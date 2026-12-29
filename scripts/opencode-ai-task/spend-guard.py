#!/usr/bin/env python3
"""Enforced per-run spend ceiling and no-progress stop from observed telemetry.

The guard reads only trusted ``CENTRAL_AGENT_METRICS`` JSON records written by
``observe-events.py``. Unreported cost is never treated as zero: the guard
reports ``unknown`` rather than claiming a provider subscription spend.
"""
import argparse
import json
import math
import os
import sys

DEFAULT_CEILING_USD = 5.0


def records_from(path):
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if not line.startswith("CENTRAL_AGENT_METRICS "):
                    continue
                try:
                    row = json.loads(line.split(" ", 1)[1])
                except (ValueError, TypeError):
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def evaluate(rows, ceiling):
    costs = [row.get("reported_cost_usd") for row in rows]
    reported = [value for value in costs if isinstance(value, (int, float)) and value >= 0]
    spent = round(sum(reported), 9) if reported else None
    if spent is not None and spent > ceiling:
        return {"status": "exceeded", "spent_usd": spent,
                "note": f"Per-run spend ceiling exceeded: reported cost ${spent} > ${ceiling}."}
    if rows and len(reported) != len(rows):
        return {"status": "unknown", "spent_usd": spent,
                "note": "Some agent telemetry reported no cost; the spend ceiling cannot be proven."}
    if not rows or not reported:
        return {"status": "unknown", "spent_usd": None,
                "note": "No reported cost telemetry is available for this run."}
    # A repeated identical usage/tool signature across consecutive failed
    # attempts means retrying again is spending without progress.
    if len(rows) >= 2:
        last, previous = rows[-2], rows[-1]
        signature = ("reported_cost_usd", "observed_tokens", "tool_calls", "step_finishes")
        if all(last.get(key) is not None and last.get(key) == previous.get(key)
               for key in signature):
            return {"status": "no-progress", "spent_usd": spent,
                    "note": "No-progress stop: two consecutive attempts produced identical usage and tool telemetry."}
    return {"status": "ok", "spent_usd": spent, "note": ""}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--metrics-file", required=True)
    parser.add_argument("--ceiling-usd", default="")
    parser.add_argument("--attempt", type=int, default=1)
    args = parser.parse_args()
    raw = args.ceiling_usd or os.environ.get("CENTRAL_RUN_COST_CEILING_USD", "")
    try:
        ceiling = float(raw) if raw else DEFAULT_CEILING_USD
        if not math.isfinite(ceiling) or ceiling < 0:
            raise ValueError
    except (ValueError, OverflowError):
        print("Invalid CENTRAL_RUN_COST_CEILING_USD", file=sys.stderr)
        return 2
    result = evaluate(records_from(args.metrics_file), ceiling)
    print(f"status={result['status']}")
    print(f"spent_usd={'' if result['spent_usd'] is None else result['spent_usd']}")
    print(f"ceiling_usd={ceiling}")
    print(f"note={result['note']}")
    if result["status"] == "exceeded":
        return 3
    if result["status"] == "no-progress":
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
