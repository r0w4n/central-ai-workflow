#!/usr/bin/env python3
"""Advisory aggregate telemetry from OpenCode JSONL; never emit raw event data in metrics."""
import argparse
import collections
import json
import math
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from model_id import MODEL_RE  # noqa: E402

TOOLS = {"read", "grep", "glob", "list", "bash", "write", "edit", "apply_patch", "task"}
BUCKETS = ("input", "output", "reasoning", "cache_read", "cache_write", "total")


def number(v):
    return type(v) in (int, float) and 0 <= v <= 10**15 and math.isfinite(v)


def safe_log(value):
    # Preserve ordinary coding-agent diagnostics, but never replay Actions commands.
    if isinstance(value, str):
        for line in value.splitlines():
            print("agent: " + line.replace("::", ": :"), flush=True)


class Observer:
    def __init__(self, mode, attempt, model=None):
        self.mode = mode
        self.attempt = attempt
        self.model = model if isinstance(model, str) and MODEL_RE.fullmatch(model) else None
        self.shell = collections.Counter()
        self.started = 0
        self.finished = 0
        self.final_stop = False
        self.invalid = 0
        self.error_events = 0
        self.tools = collections.Counter()
        self.tool_errors = collections.Counter()
        self.totals = collections.Counter()
        self.samples = collections.Counter()
        self.seen = set()

    def accept(self, line, render=False):
        if not line.strip():
            return
        try:
            e = json.loads(line)
        except (ValueError, TypeError):
            self.invalid += 1
            return
        if not isinstance(e, dict):
            self.invalid += 1
            return
        kind = e.get("type")
        p = e.get("part")
        if kind == "error":
            self.error_events += 1
            if render:
                safe_log("OpenCode runtime error event; see process diagnostics.")
            return
        if not isinstance(p, dict):
            if kind in ("step_start", "step_finish", "tool_use"):
                self.invalid += 1
            return
        if kind in ("step_start", "step_finish", "tool_use"):
            ident = p.get("id") or p.get("callID")
            session = e.get("sessionID")
            if isinstance(ident, str) and isinstance(session, str):
                key = (session, kind, ident)
                if key in self.seen:
                    return
                self.seen.add(key)
        if kind == "step_start":
            self.started += 1
            self.final_stop = False
        elif kind == "step_finish":
            self.finished += 1
            self.final_stop = p.get("reason") == "stop"
            tokens = p.get("tokens")
            if isinstance(tokens, dict):
                cache = tokens.get("cache")
                cache = cache if isinstance(cache, dict) else {}
                fields = {k: tokens.get(k) for k in ("input", "output", "reasoning", "total")}
                fields.update(cache_read=cache.get("read"), cache_write=cache.get("write"))
                for k, v in fields.items():
                    if type(v) is int and number(v):
                        self.totals[k] += v
                        self.samples[k] += 1
            cost = p.get("cost")
            if number(cost):
                self.totals["cost"] += cost
                self.samples["cost"] += 1
        elif kind == "tool_use":
            state = p.get("state")
            if not isinstance(state, dict) or state.get("status") not in ("completed", "error"):
                self.invalid += 1
                return
            name = p.get("tool")
            name = name if isinstance(name, str) and name in TOOLS else "other"
            self.tools[name] += 1
            if state["status"] == "error":
                self.tool_errors[name] += 1
            if name == "bash":
                inputs = state.get("input")
                command = inputs.get("command") if isinstance(inputs, dict) else None
                if isinstance(command, str):
                    # Heuristics count shell invocations, not files or subprocesses.
                    self.shell["command_present"] += 1
                    if re.search(r"(?:^|[\s;&|])(?:cat|sed|head|tail|nl|less)(?:\s|$)", command):
                        self.shell["read_like"] += 1
                    if re.search(r"(?:^|[\s;&|])(?:rg|grep|find|git\s+grep)(?:\s|$)", command):
                        self.shell["search_like"] += 1
                metadata = state.get("metadata")
                if isinstance(metadata, dict):
                    exit_code = next((metadata[k] for k in ("exit", "exitCode", "exit_code")
                                      if type(metadata.get(k)) is int), None)
                    if exit_code is not None:
                        self.shell["exit_reported"] += 1
                        if exit_code != 0:
                            self.shell["nonzero"] += 1
            if render:
                safe_log("tool " + name + " (" + state["status"] + ")")
                if name == "bash":
                    # Preserve ordinary shell diagnostics, not read/search payloads.
                    safe_log(state.get("output") if state["status"] == "completed" else state.get("error"))
        elif kind == "text" and render:
            safe_log(p.get("text"))

    def result(self):
        # Some CLI versions omit the final step_finish. Never turn missing fields
        # into zero or treat reported cost as actual subscription spend.
        stream_complete = (self.finished > 0 and self.started == self.finished
                           and self.final_stop and not self.invalid and not self.error_events)
        return {
            "schema": 1, "mode": self.mode, "attempt": self.attempt, "model": self.model,
            "step_starts": self.started, "step_finishes": self.finished,
            "model_invocations": self.started if self.started else None,
            "stream_complete": stream_complete, "invalid_events": self.invalid,
            "error_events": self.error_events, "tool_calls": dict(self.tools),
            "tool_errors": dict(self.tool_errors), "shell_heuristics": dict(self.shell),
            "observed_tokens": {k: self.totals[k] if self.samples[k] else None for k in BUCKETS},
            "token_steps": {k: self.samples[k] for k in BUCKETS},
            "reported_cost_usd": round(self.totals["cost"], 9) if self.samples["cost"] else None,
            "cost_steps": self.samples["cost"],
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("implementation", "revision", "remediation", "review"), required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--model")
    parser.add_argument("--file")
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--duration-seconds", type=float)
    args = parser.parse_args()
    observer = Observer(args.mode, args.attempt, args.model)
    start = time.monotonic()
    try:
        if args.file:
            with open(args.file, encoding="utf-8", errors="replace") as f:
                for line in f:
                    observer.accept(line, args.render)
        else:
            for line in sys.stdin:
                observer.accept(line, args.render)
    except (OSError, ValueError, OverflowError, RecursionError):
        observer.invalid += 1
    result = observer.result()
    # For stream mode this is the observed process-stream interval; file mode
    # parsing time is not execution duration.
    duration = args.duration_seconds if args.file else time.monotonic() - start
    result["stream_seconds"] = round(duration, 3) if number(duration) else None
    record = json.dumps(result, sort_keys=True, allow_nan=False)
    print("CENTRAL_AGENT_METRICS " + record, flush=True)
    metrics_file = os.environ.get("CENTRAL_METRICS_FILE")
    if metrics_file:
        try:
            with open(metrics_file, "a", encoding="utf-8") as f:
                f.write("CENTRAL_AGENT_METRICS " + record + "\n")
        except OSError:
            pass
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as f:
                f.write("\n### Observed agent metrics (advisory)\n\n")
                f.write("\x60\x60\x60json\n" + record + "\n\x60\x60\x60\n")
        except OSError:
            pass


if __name__ == "__main__":
    main()
