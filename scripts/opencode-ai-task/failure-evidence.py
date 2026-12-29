#!/usr/bin/env python3
"""Build one bounded, typed failure record from trusted agent telemetry.

The record names the model that actually ran, the outcome, the exit reason and
the observed stream state (error events, step counts, stream completeness). It
carries no model output and no secrets. Agents and consumer repositories cannot
influence these values: only the trusted launcher, metrics observer and exit
status are read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_id import MODEL_RE, model_name as shared_model_name  # noqa: E402

METRICS_PREFIX = "CENTRAL_AGENT_METRICS "
EXIT_REASONS = {124: "timeout", 137: "killed", 42: "diagnostic-guard"}


def model_name(value: str) -> str:
    return shared_model_name(value, "unknown")


def exit_reason(code: int | None) -> str:
    if code is None:
        return "none"
    return EXIT_REASONS.get(code, f"exit-{code}")


def read_metrics(path: str | None) -> dict:
    """Read the last trusted metrics record; missing or malformed is unknown."""
    if not path:
        return {}
    file = Path(path)
    if not file.is_file():
        return {}
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lines = text.splitlines()
    for line in reversed(lines):
        candidate = line.strip()
        if candidate.startswith(METRICS_PREFIX):
            candidate = candidate[len(METRICS_PREFIX):]
        if not candidate.startswith("{"):
            continue
        try:
            value = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    return {}


def build(mode: str, attempt: int, model: str, outcome: str,
          exit_code: int | None, reason: str, metrics: dict) -> dict:
    def field(key, default=None):
        value = metrics.get(key)
        return value if value is not None else default

    return {
        "schema": 1,
        "mode": mode,
        "attempt": attempt,
        "model": model_name(model),
        "outcome": outcome if isinstance(outcome, str) and outcome else "failed",
        "exit_code": exit_code,
        "exit_reason": reason or exit_reason(exit_code),
        "error_events": field("error_events"),
        "invalid_events": field("invalid_events"),
        "stream_complete": field("stream_complete"),
        "step_starts": field("step_starts"),
        "step_finishes": field("step_finishes"),
        "telemetry_model": field("model"),
        "observed_tokens": metrics.get("observed_tokens"),
        "reported_cost_usd": metrics.get("reported_cost_usd"),
        "stream_seconds": metrics.get("stream_seconds"),
    }


def summary(record: dict) -> str:
    entries = []
    for key in ("attempt", "model", "outcome", "exit_reason", "error_events",
                "stream_complete", "step_starts", "step_finishes"):
        value = record.get(key)
        if value is not None:
            entries.append(f"{key}={value}")
    if record.get("exit_code") is not None and "exit_code" not in record["exit_reason"]:
        entries.append(f"exit_code={record['exit_code']}")
    return " ".join(entries)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--outcome", default="failed")
    parser.add_argument("--exit-code", type=int)
    parser.add_argument("--reason", default="")
    parser.add_argument("--metrics-file")
    parser.add_argument("--output")
    args = parser.parse_args()
    record = build(args.mode, args.attempt, args.model, args.outcome,
                   args.exit_code, args.reason, read_metrics(args.metrics_file))
    encoded = json.dumps(record, sort_keys=True, allow_nan=False)
    if args.output:
        Path(args.output).write_text(encoded + "\n", encoding="utf-8")
    print(summary(record), flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError) as error:
        print(f"failure evidence unavailable: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
