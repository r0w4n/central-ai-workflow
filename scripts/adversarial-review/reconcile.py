#!/usr/bin/env python3
"""Recover missing and failed pre-handoff review runs from the trusted default branch."""
import json
import os
import re
import time
from datetime import datetime, timezone

import review
from recovery_policy import eligible, checkpoint_recovered, decide

# One finite controller observes its dispatches through to a durable outcome.
# No cron tick, workflow_run recursion, or human comment is needed to advance
# an ambiguous dispatch or a failed pre-handoff worker. All state remains in
# GitHub comments/runs, so interruption does not reset the attempt budget.
POLL_SECONDS = 30
WATCH_SECONDS = 5 * 60 * 60 + 50 * 60
CHECK_SETTLE_SECONDS = 5 * 60


def scan(wait_for_checks=False):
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
    # Trigger payloads are wake-up signals only. Never trust a CI artifact,
    # branch checkout, PR number, or result supplied by the preceding workflow.
    prs = [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page]
    pending = False
    runs = active_runs() if any(eligible(p, repository, base, author) for p in prs) else []
    for candidate in prs:
        if not eligible(candidate, repository, base, author):
            continue
        n = candidate["number"]
        os.environ["PR_NUMBER"] = str(n)
        try:
            p = review.pr()
            if not eligible(p, repository, base, author):
                continue
            try:
                review.check_pr(p)
            except review.ReviewPolicyError as exc:
                # One stale PR with a closed/unauthorised source issue must
                # not stop observation of unrelated valid obligations.
                print(f"PR #{n}: skipped: {review.diagnostic(exc)}")
                continue
            sha, base_sha = p["head"]["sha"], p["base"]["sha"]
            if os.environ.get("SYNC_BEFORE_REVIEW") == "true" and (base_sha != review.base_tip() or not review.base_fresh(sha, base_sha)):
                print(f"PR #{n}: waiting for branch synchronization")
                continue
            comments = [c for page in review.pages(f"{endpoint}/issues/{n}/comments?per_page=100") for c in page]
            if not checkpoint_recovered(p, comments):
                print(f"PR #{n}: recovery checkpoint still pending")
                continue
            action, attempt = decide(p, comments, runs, datetime.now(timezone.utc))
            print(f"PR #{n}: {action}")
            if action in ("active", "grace"):
                pending = True
                continue
            if action in ("unsafe-handoff", "exhausted"):
                marker = f"<!-- central-ai-chain-recovery-escalated head={sha} base={base_sha} -->"
                body = marker + "\n### AI review recovery: owner attention required\n\n" + (
                    "A revision handoff has no final outcome. Inspect its run and current PR head before retrying; automatic replay is unsafe."
                    if action == "unsafe-handoff" else
                    "Three recovery attempts were reserved without a completed review. Inspect Actions and issue a new /ai review when safe.")
                if review.same_snapshot(review.pr(), sha, base_sha):
                    review.gh(f"{endpoint}/issues/{n}/comments", "-X", "POST", "-f", "body=" + body)
                continue
            # CI completion wakes the controller. Missing/red checks never
            # spend review attempts; another completion will wake it again.
            if action != "dispatch":
                continue
            if not review.required_checks_green(sha, required):
                # workflow_run may precede Checks API visibility. Give reads a
                # bounded settling window without reserving a model attempt.
                pending = pending or wait_for_checks
                continue
            if not review.same_snapshot(review.pr(), sha, base_sha):
                continue
            pending = True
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
            pending = True
            print(f"PR #{n}: reconciliation error: {review.diagnostic(exc)}")
    return pending, failures


def watch():
    started = time.monotonic()
    deadline = started + WATCH_SECONDS
    failed_scans = 0
    while True:
        try:
            pending, failures = scan(wait_for_checks=time.monotonic() - started < CHECK_SETTLE_SECONDS)
        except (ValueError, OSError, KeyError, TypeError, review.subprocess.SubprocessError) as exc:
            print(f"Reconciliation read failed: {review.diagnostic(exc)}")
            pending, failures = True, 1
        failed_scans = failed_scans + 1 if failures else 0
        # API outages are exceptional; do not loop forever or reset durable
        # reservations. Other CI events, pushes and the sweep can resume later.
        if failed_scans >= 3:
            raise SystemExit("Three consecutive reconciliation failures")
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise SystemExit("Review observation deadline reached; durable state retained")
        time.sleep(POLL_SECONDS)

if __name__ == "__main__":
    watch()
