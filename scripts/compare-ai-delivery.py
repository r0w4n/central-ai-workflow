#!/usr/bin/env python3
"""Read-only paired-task delivery report using GitHub API and advisory numeric logs."""
import argparse
import collections
from datetime import datetime, timezone
import json
import re
import subprocess
import sys
from urllib.parse import urlencode

STAMP = r"(?:\d{4}-\d{2}-\d{2}T\S+\s+)?"
METRIC = re.compile(r"^" + STAMP + r"(CENTRAL_AGENT_METRICS|CENTRAL_GRAPHIFY_METRICS) (\{.*\})$")
PROMPT = re.compile(r"^" + STAMP + r"CENTRAL_GRAPHIFY_PROMPT available=(true|false)$")
AGENT_STEPS = {"Implement the task", "Independent on-demand code review (read-only, no GitHub token)"}
TOKEN_FIELDS = ("input", "output", "reasoning", "cache_read", "cache_write", "total")


def gh(endpoint, raw=False):
    text = subprocess.check_output(["gh", "api", "--method", "GET", endpoint],
                                   text=True, encoding="utf-8", errors="replace", timeout=90)
    return text if raw else json.loads(text)


def pages(endpoint, key=None):
    sep = "&" if "?" in endpoint else "?"
    result = []
    for page in range(1, 101):
        data = gh(f"{endpoint}{sep}per_page=100&page={page}")
        items = data[key] if key else data
        result.extend(items)
        if len(items) < 100:
            return result
    raise ValueError("Pagination limit reached")


def elapsed(start, end):
    if not start or not end:
        return None
    seconds = (datetime.fromisoformat(end.replace("Z", "+00:00")) -
               datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
    return round(seconds, 3) if seconds >= 0 else None


def parse_metrics(log):
    agents, graphs, prompts = [], [], []
    for line in log.splitlines():
        line = line.strip()
        match = METRIC.fullmatch(line)
        if match:
            try:
                record = json.loads(match[2])
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("schema") == 1:
                if match[1] == "CENTRAL_AGENT_METRICS":
                    agents.append(record)
                else:
                    graphs.append(record)
        else:
            match = PROMPT.fullmatch(line)
            if match:
                prompts.append(match[1] == "true")
    return agents, graphs, prompts


def trusted_comments(comments):
    return [c for c in comments if c.get("user", {}).get("login") == "github-actions[bot]"
            and c.get("user", {}).get("type") == "Bot"
            and (c.get("body") or "").startswith("<!-- central-ai-")]


def linked_runs(repo, comments):
    result = set()
    for c in trusted_comments(comments):
        body = c["body"]
        marker = body.split("-->", 1)[0]
        result.update(int(x) for x in re.findall(r"\brun=(\d+)\b", marker))
        result.update(int(x) for x in re.findall(
            r"https://github\.com/" + re.escape(repo) + r"/actions/runs/(\d+)", body, re.I))
    return result


def review_history(comments, head):
    history = []
    for c in trusted_comments(comments):
        body = c["body"]
        verdict = re.search(r"^### Independent AI review:\s*([^\n]+)", body, re.M)
        if not verdict:
            continue
        reviewed = re.search(r"^Reviewed commit:\s*[\x60]?([0-9a-f]{40})", body, re.M)
        counts = collections.Counter(re.findall(r"^\s*(P[0-3])\b", body, re.M))
        criteria = collections.Counter(re.findall(r"^\s*(MET|UNMET|UNVERIFIED|ADVISORY):", body, re.M))
        history.append({"at": c.get("created_at"), "verdict": verdict[1].strip(),
                        "head": reviewed[1] if reviewed else None,
                        "findings": {p: counts[p] for p in ("P0", "P1", "P2", "P3")},
                        "criteria": dict(criteria), "url": c.get("html_url")})
    history.sort(key=lambda r: r["at"] or "")
    exact = [r for r in history if r["head"] == head]
    return {"reviews": history, "latest_exact_head": exact[-1] if exact else None}


def aggregate(records, missing_jobs):
    result = {}
    for mode in ("implementation", "revision", "remediation", "review", "all"):
        selected = [r for r in records if mode == "all" or r.get("mode") == mode]
        fields = {}
        for k in TOKEN_FIELDS:
            vals = [r.get("observed_tokens", {}).get(k) for r in selected]
            known = [v for v in vals if type(v) is int and v >= 0]
            fields[k] = {"observed_sum": sum(known) if known else None,
                         "complete": bool(selected) and not missing_jobs and all(
                             r.get("stream_complete") is True and
                             type(r.get("observed_tokens", {}).get(k)) is int and
                             r.get("token_steps", {}).get(k) == r.get("step_finishes")
                             for r in selected)}
        costs = [r["reported_cost_usd"] for r in selected
                 if type(r.get("reported_cost_usd")) in (float, int)]
        tools = collections.Counter()
        shell = collections.Counter()
        for r in selected:
            tools.update(r.get("tool_calls", {}))
            shell.update(r.get("shell_heuristics", {}))
        result[mode] = {"observed_attempts": len(selected), "observed_tokens": fields,
                        "reported_cost_usd_not_billing": round(sum(costs), 9) if costs else None,
                        "reported_cost_complete": bool(selected) and not missing_jobs and all(
                            r.get("stream_complete") is True and r.get("reported_cost_usd") is not None
                            and r.get("cost_steps") == r.get("step_finishes") for r in selected),
                        "observed_tool_calls": dict(tools), "observed_shell_heuristics": dict(shell)}
    return result


def arm(repo, issue, initial_run, pr_number, extras):
    prefix = "repos/" + repo
    initial = gh(f"{prefix}/actions/runs/{initial_run}")
    spec = gh(f"{prefix}/issues/{issue}")
    warnings = []
    if not pr_number:
        candidates = pages(f"{prefix}/pulls?" + urlencode(
            {"state": "all", "head": f"{repo.split('/')[0]}:ai/issue-{issue}"}))
        pr_number = candidates[0]["number"] if len(candidates) == 1 else None
        if len(candidates) > 1:
            warnings.append("Multiple PR candidates; supply an explicit PR number.")
    pr = gh(f"{prefix}/pulls/{pr_number}") if pr_number else None
    if pr and pr.get("head", {}).get("ref") != f"ai/issue-{issue}":
        raise ValueError(f"PR #{pr_number} does not match issue #{issue}")
    comments = pages(f"{prefix}/issues/{pr_number}/comments") if pr else []
    runs = {initial_run, *extras} | linked_runs(repo, comments)
    start = initial.get("created_at") or initial.get("run_started_at")
    records, graph_records, jobs, missing_jobs = [], [], [], []
    for run_id in sorted(runs):
        try:
            rows = pages(f"{prefix}/actions/runs/{run_id}/jobs?filter=all", "jobs")
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            warnings.append(f"Run {run_id}: job list unavailable.")
            missing_jobs.append({"run": run_id, "job": None})
            continue
        for job in rows:
            steps = [s for s in job.get("steps", []) if s.get("name") in AGENT_STEPS
                     and s.get("started_at") and s.get("conclusion") != "skipped"]
            if not steps:
                continue
            seconds = [elapsed(s.get("started_at"), s.get("completed_at")) for s in steps]
            setup = [s for s in job.get("steps", [])
                     if "Graphify" in s.get("name", "") and "graph" in s.get("name", "").lower()
                     and s.get("conclusion") != "skipped"
                     and "Summarize" not in s.get("name", "")]
            row = {"run": run_id, "job": job["id"], "name": job["name"],
                   "conclusion": job.get("conclusion"), "agent_step_seconds": seconds,
                   "graph_setup_steps": [{"name": s["name"], "seconds": elapsed(
                       s.get("started_at"), s.get("completed_at"))} for s in setup]}
            try:
                a, g, p = parse_metrics(gh(f"{prefix}/actions/jobs/{job['id']}/logs", raw=True))
            except (subprocess.SubprocessError, OSError, ValueError):
                a, g, p = [], [], []
            if not a:
                missing_jobs.append({"run": run_id, "job": job["id"]})
            row["agent_records"] = a
            row["graph_records"] = g
            row["graph_prompt_available"] = p
            records.extend(a)
            graph_records.extend(g)
            jobs.append(row)
    timeline = pages(f"{prefix}/issues/{pr_number}/timeline") if pr else []
    ready = sorted(e["created_at"] for e in timeline
                   if e.get("event") == "ready_for_review" and e.get("created_at"))
    head = pr["head"]["sha"] if pr else None
    checks = []
    if head:
        try:
            check_rows = pages(f"{prefix}/commits/{head}/check-runs", "check_runs")
            checks = [{"name": c.get("name"), "conclusion": c.get("conclusion"),
                       "status": c.get("status")} for c in check_rows]
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            warnings.append("Exact-head checks unavailable.")
    if missing_jobs:
        warnings.append("Missing/expired or older agent logs: usage totals are partial, not zero.")
    if pr and not ready and not pr.get("draft"):
        warnings.append("PR is not draft but no readiness transition was recorded; timing unknown.")
    agent_seconds = [s for j in jobs for s in j["agent_step_seconds"]]
    return {
        "issue": issue, "initial_run": initial_run, "initial_base_sha": initial.get("head_sha"),
        "initial_workflow": initial.get("path"), "initial_event": initial.get("event"),
        "initial_conclusion": initial.get("conclusion"),
        "initial_workflow_seconds": elapsed(start, initial.get("updated_at"))
        if initial.get("status") == "completed" else None,
        "pr": pr_number, "pr_state": (("merged" if pr.get("merged_at") else
                    "closed_without_merge" if pr.get("state") == "closed" else
                    "draft" if pr.get("draft") else "open_ready") if pr else "no_pr"),
        "pr_head": head, "first_ready_at": ready[0] if ready else None,
        "seconds_to_first_ready": elapsed(start, ready[0]) if ready else None,
        "seconds_to_latest_ready": elapsed(start, ready[-1]) if ready else None,
        "seconds_to_merge": elapsed(start, pr.get("merged_at")) if pr else None,
        "observation_seconds": elapsed(start, (pr.get("closed_at") if pr else None)
                                       or datetime.now(timezone.utc).isoformat()),
        "observed_agent_step_seconds": sum(s for s in agent_seconds if s is not None)
        if any(s is not None for s in agent_seconds) else None,
        "graph_records": graph_records, "usage": aggregate(records, missing_jobs),
        "review": review_history(comments, head), "exact_head_checks": checks,
        "jobs": jobs, "missing_agent_telemetry_jobs": missing_jobs,
        "warnings": warnings, "correlated_runs": sorted(runs),
    }, spec.get("title"), spec.get("body")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True)
    for side in ("a", "b"):
        p.add_argument(f"--{side}-issue", type=int, required=True)
        p.add_argument(f"--{side}-run", type=int, required=True)
        p.add_argument(f"--{side}-pr", type=int)
        p.add_argument(f"--{side}-extra-run", type=int, action="append", default=[])
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        p.error("Expected owner/repository")
    a, at, ab = arm(args.repo, args.a_issue, args.a_run, args.a_pr, args.a_extra_run)
    b, bt, bb = arm(args.repo, args.b_issue, args.b_run, args.b_pr, args.b_extra_run)
    print(json.dumps({"schema": 1, "repo": args.repo,
                      "same_current_issue_text": (at, ab) == (bt, bb),
                      "same_initial_base": bool(a["initial_base_sha"]) and
                      a["initial_base_sha"] == b["initial_base_sha"],
                      "a": a, "b": b,
                      "caveat": "Advisory observed data; run linkage and telemetry may be incomplete. "
                      "Readiness is not merge or proof of correctness. No causal inference from one pair."},
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
