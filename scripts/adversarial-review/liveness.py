#!/usr/bin/env python3
"""Independent delivery-liveness policy: obligations, projection and health.

Pure and read-only. ``watchdog.py`` collects authoritative GitHub observations
and renders this report; nothing here dispatches work, merges or writes. A
visible blocked outcome is valid; silent abandonment is not.
"""
import json
import re
from datetime import datetime, timedelta, timezone

import assessments
from recovery_policy import (POLICY_RECOVERY, is_central_owned, remediation_active)

THRESHOLDS = {
    "command_ack_seconds": 5 * 60,
    "work_idle_seconds": 15 * 60,
    "reconciler_heartbeat_seconds": 65 * 60,
    "watchdog_heartbeat_seconds": 90 * 60,
    "surface_stall_seconds": 60 * 60,
}
STATES = ("completed", "held", "in_flight", "waiting", "unacknowledged",
          "orphaned", "stalled", "escalated", "unknown")
ACTIONABLE = frozenset(("unacknowledged", "orphaned", "stalled", "escalated"))
# Every obligation kind is routed to the existing authorised mechanism that
# owns it. The watchdog only requests that mechanism; it is never a second
# decision engine and never merges or pushes code itself.
RECOVERY_MECHANISMS = {
    "command": "reconcile",
    "pr": "reconcile",
    "arm": "reconcile",
    "ci": "remediate",
    "issue": "implement",
    "implementation": "implement",
}
DISPATCH_ACTIONS = {
    "reconcile": "reconcile-existing-recovery",
    "remediate": "remediate-existing-recovery",
    "implement": "implement-existing-recovery",
}
COMMAND = re.compile(r"^/ai(?:\s+([a-z][a-z-]*))?(?:\s|$)")
EXECUTABLE = frozenset(("review", "revise"))
ACTIVE_RUN = frozenset(("queued", "in_progress", "waiting", "pending", "requested"))
FAILED_RUN = frozenset(("failure", "cancelled", "timed_out", "startup_failure",
                       "action_required", "stale"))
# A superseded run on main is cancelled, not broken: only real failures alert.
MAIN_FAILED = frozenset(("failure", "timed_out", "startup_failure", "action_required"))
AI_BRANCH = re.compile(r"^ai/issue-([1-9][0-9]*)$")
# The trusted AI-policy context is published as a commit status (or check) by
# the policy shadow. It is required before a merge, so its absence or a stale
# pending result is a delivery obligation, not background noise.
POLICY_CONTEXT = "central-ai/ai-policy"

# Trusted bot markers. They are evidence of durable state, never instructions.
DELIVERY_STATUS = re.compile(r"<!-- central-ai-delivery-status pr=([1-9][0-9]*) -->")
CHAIN_STATUS = re.compile(r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->")
REVIEW_CLAIM = re.compile(r"<!-- central-ai-advisory-review comment=([1-9][0-9]*) -->")
ASSESSMENT = re.compile(r"<!-- central-ai-assessments v=[12] ")
HANDOFF = re.compile(r"<!-- central-ai-chain-handoff run=")
RECOVERY = re.compile(r"<!-- central-ai-chain-recovery run=")
ESCALATION = re.compile(r"<!-- central-ai-chain-recovery-escalated ")
REMEDIATION = re.compile(r"<!-- central-ai-remediation ")
REVISION = re.compile(r"<!-- central-ai-revision ")
# The trusted implementation lifecycle marker records the bounded attempt, the
# exact run that owns it and the checkpoint (if any). A completed run that did
# not finish the lifecycle is recoverable work, not an active worker.
IMPLEMENTATION = re.compile(
    r"<!-- central-ai-implementation issue=([1-9][0-9]*) phase=([a-z-]+) "
    r"attempt=([0-9]+) max=([0-9]+) head=([^ ]+) checkpoint=([^ ]+) "
    r"run=([0-9]+) -->")
IMPLEMENTATION_UNFINISHED = frozenset(("in-progress", "checkpoint"))
OUTCOME = re.compile(r"<!-- central-ai-obligation-outcome obligation=(.+?) state=([a-z-]+) -->")
OBLIGATION_ESCALATION = re.compile(r"<!-- central-ai-obligation-escalated obligation=(.+?) -->")
# First detection is durable evidence in its own right: a pass that observes an
# actionable obligation records it even when the dispatch is deferred (an active
# run, the per-pass dedup or the attempt cap), so detection can genuinely precede
# dispatch instead of being stamped onto the dispatch intent.
DETECTED = re.compile(r"<!-- central-ai-obligation-detected obligation=(.+?) "
                      r"at=(\S+) -->")
# A dispatch request is durable evidence that a mechanism was asked to run. It
# is deliberately distinct from a verified recovery: only a later run or a
# terminal outcome proves the request was honoured. ``detected`` carries the
# earliest first-detection time so detection and dispatch stay separate stages,
# and ``attempt`` bounds retries after an uncertain POST across restarts.
DISPATCH = re.compile(r"<!-- central-ai-obligation-dispatch obligation=(.+?) "
                      r"workflow=([A-Za-z0-9_.-]+) state=([a-z-]+)"
                      r"(?: detected=(\S+))?(?: attempt=([0-9]+))?"
                      r"(?: run=([1-9][0-9]*))? -->")
RUN_ID = re.compile(r"\brun=([1-9][0-9]*)\b")
PROGRESS_MARKERS = (REVIEW_CLAIM, ASSESSMENT, HANDOFF, RECOVERY, ESCALATION,
                    REMEDIATION, REVISION, IMPLEMENTATION)
TERMINAL_OUTCOMES = {"acknowledged": "in_flight", "completed": "completed",
                     "rejected": "held", "held": "held", "escalated": "escalated",
                     "recovered": "in_flight"}


def parse_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def iso(stamp):
    return stamp.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def seconds_between(later, earlier):
    return max(0, int((later - earlier).total_seconds()))


def user_login(user):
    return (user or {}).get("login") or ""


def user_type(user):
    return (user or {}).get("type") or ""


def labels_of(row):
    return {label.get("name") for label in (row.get("labels") or [])
            if isinstance(label, dict) and label.get("name")}


def comment_time(comment):
    return parse_time(comment.get("updated_at")) or parse_time(comment.get("created_at"))


def marker(comment):
    return (comment.get("body") or "").split("\n", 1)[0]


def trusted(comment, repository, number):
    """Only bot comments on this exact issue/PR are durable automation state."""
    return (user_login(comment.get("user")) == "github-actions[bot]"
            and user_type(comment.get("user")) == "Bot"
            and (comment.get("issue_url") or "").endswith(
                f"/repos/{repository}/issues/{number}"))


def trusted_comments(comments, repository, number):
    return [c for c in comments or [] if trusted(c, repository, number)]


def run_time(run):
    return parse_time(run.get("updated_at")) or parse_time(run.get("created_at"))


def run_signature(run):
    failed_jobs = tuple(sorted(job.get("name") or "" for job in run.get("jobs") or []
                               if (job.get("conclusion") or "") in
                               ("failure", "timed_out", "cancelled")))
    return (run.get("name") or "", run.get("conclusion") or "", failed_jobs)


def run_skipped(run):
    """A success whose every observed job was skipped is not progress."""
    jobs = run.get("jobs") or []
    return bool(jobs) and run.get("conclusion") == "success" and all(
        (job.get("conclusion") or "") == "skipped" for job in jobs)


def run_failed(run):
    return (run.get("conclusion") or "") in FAILED_RUN or run_skipped(run)


def linked_run_ids(comments):
    ids = set()
    for comment in comments:
        first = marker(comment)
        if any(pattern.match(first) for pattern in PROGRESS_MARKERS):
            ids.update(RUN_ID.findall(first))
    return ids


def relevant_runs(pr, comments, runs, command_at=None):
    linked = linked_run_ids(comments)
    selected = []
    for run in runs:
        associated = {row.get("number") for row in run.get("pull_requests") or []
                      if isinstance(row, dict)}
        if not (str(run.get("id")) in linked
                or pr["number"] in associated
                or run.get("head_sha") == (pr.get("head") or {}).get("sha")):
            continue
        if command_at is not None and (run_time(run) or command_at) < command_at:
            continue
        selected.append(run)
    return selected


def progress_time(command_at, comments, runs):
    """Latest meaningful progress; a repeated identical failure does not reset it."""
    stamps = [command_at] if command_at else []
    for comment in comments:
        first = marker(comment)
        if any(pattern.match(first) for pattern in PROGRESS_MARKERS):
            stamp = comment_time(comment)
            if stamp:
                stamps.append(stamp)
    for run in runs:
        if run.get("status") in ACTIVE_RUN or (run.get("conclusion") == "success"
                                              and not run_skipped(run)):
            stamp = run_time(run)
            if stamp:
                stamps.append(stamp)
    failures = sorted((r for r in runs if run_failed(r)),
                      key=lambda r: run_time(r) or command_at or datetime.min.replace(
                          tzinfo=timezone.utc))
    if failures:
        signature = run_signature(failures[-1])
        streak = []
        for run in reversed(failures):
            if run_signature(run) != signature:
                break
            streak.append(run)
        stamp = run_time(streak[-1])
        if stamp:
            stamps.append(stamp)
    return max(stamps) if stamps else None


def delivery_report_present(comments):
    return any(DELIVERY_STATUS.match(marker(c)) for c in comments)


def outcome_for(obligation_id, comments):
    """Latest durable acknowledgement/escalation for one obligation."""
    rows = []
    for comment in comments:
        first = marker(comment)
        match = OUTCOME.match(first) or OBLIGATION_ESCALATION.match(first)
        if match and match[1] == obligation_id:
            state = match[2] if match.re is OUTCOME else "escalated"
            rows.append((comment.get("id") or 0, state, comment))
    if not rows:
        return None
    _, state, comment = max(rows, key=lambda row: row[0])
    return {"state": state, "comment": comment}


def escalation_for(obligation_id, comments, pr):
    """A durable escalation that belongs to this obligation and snapshot."""
    head = (pr.get("head") or {}).get("sha")
    base = (pr.get("base") or {}).get("sha")
    for comment in comments:
        first = marker(comment)
        match = OBLIGATION_ESCALATION.match(first)
        if match:
            if match[1] == obligation_id:
                return True
            continue
        if (ESCALATION.match(first) and head and base
                and f"head={head}" in first and f"base={base}" in first):
            return True
    return False


def human_change_requested(pr):
    """Latest per-user PR review state, matching the trusted merge veto."""
    latest = {}
    for row in sorted(pr.get("reviews") or [], key=lambda r: r.get("id") or 0):
        user = row.get("user") or {}
        if user.get("type") == "User" and row.get("state") in (
                "APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user.get("login")] = row.get("state")
    return "CHANGES_REQUESTED" in latest.values()


def sanitize_cell(text):
    return " ".join(str(text or "").replace("|", "/").split())



def obligation(obligation_id, kind, repository, number, state, now, created_at=None,
               progress_at=None, blocker=None, next_action="", owner="automation",
               eligible=True, terminal=False, evidence=None, detail="", issue_number=None,
               requires_admission=False, attempt=None):
    reference = progress_at or created_at
    row = {
        "id": obligation_id,
        "kind": kind,
        "repository": repository,
        "number": number,
        "state": state,
        "terminal": terminal,
        "eligible": eligible,
        "owner": owner,
        "created_at": iso(created_at) if created_at else None,
        "progress_at": iso(reference) if reference else None,
        "age_seconds": seconds_between(now, created_at) if created_at else None,
        "idle_seconds": seconds_between(now, reference) if reference else None,
        "blocker": blocker,
        "next_action": next_action,
        "evidence": [e for e in (evidence or []) if e],
        "detail": detail,
    }
    if issue_number is not None:
        row["issue_number"] = issue_number
    if requires_admission:
        row["requires_admission"] = True
    if attempt is not None:
        row["attempt"] = attempt
    return row


def failure_detail(run):
    explicit = run.get("failure_detail")
    if isinstance(explicit, str) and explicit.strip():
        return explicit
    failed = [job.get("name") for job in run.get("jobs") or []
              if (job.get("conclusion") or "") in ("failure", "timed_out", "cancelled")]
    if failed:
        return "Failed jobs: " + ", ".join(str(name) for name in failed)
    return f"Run concluded {run.get('conclusion') or 'without a verdict'}"


def blocker(kind, detail, evidence=None):
    return {"class": kind if kind in ("transient", "deterministic", "policy", "unknown")
            else "unknown", "detail": detail, "evidence": [e for e in (evidence or []) if e]}


def is_open(pr):
    return pr.get("state") == "open" and not pr.get("merged")


def is_automation_pr(pr, observation):
    """Whether Central owns this pull request, from the shared predicate.

    Reimplemented on ``recovery_policy.is_central_owned`` (#677) so the
    watchdog projection, the recovery driver and every dispatch gate agree
    on one ownership contract: automation author, ``ai/issue-<n>``
    branch, same-repository head, approved base and generated-PR marker.
    A pull request without that provenance is not Central's to recover;
    its obligations are skipped explicitly instead of being absorbed.
    """
    return is_central_owned(
        pr, observation.get("repository"),
        observation.get("approved_base") or "",
        observation.get("automation_author") or "")


def same_repo(pr, observation):
    return ((pr.get("head") or {}).get("repo") or {}).get("full_name") == observation.get("repository")


def linked_open_prs(prs, observation, number):
    """Open pull requests that carry an issue's delivery.

    Any open PR that names the issue, not only the canonical ai/ branch, is
    evidence of work in progress. A reference is not an execution
    authorisation; it only keeps ordinary in-flight work out of alerts. A
    merged PR is not the end of an issue while a follow-up PR is open.
    """
    reference = re.compile(rf"(?<![0-9])#{number}(?![0-9])")
    return [p for p in prs if is_open(p) and same_repo(p, observation)
            and ((is_automation_pr(p, observation)
                  and (p.get("head") or {}).get("ref") == f"ai/issue-{number}")
                 or (user_login(p.get("user")) in (observation.get("owner"),
                                                   observation.get("automation_author"))
                     and reference.search(p.get("body") or "")))]


def review_eligibility(pr, observation):
    if is_automation_pr(pr, observation):
        return True, ""
    return False, (f"The automatic review path accepts Central-published AI branches; "
                   f"this PR is authored by {user_login(pr.get('user')) or 'an unknown actor'}.")


def owner_commands(pr, owner):
    rows = []
    for comment in pr.get("comments") or []:
        body = (comment.get("body") or "").strip()
        if (user_login(comment.get("user")) != owner
                or user_type(comment.get("user")) != "User"):
            continue
        match = COMMAND.match(body)
        if not match:
            continue
        rows.append({"comment_id": comment.get("id"), "family": match[1] or "unknown",
                     "body": body, "created_at": parse_time(comment.get("created_at")),
                     "edited": comment.get("created_at") != comment.get("updated_at"),
                     "url": comment.get("html_url") or ""})
    rows.sort(key=lambda row: (row["created_at"] or datetime.min.replace(tzinfo=timezone.utc),
                               row["comment_id"] or 0))
    return rows


def draft_ownership(pr, automation_author=None):
    """Who owns a draft pull request, from trusted provenance.

    ``owner`` is an explicit owner conversion to draft (or a draft authored
    outside the delivery automation), ``automation`` is a draft published or
    maintained by the delivery automation, and ``unknown`` means the provenance
    could not be read and must fail closed.
    """
    if not pr.get("draft"):
        return "ready"
    value = pr.get("owner_draft_hold")
    if value is True:
        return "owner"
    author = ((pr.get("user") or {}).get("login") or "").lower()
    expected = (automation_author or "").lower()
    if expected and author and author != expected:
        # A human (or another bot) created this draft: it is not Central's
        # delivery draft, so the owner side keeps it until explicit evidence.
        return "owner"
    if value is False:
        return "automation"
    return "unknown"


def hold_reason(pr, observation, comments, draft_is_hold=True):
    """A deliberate hold, not a lost obligation.

    ``draft_is_hold`` is false where a draft is the expected delivery state.
    When it is true, only an owner-converted draft is an owner hold: automation
    publishes and maintains AI drafts, and unverified draft provenance fails
    closed instead of being assumed either way.
    """
    repository = observation["repository"]
    linked = pr.get("linked_issue") or {}
    holds = labels_of(pr) | labels_of(linked)
    if "ai-no-merge" in holds:
        return "Owner merge hold (ai-no-merge label)"
    if pr.get("human_veto") or human_change_requested(pr):
        return "Owner change request (human veto)"
    if draft_is_hold and pr.get("draft"):
        ownership = draft_ownership(pr, observation.get("automation_author"))
        if ownership == "owner":
            return "Owner draft hold"
        if ownership == "unknown":
            return "Draft ownership unverified; treating it as an owner hold"
    latest = assessments.latest(comments, f"https://api.github.com/repos/{repository}/issues/{pr['number']}")
    if latest and latest.get("head") != (pr.get("head") or {}).get("sha"):
        # A stale assessment cannot hold the current snapshot. A base advance
        # on the same head is not stale for an owner-facing hold: only a newer
        # assessment (or explicit owner action) clears it.
        latest = None
    statuses = {row.get("status") for row in (latest or {}).get("criteria", [])}
    if "owner_clarification_required" in statuses:
        return "Owner clarification required"
    if "manual_required" in statuses:
        return "Manual acceptance required"
    return ""


def project_command(command, pr, observation, now, thresholds, comments, runs):
    repository = observation["repository"]
    obligation_id = f"command:{repository}:{pr['number']}:{command['comment_id']}"
    later = [row for row in owner_commands(pr, observation["owner"])
             if not row.get("edited") and row["comment_id"] and command["comment_id"]
             and row["comment_id"] > command["comment_id"]]
    evidence = [command["url"]]
    eligible, why = review_eligibility(pr, observation)
    if not is_open(pr):
        return obligation(obligation_id, "command", repository, pr["number"], "completed",
                          now, command["created_at"], command["created_at"], terminal=True,
                          evidence=evidence, detail="PR is closed or merged")
    if later:
        return obligation(obligation_id, "command", repository, pr["number"], "completed",
                          now, command["created_at"], command["created_at"], terminal=True,
                          evidence=evidence,
                          detail=f"Superseded by command {later[-1]['comment_id']}")
    if command.get("edited"):
        return obligation(obligation_id, "command", repository, pr["number"], "unknown",
                          now, command["created_at"], command["created_at"],
                          blocker("policy", "Owner command was edited after posting", evidence),
                          "Owner: re-issue the command or confirm the edited text; "
                          "edited commands are not executed automatically.",
                          owner="owner", evidence=evidence)
    outcome = outcome_for(obligation_id, comments)
    if outcome:
        state = TERMINAL_OUTCOMES.get(outcome["state"])
        if state is None:
            return obligation(obligation_id, "command", repository, pr["number"], "unknown",
                              now, command["created_at"], comment_time(outcome["comment"]),
                              blocker("unknown", f"Unknown durable outcome: {outcome['state']}",
                                      [outcome["comment"].get("html_url")]),
                              "Owner: inspect the durable outcome and decide the next step.",
                              owner="owner", eligible=eligible, evidence=evidence)
        return obligation(obligation_id, "command", repository, pr["number"], state, now,
                          command["created_at"], comment_time(outcome["comment"]),
                          terminal=state != "in_flight", eligible=eligible,
                          owner="owner" if state not in ("completed", "in_flight") else "automation",
                          evidence=evidence + [outcome["comment"].get("html_url")],
                          detail=f"Durable outcome: {outcome['state']}")
    hold = hold_reason(pr, observation, comments)
    if hold:
        return obligation(obligation_id, "command", repository, pr["number"], "held", now,
                          command["created_at"], command["created_at"], owner="owner",
                          evidence=evidence, detail=hold)
    command_runs = relevant_runs(pr, comments, runs, command["created_at"])
    active = [run for run in command_runs if run.get("status") in ACTIVE_RUN]
    if active:
        run = active[-1]
        return obligation(obligation_id, "command", repository, pr["number"], "in_flight",
                          now, command["created_at"], progress_time(command["created_at"], comments, command_runs),
                          eligible=eligible, evidence=evidence + [run.get("html_url")],
                          detail=f"Active run {run.get('name') or run.get('id')}")
    progress = progress_time(command["created_at"], comments, command_runs)
    idle = seconds_between(now, progress)
    failures = [run for run in command_runs if run_failed(run)]
    escalated = escalation_for(obligation_id, comments, pr)
    if escalated:
        return obligation(obligation_id, "command", repository, pr["number"], "escalated",
                          now, command["created_at"], progress, owner="owner",
                          eligible=eligible, evidence=evidence,
                          detail="Durable escalation exists")
    if failures and not eligible:
        run = failures[-1]
        detail = failure_detail(run)
        return obligation(obligation_id, "command", repository, pr["number"], "orphaned",
                          now, command["created_at"], progress,
                          blocker("policy", detail, [run.get("html_url"), command["url"]]),
                          "Owner: decide whether to review manually or move the work to a Central ai-task issue; "
                          "Central cannot execute this command on this PR.",
                          owner="owner", eligible=False, evidence=evidence + [run.get("html_url")],
                          detail=why + ("" if delivery_report_present(comments)
                                        else " No durable delivery report exists for this command."))
    if failures:
        run = failures[-1]
        kind = run.get("failure_class") or "unknown"
        if idle > thresholds["surface_stall_seconds"]:
            return obligation(obligation_id, "command", repository, pr["number"], "escalated",
                              now, command["created_at"], progress,
                              blocker(kind, failure_detail(run), [run.get("html_url")]),
                              "Owner: inspect the failed run and correct the input or policy, then retry.",
                              owner="owner", eligible=eligible,
                              evidence=evidence + [run.get("html_url")])
        return obligation(obligation_id, "command", repository, pr["number"], "orphaned",
                          now, command["created_at"], progress,
                          blocker(kind, failure_detail(run), [run.get("html_url")]),
                          "Automation: recover through the existing review reconciler or escalate with the exact blocker.",
                          evidence=evidence + [run.get("html_url")],
                          detail="" if delivery_report_present(comments)
                          else "No durable delivery report exists for this failure.")
    acknowledged = progress > command["created_at"]
    if not command_runs and not acknowledged:
        if seconds_between(now, command["created_at"]) > thresholds["command_ack_seconds"]:
            return obligation(obligation_id, "command", repository, pr["number"],
                              "unacknowledged", now, command["created_at"], command["created_at"],
                              blocker("unknown", "No workflow run or durable acknowledgement", evidence),
                              "Automation: acknowledge the command and start or reject it explicitly.",
                              eligible=eligible, evidence=evidence)
        return obligation(obligation_id, "command", repository, pr["number"], "waiting",
                          now, command["created_at"], command["created_at"],
                          eligible=eligible, evidence=evidence,
                          detail="Within command acknowledgement threshold")
    if idle > thresholds["work_idle_seconds"]:
        if idle > thresholds["surface_stall_seconds"]:
            return obligation(obligation_id, "command", repository, pr["number"], "escalated",
                              now, command["created_at"], progress,
                              blocker("unknown", "Stall exceeded the surface threshold", evidence),
                              "Owner: inspect the delivery report and decide whether to resume or close.",
                              owner="owner", eligible=eligible, evidence=evidence)
        return obligation(obligation_id, "command", repository, pr["number"], "stalled",
                          now, command["created_at"], progress,
                          blocker("unknown", "No meaningful progress within the idle threshold", evidence),
                          "Automation: inspect the delivery report and resume or escalate.", evidence=evidence)
    return obligation(obligation_id, "command", repository, pr["number"], "in_flight",
                      now, command["created_at"], progress, eligible=eligible, evidence=evidence)


def policy_evidence(pr, context):
    """Exact-head AI-policy results from check runs and commit statuses."""
    head = (pr.get("head") or {}).get("sha")
    rows = []
    for row in pr.get("checks") or []:
        if row.get("name") != context or row.get("head_sha") not in (None, head):
            continue
        status = (row.get("status") or "").lower()
        state = ("success" if status == "completed" and row.get("conclusion") == "success"
                 else "pending" if status != "completed" else "failure")
        rows.append({"state": state, "at": row.get("updated_at") or row.get("started_at"),
                     "url": row.get("html_url")})
    for row in pr.get("statuses") or []:
        if row.get("context") != context:
            continue
        state = row.get("state") if row.get("state") in ("success", "pending") else "failure"
        rows.append({"state": state, "at": row.get("updated_at") or row.get("created_at"),
                     "url": row.get("target_url")})
    return rows


def project_arming(pr, observation, now, thresholds, comments):
    """An armed native auto-merge request must be able to progress.

    The armer owns the request; this projection only notices states it must
    reconcile (armed on a draft, stuck behind a non-progressing gate) and a
    required AI-policy context that is missing or stale on the exact head.
    Every row disappears as soon as its condition clears.
    """
    if not is_open(pr) or not is_automation_pr(pr, observation):
        return []
    repository = observation["repository"]
    number = pr["number"]
    updated = parse_time(pr.get("updated_at")) or now
    head_at = parse_time(pr.get("head_committed_at")) or updated
    idle = seconds_between(now, updated)
    rows = []
    armed = pr.get("auto_merge") is not None
    if armed and pr.get("draft"):
        rows.append(obligation(f"arm:{repository}:{number}:draft", "arm", repository, number,
                               "stalled", now, updated, updated,
                               blocker("deterministic", "Auto-merge is armed on a draft pull request"),
                               "Automation: disarm or ready the pull request through the trusted armer.",
                               detail="armed-on-draft"))
    elif armed:
        merge_state = pr.get("mergeable_state") or "unknown"
        if merge_state in ("blocked", "dirty", "behind") and idle > thresholds["work_idle_seconds"]:
            rows.append(obligation(
                f"arm:{repository}:{number}:stuck", "arm", repository, number, "stalled",
                now, updated, updated,
                blocker("unknown", f"Armed auto-merge has not progressed ({merge_state})"),
                "Automation: revalidate the armed request and its blocking checks; escalate "
                "with the evidence if nothing is progressing.",
                detail="armed-but-stuck"))
    if pr.get("draft") or hold_reason(pr, observation, comments, draft_is_hold=False):
        return rows
    if "statuses" not in pr:
        return rows
    context = observation.get("policy_context") or POLICY_CONTEXT
    evidence = policy_evidence(pr, context)
    head = (pr.get("head") or {}).get("sha")
    # A bounded recovery attempt is progress: the armer re-evaluated this exact
    # head from durable evidence. It must reset the stall window without ever
    # hiding a context that is still pending.
    recoveries = [(comment_time(c), m) for c in comments
                  if (m := POLICY_RECOVERY.fullmatch(marker(c))) and m[1] == head]
    recovered_at = max((stamp for stamp, _ in recoveries if stamp), default=None)
    if evidence:
        latest = max(evidence, key=lambda row: row["at"] or "")
        if latest["state"] == "pending":
            at = parse_time(latest["at"]) or head_at
            if recovered_at and recovered_at > at:
                at = recovered_at
            if seconds_between(now, at) > thresholds["surface_stall_seconds"]:
                rows.append(obligation(
                    f"arm:{repository}:{number}:policy", "arm", repository, number, "stalled",
                    now, head_at, at,
                    blocker("unknown", "The AI-policy check has been pending too long",
                            [latest["url"] or ""]),
                    "Automation: inspect the trusted policy publisher; never merge without it.",
                    evidence=[latest["url"] or ""], detail="policy-stale"))
    elif seconds_between(now, max(filter(None, (head_at, recovered_at)))) > thresholds["work_idle_seconds"]:
        rows.append(obligation(
            f"arm:{repository}:{number}:policy", "arm", repository, number, "stalled",
            now, head_at, head_at,
            blocker("deterministic", "The AI-policy check is missing on the exact head"),
            "Automation: run the trusted policy publisher for this head.",
            detail="policy-missing"))
    return rows


def project_checks(pr, observation, now, thresholds):
    rows = []
    required = observation.get("required_checks") or []
    comments = pr.get("comments") or []
    head = (pr.get("head") or {}).get("sha")
    repository = observation["repository"]
    if pr.get("checks_unavailable"):
        return rows  # The health report already carries this unknown.
    trusted_rows = trusted_comments(comments, repository, pr["number"])
    first_seen = (parse_time(pr.get("head_committed_at"))
                  or parse_time(pr.get("updated_at")) or now)
    for name in required:
        matching = [row for row in pr.get("checks") or []
                    if row.get("name") == name and row.get("head_sha") in (None, head)]
        obligation_id = f"ci:{repository}:{pr['number']}:{name}"
        if not matching:
            age = seconds_between(now, first_seen)
            stalled = age > thresholds["work_idle_seconds"]
            rows.append(obligation(
                obligation_id, "ci", repository, pr["number"],
                "stalled" if stalled else "waiting", now, first_seen, first_seen,
                blocker("deterministic", f"Required check {name} has not run", []) if stalled else None,
                "Automation: run or explain the missing required check." if stalled else "",
                detail="Required check has no exact-head result"))
            continue
        latest = max(matching, key=lambda row: row.get("updated_at") or "")
        conclusion = (latest.get("conclusion") or "").lower()
        status = (latest.get("status") or "").lower()
        created = parse_time(latest.get("started_at")) or parse_time(latest.get("updated_at")) or now
        evidence = [latest.get("html_url") or ""]
        if conclusion == "success":
            continue
        active = (bool((pr.get("base") or {}).get("repo"))
                  and remediation_active(trusted_rows, pr, now))
        if active:
            state, detail = "in_flight", "CI remediation lifecycle is active"
            block, action = None, ""
        elif status and status != "completed":
            state = "in_flight" if seconds_between(now, created) <= thresholds["work_idle_seconds"] else "stalled"
            detail = f"Required check {name} is {status}"
            block = blocker("unknown", detail, evidence) if state == "stalled" else None
            action = "Automation: inspect the queued check." if state == "stalled" else ""
        elif conclusion in FAILED_RUN or conclusion == "skipped":
            state, detail = "orphaned", f"Required check {name} concluded {conclusion}"
            block = blocker("deterministic", detail, evidence)
            action = "Automation: decide a CI remediation or escalate with the failing evidence."
        else:
            state, detail = "stalled", f"Required check {name} is not passing ({conclusion or 'unknown'})"
            block = blocker("unknown", detail, evidence)
            action = "Automation: explain or recover the non-passing required check."
        rows.append(obligation(obligation_id, "ci", repository, pr["number"], state, now,
                               created, parse_time(latest.get("updated_at")),
                               block, action, evidence=evidence, detail=detail))
    return rows


def implementation_status(comments, p):
    """Newest trusted implementation lifecycle record for this pull request."""
    repository = ((p.get("base") or {}).get("repo") or {}).get("full_name") or ""
    number = p.get("number")
    rows = []
    for c in comments:
        if type(c.get("id")) is not int:
            continue
        if repository and not trusted(c, repository, number):
            continue
        m = IMPLEMENTATION.fullmatch(marker(c))
        if m:
            rows.append((c["id"], c, m))
    return max(rows, key=lambda row: row[0]) if rows else None


def project_implementation(pr, observation, now, thresholds, comments):
    """A bounded continuation for an interrupted initial implementation.

    The trusted lifecycle marker, not the workflow conclusion alone, decides
    whether work is unfinished. A run that is still active keeps the obligation
    in flight (no duplicate worker); a completed interrupted run with budget
    remaining and a published checkpoint asks the implementation mechanism for
    one more bounded attempt; an interruption before any trusted checkpoint is
    also bounded work, but it must be dispatched under a freshly minted
    admission claim because the gate has no checkpoint resume to trust. An
    exhausted budget or a blocked lifecycle becomes an owner-facing escalation.
    """
    if not is_automation_pr(pr, observation) or not is_open(pr):
        return []
    found = implementation_status(comments, pr)
    if not found:
        return []
    _, record, match = found
    issue, phase, attempt, limit, head, checkpoint, run_id = match.groups()
    if phase not in IMPLEMENTATION_UNFINISHED and phase != "blocked":
        return []
    issue, attempt, limit = int(issue), int(attempt), int(limit)
    has_checkpoint = checkpoint not in ("", "none")
    obligation_id = f"implementation:{observation['repository']}:{pr['number']}"
    runs = [row for row in pr.get("runs") or [] if str(row.get("id")) == run_id]
    recorded = (max(runs, key=lambda row: run_time(row)
                    or datetime.min.replace(tzinfo=timezone.utc)) if runs else None)
    relevant = relevant_runs(pr, comments, pr.get("runs") or [])
    active = [row for row in relevant if row.get("status") in ACTIVE_RUN]
    recorded_at = comment_time(record) or parse_time(pr.get("updated_at")) or now
    progress = (run_time(recorded) or recorded_at) if recorded else recorded_at
    evidence = [record.get("html_url") or ""]
    if recorded:
        evidence.append(recorded.get("html_url") or "")

    hold = hold_reason(pr, observation, comments, draft_is_hold=True)
    if hold:
        return [obligation(obligation_id, "implementation", observation["repository"],
                           pr["number"], "held", now, recorded_at, progress,
                           owner="owner", evidence=evidence, detail=hold,
                           issue_number=issue)]
    if active:
        return [obligation(obligation_id, "implementation", observation["repository"],
                           pr["number"], "in_flight", now, recorded_at, progress,
                           evidence=evidence + [active[-1].get("html_url") or ""],
                           detail=f"Active implementation run {active[-1].get('id')}",
                           issue_number=issue)]
    if attempt >= limit:
        return [obligation(
            obligation_id, "implementation", observation["repository"], pr["number"],
            "escalated", now, recorded_at, progress,
            blocker("deterministic",
                    f"implementation attempt budget is exhausted ({attempt} of {limit})",
                    evidence),
            "Owner: inspect the preserved checkpoint and the run diagnostics, then retry "
            "with an owner dispatch or change the approach.",
            owner="owner", eligible=False, evidence=evidence,
            detail=f"Implementation phase {phase} did not finish within its bounded budget.",
            issue_number=issue)]
    # Only a published checkpoint marker is a trusted resume the task gate
    # accepts from a bot sender. Every other dispatched attempt must carry a
    # freshly minted admission claim, because the gate has no trusted resume.
    trusted_resume = phase == "checkpoint" and has_checkpoint
    if phase == "blocked":
        # A blocked lifecycle is owner-terminal: the protected task gate only
        # retries it for the authorised owner, never for a bot dispatch. Keep it
        # visible as an owner escalation and classify an interruption
        # separately from a deterministic blocker.
        conclusion = (recorded.get("conclusion") or "") if recorded else ""
        interrupted = conclusion in ("cancelled", "timed_out")
        detail = "the implementation lifecycle recorded a blocker"
        if recorded:
            detail += (f": run {run_id} concluded {conclusion or 'without a verdict'}")
        if has_checkpoint:
            detail += f" with checkpoint {checkpoint[:12]}"
        return [obligation(
            obligation_id, "implementation", observation["repository"], pr["number"],
            "escalated", now, recorded_at, progress,
            blocker("transient" if interrupted else "unknown", detail, evidence),
            "Owner: inspect the run diagnostics and dispatch the implementation again; "
            "a blocked lifecycle only accepts an owner retry.",
            owner="owner", eligible=False, evidence=evidence, detail=detail,
            issue_number=issue)]
    if recorded is None:
        idle = seconds_between(now, recorded_at)
        if idle > thresholds["work_idle_seconds"]:
            return [obligation(
                obligation_id, "implementation", observation["repository"], pr["number"],
                "stalled", now, recorded_at, recorded_at,
                blocker("unknown", f"implementation run {run_id} is not observed", evidence),
                "Automation: reconcile the task run before dispatching another attempt.",
                evidence=evidence, issue_number=issue,
                requires_admission=not trusted_resume, attempt=attempt)]
        return [obligation(obligation_id, "implementation", observation["repository"],
                           pr["number"], "waiting", now, recorded_at, recorded_at,
                           evidence=evidence, issue_number=issue,
                           requires_admission=not trusted_resume, attempt=attempt,
                           detail=f"Implementation run {run_id} is not yet observed")]
    if recorded.get("status") != "completed":
        return [obligation(obligation_id, "implementation", observation["repository"],
                           pr["number"], "in_flight", now, recorded_at, progress,
                           evidence=evidence, issue_number=issue,
                           detail=f"Implementation run {run_id} is {recorded.get('status')}")]
    if not run_failed(recorded):
        idle = seconds_between(now, progress)
        state = "stalled" if idle > thresholds["work_idle_seconds"] else "waiting"
        return [obligation(
            obligation_id, "implementation", observation["repository"], pr["number"],
            state, now, recorded_at, progress,
            blocker("unknown", f"implementation lifecycle still records {phase} after "
                               f"run {run_id} completed", evidence) if state == "stalled" else None,
            "Automation: reconcile the lifecycle marker or dispatch the bounded "
            "continuation." if state == "stalled" else "",
            evidence=evidence, issue_number=issue,
            requires_admission=not trusted_resume, attempt=attempt,
            detail=f"Implementation phase {phase} is not terminal")]
    detail = f"implementation run {run_id} concluded {recorded.get('conclusion')}"
    if (recorded.get("conclusion") or "") in ("cancelled", "timed_out"):
        detail += " (interrupted)"
    if has_checkpoint:
        detail += f" with checkpoint {checkpoint[:12]}"
    if trusted_resume:
        return [obligation(
            obligation_id, "implementation", observation["repository"], pr["number"],
            "orphaned", now, recorded_at, progress,
            blocker("transient" if (recorded.get("conclusion") or "") in
                    ("cancelled", "timed_out") else "unknown",
                    detail, evidence),
            "Automation: dispatch a bounded implementation continuation from the "
            "trusted checkpoint marker.",
            evidence=evidence, detail=detail, issue_number=issue, attempt=attempt)]
    # An interruption before checkpoint publication is still bounded work with
    # attempt budget left. There is no checkpoint for the task gate to trust, so
    # the recovery pass mints the same single-attempt admission claim the
    # maintenance scheduler uses before dispatching the fresh attempt.
    return [obligation(
        obligation_id, "implementation", observation["repository"], pr["number"],
        "orphaned", now, recorded_at, progress,
        blocker("transient" if (recorded.get("conclusion") or "") in
                ("cancelled", "timed_out") else "unknown",
                detail, evidence),
        "Automation: dispatch a bounded fresh implementation attempt under a "
        "trusted admission claim.",
        evidence=evidence, detail=detail, issue_number=issue,
        requires_admission=True, attempt=attempt)]


def project_ai_pr(pr, observation, now, thresholds, comments):
    if not is_automation_pr(pr, observation) or not is_open(pr):
        return []
    obligation_id = f"pr:{observation['repository']}:{pr['number']}"
    hold = hold_reason(pr, observation, comments)
    runs = relevant_runs(pr, comments, pr.get("runs") or [])
    active = [run for run in runs if run.get("status") in ACTIVE_RUN]
    progress = progress_time(parse_time(pr.get("created_at")) or now, comments, runs)
    if hold:
        return [obligation(obligation_id, "pr", observation["repository"], pr["number"],
                           "held", now, parse_time(pr.get("created_at")), progress,
                           owner="owner", detail=hold)]
    if active:
        return [obligation(obligation_id, "pr", observation["repository"], pr["number"],
                           "in_flight", now, parse_time(pr.get("created_at")), progress,
                           evidence=[active[-1].get("html_url")])]
    if seconds_between(now, progress) > thresholds["work_idle_seconds"]:
        return [obligation(obligation_id, "pr", observation["repository"], pr["number"],
                           "stalled", now, parse_time(pr.get("created_at")), progress,
                           blocker("unknown", "AI PR has no active lifecycle progress"),
                           "Automation: reconcile the PR lifecycle or escalate.")]
    return [obligation(obligation_id, "pr", observation["repository"], pr["number"],
                       "in_flight", now, parse_time(pr.get("created_at")), progress)]


def project_issues(observation, now, thresholds, prs):
    rows = []
    for issue in observation.get("issues") or []:
        number = issue.get("number")
        if issue.get("state") != "open" or "ai-task" not in labels_of(issue) \
                or type(number) is not int:
            continue
        # An issue assigned to the repository owner is an explicit hold: the
        # automation has no obligation to start or advance it. A bot assignee
        # is not such a hold.
        owner = (observation.get("owner") or "").lower()
        assignees = [((row or {}).get("login") or "").lower()
                     for row in issue.get("assignees") or []]
        if owner and owner in assignees:
            continue
        obligation_id = f"issue:{observation['repository']}:{number}"
        linked = linked_open_prs(prs, observation, number)
        created = parse_time(issue.get("created_at")) or parse_time(issue.get("updated_at")) or now
        progress = parse_time(issue.get("updated_at")) or created
        if linked:
            state, detail, action = "in_flight", "An open PR references this issue", ""
        elif seconds_between(now, progress) > thresholds["work_idle_seconds"]:
            state = "stalled"
            detail = "ai-task issue has no in-progress implementation"
            action = "Automation: start the implementation or escalate with the exact blocker."
        else:
            state, detail, action = "waiting", "Within intake threshold", ""
        # A fresh issue dispatch has no checkpoint the task gate can trust, so
        # the recovery pass must mint an admission claim before requesting the
        # implementation workflow. Without it the dispatched run fails
        # authorisation and the obligation never advances.
        rows.append(obligation(obligation_id, "issue", observation["repository"],
                               number, state, now, created, progress,
                               blocker("unknown", detail) if state == "stalled" else None,
                               action, detail=detail, requires_admission=True))
    return rows


def discover(observation, now, thresholds):
    obligations = []
    prs = observation.get("pull_requests") or []
    for pr in prs:
        number = pr.get("number")
        if type(number) is not int or number <= 0:
            continue
        comments = pr.get("comments") or []
        trusted_rows = trusted_comments(comments, observation["repository"], number)
        runs = pr.get("runs") or []
        for command in owner_commands(pr, observation["owner"]):
            obligations.append(project_command(command, pr, observation, now, thresholds,
                                               trusted_rows, runs))
        obligations.extend(project_ai_pr(pr, observation, now, thresholds, trusted_rows))
        obligations.extend(project_implementation(pr, observation, now, thresholds, trusted_rows))
        admitted = bool(owner_commands(pr, observation["owner"])) or is_automation_pr(pr, observation)
        held = hold_reason(pr, observation, trusted_rows, draft_is_hold=True)
        if admitted and is_open(pr):
            if not held:
                obligations.extend(project_checks(pr, observation, now, thresholds))
            # Arming invariants still run for drafts: armed-on-draft is itself
            # the obligation, and the projection skips the rest once held.
            obligations.extend(project_arming(pr, observation, now, thresholds, trusted_rows))
    obligations.extend(project_issues(observation, now, thresholds, prs))
    seen, unique = set(), []
    for row in obligations:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        unique.append(row)
    return sorted(unique, key=lambda row: row["id"])


def heartbeat_state(now, last_success, threshold):
    stamp = parse_time(last_success)
    if stamp is None:
        return {"state": "unknown", "last_success": None, "age_seconds": None,
                "threshold_seconds": threshold}
    age = seconds_between(now, stamp)
    return {"state": "healthy" if age <= threshold else "missed",
            "last_success": iso(stamp), "age_seconds": age,
            "threshold_seconds": threshold}


def percentile(values, fraction):
    """Linear-interpolated percentile over known values only.

    Missing evidence is excluded rather than treated as zero, so an
    unmeasured stage stays unknown instead of looking fast.
    """
    rows = sorted(value for value in values if value is not None)
    if not rows:
        return None
    if len(rows) == 1:
        return float(rows[0])
    rank = (len(rows) - 1) * fraction
    low = int(rank)
    high = min(low + 1, len(rows) - 1)
    weight = rank - low
    return round(rows[low] + (rows[high] - rows[low]) * weight, 1)


def stall_threshold(row, thresholds):
    """The documented threshold that makes this row's state actionable."""
    if row["state"] == "unacknowledged":
        return thresholds["command_ack_seconds"]
    if row["state"] == "escalated":
        return thresholds["surface_stall_seconds"]
    return thresholds["work_idle_seconds"]


def recovery_records(comments_by_number, repository, numbers=None):
    """Durable dispatch and terminal-outcome times per obligation id.

    Only trusted bot markers on the exact issue/PR count. A dispatch record
    proves a request was made; ``resolved_at`` is set only by a later terminal
    outcome, so the two are never conflated.
    """
    records = {}
    selected = numbers if numbers is not None else sorted(comments_by_number)
    for number in selected:
        comments = trusted_comments(comments_by_number.get(number) or [], repository, number)
        for comment in comments:
            stamp = comment_time(comment)
            if not stamp:
                continue
            first = marker(comment)
            match = DETECTED.match(first)
            if match:
                record = records.setdefault(match[1], {})
                observed = parse_time(match[2]) or stamp
                earliest = parse_time(record.get("detected_at"))
                if earliest is None or observed < earliest:
                    record["detected_at"] = iso(observed)
                continue
            match = DISPATCH.match(first)
            if match:
                record = records.setdefault(match[1], {})
                previous = parse_time(record.get("dispatched_at"))
                # Comments arrive oldest first, so an equal timestamp (the
                # format has second precision) is still newer evidence: keep
                # the later record instead of letting the first one win.
                if previous is None or stamp >= previous:
                    record["dispatched_at"] = iso(stamp)
                    record["dispatch_state"] = match[3]
                    record["dispatch_attempt"] = int(match[5]) if match[5] else None
                    record["dispatch_run"] = match[6]
                # Detection is the earliest evidence, dispatch the latest.
                detected = parse_time(match[4])
                earliest = parse_time(record.get("detected_at"))
                if detected is not None and (earliest is None or detected < earliest):
                    record["detected_at"] = iso(detected)
                continue
            match = OUTCOME.match(first) or OBLIGATION_ESCALATION.match(first)
            if not match:
                continue
            state = match[2] if match.re is OUTCOME else "escalated"
            if state not in ("completed", "rejected", "held", "escalated"):
                continue
            record = records.setdefault(match[1], {})
            previous = parse_time(record.get("resolved_at"))
            if previous is None or stamp > previous:
                record["resolved_at"] = iso(stamp)
                record["resolution_state"] = state
    return records


STAGES = ("stall_to_detection_seconds", "detection_to_dispatch_seconds",
          "dispatch_to_resolution_seconds")


def stage_summary(values, outstanding=()):
    rows = [value for value in values if value is not None]
    waiting = [value for value in outstanding if value is not None]
    return {"observed": len(rows),
            "outstanding": len(waiting),
            "p50": percentile(rows, 0.50),
            "p95": percentile(rows, 0.95),
            "oldest_outstanding_seconds": max(waiting) if waiting else None}


def latency_metrics(obligations, thresholds, records=None, now=None):
    """Measure the three recovery stages independently.

    A five-minute cadence can only bound ``stall_to_detection``. Dispatch and
    verified resolution keep their own distribution, and any stage without
    evidence is listed as unknown rather than reported as healthy.
    ``oldest_outstanding_seconds`` is the age of work still waiting at that
    stage, not the slowest completed sample.
    """
    records = records or {}
    detection, to_dispatch, to_resolution = [], [], []
    outstanding_detection, outstanding_dispatch, outstanding_resolution = [], [], []
    for row in obligations:
        # Completed, held and in-flight rows are not skipped: a durable record
        # is still valid evidence of a finished stage, and dropping it would
        # bias the distribution towards work that is still stuck.
        record = records.get(row["id"]) or {}
        reference = parse_time(row.get("progress_at"))
        crossing = (reference + timedelta(seconds=stall_threshold(row, thresholds))
                    if reference is not None else None)
        detected = parse_time(record.get("detected_at"))
        dispatched = parse_time(record.get("dispatched_at"))
        resolved = parse_time(record.get("resolved_at"))
        if detected is not None:
            # Detection is a recorded event, not the threshold crossing.
            if crossing is not None and detected >= crossing:
                detection.append(int((detected - crossing).total_seconds()))
        elif row["state"] in ACTIONABLE and crossing is not None and now is not None \
                and now >= crossing:
            # Still past the threshold with no recorded detection: the wait
            # belongs to detection, not to a later stage.
            outstanding_detection.append(int((now - crossing).total_seconds()))
        if detected is not None:
            if dispatched is not None and dispatched >= detected:
                to_dispatch.append(int((dispatched - detected).total_seconds()))
            elif dispatched is None and now is not None and now >= detected:
                outstanding_dispatch.append(int((now - detected).total_seconds()))
        if dispatched is not None:
            if resolved is not None and resolved >= dispatched:
                to_resolution.append(int((resolved - dispatched).total_seconds()))
            elif resolved is None and now is not None and now >= dispatched:
                outstanding_resolution.append(int((now - dispatched).total_seconds()))
    # A merged or closed PR is no longer projected, but its durable records are
    # still completed evidence. Skipping them would hide resolved work.
    projected = {row["id"] for row in obligations}
    for obligation_id, record in records.items():
        if obligation_id in projected:
            continue
        detected = parse_time(record.get("detected_at"))
        dispatched = parse_time(record.get("dispatched_at"))
        resolved = parse_time(record.get("resolved_at"))
        if detected is not None and dispatched is not None and dispatched >= detected:
            to_dispatch.append(int((dispatched - detected).total_seconds()))
        if dispatched is not None and resolved is not None and resolved >= dispatched:
            to_resolution.append(int((resolved - dispatched).total_seconds()))
    metrics = {"stall_to_detection_seconds": stage_summary(detection, outstanding_detection),
               "detection_to_dispatch_seconds": stage_summary(to_dispatch,
                                                              outstanding_dispatch),
               "dispatch_to_resolution_seconds": stage_summary(to_resolution,
                                                               outstanding_resolution)}
    metrics["unknown_stages"] = [stage for stage in STAGES
                                 if metrics[stage]["observed"] == 0
                                 and metrics[stage]["outstanding"] == 0]
    metrics["note"] = ("Stages are measured separately. Scheduling cadence bounds "
                       "detection only; it is not a recovery-time guarantee.")
    return metrics


def attribution(observation, heartbeat):
    """Separate legitimate queue waits from scheduler and API outages."""
    queued = 0
    for pr in observation.get("pull_requests") or []:
        if not isinstance(pr, dict):
            continue
        for run in pr.get("runs") or []:
            if isinstance(run, dict) and (run.get("status") or "") in (
                    "queued", "waiting", "pending", "requested"):
                queued += 1
    beats = heartbeat or {}
    return {
        "queue_wait_observations": queued,
        "scheduler_heartbeat_missed": sorted(
            name for name, beat in beats.items() if beat.get("state") == "missed"),
        "heartbeat_unknown": sorted(
            name for name, beat in beats.items() if beat.get("state") == "unknown"),
        "api_degraded": sorted({str(row) for row in observation.get("unknowns") or []
                               if re.search(r"unavailable|rate|truncat|timeout|failed",
                                            str(row), re.I)}),
    }


def summary(obligations, unknowns):
    by_state = {}
    for row in obligations:
        by_state[row["state"]] = by_state.get(row["state"], 0) + 1
    actionable = [row for row in obligations if row["state"] in ACTIONABLE]
    unknown = [row for row in obligations if row["state"] == "unknown"]
    degraded = bool(unknowns) or bool(unknown)
    return {
        "obligations": len(obligations),
        "by_state": by_state,
        "actionable": len(actionable),
        "unknown": len(unknown),
        "oldest_obligation_age_seconds": max(
            (row["age_seconds"] for row in obligations if row["age_seconds"] is not None), default=0),
        "oldest_actionable_age_seconds": max(
            (row["age_seconds"] for row in actionable if row["age_seconds"] is not None), default=0),
        "degraded": degraded,
        "healthy": not actionable and not degraded,
    }


def audit(observation, thresholds=None, mode="audit"):
    """Project obligations and heartbeat into one deterministic health report."""
    effective = {**THRESHOLDS, **(thresholds or {})}
    now = parse_time(observation.get("now")) or datetime.now(timezone.utc)
    obligations = discover(observation, now, effective)
    beats = observation.get("heartbeat") or {}
    heartbeat = {
        "watchdog": heartbeat_state(now, beats.get("watchdog_last_success"),
                                    effective["watchdog_heartbeat_seconds"]),
        "reconciler": heartbeat_state(now, beats.get("reconciler_last_success"),
                                      effective["reconciler_heartbeat_seconds"]),
    }
    unknowns = [str(row) for row in observation.get("unknowns") or []]
    for index, row in enumerate(observation.get("pull_requests") or []):
        if not isinstance(row, dict):
            unknowns.append(f"pull request observation {index} is not an object")
            continue
        missing = [key for key in ("number", "state") if row.get(key) in (None, "")]
        missing += [key for key in ("comments", "runs", "checks") if not isinstance(row.get(key), list)]
        for parent, child in (("head", "sha"), ("base", "sha")):
            value = row.get(parent)
            if not isinstance(value, dict) or not isinstance(value.get(child), str):
                missing.append(f"{parent}.{child}")
        if not isinstance((row.get("base") or {}).get("repo"), dict):
            missing.append("base.repo")
        if missing:
            unknowns.append(f"PR observation {index} is missing: {', '.join(missing)}")
    if not observation.get("required_checks"):
        unknowns.append("required checks are not configured; CI obligations were not audited")
    for name, beat in heartbeat.items():
        if beat["state"] == "unknown":
            unknowns.append(f"{name} heartbeat unavailable")
        elif beat["state"] == "missed":
            unknowns.append(f"{name} heartbeat missed by {beat['age_seconds'] - beat['threshold_seconds']}s")
    # Durable markers live on both pull requests and ai-task issues. An issue
    # stranded before PR creation has no PR to carry its dispatch record.
    comments_by_number = {}
    for row in list(observation.get("pull_requests") or []) + list(
            observation.get("issues") or []):
        if isinstance(row, dict) and type(row.get("number")) is int:
            comments_by_number.setdefault(row["number"], row.get("comments") or [])
    records = recovery_records(comments_by_number, observation.get("repository"),
                               numbers=comments_by_number)
    metrics = latency_metrics(obligations, effective, records, now=now)
    repository_advisories = advisories(observation, now, effective)
    metrics["attribution"] = attribution(observation, heartbeat)
    return {
        "schema": 1,
        "repository": observation.get("repository"),
        "generated_at": iso(now),
        "mode": mode,
        "thresholds": effective,
        "summary": summary(obligations, unknowns),
        "heartbeat": heartbeat,
        "metrics": metrics,
        "obligations": obligations,
        "advisories": repository_advisories,
        "unknowns": sorted(set(unknowns)),
        # Every observed open pull request Central does not own is reported
        # (#677): the skip is explicit, never a silent omission, and it
        # carries no obligation or recovery mechanism.
        "not_owned": sorted(
            f"{observation.get('repository')}#{row['number']}"
            for row in observation.get("pull_requests") or []
            if isinstance(row, dict) and type(row.get("number")) is int
            and is_open(row) and not is_automation_pr(row, observation)),
    }


def advisories(observation, now, thresholds):
    """Repository-level conditions that need an owner-visible alert, not a dispatch.

    They carry no recovery mechanism: the rolling alert surfaces them and they
    disappear as soon as the condition clears. Only the latest push run per
    workflow on the approved base is considered, so a superseded failure is
    cleared by the next success rather than alerting forever.
    """
    repository = observation.get("repository")
    base = observation.get("approved_base")
    latest = {}
    for run in observation.get("recent_runs") or []:
        if not isinstance(run, dict) or run.get("event") != "push":
            continue
        if run.get("head_branch") != base:
            continue
        name = run.get("name") or str(run.get("workflow_id") or "")
        at = run_time(run)
        if not name or at is None:
            continue
        if name not in latest or at > latest[name][0]:
            latest[name] = (at, run)
    rows = []
    for name, (at, run) in sorted(latest.items()):
        if run.get("conclusion") not in MAIN_FAILED:
            continue
        url = run.get("html_url") or ""
        rows.append(obligation(
            f"main:{repository}:{name}", "advisory", repository, 0, "stalled", now, at, at,
            blocker("deterministic",
                    f"Post-merge run {name} concluded {run.get('conclusion')}", [url]),
            "Automation: fix forward on main or revert through the protected path.",
            evidence=[url], detail="post-merge-main-failure"))
    for row in observation.get("merged_pull_requests") or []:
        if not isinstance(row, dict) or row.get("issue_state") != "open":
            continue
        issue = row.get("issue")
        # A follow-up PR for the same issue is active delivery, not an
        # abandoned merged-but-open issue (for example a continuation after a
        # partial fix). Re-admitting or nagging would duplicate the open work.
        if type(issue) is int and linked_open_prs(
                observation.get("pull_requests") or [], observation, issue):
            continue
        number = row.get("number") or 0
        at = parse_time(row.get("merged_at")) or now
        url = row.get("html_url") or ""
        rows.append(obligation(
            f"merge:{repository}:{number}", "advisory", repository, number, "stalled",
            now, at, at,
            blocker("deterministic",
                    f"Merged pull request #{number} left issue #{row.get('issue')} open", [url]),
            "Automation: close the delivery issue through the verified closure path.",
            evidence=[url], detail="merged-but-issue-not-closed"))
    settings = observation.get("settings") or {}
    if settings.get("allow_auto_merge") is False:
        rows.append(obligation(
            f"settings:{repository}:allow-auto-merge", "advisory", repository, 0, "stalled",
            now, now, now,
            blocker("policy", "Auto-merge is disabled for the repository"),
            "Owner: enable Allow auto-merge in the repository settings.",
            detail="allow-auto-merge-disabled"))
    if settings.get("bypass_actors"):
        rows.append(obligation(
            f"settings:{repository}:ruleset-bypass", "advisory", repository, 0, "stalled",
            now, now, now,
            blocker("policy",
                    f"{len(settings['bypass_actors'])} ruleset bypass actor(s) configured"),
            "Owner: review the bypass actors on the approved base ruleset.",
            detail="ruleset-bypass-non-empty"))
    return rows


def render_markdown(report):
    rows = ["# Delivery liveness", "",
            f"Repository: `{report['repository']}`  ",
            f"Mode: `{report['mode']}`  ",
            f"Generated: `{report['generated_at']}`", "",
            "## Heartbeat", "", "| Component | State | Age | Threshold |", "| --- | --- | --- | --- |"]
    for name, beat in report["heartbeat"].items():
        age = "unknown" if beat["age_seconds"] is None else f"{beat['age_seconds']}s"
        rows.append(f"| {name} | {beat['state']} | {age} | {beat['threshold_seconds']}s |")
    s = report["summary"]
    rows += ["", "## Summary", "",
             f"- Obligations: {s['obligations']}",
             f"- Actionable: {s['actionable']} (oldest {s['oldest_actionable_age_seconds']}s)",
             f"- Degraded: {'yes' if s['degraded'] else 'no'}",
             "", "| State | Count |", "| --- | --- |"]
    rows += [f"| {state} | {count} |" for state, count in sorted(s["by_state"].items())]
    metrics = report.get("metrics") or {}
    if metrics:
        rows += ["", "## Recovery latency", "",
                 "| Stage | Observed | p50 | p95 | Oldest |",
                 "| --- | --- | --- | --- | --- |"]
        for stage in STAGES:
            value = metrics.get(stage) or {}
            observed = value.get("observed", 0)
            p50, p95 = value.get("p50"), value.get("p95")
            oldest = value.get("oldest_outstanding_seconds")
            rows.append(f"| {stage} | {observed} | {p50} | {p95} | {oldest} |")
        unknown = metrics.get("unknown_stages") or []
        if unknown:
            rows += ["", "Unknown stages (no durable evidence, not healthy): "
                     + ", ".join(f"`{stage}`" for stage in unknown)]
        attribution_row = metrics.get("attribution") or {}
        if attribution_row:
            rows += ["", "Attribution: "
                     + "; ".join(f"{name}={value}" for name, value in sorted(attribution_row.items())
                                 if value not in ([], 0, None))]
    actionable = [row for row in report["obligations"] if row["state"] in ACTIONABLE]
    if actionable:
        rows += ["", "## Actionable obligations", "",
                 "| Obligation | State | Age | Owner | Blocker | Next action |",
                 "| --- | --- | --- | --- | --- | --- |"]
        for row in actionable:
            detail = (row["blocker"] or {}).get("detail", "") if row["blocker"] else row["detail"]
            rows.append(f"| `{row['id']}` | {row['state']} | {row['age_seconds']}s | {row['owner']} "
                        f"| {sanitize_cell(detail)} | {sanitize_cell(row['next_action'])} |")
    for row in report.get("advisories") or []:
        rows += ["", "## Repository advisories", "",
                 "| Advisory | Detail | Next action |",
                 "| --- | --- | --- |"]
        break
    rows += [f"| `{row['id']}` | {sanitize_cell(row['detail'])} | {sanitize_cell(row['next_action'])} |"
             for row in report.get("advisories") or []]
    unknown = [row for row in report["obligations"] if row["state"] == "unknown"]
    if unknown:
        rows += ["", "## Unknown obligations (owner action)", "",
                 "| Obligation | Age | Detail | Next action |",
                 "| --- | --- | --- | --- |"]
        rows += [f"| `{row['id']}` | {row['age_seconds']}s | {sanitize_cell(row['detail'])} "
                 f"| {sanitize_cell(row['next_action'])} |" for row in unknown]
    if report["unknowns"]:
        rows += ["", "## Unknown / degraded observations", ""]
        rows += [f"- {row}" for row in report["unknowns"]]
    if report.get("not_owned"):
        rows += ["", "## Pull requests Central does not own", "",
                 "Observed open pull requests without Central provenance. They carry "
                 "no obligation here and no recovery episode; their failures are their "
                 "owner's to resolve.", ""]
        rows += [f"- `{row}`" for row in report["not_owned"]]
    rows += ["", "A green report only means this read-only audit saw no actionable obligation "
             "in the observed window. It is not a merge gate or a deployment claim."]
    return "\n".join(rows) + "\n"


if __name__ == "__main__":
    import sys
    report = audit(json.load(sys.stdin))
    print(json.dumps(report, indent=2, sort_keys=True))
