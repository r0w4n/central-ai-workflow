#!/usr/bin/env python3
"""Recover missing and failed pre-handoff review runs from the trusted default branch."""
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone

import review
import recovery_policy as policy
import assessments
from recovery_policy import eligible, checkpoint_recovered, decide, handoff_run_ids, trusted, first, REMEDIATION
from recovery_policy import GRACE_SECONDS
import event_scope

# A short observation window absorbs CI visibility delays. Completion events
# and the consumer's scheduled fallback resume durable reservations after it.
# No run needs to occupy the workflow queue for hours while a reviewer works.
POLL_SECONDS = 30
WATCH_SECONDS = 5 * 60 + 50
CHECK_SETTLE_SECONDS = 5 * 60
REPORT_SCRIPT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..",
                                             "delivery-report", "delivery-status.sh"))


def report_delivery(p, status_value, reason, next_step):
    """Best-effort progress in the sticky delivery status; never affects policy.

    Machine-readable reservation/consumption markers remain authoritative.
    This only gives the owner the meaningful human-facing state, and a failed
    report is logged without changing the recovery decision.
    """
    env = {**os.environ, "PR_NUMBER": str(p["number"]),
           "DELIVERY_REASON": reason, "DELIVERY_NEXT": next_step}
    try:
        subprocess.run(["bash", REPORT_SCRIPT, "stage", "independent-review", status_value],
                       env=env, timeout=90, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"PR #{p['number']}: delivery report unavailable: {review.diagnostic(exc)}")


def reconcile_terminal_statuses(p, comments, observed, now):
    """Close stale live-status claims from completed workers without replaying AI."""
    endpoint = review.repo()
    changed = False
    for c in comments:
        if not trusted(c, p) or type(c.get("id")) is not int:
            continue
        line = first(c)
        remediation = REMEDIATION.fullmatch(line)
        revision = re.fullmatch(r"<!-- central-ai-revision comment=([1-9][0-9]*) status=accepted run=([1-9][0-9]*) -->", line)
        if remediation and (int(remediation[1]) != p["number"] or remediation[5] != "in_progress"):
            continue
        if not remediation and not revision:
            continue
        rid = remediation[6] if remediation else revision[2]
        run = observed.get(rid, {})
        if run.get("status") != "completed":
            continue
        stamp = datetime.fromisoformat(c["updated_at"].replace("Z", "+00:00"))
        if (now - stamp).total_seconds() < GRACE_SECONDS:
            continue
        current = review.api(f"{endpoint}/issues/comments/{c['id']}")
        if current.get("body") != c.get("body"):
            continue
        if remediation:
            marker = line.replace("status=in_progress", "status=escalated")
            reason = ("The remediation workflow finished without updating its status. "
                      "Inspect the run and exact-head CI; the current PR head is " + p["head"]["sha"] +
                      ". No coding run was replayed.")
        else:
            marker = line.replace("status=accepted", "status=failed")
            reason = ("The revision workflow finished without a terminal status. "
                      "Inspect its run and current PR head before requesting a new review; "
                      "the coding handoff was not replayed.")
        review.gh(f"{endpoint}/issues/comments/{c['id']}", "-X", "PATCH", "-f",
                  "body=" + marker + "\n### Central AI status reconciled: owner attention required\n\n" +
                  reason + "\n\nWorkflow run: " + run.get("html_url", ""))
        print(f"PR #{p['number']}: reconciled completed worker run {rid}")
        changed = True
    return changed


def stale_status_run_ids(p, comments, now):
    ids = set()
    for c in comments:
        if not trusted(c, p):
            continue
        line = first(c)
        remediation = REMEDIATION.fullmatch(line)
        revision = re.fullmatch(r"<!-- central-ai-revision comment=[1-9][0-9]* status=accepted run=([1-9][0-9]*) -->", line)
        if remediation and remediation[5] == "in_progress" and remediation[6] != "0":
            rid = remediation[6]
        elif revision:
            rid = revision[1]
        else:
            continue
        stamp = datetime.fromisoformat(c["updated_at"].replace("Z", "+00:00"))
        if (now - stamp).total_seconds() >= GRACE_SECONDS:
            ids.add(rid)
    return ids


def discover_status():
    endpoint = review.repo()
    base = os.environ["APPROVED_BASE"]
    scope = event_scope.scope_for(os.environ.get("GITHUB_EVENT_NAME", ""),
                                  event_scope.load_event())
    prs = [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page]
    prs = event_scope.filter_pulls(prs, scope)
    print(f"Status discovery: {scope.describe()}; {len(prs)} pull request(s)")
    candidates = []
    for p in prs:
        if not eligible(p, os.environ["GITHUB_REPOSITORY"], base, os.environ["AUTOMATION_PR_AUTHOR"]):
            continue
        comments = [c for page in review.pages(f"{endpoint}/issues/{p['number']}/comments?per_page=100") for c in page]
        if stale_status_run_ids(p, comments, datetime.now(timezone.utc)):
            candidates.append(p["number"])
    review.require(len(candidates) <= 100, "Too many stale status candidates")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("prs=" + json.dumps(candidates, separators=(",", ":")) + "\n")


def reconcile_status_one():
    endpoint = review.repo()
    review.require(os.environ["GITHUB_REF"] == f"refs/heads/{os.environ['APPROVED_BASE']}",
                   "Status reconciliation must run from the default branch")
    p = review.pr()
    review.require(eligible(p, os.environ["GITHUB_REPOSITORY"], os.environ["APPROVED_BASE"],
                            os.environ["AUTOMATION_PR_AUTHOR"]), "Status PR is no longer eligible")
    comments = [c for page in review.pages(f"{endpoint}/issues/{p['number']}/comments?per_page=100") for c in page]
    ids = stale_status_run_ids(p, comments, datetime.now(timezone.utc))
    observed = {}
    for rid in ids:
        observed[rid] = review.api(f"{endpoint}/actions/runs/{rid}")
    reconcile_terminal_statuses(p, comments, observed, datetime.now(timezone.utc))


def requirements_digest(issue, comments, endpoint, p, cache):
    """Owner-controlled requirement fingerprint; base and bot traffic excluded."""
    number = int(re.fullmatch(r"ai/issue-([1-9][0-9]*)", p["head"]["ref"])[1])
    if "_claim_comments" in issue:
        issue_comments = issue["_claim_comments"]
    else:
        key = ("issue-comments", number)
        if key not in cache:
            cache[key] = [c for page in review.pages(
                f"{endpoint}/issues/{number}/comments?per_page=100") for c in page]
        issue_comments = cache[key]

    def owner(rows):
        return [c.get("body") for c in rows
                if (c.get("user") or {}).get("login") == review.OWNER
                and (c.get("user") or {}).get("type") == "User"
                and not (c.get("body") or "").strip().startswith("/ai review")]

    payload = {"title": issue.get("title"), "issue": issue.get("body"),
               "issue_comments": owner(issue_comments), "pr_comments": owner(comments)}
    if issue.get("_requirements") is not None:
        # The frozen effective record also captures linked owner decisions that
        # are not comments on this issue.
        payload["effective_requirements"] = issue["_requirements"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def work_identity(issue, comments, endpoint, p, sha, cache, policy_identity=None):
    """Durable work state, or None when trusted reads are unavailable."""
    try:
        key = ("files", sha)
        if key not in cache:
            files = review.reviewed_file_fingerprints(p)
            # The PR's own file blobs, not the moving base tree: a base merge
            # must not look like new work.
            cache[key] = hashlib.sha256(
                json.dumps(sorted(files.items())).encode()).hexdigest()
        return policy.work_identity(cache[key],
                                    requirements_digest(issue, comments, endpoint, p, cache),
                                    os.environ["CENTRAL_SHA"], policy_identity)
    except (ValueError, OSError, KeyError, TypeError, review.subprocess.SubprocessError) as exc:
        print(f"PR #{p['number']}: recovery identity unavailable: {review.diagnostic(exc)}")
        return None


def record_verification_obligation(p, comments, work=None):
    """Publish one deduplicated hosted-verification obligation.

    Returns the trusted evidence-pending state, or None when no exact-snapshot
    assessment can be validated. The record is idempotent per obligation
    identity: a repeated sweep adds nothing, and a concurrent duplicate is
    harmless because it writes the identical marker.
    """
    info = policy.verification_state(comments, p, review.base_contains)
    if info is None:
        return None
    if not policy.obligation_recorded(comments, p, info["obligation"]):
        review.gh(f"{review.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
                  "body=" + policy.verification_obligation(info, p, work))
    return info


def latest_remediation_status(comments, p):
    """Newest trusted CI or conflict remediation state, if any.

    A terminal escalation is a stop for this work state, not a reason to keep
    reserving review attempts or dispatching no-op workflows. The gate remains
    authoritative: this is only a read of its durable sticky records.
    """
    rows = []
    for c in comments:
        if not trusted(c, p) or type(c.get("id")) is not int:
            continue
        m = REMEDIATION.fullmatch(first(c))
        if m and int(m[1]) == p["number"]:
            rows.append((c["id"], {"status": m[5], "kind": m[8] or "ci", "head": m[7]}))
    return max(rows, key=lambda row: row[0])[1] if rows else None


CATCH_UP_LIMIT = 3
# Bounded fan-out for per-PR reservation jobs. Discovery is read-only; each
# selected pull request revalidates itself in its own short concurrency slot.
TARGET_LIMIT = 20


def catch_up_candidates(inventory, scoped, repository, base, author, runs=()):
    """Oldest eligible out-of-scope pull requests for one bounded catch-up.

    A targeted wake still reconciles its own target first. These extra
    candidates let a cancelled or failed final wake recover a green pull
    request without waiting for the hourly full sweep. Ordering is the pull
    request's durable ``updated_at``: GitHub advances it whenever Central
    writes a reservation or status, so a handled pull request moves behind
    unhandled ones instead of being selected forever. The caller stops after
    the first dispatch, so at most one catch-up review is reserved, while a
    reserved, held or otherwise settled older candidate cannot starve the
    next one. Already-active targets are removed *before* truncation: three
    older PRs with live workers must not hide a fourth due PR forever.
    Selection reads only the inventory row; the caller re-reads live identity
    before reserving.
    """
    numbers = {p.get("number") for p in scoped}
    rows = [p for p in inventory
            if p.get("number") not in numbers
            and eligible(p, repository, base, author)]
    rows.sort(key=lambda p: (str(p.get("updated_at") or p.get("created_at") or ""),
                             p["number"]))
    rows = [p for p in rows if not policy.active_for(runs, p)]
    return rows[:CATCH_UP_LIMIT]


def active_review_runs(endpoint, router):
    """Review-router runs in every non-terminal state (single implementation)."""
    return [r for status in ("queued", "in_progress", "waiting", "pending", "requested")
            for page in review.pages(f"{endpoint}/actions/workflows/{router}/runs?status={status}&per_page=100")
            for r in page["workflow_runs"]]


def discover_targets(inventory, scoped, repository, base, author, runs, full=False):
    """Bounded, fair list of pull requests that deserve a reservation pass.

    A targeted wake keeps its named targets first. A full sweep has no named
    target, so the whole inventory is ordered by durable ``updated_at`` before
    truncation: otherwise GitHub's newest-first listing would let twenty newer
    settled pull requests starve an older due one forever. Active targets are
    filtered before the bound is applied. Read-only: live head, holds and
    workers are revalidated per PR inside the short lock.
    """
    def order(rows):
        return sorted(rows, key=lambda p: (str(p.get("updated_at") or p.get("created_at") or ""),
                                          p["number"]))

    ordered = [p for p in scoped if eligible(p, repository, base, author)]
    if full:
        ordered = order(ordered)
    seen = {p.get("number") for p in ordered}
    rest = [p for p in inventory
            if p.get("number") not in seen
            and eligible(p, repository, base, author)]
    ordered.extend(order(rest))
    ordered = [p for p in ordered if not policy.active_for(runs, p)]
    return ordered[:TARGET_LIMIT]


def reservation_wait(comments, p, now, work=None):
    """Age of the newest current review reservation and its remaining grace."""
    rows = []
    for c in comments:
        if not trusted(c, p) or not c.get("created_at"):
            continue
        m = policy.RESERVATION.fullmatch(first(c))
        if not m:
            continue
        if work and m[5] == work.get("signature"):
            rows.append(c)
        elif m[3] == p["head"]["sha"] and m[4] == p["base"]["sha"]:
            rows.append(c)
    if not rows:
        return None
    latest = max(rows, key=lambda c: c["id"] if type(c.get("id")) is int else 0)
    stamp = datetime.fromisoformat(latest["created_at"].replace("Z", "+00:00"))
    age = max(int((now - stamp).total_seconds()), 0)
    return age, max(GRACE_SECONDS - age, 0)


def scan(wait_for_checks=False, cache=None, catch_up=True, target=None):
    cache = {} if cache is None else cache
    # A watch may pass one mutable state so the bounded catch-up is spent at
    # most once per invocation, not once per poll; an unreadable candidate is
    # retried (and the existing consecutive-failure stop still applies).
    catch_state = catch_up if isinstance(catch_up, dict) else {"spent": False}
    catch_enabled = catch_up if isinstance(catch_up, bool) else True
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
    runs_cache = {"loaded": False, "rows": []}

    def active_runs():
        # Active-run discovery is reused across the whole pass: neither the
        # candidate loop nor a catch-up lookup repeats the status fan-out.
        if not runs_cache["loaded"]:
            runs_cache["rows"] = active_review_runs(endpoint, router)
            runs_cache["loaded"] = True
        return runs_cache["rows"]
    # Trigger payloads are wake-up signals only. Never trust a CI artifact,
    # branch checkout, PR number, or result supplied by the preceding workflow;
    # the event only narrows which live pull requests this run revalidates.
    scope = event_scope.scope_for(os.environ.get("GITHUB_EVENT_NAME", ""),
                                  event_scope.load_event())
    inventory = ([] if target is not None else
                 [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page])
    if target is not None:
        # Per-PR reservation job: its concurrency key already names this pull
        # request, so no inventory fan-out is needed. Re-read live identity.
        os.environ["PR_NUMBER"] = str(target)
        current = review.pr()
        prs = [current] if eligible(current, repository, base, author) else []
        catch = []
    else:
        prs = event_scope.filter_pulls(inventory, scope)
        if scope.full:
            prs.sort(key=lambda p: (str(p.get("updated_at") or p.get("created_at") or ""),
                                    p.get("number", 0)))
    print(f"Reconciliation scan: {scope.describe()}; {len(prs)} pull request(s)")
    pending = False
    # A targeted wake is a hint, not proof that every other obligation is
    # handled. On a healthy targeted scan, reconcile the oldest out-of-scope
    # candidates too, stopping at one dispatch; the full sweep remains the
    # quiet-period path. An attributable wake may still have no live target
    # (it just merged): the catch-up is then exactly what keeps another
    # obligation from being stranded. An unattributable event stays a no-op.
    named = bool(prs) or bool(scope.prs or scope.heads or scope.issues)
    if target is None:
        needs_catch = (catch_enabled and not catch_state["spent"]
                       and not scope.full and named)
        runs = active_runs() if needs_catch else []
        catch = (catch_up_candidates(inventory, prs, repository, base, author, runs)
                 if needs_catch else [])
    else:
        catch = []
    catch_numbers = {p["number"] for p in catch}
    targets = list(prs) + catch
    dispatched = False
    for candidate in targets:
        if candidate["number"] in catch_numbers and (failures or dispatched):
            # The targeted scan was unhealthy, or the one catch-up reservation
            # is already spent; do not widen either an unknown read or the
            # bounded recovery into a second dispatch.
            continue
        if not eligible(candidate, repository, base, author):
            continue
        n = candidate["number"]
        os.environ["PR_NUMBER"] = str(n)
        try:
            p = review.pr()
            if not eligible(p, repository, base, author):
                continue
            comments = [c for page in review.pages(f"{endpoint}/issues/{n}/comments?per_page=100") for c in page]
            # A durable throttle record stops repeated expensive scans for the
            # exhausted operation; unaffected PRs continue. A healthy wake at
            # or after the retry time resumes the original operation.
            throttle = policy.throttle_decision(
                comments, p, int(datetime.now(timezone.utc).timestamp()),
                "reserve", reserve_signature(p),
                credential=review.credential_class(), resource=None)
            if throttle["state"] == "deferred":
                print(f"PR #{n}: reservation throttled (deferred); "
                      f"retry at {throttle['retry']}")
                continue
            try:
                issue = review.check_pr(p)
            except review.ReviewPolicyError as exc:
                # One stale PR with a closed/unauthorised source issue must
                # not stop observation of unrelated valid obligations.
                print(f"PR #{n}: skipped: {review.diagnostic(exc)}")
                continue
            sha, base_sha = p["head"]["sha"], p["base"]["sha"]
            if os.environ.get("SYNC_BEFORE_REVIEW") == "true":
                refresh = review.branch_refresh_required(p)
                if refresh:
                    print(f"PR #{n}: waiting for branch refresh ({refresh})")
                    continue
            # A handoff's own bounded-review run and the branch-writing
            # revision/remediation workers are authoritative lifecycle signals.
            # Workflow-dispatch runs often have the default branch as their
            # head, so a branch-name search cannot identify them reliably.
            run_ids = handoff_run_ids(comments, p)
            for c in comments:
                if not trusted(c, p):
                    continue
                line = first(c)
                m = re.fullmatch(r"<!-- central-ai-revision comment=[1-9][0-9]* status=(?:accepted|checkpoint-pending-ci|published-pending-reconciliation) run=([1-9][0-9]*) -->", line)
                if m:
                    run_ids.add(m[1])
                m = REMEDIATION.fullmatch(line)
                if m and int(m[1]) == n and m[5] in ("in_progress", "ci-retry") and m[6] != "0":
                    run_ids.add(m[6])
            observed = {}
            for rid in run_ids:
                try:
                    observed[rid] = review.api(f"{endpoint}/actions/runs/{rid}")
                except (ValueError, OSError, KeyError, TypeError, review.subprocess.SubprocessError):
                    # Unknown lifecycle is not evidence of abandonment.
                    observed[rid] = {"status": "unknown"}
            active_workers = any(row.get("status") != "completed" for row in observed.values())
            if any(trusted(c, p) and (
                    re.fullmatch(r"<!-- central-ai-revision comment=[1-9][0-9]* status=accepted run=[1-9][0-9]* -->", first(c)) or
                    ((m := REMEDIATION.fullmatch(first(c))) and m[5] == "in_progress")) for c in comments):
                print(f"PR #{n}: awaiting branch-locked worker status reconciliation")
                pending = True
                continue
            if not checkpoint_recovered(p, comments):
                print(f"PR #{n}: recovery checkpoint still pending")
                continue
            policy_identity = assessments.review_policy_identity()
            work = work_identity(issue, comments, endpoint, p, sha, cache,
                                 policy_identity)
            action, attempt = ("active", 0) if active_workers else decide(
                p, comments, active_runs(), datetime.now(timezone.utc), observed, work,
                os.environ["CENTRAL_SHA"], review.base_contains,
                current_identity=policy_identity, owner=review.OWNER)
            if action in ("active", "grace"):
                print(f"PR #{n}: {action}")
                now = datetime.now(timezone.utc)
                if action == "active":
                    blocking = next((rid for rid, row in observed.items()
                                     if row.get("status") != "completed"), None)
                    reason = ("independent review worker is active"
                              + (f" (run {blocking})" if blocking else ""))
                    next_step = "the worker updates its durable status when it completes"
                else:
                    wait = reservation_wait(comments, p, now, work)
                    if wait is None:
                        reason = "independent review reservation is in its visibility grace"
                        next_step = "retry after the reservation grace period"
                    else:
                        age, retry = wait
                        reason = (f"independent review reservation observed {age}s ago "
                                  "is in its visibility grace")
                        next_step = f"retry eligible in {retry}s unless the worker starts first"
                report_delivery(p, "waiting", reason, next_step)
                pending = True
                continue
            if action in ("abandoned-handoff", "exhausted"):
                print(f"PR #{n}: {action}")
                state = policy.budget(comments, p, work, review.base_contains)
                reason = ("handoff" if action == "abandoned-handoff"
                          else policy.exhaustion_reason(state))
                body = policy.escalation(sha, base_sha, work, state, reason,
                                         abandoned=action == "abandoned-handoff")
                latest = [c for page in review.pages(f"{endpoint}/issues/{n}/comments?per_page=100") for c in page]
                if latest != comments:
                    pending = True
                    continue
                if review.snapshot_valid(review.pr(), sha, base_sha):
                    review.gh(f"{endpoint}/issues/{n}/comments", "-X", "POST", "-f", "body=" + body)
                    report_delivery(p, "blocked",
                                    f"independent review recovery escalated ({reason})",
                                    "inspect the escalation comment and post /ai review or change the source")
                continue
            if action == "awaiting-verification":
                # The review published a valid assessment; only hosted evidence
                # is missing. Record one deduplicated obligation instead of
                # spending review attempts or asking the owner to intervene.
                info = record_verification_obligation(p, comments, work)
                if info is None:
                    print(f"PR #{n}: awaiting-verification without trusted obligation state")
                    continue
                print(f"PR #{n}: awaiting-verification obligation {info['obligation'][:16]}")
                report_delivery(p, "waiting",
                                "independent review awaits hosted verification evidence",
                                "an authorised hosted scenario publishes one trusted receipt; the exact snapshot is then re-evaluated")
                continue
            if action == "verification-blocked":
                # The bounded wait (or receipt allowance) is spent with no trusted
                # evidence. Report the concrete missing capability once; never
                # claim the reviewer crashed and never dispatch another review.
                info = policy.verification_state(comments, p, review.base_contains)
                reason = (policy.verification_blocked(comments, p, info,
                                                     datetime.now(timezone.utc))
                          if info is not None else None)
                if info is None or reason is None:
                    print(f"PR #{n}: verification-blocked without trusted obligation state")
                    continue
                print(f"PR #{n}: verification-blocked {reason} obligation {info['obligation'][:16]}")
                if not policy.verification_blocked_recorded(comments, p, info["obligation"], reason):
                    review.gh(f"{endpoint}/issues/{n}/comments", "-X", "POST", "-f",
                              "body=" + policy.verification_blocked_body(info, p, work, reason))
                report_delivery(p, "blocked",
                                "independent review cannot establish hosted evidence",
                                "provide or authorise the hosted scenario, declare manual acceptance, or waive the criterion")
                continue
            # CI completion wakes the controller. Missing/red checks never
            # spend review attempts; another completion will wake it again.
            if action != "dispatch":
                print(f"PR #{n}: {action}")
                continue
            if not review.required_checks_green(sha, required):
                # Never announce a dispatch that the green-check precondition
                # prevents. A terminal remediation escalation is owner-facing:
                # do not keep observing it or reserving review attempts.
                state = latest_remediation_status(comments, p)
                if state and state["status"] == "escalated":
                    print(f"PR #{n}: remediation escalated; owner action required before review")
                    continue
                # workflow_run may precede Checks API visibility. Give reads a
                # bounded settling window without reserving a model attempt.
                print(f"PR #{n}: waiting for required checks")
                report_delivery(p, "waiting",
                                f"required checks are not green on head {sha[:12]}",
                                "the next CI completion re-evaluates this exact head")
                pending = pending or wait_for_checks
                continue
            print(f"PR #{n}: dispatch")
            if not review.snapshot_valid(review.pr(), sha, base_sha):
                continue
            pending = True
            # The caller serialises all reservation scans across event kinds.
            # A worker or human may still have written feedback during the CI
            # read. Re-observe before spending an attempt; do not use a stale
            # decision or reserve again after another run's ambiguous POST.
            latest = [c for page in review.pages(f"{endpoint}/issues/{n}/comments?per_page=100") for c in page]
            if latest != comments:
                print(f"PR #{n}: comments changed before reservation; rescan")
                continue
            # Durable reservation before dispatch; no blind retry of ambiguous POST.
            # A lost response consumes an attempt and the grace period.
            identity = (f" signature={work['signature']} scope={work['scope']}" if work else "")
            marker = f"<!-- central-ai-chain-recovery run={os.environ['GITHUB_RUN_ID']} attempt={attempt} head={sha} base={base_sha}{identity} -->"
            row = post_comment_once(endpoint, n, marker, p)
            cid = row.get("id")
            if type(cid) is not int or cid <= 0:
                raise ValueError("Missing recovery reservation ID")
            review.gh(f"{endpoint}/actions/workflows/{router}/dispatches", "-X", "POST",
                "-f", f"ref={base}", "-f", f"inputs[pr_number]={n}",
                "-f", f"inputs[expected_head]={sha}", "-f", f"inputs[expected_base]={base_sha}",
                "-f", f"inputs[reservation_id]={cid}")
            dispatched = True
            catch_state["spent"] = True
            report_delivery(p, "waiting",
                            f"independent review recovery reserved (attempt {attempt})",
                            "the review workflow will consume the reservation")
        except review.RateLimitError:
            raise
        except (ValueError, OSError, KeyError, TypeError, review.subprocess.SubprocessError) as exc:
            failures += 1
            pending = True
            print(f"PR #{n}: reconciliation error: {review.diagnostic(exc)}")
    return pending, failures


def discover():
    """Read-only, bounded inventory of pull requests for reservation jobs.

    Runs before any mutation. It never derives a target from the dispatch's
    default-branch SHA: workflow_dispatch has no PR, so it lists eligible
    inventory rows, ordered fairly by durable updated_at.
    """
    endpoint = review.repo()
    repository = os.environ["GITHUB_REPOSITORY"]
    base = os.environ["APPROVED_BASE"]
    author = os.environ["AUTOMATION_PR_AUTHOR"]
    router = os.environ["REVIEW_ROUTER"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", router):
        raise ValueError("Invalid review router filename")
    if os.environ["GITHUB_REF"] != f"refs/heads/{base}":
        raise ValueError("Discovery must run on default branch")
    scope = event_scope.scope_for(os.environ.get("GITHUB_EVENT_NAME", ""),
                                  event_scope.load_event())
    inventory = [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page]
    prs = event_scope.filter_pulls(inventory, scope)
    runs = active_review_runs(endpoint, router)
    targets = discover_targets(inventory, prs, repository, base, author, runs,
                               full=scope.full)
    numbers = [p["number"] for p in targets]
    print(f"Reservation discovery: {scope.describe()}; {len(numbers)} target(s): {numbers}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("prs=" + json.dumps(numbers, separators=(",", ":")) + "\n")


def reserve_signature(p):
    """Evidence identity for a reservation deferral (no model or file reads)."""
    return hashlib.sha256(("reserve:" + p["head"]["sha"] + ":" + p["base"]["sha"]
                          + ":" + os.environ.get("CENTRAL_SHA", "")).encode()).hexdigest()


def post_comment_once(endpoint, number, body, p, marker=None):
    """POST one comment, reading back the exact record before any repeat.

    A lost response may still have been accepted by GitHub. Only an ambiguous
    response is read back; a rate limit is surfaced to the caller for durable
    deferral and ordinary permission errors still fail closed.
    """
    try:
        raw = review.gh(f"{endpoint}/issues/{number}/comments", "-X", "POST",
                        "-f", "body=" + body)
        return json.loads(raw)
    except review.RateLimitError:
        raise
    except (review.subprocess.TimeoutExpired, review.subprocess.CalledProcessError):
        rows = [c for page in review.pages(
            f"{endpoint}/issues/{number}/comments?per_page=100") for c in page]
        expected_marker = marker or body.split("\n", 1)[0]
        row = next((c for c in rows
                    if policy.trusted(c, p)
                    and ((c.get("body") or "") == body
                         or policy.first(c) == expected_marker)), None)
        if row is None:
            raise
        print(f"Comment POST response was lost; read back durable record {row.get('id')}")
        return row


def record_throttle(endpoint, p, signature, now, exc, previous_attempts,
                    stage="reserve"):
    """Write one durable deferral for this exact identity, idempotently."""
    credential = (getattr(exc, "credential", None)
                  or policy.DEFAULT_CREDENTIAL)
    resource = (getattr(exc, "resource", None)
                or policy.DEFAULT_RESOURCE)
    comments = [c for page in review.pages(
        f"{endpoint}/issues/{p['number']}/comments?per_page=100") for c in page]
    existing = policy.throttle_recorded(comments, p, stage, credential, resource)
    if (existing is not None and existing["signature"] == signature
            and existing["head"] == p["head"]["sha"]
            and existing["base"] == p["base"]["sha"]
            and existing["retry"] > now):
        # A throttle during an existing cooldown adds nothing: same identity,
        # same durable retry time.
        return existing["retry"]
    if (existing is not None and existing["signature"] == signature
            and existing["head"] == p["head"]["sha"]
            and existing["base"] == p["base"]["sha"]):
        # Never reset a higher attempt count (and its cooldown) backwards.
        previous_attempts = max(previous_attempts, existing["attempts"])
    attempts = min(previous_attempts + 1, policy.MAX_THROTTLE_ATTEMPTS)
    # Deterministic per-identity jitter spreads PRs without breaking the
    # idempotency of the marker for identical inputs.
    jitter = int(hashlib.sha256(signature.encode()).hexdigest()[:4], 16) % 61
    retry = policy.retry_at(now, attempts, retry_after=getattr(exc, "retry_after", None),
                           reset=getattr(exc, "reset", None), jitter=jitter)
    body = policy.throttle_body(stage, p, retry, attempts, signature,
                               credential=credential, resource=resource)
    marker = body.split("\n", 1)[0]
    if any(policy.first(c) == marker for c in comments if policy.trusted(c, p)):
        return retry
    row = post_comment_once(endpoint, p["number"], body, p, marker)
    written = row
    if not isinstance(row.get("body"), str) or not row.get("body", "").startswith(marker):
        written = review.api(f"{endpoint}/issues/comments/{row['id']}")
    if (written.get("body") or "").split("\n", 1)[0] != marker:
        raise ValueError("Throttle record was not verified")
    return retry


def reserve():
    """One short reservation pass for the pull request named by the job key.

    The workflow concurrency for this job is keyed by repository and PR, so
    the critical section is per-PR: discovery, live revalidation, durable
    reservation and dispatch. It never waits for CI, polls runs or sleeps;
    the model executes afterwards in the review workflow. A throttled pass
    records a durable deferral and returns instead of retrying under the lock.
    """
    number = os.environ.get("PR_NUMBER", "")
    if not re.fullmatch(r"[1-9][0-9]*", number):
        raise ValueError("Reservation requires a pull request number")
    os.environ["PR_NUMBER"] = number
    endpoint = review.repo()
    now = int(datetime.now(timezone.utc).timestamp())
    p = None
    signature = None
    decision = {"attempts": 0}
    pending = failures = None
    with review.defer_rate_limits():
        try:
            p = review.pr()
            signature = reserve_signature(p)
            comments = [c for page in review.pages(
                f"{endpoint}/issues/{p['number']}/comments?per_page=100") for c in page]
            decision = policy.throttle_decision(
                comments, p, now, "reserve", signature,
                credential=review.credential_class(), resource=None)
            if decision["state"] == "deferred":
                print(f"PR #{number}: reservation throttled (deferred); "
                      f"retry at {decision['retry']}")
                return
            pending, failures = scan(wait_for_checks=False, cache={}, catch_up=False,
                                     target=int(number))
        except review.RateLimitError as exc:
            if p is None:
                # No identity was read, so no durable record can be bound. The
                # next wake retries from live state; nothing is lost.
                print(f"PR #{number}: GitHub API throttled before identity; next wake retries")
                return
            try:
                retry = record_throttle(
                    endpoint, p, signature or reserve_signature(p), now, exc,
                    decision["attempts"])
                print(f"PR #{number}: GitHub API throttled; deferred until {retry}")
            except review.RateLimitError:
                print(f"PR #{number}: GitHub API throttled; deferral record not writable yet")
            return
    if failures:
        raise SystemExit("Reservation scan failed; the next event retries")
    print(f"Reservation pass for PR #{number}: pending={pending}")


def watch():
    started = time.monotonic()
    deadline = started + WATCH_SECONDS
    failed_scans = 0
    cache = {}
    catch_up = {"spent": False}
    while True:
        try:
            with review.defer_rate_limits():
                pending, failures = scan(
                    wait_for_checks=time.monotonic() - started < CHECK_SETTLE_SECONDS,
                    cache=cache, catch_up=catch_up)
        except review.RateLimitError as exc:
            # Infrastructure, not a failed scan: stop and let the next event
            # resume from durable state instead of burning the watch window.
            print(f"Reconciliation throttled: {review.diagnostic(exc)}; the next event resumes")
            return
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
            print("Review observation window ended; durable state awaits the next event or scheduled scan")
            return
        time.sleep(POLL_SECONDS)

if __name__ == "__main__":
    command = __import__("sys").argv[1] if len(__import__("sys").argv) > 1 else "watch"
    try:
        {"watch": watch, "discover-status": discover_status,
         "reconcile-status": reconcile_status_one,
         "discover": discover, "reserve": reserve}[command]()
    finally:
        review.budget_report(query=True)
