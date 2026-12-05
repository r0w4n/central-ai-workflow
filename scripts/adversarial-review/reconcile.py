#!/usr/bin/env python3
"""Recover missing and failed pre-handoff review runs from the trusted default branch."""
import json
import os
import re
from pathlib import Path
from datetime import datetime, timezone

import review
from recovery_policy import eligible, decide

def event_target(event_name, event):
    if event_name != "pull_request_target":
        return None
    p = event.get("pull_request") or {}
    if event.get("action") not in ("opened", "ready_for_review", "reopened") or type(p.get("number")) is not int:
        raise ValueError("Invalid immediate review event")
    sha = (p.get("head") or {}).get("sha", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Invalid immediate event head")
    return p["number"], sha


def scan():
    repository = os.environ["GITHUB_REPOSITORY"]
    base = os.environ["APPROVED_BASE"]
    author = os.environ["AUTOMATION_PR_AUTHOR"]
    required = json.loads(os.environ["REQUIRED_CHECKS"])
    router = os.environ["REVIEW_ROUTER"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", router):
        raise ValueError("Invalid review router filename")
    if os.environ["GITHUB_REF"] != f"refs/heads/{base}":
        raise ValueError("Recovery must run on default branch")
    endpoint = review.repo()
    failures = 0
    # Retrieve active runs across all relevant states rather than only the newest
    # page, so a long-running review cannot be mistaken for a missing review.
    def active_runs():
        return [r for status in ("queued", "in_progress", "waiting", "pending", "requested")
                for page in review.pages(f"{endpoint}/actions/workflows/{router}/runs?status={status}&per_page=100")
                for r in page["workflow_runs"]]
    target = event_target(os.environ["GITHUB_EVENT_NAME"], json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()))
    prs = ([review.api(f"{endpoint}/pulls/{target[0]}")] if target else
           [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page])
    for candidate in prs:
        if not eligible(candidate, repository, base, author):
            continue
        n = candidate["number"]
        os.environ["PR_NUMBER"] = str(n)
        try:
            p = review.pr()
            if not eligible(p, repository, base, author):
                continue
            review.check_pr(p)
            sha, base_sha = p["head"]["sha"], p["base"]["sha"]
            if target and sha != target[1]:
                continue
            comments = [c for page in review.pages(f"{endpoint}/issues/{n}/comments?per_page=100") for c in page]
            action, attempt = decide(p, comments, active_runs(), datetime.now(timezone.utc))
            print(f"PR #{n}: {action}")
            if action in ("unsafe-handoff", "exhausted"):
                marker = f"<!-- central-ai-chain-recovery-escalated head={sha} base={base_sha} -->"
                body = marker + "\n### AI review recovery: owner attention required\n\n" + (
                    "A revision handoff has no final outcome. Inspect its run and current PR head before retrying; automatic replay is unsafe."
                    if action == "unsafe-handoff" else
                    "Three recovery attempts were reserved without a completed review. Inspect Actions and issue a new /ai review when safe.")
                if review.same_snapshot(review.pr(), sha, base_sha):
                    review.gh(f"{endpoint}/issues/{n}/comments", "-X", "POST", "-f", "body=" + body)
                continue
            # The immediate trigger may queue a review before CI completes; the
            # bounded chain performs its own mandatory exact-head CI wait.
            # Recovery scans do not spend attempts while CI is red or missing.
            if action != "dispatch" or (not target and not review.required_checks_green(sha, required)):
                continue
            if not review.same_snapshot(review.pr(), sha, base_sha):
                continue
            # Durable reservation before dispatch; no blind retry of ambiguous POST.
            # A lost response consumes an attempt and the grace period.
            marker = f"<!-- central-ai-chain-recovery run={os.environ['GITHUB_RUN_ID']} attempt={attempt} head={sha} base={base_sha} -->"
            row = json.loads(review.gh(f"{endpoint}/issues/{n}/comments", "-X", "POST", "-f",
                "body=" + marker + f"\nAI review recovery attempt {attempt}/3 reserved."))
            cid = row.get("id")
            if type(cid) is not int or cid <= 0:
                raise ValueError("Missing recovery reservation ID")
            review.gh(f"{endpoint}/actions/workflows/{router}/dispatches", "-X", "POST",
                "-f", f"ref={base}", "-f", f"inputs[pr_number]={n}",
                "-f", f"inputs[expected_head]={sha}", "-f", f"inputs[expected_base]={base_sha}",
                "-f", f"inputs[reservation_id]={cid}")
        except (ValueError, OSError, KeyError, TypeError, review.subprocess.SubprocessError) as exc:
            failures += 1
            print(f"PR #{n}: reconciliation error: {review.diagnostic(exc)}")
    if failures:
        raise SystemExit(1)

if __name__ == "__main__":
    scan()
