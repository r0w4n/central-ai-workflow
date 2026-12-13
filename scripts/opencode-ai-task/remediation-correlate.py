#!/usr/bin/env python3
"""Bounded cross-PR correlation of CI remediation failure signatures.

This is a read-only advisor to the remediation gate. It never edits a branch,
marks checks green or merges. It only answers: is another open AI pull request
in this repository actively remediating the same structured failure signature?

A match defers the current dispatch for one bounded observation window. It does
not suppress it permanently: once the other episode ends, becomes stale or the
head changes, the next event dispatches normally.

Modes:
  scan    Read open AI PRs and print decision=dispatch|wait, source_pr, reason.
  decide  Pure decision from a JSON episode list (tests/observability).

Environment for scan: REPOSITORY, PR_NUMBER, APPROVED_BASE,
AUTOMATION_PR_AUTHOR, SIGNATURE, optional NOW and STALE_SECONDS.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adversarial-review"))
from recovery_policy import REMEDIATION, eligible, first, trusted  # noqa: E402

MAX_PRS = 50
STALE_SECONDS = 7200
ACTIVE = ("in_progress", "ci-retry")


def pages(endpoint):
    raw = subprocess.check_output(["gh", "api", "--paginate", "--slurp", endpoint],
                                  text=True, timeout=40)
    return [row for page in json.loads(raw) for row in page]


def latest_ci_episode(p, comments):
    """Newest trusted CI remediation record for one PR, or None."""
    rows = []
    for c in comments:
        if not trusted(c, p) or type(c.get("id")) is not int:
            continue
        match = REMEDIATION.fullmatch(first(c))
        if not match or int(match[1]) != p["number"] or (match[8] or "ci") != "ci":
            continue
        rows.append({"id": c["id"], "pr": p["number"], "status": match[5],
                     "head": match[7], "run": match[6],
                     "signature": match[10] or "",
                     "signatures": [row for row in (match[11] or "").split(",") if row],
                     "updated_at": c.get("updated_at") or c.get("created_at") or ""})
    return max(rows, key=lambda row: row["id"]) if rows else None


def epoch(value):
    from datetime import datetime
    if not value:
        return 0
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def signature_set(value):
    if isinstance(value, (list, tuple, set)):
        rows = value
    else:
        rows = str(value or "").split(",")
    return {row for row in rows if row}


def correlate(signature, pr_number, episodes, now, stale_seconds=STALE_SECONDS):
    """Decide whether any identical test signature is actively owned elsewhere.

    A PR with a mix of shared and unique failures may still defer on the shared
    part; its unique failures stay on its own record and are not suppressed.
    """
    current = signature_set(signature)
    if not current:
        return "dispatch", "", "no structured failure signature"
    active = []
    for row in episodes:
        if (row.get("pr") == pr_number or row.get("status") not in ACTIVE
                or now - int(row.get("updated_epoch") or 0) >= stale_seconds):
            continue
        shared = current & signature_set(row.get("signatures") or row.get("signature"))
        if shared:
            active.append((len(shared), row))
    if not active:
        return "dispatch", "", "no active identical signature"
    shared, source = max(active, key=lambda item: (item[0], item[1].get("updated_epoch") or 0,
                                                   item[1].get("pr") or 0))
    return ("wait", str(source["pr"]),
            f"an identical failure signature is actively being remediated ({shared} shared)")


def scan():
    repository = os.environ["REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    base = os.environ["APPROVED_BASE"]
    author = os.environ["AUTOMATION_PR_AUTHOR"]
    signature = os.environ.get("SIGNATURE", "")
    now = int(os.environ.get("NOW") or __import__("time").time())
    stale = int(os.environ.get("STALE_SECONDS") or STALE_SECONDS)
    episodes = []
    try:
        pulls = pages(f"repos/{repository}/pulls?state=open&base={base}&per_page=100")[:MAX_PRS]
        for p in pulls:
            if p.get("number") == number or not eligible(p, repository, base, author):
                continue
            comments = pages(f"repos/{repository}/issues/{p['number']}/comments?per_page=100")
            episode = latest_ci_episode(p, comments)
            if episode:
                episodes.append({**episode, "updated_epoch": epoch(episode["updated_at"])})
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
        # Correlation is an optimisation. Unavailable evidence must never
        # suppress a legitimate remediation; report and dispatch.
        print(f"::warning::Shared-failure correlation unavailable: {type(exc).__name__}")
        return {"decision": "dispatch", "source_pr": "", "reason": "correlation evidence unavailable"}
    decision, source, reason = correlate(signature, number, episodes, now, stale)
    return {"decision": decision, "source_pr": source, "reason": reason}


def main(argv):
    mode = argv[1] if len(argv) > 1 else "scan"
    if mode == "scan":
        result = scan()
    elif mode == "decide" and len(argv) == 6:
        signature, number, episodes, now, stale = argv[2:]
        decision, source, reason = correlate(
            signature, int(number), json.loads(episodes), int(now), int(stale))
        result = {"decision": decision, "source_pr": source, "reason": reason}
    else:
        print("usage: remediation-correlate.py scan | decide SIGNATURE PR EPISODES NOW STALE",
              file=sys.stderr)
        return 2
    for key in ("decision", "source_pr", "reason"):
        print(f"{key}={result[key]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
