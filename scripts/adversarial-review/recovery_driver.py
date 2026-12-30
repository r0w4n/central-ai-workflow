#!/usr/bin/env python3
"""Read-only recovery classification for open Central AI pull requests.

Slice 1 of the non-absorbing recovery driver (#478). Every open AI pull
request is classified into exactly one recovery class from live GitHub state,
and a recovery episode is keyed by the material inputs that distinguish it
from an already-recorded episode. The same key is a no-op.

This module is pure policy: it never dispatches work, writes a comment, pushes,
merges or re-runs a workflow. Later slices consume the classification to
dispatch exactly one bounded transition per fresh episode.

An ambiguous state is classified as an explicit escalation, never as a
dispatchable transition. A recorded escalation is absorbing only while the
current episode key is the one already recorded; any material change yields a
different key and a fresh bounded episode.
"""
import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone

import assessments
import liveness
from recovery_policy import (CLARIFICATION, ESCALATION, REMEDIATION, REQUEST,
                             RESERVATION, HANDOFF,
                             CLAIM, CLAIM_HEAD, COMPLETED_REVIEW, PASSED_REVIEW,
                             evidence_pending, failure, first, fresh_evidence,
                             is_central_owned, order, pending_handover,
                             remediation_active, review_claim_active, trusted,
                             arm_policy_escalation)

# Exactly one of these describes an open pull request observed by the driver.
CLASSES = (
    "completed",          # merged or closed; no obligation
    "not-owned",          # not Central's work: explicit skip, no episode (#677)
    "held",               # deliberate owner/consumer hold
    "in-flight",          # an active worker or run owns the branch
    "conflict-remediation",
    "ci-remediation",
    "review",             # exact-head independent review (missing/failed/stale)
    "revision",           # assessment-driven revision or clarification
    "handover",           # ready the PR and arm native auto-merge
    "clean-completion",   # already clean: bounded trusted-gate completion
    "waiting",            # time-based wait with no dispatch yet
    "escalated",          # explicit, evidence-backed owner decision
)
DISPATCHABLE = frozenset((
    "conflict-remediation", "ci-remediation", "review", "revision",
    "handover", "clean-completion",
))
MECHANISMS = {
    "conflict-remediation": "remediate",
    "ci-remediation": "remediate",
    "review": "review",
    "revision": "revise",
    "handover": "handover",
    "clean-completion": "complete",
    "escalated": "escalate",
}
TRANSITIONS = {
    "conflict-remediation": "conflict",
    "ci-remediation": "ci",
    "review": "review",
    "revision": "revision",
    "handover": "handover",
    "clean-completion": "completion",
}
# Bounds shared with the liveness projection so the driver and the watchdog
# agree on what "idle" and "stalled" mean.
IDLE_SECONDS = liveness.THRESHOLDS["work_idle_seconds"]
STALL_SECONDS = liveness.THRESHOLDS["surface_stall_seconds"]

REVISION_STATUS = re.compile(
    r"<!-- central-ai-revision comment=([1-9][0-9]*) status=([a-z-]+) run=([1-9][0-9]*) -->")
REMEDIATION_PAUSED = re.compile(
    r"<!-- central-ai-remediation-paused pr=([1-9][0-9]*) kind=([a-z]+) "
    r"identity=([^ ]+) head=([0-9a-f]{40}) reason=([0-9a-f]+) -->")
ARMED = re.compile(
    r"<!-- central-ai-auto-merge-armed head=([0-9a-f]{40}) base=([0-9a-f]{40}) ")
# Durable, auditable recovery episode ledger. One trusted comment records the
# material key and the inputs that produced it, so a later sweep can prove that
# the same key is a no-op and that a changed key is a genuine re-evaluation.
EPISODE = re.compile(
    r"<!-- central-ai-recovery-episode pr=([1-9][0-9]*) key=([0-9a-f]{64}) "
    r"class=([a-z-]+) outcome=([a-z-]+) policy=([0-9a-f]{64}|[0-9a-f]{40}|none) "
    r"head=([0-9a-f]{40}) base=([0-9a-f]{40}) blocker=([0-9a-f]{64}) "
    r"owner=([0-9a-f]{16}) clarification=([0-9a-f]{16})"
    r"(?: claim=([0-9a-f]{16}))?(?: work=([0-9a-f]{16}))?"
    r"(?: repo=([\w.-]+/[\w.-]+))?(?: attempt=([1-9][0-9]*))?"
    r"(?: workflow=([A-Za-z0-9_.-]+\.yml))?"
    r"(?: run=([1-9][0-9]*))?"
    r"(?: caller=([0-9a-f]{64}|unknown))? -->")
OUTCOMES = ("planned", "dispatched", "completed", "escalated", "failed",
            "ambiguous", "released")
EPISODE_CLASSES = frozenset(DISPATCHABLE | {"escalated"})
MAX_EPISODE_ATTEMPTS = 3
# Terminal outcomes that can never spend another attempt. A "released" record
# supersedes an episode Central claimed on a pull request it does not own
# (#677): the original stays as audit history and the claim is closed.
RELEASED_OUTCOME = "released"
TERMINAL_OUTCOMES = frozenset(("completed", "escalated", "ambiguous", "released"))
# Outcomes that still claim activity on a pull request and can be released.
RELEASEABLE_OUTCOMES = frozenset(("planned", "dispatched", "failed"))
# A dispatched episode is a lease, not a permanent claim (#677). The gate may
# deny a dispatch silently (acknowledge=silent, no callback): if the dispatched
# mechanism leaves no durable record on the pull request within this bound, the
# dispatch was denied or lost, and the lease makes that visible - one more
# bounded attempt while the cap allows it, then one named owner escalation.
# The bound sits between the sweep cadence (hourly) and the remediation
# in-progress staleness bound (7200s), so a genuinely queued mechanism that
# eventually starts and writes its status record is never retried underneath.
DISPATCH_LEASE_SECONDS = 45 * 60
# A receiver run can take a moment to appear in the Actions run index. Within
# this observation grace a dispatched episode is still reserved; after it,
# missing receiver evidence is a timed-out dispatch, not a blind retry (#615).
RECEIVER_OBSERVATION_GRACE_SECONDS = 10 * 60
# Trusted first-line markers a dispatched mechanism writes when it honours the
# request. Any of them recorded after the episode record proves the dispatch
# reached a mechanism and the episode is no longer the driver's to replay.
MECHANISM_MARKERS = (REMEDIATION, REVISION_STATUS, RESERVATION, HANDOFF,
                     REQUEST, CLAIM, ESCALATION)


def attempt_cap(classification):
    """The mechanism's own bound, never widened by the episode ledger."""
    return min(int(classification.get("attempt_budget") or MAX_EPISODE_ATTEMPTS),
               MAX_EPISODE_ATTEMPTS)

# A mechanism that reported an exhausted candidate while its own durable budget
# still allows another attempt must not silently absorb recovery. The episode
# may spend the next bounded attempt; the mechanism's own gate stays
# authoritative.
RETRY_REASONS = frozenset(("ci-remediation-budget-remaining",
                           "conflict-remediation-budget-remaining"))
# Slice 3 transitions reuse the existing bounded mechanisms. Handover and
# completion are owned by slice 4.
TRANSITION_REQUESTS = {
    "conflict": {"mechanism": "remediate", "workflow": "central-ai-task.yml",
                 "entrypoint": "task:remediation",
                 "inputs": {"task_mode": "remediation", "dry_run": "false"}},
    "ci": {"mechanism": "remediate", "workflow": "central-ai-task.yml",
           "entrypoint": "task:remediation",
           "inputs": {"task_mode": "remediation",
                      "remediation_event": "checks-failed", "dry_run": "false"}},
    "review": {"mechanism": "review", "workflow": "central-ai-review.yml",
               "entrypoint": "review:reservation", "requires_reservation": True},
    "revision": {"mechanism": "revise", "workflow": "central-ai-task.yml",
                 "entrypoint": "task:revision",
                 "inputs": {"task_mode": "revision", "dry_run": "false"}},
    # The handover job readies the PR and then the arming step owns native
    # auto-merge. On an already-clean PR GitHub refuses to arm, and
    # auto_merge.arm terminates in bounded completion (#477) itself.
    "handover": {"mechanism": "handover", "workflow": "reconcile-review.yml",
                 "entrypoint": "handover.py recover",
                 "followup": "auto_merge.py arm"},
    "completion": {"mechanism": "complete", "workflow": "reconcile-review.yml",
                   "entrypoint": "auto_merge.py arm"},
}
DISARM_REQUEST = {"mechanism": "handover", "workflow": "reconcile-review.yml",
                  "entrypoint": "auto_merge.py disarm"}
ACTIVE_RUN = liveness.ACTIVE_RUN
# Only "accepted" means the revision worker may still write. A checkpoint or
# published-pending status is a terminal record of an attempt: the branch is
# stable and needs independent review, not another wait.
REVISION_ACTIVE = frozenset(("accepted",))
# Owner commands are material input, but they are requests, not clarifications.
# A leading "/ai" is a command token: whatever follows it must be an exact
# recognised command. Case and format variants are malformed commands, never
# clarification answers, so they fail closed instead of authorising a run.
OWNER_COMMAND = re.compile(r"^/ai(?=\s|$)", re.IGNORECASE)
REVIEW_COMMAND = re.compile(r"^/ai review(?:\s|$)")
REVISE_COMMAND = re.compile(r"^/ai revise(?:\s+(\S.*))?$", re.DOTALL)
REDRIVE_COMMAND = re.compile(r"^/ai redrive$")

# Ordinary-language change requests in an owner answer. The authoritative
# authorisation classifier (scripts/opencode-ai-task/feedback-classify.sh)
# decides whether a comment starts a revision run; this narrower mirror only
# decides whether an answer to an assessment's clarification asks for code to
# change. It is deliberately conservative: an ambiguous answer is reassessed by
# independent review (which can still route a real gap to revision) instead of
# churning the head. "merge" is deliberately not a revision verb: merging is
# owned by the merge gate (and conflicts by remediation), so "keep the merge
# gates" in a clarification answer must not be read as a request to change code.
CHANGE_VERB = re.compile(
    r"\b(?:fix|resolve|update|change|remove|delete|add|adjust|handle|correct|"
    r"rebase|refactor|revert|improve|revise|rework|implement|support|"
    r"prevent|restore)\w*\b")
IMPERATIVE = re.compile(
    r"^(?:fix|resolve|update|change|remove|delete|add|adjust|handle|correct|"
    r"rebase|refactor|revert|improve|revise|rework|implement|support|"
    r"prevent|restore)\w*\b")


NEGATED_REQUEST = re.compile(
    r"\b(?:don't|do not|no need|no change|keep|leave|without changing|"
    r"not required|isn't needed)\b")
DECLARATIVE_REQUEST = re.compile(r"\b(?:should|must|ought to)\b")


def requests_change(body):
    """True when an owner answer plainly asks for a concrete code change.

    Mixed feedback keeps its genuine request: each clause is judged alone, so
    "keep X and fix Y" is a change while a plainly negated clause is not.
    Inflected declarative forms ("should be handled") count; ambiguous intent
    routes to the bounded revision, never to an approving review.
    """
    text = (body or "").strip().lower()
    for clause in re.split(r"\b(?:and|but|then|also|;)\b", text):
        clause = clause.strip()
        if not clause:
            continue
        if NEGATED_REQUEST.search(clause) and not DECLARATIVE_REQUEST.search(clause):
            continue
        if (IMPERATIVE.match(clause)
                or CHANGE_VERB.search(clause)
                or DECLARATIVE_REQUEST.search(clause)):
            return True
    return False


def owner_command(body):
    """Exact command identity: "review", "revise" or "malformed".

    Returns None when the comment is not a command at all. Only the exact
    lowercase commands the authoritative classifier recognises are valid; a
    bare "/ai revise" (no feedback), an unknown command and any case or format
    variant are malformed and must not clear a clarification or spend a
    revision episode.
    """
    text = (body or "").strip()
    if not OWNER_COMMAND.match(text):
        return None
    if REVIEW_COMMAND.match(text):
        return "review"
    if REDRIVE_COMMAND.match(text):
        return "redrive"
    match = REVISE_COMMAND.match(text)
    if match and (match[1] or "").strip():
        return "revise"
    return "malformed"


def clean(text, limit=200):
    """Keep bounded static policy text; never model prose."""
    return re.sub(r"[^A-Za-z0-9 _.,:;()\[\]/-]", "", text or "")[:limit].strip()


def bounded_line(text, limit=1000):
    """One bounded trusted line, keeping path punctuation and quotes intact.

    A scope rejection names offending repository paths (and may name expected
    and actual scope values). clean()'s static-text filter and short cap would
    drop or truncate them, so the already-trusted Diagnosis line is preserved
    as written, with only control characters removed (#575).
    """
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text or "").strip()[:limit]


# Rejection reasons written by the trusted workflow, never by an agent. The
# status body also carries model-authored findings and failing-check names, so
# only these exact static lines may become owner-facing policy evidence.
STATIC_REJECTION_PREFIXES = (
    "Trusted scope validation rejected",
)


def mechanism_rejection(row):
    """The static rejection line from a trusted mechanism status, if any.

    The status body mixes trusted policy text with agent findings and check
    names. Only a known static rejection line inside the first Diagnosis
    section is returned; model prose and failing-check names are never
    republished as trusted evidence, and a later heading cannot re-open the
    section.
    """
    body = (row or {}).get("body") or ""
    in_diagnosis = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            if in_diagnosis:
                break
            in_diagnosis = stripped.lstrip("#").strip().lower().startswith("diagnosis")
            continue
        if not in_diagnosis:
            continue
        if stripped.startswith(STATIC_REJECTION_PREFIXES):
            return bounded_line(stripped)
    return ""


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def issue_url(p):
    """The issue endpoint of this pull request, tolerating a partial base.

    A non-owned pull request (#677) may carry an unusual projection; the
    episode key still needs a stable endpoint identity, never a crash.
    """
    repo = ((p.get("base") or {}).get("repo") or {}).get("full_name") \
        or ((p.get("head") or {}).get("repo") or {}).get("full_name") or ""
    return f"https://api.github.com/repos/{repo}/issues/{p['number']}"


def trusted_rows(comments, p):
    return [c for c in comments or []
            if trusted(c, p) and type(c.get("id")) is int and c["id"] > 0]


def open_pr(pr):
    return pr.get("state") == "open" and not pr.get("merged")


def central_owned(pr, observation):
    """Whether Central owns this pull request, from the shared predicate.

    The event router and the remediation gate already refuse pull requests
    without this provenance; the driver must agree with them (#677). A
    non-owned pull request is never classified into a dispatchable class,
    never receives an episode comment and is never dispatched.
    """
    return is_central_owned(pr, observation.get("repository") or "",
                            observation.get("approved_base") or "",
                            observation.get("automation_author") or "")


def valid_snapshot(pr):
    return bool(re.fullmatch(r"[0-9a-f]{40}", (pr.get("head") or {}).get("sha") or "")
                and re.fullmatch(r"[0-9a-f]{40}", (pr.get("base") or {}).get("sha") or ""))


def claim_identity(pr):
    """Identity of the frozen issue claim carried by the PR, if any."""
    matches = re.findall(
        r"<!-- central-ai-issue-claim id=([1-9][0-9]*) sha256=([0-9a-f]{64}) -->",
        pr.get("body") or "")
    return f"{matches[0][0]}:{matches[0][1]}" if len(matches) == 1 else "none"


def owner_inputs(comments, p, observation):
    """Owner-authored comments and trusted clarification markers, by id.

    Only identity is keyed, never prose. A command is owner input too, but
    only non-command rows are called a clarification.
    """
    owner = (observation.get("owner") or "").lower()
    rows = []
    for c in comments or []:
        if type(c.get("id")) is not int or c["id"] <= 0:
            continue
        user = c.get("user") or {}
        body = (c.get("body") or "").strip()
        if owner and (user.get("login") or "").lower() == owner and user.get("type") == "User":
            command = owner_command(body)
            rows.append({"id": c["id"],
                         "kind": "clarification" if command is None else "command",
                         "command": command or "",
                         "requests_change": bool(command is None
                                                 and requests_change(body)),
                         "at": c.get("updated_at") or c.get("created_at") or ""})
        elif trusted(c, p) and CLARIFICATION.fullmatch(first(c)):
            rows.append({"id": c["id"], "kind": "clarification", "command": "",
                         "requests_change": False,
                         "at": c.get("updated_at") or c.get("created_at") or ""})
    return sorted(rows, key=lambda row: row["id"])


def latest_input(rows, after=0):
    """The newest owner input newer than ``after``, or ``None``."""
    relevant = [row for row in rows if row["id"] > after]
    return max(relevant, key=lambda item: item["id"]) if relevant else None


def input_identity(rows, after=0):
    """Stable identity string for the newest relevant input, or ``none``."""
    row = latest_input(rows, after)
    if row is None:
        return "none"
    return f"{row['kind']}:{row['id']}:{row['at']}"


def latest_revision(comments, p):
    rows = [(c["id"], m, c) for c in trusted_rows(comments, p)
            if (m := REVISION_STATUS.fullmatch(first(c)))]
    return max(rows, key=lambda row: row[0]) if rows else None


def failed_revision_state(comments, pr, assessment=None):
    """Latest failed revision on this assessment and its checkpoint state.

    A failed revision is resumable only when its preserved checkpoint was
    validated. Legacy records without an explicit passed validation are not
    resumable. The count is three failed revision dispatches (each dispatch
    may contain its own bounded agent attempts), so a chain cannot loop on a
    failed revision forever.
    """
    revision = latest_revision(comments, pr)
    if not revision or revision[1][2] != "failed":
        return None
    anchor = (assessment.get("id") or 0) if assessment else 0
    if anchor and revision[0] <= anchor:
        return None
    body = revision[2].get("body") or ""
    validation = "legacy"
    if re.search(r"^Checkpoint validation: failed", body, re.M):
        validation = "failed"
    elif re.search(r"^Checkpoint validation: passed", body, re.M):
        validation = "passed"
    attempts = sum(
        1 for c in trusted_rows(comments, pr)
        if (m := REVISION_STATUS.fullmatch(first(c)))
        and m[2] == "failed" and c["id"] > anchor)
    return {"revision": revision, "validation": validation,
            "attempts": max(1, attempts), "max": MAX_EPISODE_ATTEMPTS}


def no_change_revision(comments, pr, assessment=None):
    """The newest completed revision that produced no code change, if current.

    A diagnostic no-change revision is not a failed attempt and must not be
    re-dispatched forever: the unchanged head needs one fresh independent
    review of the agent's decision. A later assessment already consumed it.
    """
    revision = latest_revision(comments, pr)
    if not revision or revision[1][2] != "completed":
        return None
    if assessment:
        # Status comments are PATCHed in place, so comment id is creation
        # order, not state order: compare the revision's durable state time
        # with the assessment's publication time.
        assessment_row = next((c for c in comments
                               if c.get("id") == assessment.get("id")), None)
        assessed_at = (assessment_row or {}).get("created_at") or ""
        revised_at = revision[2].get("updated_at") or revision[2].get("created_at") or ""
        if assessed_at and revised_at and revised_at != assessed_at:
            if revised_at < assessed_at:
                return None
        elif revision[0] <= (assessment.get("id") or 0):
            return None
    body = revision[2].get("body") or ""
    if "without producing code changes" not in body \
            and "No commit was pushed" not in body:
        return None
    return revision


def remediation_records(comments, p):
    return [(c["id"], m, c) for c in trusted_rows(comments, p)
            if (m := REMEDIATION.fullmatch(first(c))) and int(m[1]) == p["number"]]


def latest_remediation(comments, p):
    rows = remediation_records(comments, p)
    return max(rows, key=lambda row: row[0]) if rows else None


def paused_records(comments, p):
    return [(c["id"], m, c) for c in trusted_rows(comments, p)
            if (m := REMEDIATION_PAUSED.fullmatch(first(c))) and int(m[1]) == p["number"]]


def active_worker(pr, comments, now):
    """A branch-writing or read-only worker currently owns this PR."""
    rows = trusted_rows(comments, pr)
    if remediation_active(rows, pr, now):
        return "remediation"
    if review_claim_active(rows, pr, now):
        return "review"
    head = pr["head"]["sha"]
    for run in pr.get("runs") or []:
        if run.get("status") not in ACTIVE_RUN:
            continue
        associated = {row.get("number") for row in run.get("pull_requests") or []
                      if isinstance(row, dict)}
        if run.get("head_sha") == head or pr["number"] in associated:
            return "run"
    revision = latest_revision(comments, pr)
    if revision and revision[1][2] in REVISION_ACTIVE:
        return "revision"
    return ""


def check_state(pr, observation):
    """Exact-head required-check state: green, failed, pending or unknown."""
    if pr.get("checks_unavailable"):
        return {"state": "unknown", "failed": [], "pending": [], "missing": []}
    head = pr["head"]["sha"]
    rows = pr.get("checks") or []
    failed, pending, missing = [], [], []
    for name in observation.get("required_checks") or []:
        # A row without an exact head binding is not evidence for this head:
        # treat it as missing rather than trusting a possibly stale result.
        matching = [row for row in rows
                    if row.get("name") == name and row.get("head_sha") == head]
        if not matching:
            missing.append(name)
            continue
        latest = max(matching, key=lambda row: row.get("updated_at") or row.get("started_at") or "")
        status = (latest.get("status") or "").lower()
        conclusion = (latest.get("conclusion") or "").lower()
        if status != "completed":
            pending.append({"name": name, "status": status or "unknown",
                            "url": latest.get("html_url") or ""})
        elif conclusion != "success":
            failed.append({"name": name, "conclusion": conclusion or "unknown",
                           "url": latest.get("html_url") or ""})
    state = "failed" if failed else "pending" if pending else "missing" if missing else "green"
    return {"state": state, "failed": failed, "pending": pending, "missing": missing}


def policy_state(pr, observation):
    """Exact-head AI-policy context: success, pending, failure, missing or unknown."""
    if "statuses" not in pr and not pr.get("checks"):
        return "unknown"
    rows = liveness.policy_evidence(pr, observation.get("policy_context") or liveness.POLICY_CONTEXT)
    if not rows:
        return "missing"
    return max(rows, key=lambda row: row["at"] or "")["state"]


def review_state(pr, comments, review_mode, current_policy=None, base_contains=None,
                 policy_identity=None):
    """Latest trusted review evidence for this snapshot.

    A passing handover record is only ``passed`` when the matching assessment
    still validates under the current policy (context, digest, verdict,
    findings). A record whose assessment is stale or invalid is never
    dispatched as a passing handover; it becomes a fresh exact-head review.
    The reviewed base may be an ancestor of the live base: ``base_contains`` is
    the shared ancestry contract, so an additive advance keeps evidence while a
    diverged base does not.
    """
    compatible = base_contains or (lambda reviewed, current: reviewed == current)
    rows = trusted_rows(comments, pr)
    latest = assessments.latest(comments, issue_url(pr))
    record = pending_handover(pr, rows)
    exact = (latest is not None and latest.get("head") == pr["head"]["sha"]
             and compatible(latest.get("base"), pr["base"]["sha"]))
    criteria = (latest or {}).get("criteria") or []
    statuses = {row.get("status") for row in criteria}
    blocking = [row for row in criteria
                if row.get("status") == "unmet"
                or (row.get("status") == "unverified"
                    and (row.get("correction") or "").strip())]
    findings = assessments.blocking_findings((latest or {}).get("findings") or [],
                                             review_mode)
    blocks = bool(exact and (blocking or findings
                             or (latest or {}).get("verdict") != "pass"
                             or "owner_clarification_required" in statuses
                             or "manual_required" in statuses))
    if record is not None:
        verdict = assessments.passing_state(latest, record, current_policy or "",
                                            review_mode,
                                            current_identity=policy_identity)
        if verdict == "current" and compatible(record.get("base"), pr["base"]["sha"]):
            return {"state": "passed", "record": record, "assessment": latest}
        if not blocks:
            return {"state": "stale-policy" if verdict == "stale-policy"
                    else "invalid-handover", "record": record, "assessment": latest}
    if exact:
        awaiting = [row for row in criteria
                    if row.get("status") == "unverified"
                    and not (row.get("correction") or "").strip()]
        covered = set(latest.get("coverage") or []) == \
            set((latest.get("changed_files") or {}).keys())
        claim_row = next((c for c in rows
                          if str(c.get("id")) == str((latest or {}).get("claim"))), None)
        # The chain appends this marker when a repeated assessment made no
        # actionable progress and it escalated locally. The recovery driver
        # must not contradict that terminal decision by dispatching another
        # revision for the same unchanged evidence.
        # The marker is appended at the end of the trusted claim body, after
        # the model-rendered review. Only the tail is authority: a sentence
        # quoted inside finding evidence must not flip a blocking verdict.
        no_progress = bool(claim_row and "No further automatic revision:"
                           in (claim_row.get("body") or "")[-500:])
        return {"state": "assessed", "record": record, "assessment": latest,
                "verdict": latest.get("verdict"), "blocking": blocking,
                "findings": findings,
                "owner_clarification": "owner_clarification_required" in statuses,
                "manual": "manual_required" in statuses,
                "no_progress": no_progress,
                # A valid assessment whose only gap is hosted evidence is not a
                # code verdict against the branch: it must never dispatch a
                # revision. Repeated sweeps stay a no-op until trusted evidence
                # arrives.
                "evidence_pending": bool(
                    latest.get("verdict") == "incomplete" and not blocking
                    and not findings and covered and awaiting
                    and "owner_clarification_required" not in statuses
                    and "manual_required" not in statuses),
                "awaiting_evidence": awaiting,
                "pass": (latest.get("verdict") == "pass" and not blocking
                         and not findings and "owner_clarification_required" not in statuses
                         and "manual_required" not in statuses)}
    claims = [c for c in rows if CLAIM.fullmatch(first(c))]
    superseded_claim = False
    for c in sorted(claims, key=lambda row: row["id"], reverse=True):
        body = c.get("body") or ""
        reviewed = CLAIM_HEAD.search(body)
        if not reviewed or reviewed[1] != pr["head"]["sha"]:
            if reviewed and COMPLETED_REVIEW.search(body):
                superseded_claim = True
            continue
        if COMPLETED_REVIEW.search(body):
            return {"state": ("passed-claim" if PASSED_REVIEW.search(body)
                              else "changes-required"),
                    "record": None, "assessment": latest, "claim": c["id"]}
    info = failure(rows, pr, base_contains)
    if info:
        return {"state": "failed", "record": None, "assessment": latest,
                "failure": info}
    return {"state": "missing", "record": None, "assessment": latest,
            "superseded": superseded_claim}


def hold_state(pr, comments, observation):
    """Explicit holds, including an owner-converted draft."""
    owner = (observation.get("owner") or "").lower()
    assigned = list(pr.get("assignees") or []) \
        + list((pr.get("linked_issue") or {}).get("assignees") or [])
    if owner and any(((row or {}).get("login") or "").lower() == owner
                     for row in assigned):
        return "held", "Owner assignment hold"
    reason = liveness.hold_reason(pr, observation, comments, draft_is_hold=True)
    if reason == "Owner clarification required":
        return "owner-clarification", reason
    return ("held", reason) if reason else ("", "")


def snapshot_health(pr, now):
    """Age of the current head and whether a wait has become a stall."""
    head_at = liveness.parse_time(pr.get("head_committed_at")) \
        or liveness.parse_time(pr.get("updated_at")) or now
    age = liveness.seconds_between(now, head_at)
    return {"head_at": head_at, "age_seconds": age,
            "idle": age > IDLE_SECONDS, "stalled": age > STALL_SECONDS}


def _base(pr, observation, kind, reason, *, dispatchable=False, detail="",
          evidence=(), blocker_class="unknown", owner_decision="", hold="",
          snapshot=None):
    row = {"class": kind, "dispatchable": dispatchable,
           "mechanism": MECHANISMS.get(kind, "none"),
           "transition": TRANSITIONS.get(kind, "none"),
           "repository": observation.get("repository") or "",
           "number": pr.get("number"),
           "reason": reason, "detail": detail, "owner_decision": owner_decision,
           "hold": hold, "evidence": [e for e in evidence if e][:5],
           "blocker": {"class": blocker_class, "reason": reason,
                       "snapshot": snapshot or {}},
           "class_is_ambiguous": False}
    row["disposition"] = disposition(row)
    return row


def classify(pr, comments, observation, now=None, policy_revision="", work=None,
             review_mode=assessments.CONSUMER_POLICY, recorded=None, base_contains=None,
             policy_identity=None):
    """Classify one open AI PR and key its recovery episode.

    ``recorded`` is the set of episode keys already durably handled (slice 2's
    ledger). A recorded escalation with the same key is a no-op; an unrecorded
    key re-evaluates it. Without a ledger an applicable escalation stays
    conservative. ``work`` is the durable review work identity when known.
    ``base_contains`` is the shared ancestry contract supplied by the GitHub
    observation boundary; pure callers default to exact base matching.
    """
    comments = comments or []
    observation = observation or {}
    now = now or datetime.now(timezone.utc)
    if type(pr.get("number")) is not int or pr["number"] <= 0:
        raise ValueError("Recovery classification requires a positive PR number")
    if not open_pr(pr):
        row = _base(pr, observation, "completed", "merged-or-closed")
        row["episode"] = episode(pr, comments, observation, row, policy_revision, work)
        return row
    if not central_owned(pr, observation):
        # Not Central's work (#677): local-agent and human pull requests
        # bypass Central by design. The skip is explicit and reported; no
        # episode comment, no dispatch and no claim that absorbs a failure.
        row = _base(pr, observation, "not-owned", "not-central-owned",
                    detail="The pull request does not carry Central's "
                           "provenance (automation author, AI branch, "
                           "same-repository head, approved base or generated "
                           "marker); Central cannot claim its recovery.")
        row["episode"] = episode(pr, comments, observation, row,
                                 policy_revision, work)
        return row
    if not valid_snapshot(pr):
        return _escalate(pr, comments, observation, policy_revision,
                         "ambiguous-snapshot",
                         "The pull request head or base is not a valid commit.",
                         "Supply the exact head and base commit before recovery can proceed.")
    rows = trusted_rows(comments, pr)
    owners = owner_inputs(comments, pr, observation)
    latest_assessment = assessments.latest(comments, issue_url(pr))
    assessment_id = latest_assessment.get("id") if latest_assessment else 0
    hold_kind, hold = hold_state(pr, comments, observation)

    if hold_kind == "held":
        row = _base(pr, observation, "held", "owner-hold", detail=hold, hold=hold)
        row["episode"] = episode(pr, comments, observation, row, policy_revision, work)
        return row
    worker = active_worker(pr, comments, now)
    if worker:
        row = _base(pr, observation, "in-flight", f"active-{worker}")
        row["episode"] = episode(pr, comments, observation, row, policy_revision, work)
        return row

    # A publication-timeout receipt is operational, not review invalidation:
    # once the exact-head context succeeds it must not keep the PR escalated.
    policy_now = policy_state(pr, observation)
    timeout = arm_policy_escalation(comments, pr, base_contains=base_contains,
                                    policy_success=(policy_now == "success"))
    if timeout:
        row = _base(pr, observation, "escalated", "policy-pending-timeout",
                    detail="The native armer already reported the bounded policy wait.",
                    owner_decision="Restore policy publication and request a fresh review.",
                    evidence=[timeout.get("html_url")])
        row["episode"] = episode(pr, comments, observation, row, policy_revision, work)
        return row

    candidate = _classify_transition(
        pr, comments, observation, now, rows, owners, latest_assessment,
        review_mode, policy_revision, base_contains, policy_identity)
    candidate["episode"] = episode(pr, comments, observation, candidate,
                                   policy_revision, work, policy_identity)
    escalation = _applicable_escalation(comments, pr, rows, owners, work, base_contains)
    if escalation is not None and escalation["applies"]:
        if recorded is None or candidate["episode"]["key"] in set(recorded):
            escalated = {**candidate, "class": "escalated", "dispatchable": False,
                         "mechanism": "escalate", "transition": "none",
                         "reason": "recorded-escalation",
                         "underlying": candidate["class"],
                         "owner_decision": _escalation_decision(escalation),
                         "detail": "A trusted escalation already covers this episode.",
                         "evidence": (candidate["evidence"] + [escalation["url"]])[:5],
                         "blocker": {**candidate["blocker"], "reason": "recorded-escalation"},
                         "class_is_ambiguous": False}
            escalated["disposition"] = disposition(escalated)
            return escalated
    if recorded is not None and candidate["episode"]["key"] in set(recorded):
        # A dispatchable class whose exact episode is already recorded is not
        # dispatchable again. The class stays truthful; the no-op is explicit.
        candidate["episode_recorded"] = True
        candidate["dispatchable"] = False
    else:
        candidate["episode_recorded"] = False
    return candidate


def _classify_transition(pr, comments, observation, now, rows, owners,
                         latest_assessment, review_mode, policy_revision,
                         base_contains=None, policy_identity=None):
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    health = snapshot_health(pr, now)
    checks = check_state(pr, observation)
    remediation = latest_remediation(comments, pr)
    revision = latest_revision(comments, pr)
    paused = paused_records(comments, pr)
    newest_pause = max(paused, key=lambda row: row[0]) if paused else None
    newest_mechanism = max(
        [row[0] for row in (remediation, revision) if row]
        + ([newest_pause[0]] if newest_pause else []), default=0)
    # A clarification is material when it is newer than the assessment that
    # demanded it (or, with no assessment, the newest mechanism record). A later
    # failed revision attempt does not consume it: that is exactly the pause the
    # driver must not absorb.
    anchor = (latest_assessment.get("id") if latest_assessment else 0) or newest_mechanism
    owner_after = input_identity(owners, after=anchor)
    owner_after_row = latest_input(owners, after=anchor)
    clarification_after = input_identity(
        [row for row in owners if row["kind"] == "clarification"], after=anchor)

    conflict = pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty"
    if conflict:
        identity, attempt, maximum, status = "none", 0, 0, ""
        # Only a conflict remediation for this exact head describes this
        # conflict; an exhausted attempt on an older head is not binding.
        current = [row for row in remediation_records(comments, pr)
                   if (row[1][8] or "ci") == "conflict" and row[1][7] == head]
        conflict_remediation = max(current, key=lambda row: row[0]) if current else None
        if conflict_remediation:
            attempt, maximum = (int(conflict_remediation[1][3]),
                                int(conflict_remediation[1][4]))
            identity = conflict_remediation[1][9] or "none"
            status = conflict_remediation[1][5]
        exhausted = status == "escalated" and bool(maximum) and attempt >= maximum
        if exhausted and owner_after == "none":
            rejection = mechanism_rejection(conflict_remediation[2]) \
                if conflict_remediation else ""
            return _escalate(
                pr, comments, observation, policy_revision,
                "conflict-exhausted",
                f"Conflict remediation exhausted {attempt} of {maximum} bounded attempts "
                f"for conflict identity {identity[:12]}."
                + (f" Final rejection: {rejection}" if rejection else ""),
                "Decide how to resolve the remaining conflict with base "
                f"{base[:12]}: accept a manual resolution, narrow the change, or "
                "approve a different strategy."
                + (f" The rejected candidate named: {rejection}" if rejection else ""),
                evidence=[conflict_remediation[2].get("html_url")]
                        if conflict_remediation else [])
        reason = ("conflict-owner-input" if exhausted and owner_after != "none"
                  else "conflict-remediation-budget-remaining"
                  if status == "escalated" and maximum and attempt < maximum
                  else "conflict-remediation")
        row = _base(pr, observation, "conflict-remediation", reason,
                    dispatchable=True,
                    detail="The pull request does not merge cleanly with its base.",
                    evidence=[conflict_remediation[2].get("html_url")]
                             if conflict_remediation else [],
                    blocker_class="deterministic")
        row["conflict_identity"] = identity
        row["mechanism_attempt"] = attempt
        row["mechanism_max"] = maximum
        row["attempt_budget"] = min(MAX_EPISODE_ATTEMPTS, maximum) \
            if maximum else MAX_EPISODE_ATTEMPTS
        return row

    if checks["state"] == "unknown":
        return _escalate(pr, comments, observation, policy_revision,
                         "ambiguous-checks", "Required check evidence is unavailable.",
                         "Restore check-run visibility for this head before recovery can decide.")
    if checks["state"] == "failed":
        attempt, maximum, status = 0, 0, ""
        current_ci = [row for row in remediation_records(comments, pr)
                      if (row[1][8] or "ci") == "ci" and row[1][7] == head]
        ci_remediation = max(current_ci, key=lambda row: row[0]) if current_ci else None
        if ci_remediation:
            attempt, maximum, status = (int(ci_remediation[1][3]),
                                        int(ci_remediation[1][4]),
                                        ci_remediation[1][5])
        if status == "escalated" and maximum and attempt >= maximum \
                and owner_after == "none":
            rejection = mechanism_rejection(ci_remediation[2]) if ci_remediation else ""
            return _escalate(
                pr, comments, observation, policy_revision,
                "ci-remediation-exhausted",
                f"CI remediation exhausted {attempt} of {maximum} bounded attempts on this head."
                + (f" Final rejection: {rejection}" if rejection else ""),
                "Decompose the failing CI scope, approve a narrower change, or correct "
                "the consumer test/policy that cannot be satisfied in this pull request."
                + (f" The rejected candidate named: {rejection}" if rejection else ""),
                evidence=[row["url"] for row in checks["failed"]]
                         + ([ci_remediation[2].get("html_url")] if ci_remediation else []))
        reason = ("ci-remediation-budget-remaining" if status == "escalated"
                  else "ci-owner-input" if status and owner_after != "none"
                  else "ci-remediation")
        row = _base(pr, observation, "ci-remediation", reason, dispatchable=True,
                    detail="A required check is failing on the exact head.",
                    evidence=[row["url"] for row in checks["failed"]]
                             + ([ci_remediation[2].get("html_url")]
                                if ci_remediation else []),
                    blocker_class="deterministic",
                    snapshot={"failed": [(row["name"], row["conclusion"])
                                         for row in checks["failed"]]})
        row["mechanism_attempt"] = attempt
        row["mechanism_max"] = maximum
        row["attempt_budget"] = min(MAX_EPISODE_ATTEMPTS, maximum) \
            if maximum else MAX_EPISODE_ATTEMPTS
        return row

    policy = policy_state(pr, observation)
    if policy == "failure":
        return _escalate(pr, comments, observation, policy_revision,
                         "ai-policy-failed",
                         "The mandatory central-ai/ai-policy context failed on this head.",
                         "Correct the policy inputs or re-publish the AI-policy context "
                         "for this head.")
    if checks["state"] == "pending":
        if health["stalled"]:
            return _escalate(pr, comments, observation, policy_revision,
                             "ci-check-stalled",
                             "A required check has remained pending beyond the surface stall bound.",
                             "Investigate the stuck required check or cancel and re-run it.",
                             evidence=[row["url"] for row in checks["pending"]])
        return _base(pr, observation, "waiting", "required-checks-pending",
                     detail="A required check is still running.")
    if checks["state"] == "missing":
        if health["idle"]:
            return _base(pr, observation, "ci-remediation", "required-check-missing",
                         dispatchable=True,
                         detail="A required check has no exact-head result.",
                         blocker_class="deterministic",
                         snapshot={"missing": checks["missing"]})
        return _base(pr, observation, "waiting", "required-check-queued",
                     detail="A required check has not reported yet.")

    review = review_state(pr, comments, review_mode, policy_revision, base_contains,
                          policy_identity)
    state = review["state"]
    assessment = review.get("assessment")
    if state == "assessed" and review.get("pass") and review.get("record") is None:
        return _base(pr, observation, "review", "review-pass-without-handover",
                     dispatchable=True,
                     detail="A passing assessment has no trusted handover record.",
                     evidence=[_comment_url(assessment)], blocker_class="unknown")
    if state in ("stale-policy", "invalid-handover"):
        return _base(pr, observation, "review", f"review-{state}", dispatchable=True,
                     detail="The recorded handover cannot authorise delivery under "
                            "the current policy or evidence.",
                     evidence=[_comment_url(review.get("record"))],
                     blocker_class="deterministic")
    if state == "assessed":
        unchanged = no_change_revision(comments, pr, assessment)
        if unchanged is not None and latest_input(owners, after=unchanged[0]) is None:
            # The revision worker examined this snapshot and deliberately made
            # no code change. Re-dispatching the same revision would be an
            # absorbing loop; one fresh exact-head review evaluates the decision
            # without requiring an artificial commit. A newer owner input is not
            # swallowed by that review: it is handled below with the same
            # authority as any other feedback (an explicit revise or a concrete
            # change request still spends the bounded revision).
            return _base(pr, observation, "review", "review-no-change-revision",
                         dispatchable=True,
                         detail="The last revision completed without code changes; "
                                "re-review this exact snapshot instead of re-dispatching it.",
                         evidence=[unchanged[2].get("html_url")], blocker_class="unknown")
        if review.get("evidence_pending"):
            info = evidence_pending(comments, pr,
                                    claim=str((assessment or {}).get("claim")),
                                    base_contains=base_contains)
            if info is None:
                # An assessment that cannot be re-bound to the exact snapshot
                # is not evidence: use the existing bounded review, never a
                # coding revision and never an owner escalation.
                return _base(pr, observation, "review", "review-evidence-unbound",
                             dispatchable=True,
                             detail="The latest assessment is not bound to the current "
                                    "review claim and exact snapshot; re-review it once.",
                             evidence=[_comment_url(assessment)], blocker_class="unknown")
            receipt = fresh_evidence(rows, pr, info)
            if receipt is not None:
                return _base(pr, observation, "review", "review-evidence-received",
                             dispatchable=True,
                             detail="Fresh hosted verification evidence arrived for this "
                                    "exact snapshot; re-evaluate it once.",
                             evidence=[receipt.get("html_url"), _comment_url(assessment)],
                             blocker_class="unknown",
                             snapshot={"evidence": receipt["id"]})
            return _base(pr, observation, "waiting", "review-awaiting-evidence",
                         detail=info["detail"], evidence=[_comment_url(assessment)])
        if review.get("manual"):
            return _base(pr, observation, "held", "manual-acceptance-required",
                         hold="Manual acceptance required")
        blocking = review.get("blocking") or []
        findings = review.get("findings") or []
        if review.get("owner_clarification"):
            command = (owner_after_row or {}).get("command") or ""
            answered = owner_after_row is not None and (
                owner_after_row.get("kind") == "clarification"
                or command in ("review", "revise"))
            if not answered:
                correction = ""
                for criterion in (assessment or {}).get("criteria") or []:
                    if criterion.get("status") == "owner_clarification_required" \
                            and criterion.get("correction"):
                        correction = clean(criterion["correction"], 160)
                        break
                return _escalate(
                    pr, comments, observation, policy_revision,
                    "owner-clarification-required",
                    "The assessment requires an owner product decision before revision.",
                    "Answer the assessment's owner clarification"
                    + (f": {correction}" if correction else " and record it on the PR."),
                    evidence=[_comment_url(assessment)])
            # An authorised answer to the outstanding question is new
            # requirement context, not automatically a coding request. Unless
            # the owner explicitly asked for a revision or objective blockers
            # already require one, reassess the exact current snapshot instead
            # of churning the head. A reassessment that finds a real gap routes
            # back through the ordinary revision mechanism.
            if command != "revise" and not blocking and not findings \
                    and not (owner_after_row or {}).get("requests_change"):
                return _base(
                    pr, observation, "review",
                    "review-clarification-reassessment", dispatchable=True,
                    detail="The owner answered the outstanding clarification on this "
                           "exact snapshot; reassess it rather than revising blindly.",
                    evidence=[_comment_url(assessment)], blocker_class="unknown")
        if blocking or findings or review.get("verdict") != "pass":
            if review.get("no_progress"):
                return _escalate(
                    pr, comments, observation, policy_revision,
                    "review-no-progress",
                    "The bounded chain repeated the same blocking findings or criteria "
                    "with unchanged evidence and escalated instead of looping.",
                    "Decompose the remaining work, amend the issue contract, or "
                    "explicitly authorise another attempt.",
                    evidence=[_comment_url(assessment)])
            reason = ("revision-clarification" if clarification_after != "none"
                      else "assessment-driven-revision")
            failed = failed_revision_state(comments, pr, latest_assessment)
            if failed and failed["validation"] != "passed":
                invalid = failed["validation"] == "failed"
                return _escalate(
                    pr, comments, observation, policy_revision,
                    "checkpoint-invalid" if invalid else "checkpoint-unvalidated",
                    ("The failed revision left a checkpoint that failed trusted "
                     "validation, so it cannot be resumed automatically.")
                    if invalid else
                    ("The failed revision has no explicit passed checkpoint "
                     "validation, so it cannot be resumed automatically."),
                    "Inspect the failed revision log, correct the checkpoint "
                    "issue, and request a new revision.",
                    evidence=[failed["revision"][2].get("html_url")])
            if failed and failed["attempts"] >= failed["max"]:
                return _escalate(
                    pr, comments, observation, policy_revision,
                    "revision-exhausted",
                    f"The revision failed {failed['attempts']} of {failed['max']} "
                    "bounded automatic revision dispatches on this snapshot.",
                    "Inspect the failure evidence on the pull request, decide "
                    "whether to retry manually, decompose the work, or accept "
                    "the current head.",
                    evidence=[failed["revision"][2].get("html_url")])
            if failed and failed["validation"] == "passed":
                reason = "validated-checkpoint-resume"
            row = _base(
                pr, observation, "revision", reason, dispatchable=True,
                detail=(f"The latest assessment on this snapshot leaves "
                        f"{len(blocking)} blocking criteria and {len(findings)} "
                        f"blocking findings."),
                evidence=[_comment_url(assessment)], blocker_class="deterministic",
                snapshot={"assessment": assessment.get("id") if assessment else None,
                          "criteria": sorted(row.get("id") or "" for row in blocking)[:20],
                          "findings": sorted(row.get("id") or "" for row in findings)[:20]})
            if failed:
                row["mechanism_attempt"] = failed["attempts"]
                row["mechanism_max"] = failed["max"]
                row["attempt_budget"] = max(1, failed["max"] - failed["attempts"] + 1)
                row["checkpoint_validation"] = failed["validation"]
            return row
    if state in ("passed", "passed-claim"):
        record = review.get("record") or {}
        if state == "passed-claim":
            return _escalate(
                pr, comments, observation, policy_revision,
                "review-verdict-without-handover",
                "A passing verdict exists without the exact-head handover record.",
                "Repair the missing handover record or accept this pull request manually; "
                "a passing verdict alone cannot arm delivery.",
                evidence=[review.get("claim") and
                          f"https://github.com/{observation.get('repository')}/pull/"
                          f"{pr['number']}#issuecomment-{review['claim']}"])
        if policy in ("pending", "missing"):
            return _base(pr, observation, "handover", "handover-policy-pending",
                         dispatchable=True,
                         detail="The review passed; ready the PR and arm native "
                                "auto-merge while the AI-policy context settles.",
                         evidence=[_comment_url(record or assessment)])
        if policy == "unknown":
            return _escalate(pr, comments, observation, policy_revision,
                             "ambiguous-policy",
                             "The exact-head AI-policy context could not be read.",
                             "Restore AI-policy status visibility for this head.")
        armed = pr.get("auto_merge") is not None
        armed_record = _armed_record(comments, pr)
        if pr.get("draft") or not armed:
            return _base(pr, observation, "handover", "handover-ready",
                         dispatchable=True,
                         detail="The review passed and mandatory checks are green.",
                         evidence=[_comment_url(record or assessment)])
        armed_snapshot = armed_record[1] if armed_record else None
        compatible_armed = bool(
            armed_snapshot and armed_snapshot[0] == head
            and (armed_snapshot[1] == base
                 or (base_contains and base_contains(armed_snapshot[1], base))))
        if (pr.get("mergeable_state") or "") in ("clean", "has_hooks") \
                and compatible_armed:
            return _base(pr, observation, "clean-completion", "already-clean",
                         dispatchable=True,
                         detail="Review, policy and checks are all green on this exact snapshot.",
                         evidence=[armed_record[2].get("html_url")])
        return _base(pr, observation, "waiting", "armed-awaiting-checks",
                     detail="Native auto-merge is armed and waiting for its checks.",
                     evidence=[armed_record[2].get("html_url")] if armed_record else [])
    if state == "changes-required":
        return _base(pr, observation, "revision", "review-changes-required",
                     dispatchable=True,
                     detail="The independent review requested changes on this head.",
                     evidence=[f"https://github.com/{observation.get('repository')}/pull/"
                               f"{pr['number']}#issuecomment-{review['claim']}"])
    if state == "failed":
        info = review.get("failure") or {}
        return _base(pr, observation, "review",
                     f"review-failed-{info.get('class') or 'unknown'}",
                     dispatchable=True,
                     detail=f"The last exact-head review did not complete: "
                            f"{info.get('detail') or 'unknown'}.",
                     evidence=[info.get("evidence")],
                     blocker_class=info.get("class") or "unknown")
    if state == "missing":
        if review.get("superseded"):
            # A completed review pinned to an older head is superseded by the
            # live snapshot, not an unknown failure: request a fresh exact-head
            # review without spending a revision or failure attempt.
            return _base(pr, observation, "review", "review-superseded",
                         dispatchable=True,
                         detail="A completed review for an older head was superseded "
                                "by the current snapshot; request one fresh exact-head review.",
                         evidence=[_comment_url(assessment)], blocker_class="unknown")
        return _base(pr, observation, "review", "review-missing", dispatchable=True,
                     detail="No independent review exists for this exact head/base.",
                     blocker_class="unknown")
    return _escalate(pr, comments, observation, policy_revision,
                     "ambiguous-review",
                     "The review state could not be determined deterministically.",
                     "Inspect the review chain for this head and decide whether to re-run it.")


def _comment_url(comment):
    return comment.get("html_url") if isinstance(comment, dict) else ""


def _armed_record(comments, pr):
    rows = []
    for c in trusted_rows(comments, pr):
        match = ARMED.match(first(c))
        if match:
            rows.append((c["id"], (match[1], match[2]), c))
    return max(rows, key=lambda row: row[0]) if rows else None


def _applicable_escalation(comments, pr, rows, owners, work, base_contains=None):
    """Newest trusted chain escalation, and whether it still covers this state.

    A newer owner input, a moved snapshot, a newer assessment or a different
    work signature is a material change: the old record describes a closed
    state and must not absorb the new one.
    """
    markers = [(c["id"], m, c) for c in rows
               if (m := ESCALATION.fullmatch(first(c)))]
    if not markers:
        return None
    cid, match, comment = max(markers, key=lambda row: row[0])
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    marker_head, marker_base = match[1], match[2]
    signature, scope, reason = match[3], match[4], match[5]
    compatible = base_contains or (lambda reviewed, current: reviewed == current)
    if marker_head != head or not compatible(marker_base, base):
        applies = False
    elif reason == "handoff":
        applies = bool(work and signature and signature == work["signature"]) \
            or not work
    elif reason == "scope":
        applies = bool(work and scope and scope == work["scope"]) or not work
    elif signature:
        applies = (bool(work) and signature == work["signature"]) or not work
    else:
        applies = True
    remediation = [row for row in trusted_rows(comments, pr)
                   if (m := REMEDIATION.fullmatch(first(row)))
                   and int(m[1]) == pr["number"]]
    revision = latest_revision(comments, pr)
    material = (any(row["id"] > cid for row in owners)
                or any((assessment.get("id") or 0) > cid
                       for assessment in [assessments.latest(comments, issue_url(pr))]
                       if assessment)
                or any(row["id"] > cid for row in remediation)
                or bool(revision and revision[0] > cid))
    return {"applies": applies and not material,
            "reason": reason or "signature", "url": comment.get("html_url") or "",
            "id": cid}


def _escalation_decision(record):
    reason = record.get("reason") or "signature"
    if reason == "handoff":
        return ("Decide whether to resume the revision handoff or accept the current head "
                "as the reviewed state; replaying the coding handoff is unsafe.")
    if reason == "scope":
        return ("Decide whether to keep the current requirements scope (and raise its safety "
                "cap) or split the work into a smaller issue scope.")
    return ("Decide whether the remaining review work should be retried, decomposed, or "
            "accepted manually; the bounded review budget for this work state is exhausted.")


def _escalate(pr, comments, observation, policy_revision, reason, detail, decision,
              evidence=()):
    row = _base(pr, observation, "escalated", reason, detail=detail,
                owner_decision=decision, evidence=evidence, blocker_class="policy")
    row["class_is_ambiguous"] = reason.startswith("ambiguous")
    row["episode"] = episode(pr, comments, observation, row, policy_revision)
    return row


def owner_anchor(comments, p):
    """Owner input already consumed by the latest trusted review evidence.

    A clarification is material only when it is newer than the assessment (or
    review request) that could have seen it. Older owner prose is history, not
    a fresh input, so unrelated chatter cannot mint episodes.
    """
    anchor = 0
    latest = assessments.latest(comments or [], issue_url(p))
    if latest:
        anchor = latest["id"]
    for c in trusted_rows(comments, p):
        if REQUEST.fullmatch(first(c)):
            anchor = max(anchor, c["id"])
    return anchor


def episode(pr, comments, observation, classification, policy_revision="", work=None,
            policy_identity=None):
    """Material inputs that distinguish one bounded recovery episode.

    The same key is a no-op. Head or base movement, a new frozen claim, a
    material review-policy change, a new blocker signature or new owner evidence
    each produce a different key. The immutable Central SHA is provenance, not
    identity: when the verified policy identity is available an unrelated
    deployment keeps the same key. Attempt counters are deliberately excluded:
    retrying the same episode does not mint a new one.
    """
    blocker = digest({"class": classification.get("class"),
                      "reason": classification.get("reason"),
                      "blocker": classification.get("blocker"),
                      "conflict_identity": classification.get("conflict_identity")})
    anchor = owner_anchor(comments, pr)
    owners = [row for row in owner_inputs(comments or [], pr, observation)
              if row["id"] > anchor]
    policy_key = policy_identity or policy_revision or ""
    payload = {
        "schema": 1,
        "repository": observation.get("repository") or "",
        "pull_request": pr.get("number"),
        "claim": claim_identity(pr),
        "head": (pr.get("head") or {}).get("sha") or "",
        "base": (pr.get("base") or {}).get("sha") or "",
        "policy": policy_key,
        "work": (work or {}).get("signature") or "",
        "blocker": blocker,
        "owner": input_identity(owners),
        "clarification": input_identity([row for row in owners
                                         if row["kind"] == "clarification"]),
    }
    return {"schema": 1, "key": digest(payload), "material": payload,
            "provenance": {"policy_revision": policy_revision or ""}}


def no_op(episode_row, recorded):
    """True when this exact episode key was already durably handled."""
    return episode_row["key"] in set(recorded or ())


def short(value):
    """Bounded identity for audit fields that do not need the full value."""
    return hashlib.sha256(str(value or "").encode()).hexdigest()[:16]


def episode_records(comments, p):
    """Trusted durable episode records for this PR, oldest first."""
    rows = []
    for c in trusted_rows(comments, p):
        match = EPISODE.fullmatch(first(c))
        if not match or int(match[1]) != p["number"]:
            continue
        # A malformed trusted record must never no-op a real episode.
        if match[3] not in EPISODE_CLASSES or match[4] not in OUTCOMES:
            continue
        rows.append({"id": c["id"], "comment": c, "match": match,
                     "key": match[2], "class": match[3], "outcome": match[4],
                     "policy": match[5], "head": match[6], "base": match[7],
                     "blocker": match[8], "owner": match[9],
                     "clarification": match[10],
                     "claim": match[11] or "none", "work": match[12] or "none",
                     "repo": match[13] or "", "attempt": int(match[14]) if match[14] else 1,
                     "workflow": match[15] or "",
                     "receiver_run": int(match[16]) if match[16] else None,
                     "caller": match[17] or ""})
    return sorted(rows, key=lambda row: row["id"])


def episode_ledger(comments, p):
    """Latest durable record per episode key; duplicates collapse to one."""
    ledger = {}
    for row in episode_records(comments, p):
        ledger[row["key"]] = row
    return ledger


def material_changes(previous, classification):
    """Which material inputs differ from the previous recorded episode.

    Every component of the episode key is represented, so a claim- or
    work-signature-only change cannot report "none".
    """
    if previous is None:
        return ["initial"]
    material = classification["episode"]["material"]
    current = {
        "repo": material["repository"],
        "claim": short(material["claim"]),
        "policy": material["policy"] or "none",
        "head": material["head"],
        "base": material["base"],
        "work": short(material["work"]),
        "blocker": material["blocker"],
        "owner": short(material["owner"]),
        "clarification": short(material["clarification"]),
    }
    return [name for name in ("repo", "claim", "policy", "head", "base", "work",
                              "blocker", "owner", "clarification")
            if current[name] != previous[name]]


def episode_outcome(classification, outcome=None):
    if outcome:
        return outcome
    return "escalated" if classification["class"] == "escalated" else "planned"


from disposition import disposition  # noqa: E402  one shared vocabulary


def episode_body(classification, changed, outcome=None, attempt=1,
                 failure_reason=None, receiver_run=None, caller=None):
    """Auditable episode record: trusted marker plus bounded static text.

    It contains no model prose and no untrusted text. The marker is the
    machine-readable state; the lines below it explain the decision to the owner.
    A failure reason is reduced to bounded static text before it is rendered.
    """
    material = classification["episode"]["material"]
    key = classification["episode"]["key"]
    provenance = (classification["episode"].get("provenance") or {}).get(
        "policy_revision") or material["policy"]
    marker = (f"<!-- central-ai-recovery-episode pr={classification['number']} "
              f"key={key} class={classification['class']} "
              f"outcome={episode_outcome(classification, outcome)} "
              f"policy={material['policy'] or 'none'} head={material['head']} "
              f"base={material['base']} blocker={material['blocker']} "
              f"owner={short(material['owner'])} "
              f"clarification={short(material['clarification'])} "
              f"claim={short(material['claim'])} work={short(material['work'])} "
              f"repo={material['repository']} attempt={attempt}"
              + (f" workflow={classification['effective_workflow']}"
                 if classification.get("effective_workflow") else "")
              + (f" run={receiver_run}"
                 if type(receiver_run) is int and receiver_run > 0 else "")
              + (f" caller={caller}"
                 if isinstance(caller, str) and
                 re.fullmatch(r"[0-9a-f]{64}|unknown", caller) else "")
              + " -->")
    resolved = episode_outcome(classification, outcome)
    lines = [marker,
             f"### AI recovery episode: {classification['class']}",
             "",
             f"- Outcome: {resolved}",
             f"- Attempt: {attempt}",
             f"- Reason: {classification['reason']}",
             f"- Disposition: {disposition(classification)}",
             f"- Material change: {', '.join(changed) or 'none'}",
             f"- Snapshot: head `{material['head'][:12]}`, base `{material['base'][:12]}`, "
             f"Central revision `{provenance[:12] or 'unknown'}`",
             f"- Episode key: `{key[:16]}`"]
    if failure_reason:
        lines.append(f"- Failure: {clean(failure_reason, 160)}")
    if resolved == "failed":
        cap = attempt_cap(classification)
        lines.append(f"- Next attempt: {attempt + 1} of {cap}"
                     if attempt < cap else "- Next attempt: none; owner escalation required")
    elif resolved == "ambiguous":
        # The POST may have reached GitHub. A blind replay could start a second
        # worker, so the attempt is recorded and the owner verifies it instead.
        lines.append("- Next attempt: none until the dispatch outcome is verified; "
                     "owner escalation follows")
    if classification.get("detail"):
        lines.append(f"- Detail: {classification['detail']}")
    if classification.get("owner_decision"):
        lines.append(f"- Owner decision needed: {classification['owner_decision']}")
    lines += ["",
              "This durable record is idempotent. The same episode key is a no-op; "
              "only a material input change starts a new bounded episode."]
    return "\n".join(lines)


def _retry_attempt(classification, latest):
    """Next bounded attempt inside the same episode, or None to stay no-op.

    A mechanism rejection with durable budget left, or a definite failed
    dispatch, may spend one more attempt. The mechanism must have moved past
    the recorded attempt: a lost dispatch response consumes the attempt instead
    of replaying it. An ambiguous dispatch response is never replayed blindly.
    Attempts never exceed the mechanism's own documented bound (capped at
    three) and are never widened here.
    """
    if classification.get("class") not in DISPATCHABLE:
        return None
    if latest["outcome"] in TERMINAL_OUTCOMES:
        return None
    cap = attempt_cap(classification)
    if latest["attempt"] >= cap:
        return None
    if latest["outcome"] == "failed":
        return latest["attempt"] + 1
    if (classification.get("reason") in RETRY_REASONS
            and int(classification.get("mechanism_attempt") or 0) > latest["attempt"]):
        return latest["attempt"] + 1
    return None


def _marker_identity(c):
    """(run ids, heads) carried by a trusted mechanism marker.

    Worker and effect evidence is bound to the exact receiver attempt: a
    revision or remediation status names its run id and head, and chain
    records name their head. A marker without either cannot be tied to a
    specific attempt, so it is never accepted as that attempt's effect.
    """
    text = first(c)
    if (m := REVISION_STATUS.fullmatch(text)):
        return {int(m[3])}, set()
    if (m := REMEDIATION.fullmatch(text)):
        return ({int(m[6])} if m[6] != "0" else set()), {m[7]}
    if (m := RESERVATION.fullmatch(text)):
        return {int(m[1])}, {m[3]}
    if (m := HANDOFF.fullmatch(text)):
        return set(), {m[1]}
    if (m := REQUEST.fullmatch(text)):
        return {int(m[1])}, {m[2]}
    if (m := ESCALATION.fullmatch(text)):
        return set(), {m[1]}
    if CLAIM.fullmatch(text):
        hm = CLAIM_HEAD.search(c.get("body") or "")
        return set(), ({hm[1]} if hm else set())
    return set(), set()


def mechanism_record_after(comments, p, anchor, expected_run=None, expected_head=None):
    """The newest trusted mechanism state recorded after ``anchor``.

    ``anchor`` is the durable order of an episode record. Mechanism status
    comments are reused and PATCHed in place, so the comparison uses the
    shared durable order (latest state time, then id), never the creation id
    alone. A marker newer than the episode record proves the dispatched
    mechanism honoured the request only when it also binds to the same
    attempt: its run id, when present, must equal ``expected_run`` and its
    head, when present, must equal ``expected_head``. An unbound marker is
    never accepted as evidence for a specific receiver attempt.
    """
    newest = None
    for c in trusted_rows(comments, p):
        marker = first(c)
        if not any(pattern.fullmatch(marker) for pattern in MECHANISM_MARKERS):
            continue
        run_ids, heads = _marker_identity(c)
        if expected_run is not None:
            if expected_run not in run_ids:
                continue
        if expected_head is not None and heads and expected_head not in heads:
            continue
        if newest is None or order(c) > order(newest):
            newest = c
    if newest is None or order(newest) <= anchor:
        return None
    return newest


def dispatch_lease_expired(classification, latest, comments, p, now=None):
    """True when a dispatched episode's mechanism recorded nothing.

    A recorded ``dispatched`` outcome is a lease, not a permanent no-op
    (#677). The gate denies silently with no callback, so the only durable
    evidence that a dispatch was honoured is a mechanism record written after
    the episode record. Without one, and after the lease bound, the dispatch
    was denied or lost: the episode must spend one more bounded attempt or
    escalate by name. Without a verifiable clock the lease cannot be proven
    expired, so the episode stays conservative.
    """
    if latest.get("outcome") != "dispatched" \
            or classification.get("class") not in DISPATCHABLE:
        return False
    if now is None:
        return False
    comment = latest.get("comment") or {}
    recorded_at = liveness.parse_time(comment.get("created_at")) \
        or liveness.parse_time(comment.get("updated_at"))
    if recorded_at is None:
        return True
    if (now - recorded_at).total_seconds() < DISPATCH_LEASE_SECONDS:
        return False
    return mechanism_record_after(comments, p, order(comment)) is None


def _marker_state(row):
    """Machine-readable (kind, status) for a trusted mechanism record."""
    marker = first(row)
    if (m := REVISION_STATUS.fullmatch(marker)):
        return "revision", m[2]
    if (m := REMEDIATION.fullmatch(marker)):
        return "remediation", m[5]
    if RESERVATION.fullmatch(marker):
        return "review", "accepted"
    if CLAIM.fullmatch(marker) or HANDOFF.fullmatch(marker) \
            or REQUEST.fullmatch(marker):
        return "review", "completed"
    if ESCALATION.fullmatch(marker):
        return "escalation", "escalated"
    return "unknown", "unknown"


def receiver_intent(latest, comments, pr):
    """The first reservation for this exact attempt, before any POST."""
    return next((row for row in episode_records(comments, pr)
                 if row["key"] == latest["key"]
                 and row["attempt"] == latest["attempt"]
                 and row["outcome"] == "dispatched"
                 and row["id"] <= latest["id"]), None)


def receiver_run_id(latest, intent, comments, pr):
    """An explicit dispatch receipt or a revision echo of this #601 handoff."""
    if latest.get("receiver_run"):
        return latest["receiver_run"]
    if not intent or latest["class"] != "revision":
        return None
    candidates = {
        int(match[3]) for row in trusted_rows(comments, pr)
        if (match := REVISION_STATUS.fullmatch(first(row)))
        and int(match[1]) == intent["id"] and int(match[3]) > 0
        and order(row) > order(intent["comment"])
    }
    return next(iter(candidates)) if len(candidates) == 1 else None


def receiver_state(classification, latest, comments, p, observation, now=None):
    """Observe what happened to one dispatched recovery request (#615).

    The episode comment binds the trusted episode key, attempt, head and base;
    the dispatch read-back binds the authoritative receiver run id and the
    installed caller contract digest to that attempt. A receiver run is only
    this attempt's receiver when it carries the recorded run id. Display titles,
    pull request numbers and the same head are never enough to adopt an
    unrelated manual or second-mechanism run. Effect markers must bind to the
    same run id or head. The result distinguishes reserved, accepted,
    worker-started, completed-with-effect, green-no-op, rejected-before-start,
    failed-after-start, timed-out and indeterminate evidence.
    """
    if not observation or latest is None \
            or latest.get("outcome") not in ("dispatched", "ambiguous"):
        return {"state": "not-applicable"}
    request = dispatch_request(classification) or {}
    # A persisted route binds observation to the consumer override that was
    # actually dispatched; old records fall back to the static template.
    workflow = latest.get("workflow") or request.get("workflow") or ""
    intent = receiver_intent(latest, comments, p)
    comment = (intent or latest).get("comment") or {}
    recorded_at = liveness.parse_time(comment.get("created_at")) \
        or liveness.parse_time(comment.get("updated_at"))
    if recorded_at is None:
        return {"state": "indeterminate", "reason": "episode record time unavailable",
                "age_seconds": None}
    read_run = observation.get("read_receiver_run")
    if not read_run and "recent_runs" not in observation:
        # Older replay fixtures without a run index keep the legacy lease path.
        return {"state": "unobserved"}
    age = (now - recorded_at).total_seconds() if now is not None else None
    age_field = {"age_seconds": int(age) if age is not None else None}
    unknowns = [str(row) for row in observation.get("unknowns") or []]
    if not read_run and any(row.startswith("workflow run index unavailable") for row in unknowns):
        # Transient observation failure: keep the attempt through bounded
        # read-back (the dispatch lease), never a terminal outcome at once.
        return {"state": "indeterminate", "reason": "workflow run index unavailable",
                **age_field}
    truncated = not read_run and any(
        row.startswith("workflow run index truncated") for row in unknowns)
    runs = observation.get("recent_runs") or []
    if not isinstance(runs, list):
        return {"state": "indeterminate", "reason": "workflow run index malformed",
                **age_field}
    approved_base = observation.get("approved_base") or "main"
    workflow_name = workflow.rsplit("/", 1)[-1]
    expected_path = "/.github/workflows/" + workflow_name
    def matches_scope(run):
        path = str(run.get("path") or "")
        if path.rsplit("/", 1)[-1] != workflow_name and not path.endswith(expected_path):
            return False
        if run.get("event") != "workflow_dispatch":
            return False
        if run.get("head_branch") != approved_base:
            return False
        if run.get("head_sha") != latest.get("base"):
            return False
        started = liveness.parse_time(run.get("created_at"))
        return started is not None and started >= recorded_at

    bound = receiver_run_id(latest, intent, comments, p)
    if bound is None:
        # Without the authoritative run id recorded at dispatch, a run must
        # never be adopted by display title, pull request association or head.
        reason = ("receiver run identity not recorded for this dispatch attempt"
                  if latest.get("outcome") == "dispatched" else
                  "ambiguous dispatch has no authoritative receiver run identity")
        return {"state": "indeterminate", "reason": reason, **age_field}
    if read_run:
        direct = read_run(bound)
        if not isinstance(direct, dict) or direct.get("id") != bound:
            return {"state": "indeterminate",
                    "reason": "bound receiver read-back unavailable", **age_field}
        visible = [direct]
    else:
        visible = [run for run in runs
                   if isinstance(run, dict) and run.get("id") == bound]
    if visible and not matches_scope(visible[0]):
        return {"state": "indeterminate",
                "reason": "recorded receiver run does not match the dispatch scope",
                **age_field}
    candidates = [run for run in visible if matches_scope(run)]
    if not candidates:
        # A repository-wide truncated index is harmless when this episode's
        # relevant time window is fully covered by the visible page. Only an
        # uncovered window is unknown evidence.
        if truncated:
            stamps = [liveness.parse_time(run.get("created_at")) for run in runs
                      if isinstance(run, dict)]
            stamps = [stamp for stamp in stamps if stamp is not None]
            if not stamps or min(stamps) > recorded_at:
                return {"state": "indeterminate",
                        "reason": "relevant receiver run window not covered",
                        **age_field}
        if age is None:
            return {"state": "indeterminate", "reason": "observation clock unavailable",
                    "age_seconds": None}
        if age < RECEIVER_OBSERVATION_GRACE_SECONDS:
            return {"state": "reserved", "reason": "recorded receiver run not visible yet",
                    **age_field}
        if age < DISPATCH_LEASE_SECONDS:
            return {"state": "reserved", "reason": "recorded receiver run absent within grace",
                    **age_field}
        return {"state": "timed-out",
                "reason": "recorded receiver run absent within the dispatch lease",
                **age_field}
    run = candidates[0]
    run_id = run.get("id")
    run_url = run.get("html_url") or (f"https://github.com/{latest.get('repo') or ''}"
                                      f"/actions/runs/{run_id}" if run_id else "")
    marker = mechanism_record_after(
        comments, p, order(comment),
        expected_run=run_id if type(run_id) is int else None,
        expected_head=latest.get("head"))
    marker_kind, marker_status = _marker_state(marker) if marker else ("", "")
    if marker_kind == "revision" and marker_status == "accepted":
        marker_accepted = True
    elif marker_kind in ("remediation", "implementation", "review") \
            and marker_status in ("in_progress", "accepted"):
        marker_accepted = True
    else:
        marker_accepted = False
    base = {"run": run_id, "run_url": run_url, "conclusion": run.get("conclusion"),
            "status": run.get("status")}
    if run.get("status") in ACTIVE_RUN:
        if marker_accepted:
            return {**base, "state": "worker-started",
                    "reason": "accepted receiver run is in progress"}
        if run.get("status") == "in_progress":
            return {**base, "state": "worker-started",
                    "reason": "receiver run is in progress"}
        return {**base, "state": "accepted",
                "reason": "receiver run accepted and waiting to start"}
    if run.get("status") != "completed":
        return {**base, "state": "indeterminate",
                "reason": "receiver run status is unknown", **age_field}
    conclusion = run.get("conclusion")
    if conclusion == "success":
        verifiable = (marker_kind in ("revision", "remediation", "review",
                                      "implementation", "escalation")
                      and marker_status not in ("accepted", "in_progress"))
        if verifiable:
            return {**base, "state": "completed",
                    "reason": f"receiver completed with {marker_kind} effect {marker_status}"}
        return {**base, "state": "green-no-op",
                "reason": ("receiver run completed green without a verifiable "
                           "final effect" if marker_accepted else
                           "receiver run completed green without an accepted worker or effect")}
    if conclusion in ("failure", "timed_out", "startup_failure", "cancelled",
                      "action_required"):
        if marker_accepted or marker_kind in ("revision", "remediation", "review"):
            return {**base, "state": "failed-after-start",
                    "reason": f"receiver failed after mechanism record ({marker_status or conclusion})"}
        return {**base, "state": "rejected-before-start",
                "caller_corrected": bool(
                    intent and observation.get("verify_receiver_correction")
                    and observation["verify_receiver_correction"](
                        classification, latest, intent, run, workflow)),
                "reason": f"receiver rejected before a worker acceptance record ({conclusion})"}
    return {**base, "state": "indeterminate",
            "reason": "receiver conclusion is unknown", **age_field}


def escalation_classification(classification, reason, owner_decision):
    """Relabel the current episode as one explicit owner escalation.

    The episode key and its material inputs are preserved, so the escalation
    is deduplicated against the attempts it concludes instead of minting a new
    episode that would retry the same exhausted transition.
    """
    return {**classification, "class": "escalated", "dispatchable": False,
            "mechanism": "escalate", "transition": "none", "reason": reason,
            "owner_decision": owner_decision}


def episode_decision(classification, comments, p, now=None, observation=None):
    """Create a fresh episode or prove the current key is a no-op.

    Terminal/held/in-flight/waiting states have no dispatch episode. A key that
    is already recorded is never re-dispatched unless the mechanism rejected a
    candidate while its bounded budget remains; that spends exactly one more
    attempt. A failed dispatch that spent the whole bound, or an ambiguous
    dispatch that must not be replayed, converts once into an explicit owner
    escalation. A different key is a fresh bounded episode and carries the
    audit list of changed material inputs.
    """
    kind = classification.get("class")
    key = (classification.get("episode") or {}).get("key")
    if kind not in EPISODE_CLASSES:
        return {"action": "skip", "key": key, "reason": kind or "none"}
    if classification.get("reason") == "policy-pending-timeout":
        return {"action": "no-op", "key": key, "reason": "already escalated by native armer"}
    ledger = episode_ledger(comments, p)
    if key in ledger:
        latest = ledger[key]
        attempt = _retry_attempt(classification, latest)
        changed = material_changes(latest, classification)
        lease_retry = False
        receiver = receiver_state(classification, latest, comments, p,
                                  observation, now)
        state = receiver.get("state")
        if state in ("reserved",):
            return {"action": "no-op", "key": key, "record": latest,
                    "reason": "receiver-reserved", "receiver": receiver}
        if state in ("accepted", "worker-started"):
            return {"action": "no-op", "key": key, "record": latest,
                    "reason": "receiver-running", "receiver": receiver}
        if state == "completed":
            return {"action": "no-op", "key": key, "record": latest,
                    "reason": "receiver-completed", "receiver": receiver}
        if state == "failed-after-start":
            if (classification.get("reason") == "validated-checkpoint-resume"
                    and latest["attempt"] < attempt_cap(classification)
                    and int(classification.get("mechanism_attempt") or 0)
                    > latest["attempt"]):
                attempt = latest["attempt"] + 1
                return {"action": "create", "key": key, "previous": latest,
                        "changed": changed, "attempt": attempt,
                        "retry_reason": "receiver-failed-checkpoint-retry",
                        "receiver": receiver,
                        "body": episode_body(classification, changed,
                                             outcome=_episode_intent(classification),
                                             attempt=attempt)}
            if classification.get("reason") in RETRY_REASONS:
                # Reuse the existing bounded remediation retry policy once the
                # mechanism reports a newer attempt (the cause changed). When
                # the policy cannot spend another attempt, route the exhausted
                # work to one truthful owner disposition instead of absorbing
                # it at receiver-failed-after-start forever.
                retry = _retry_attempt(classification, latest)
                if retry is not None:
                    return {"action": "create", "key": key, "previous": latest,
                            "changed": changed, "attempt": retry,
                            "retry_reason": "receiver-failed-remediation-retry",
                            "receiver": receiver,
                            "body": episode_body(classification, changed,
                                                 outcome=_episode_intent(classification),
                                                 attempt=retry)}
                escalated = escalation_classification(
                    classification, "dispatch-receiver-failed",
                    "The dispatched remediation failed after a worker started and "
                    "the bounded retry policy cannot spend another attempt: decide "
                    "whether to retry manually, decompose the work, or accept "
                    "this pull request.")
                return {"action": "escalate", "key": key, "previous": latest,
                        "changed": changed, "attempt": latest["attempt"],
                        "receiver": receiver,
                        "escalation_reason": "escalated-dispatch-receiver-failed",
                        "body": episode_body(escalated, changed,
                                             outcome="escalated",
                                             attempt=latest["attempt"])}
            return {"action": "no-op", "key": key, "record": latest,
                    "reason": "receiver-failed-after-start", "receiver": receiver}
        if state == "indeterminate":
            # Transient or unbound observation evidence is held through the
            # bounded read-back window before any terminal owner outcome.
            age = receiver.get("age_seconds")
            if age is None or age < DISPATCH_LEASE_SECONDS:
                return {"action": "no-op", "key": key, "record": latest,
                        "reason": "receiver-observation-pending",
                        "receiver": receiver}
        if state == "rejected-before-start":
            # A definite rejection with a correctable cause: hold the episode
            # while the caller contract is unchanged, then retry once after a
            # verified correction within the existing bounded attempt budget.
            cap = attempt_cap(classification)
            if receiver.get("caller_corrected") and latest["attempt"] < cap:
                retry = latest["attempt"] + 1
                return {"action": "create", "key": key, "previous": latest,
                        "changed": changed, "attempt": retry,
                        "retry_reason": "receiver-rejected-caller-corrected",
                        "receiver": receiver,
                        "body": episode_body(classification, changed,
                                             outcome=_episode_intent(classification),
                                             attempt=retry)}
            if latest["attempt"] >= cap:
                run_note = (f" Receiver run: {receiver['run']}."
                            if type(receiver.get("run")) is int else "")
                escalated = escalation_classification(
                    classification, "dispatch-rejected-before-start",
                    f"The receiver rejected the request before a worker started and "
                    f"the bounded attempt budget is exhausted.{run_note} Decide whether "
                    "to retry manually, decompose the work, or accept this pull request.")
                return {"action": "escalate", "key": key, "previous": latest,
                        "changed": changed, "attempt": latest["attempt"],
                        "receiver": receiver,
                        "escalation_reason": "escalated-dispatch-rejected-before-start",
                        "body": episode_body(escalated, changed,
                                             outcome="escalated",
                                             attempt=latest["attempt"])}
            return {"action": "no-op", "key": key, "record": latest,
                    "reason": "receiver-rejected-awaiting-correction",
                    "receiver": receiver}
        if state in ("green-no-op", "timed-out", "indeterminate"):
            reason = {
                "green-no-op": ("dispatch-green-no-op",
                                "The receiver workflow completed green without accepting "
                                "the request or producing a verifiable effect."),
                "timed-out": ("dispatch-timed-out",
                              "No correlated receiver run appeared within the dispatch "
                              "lease; the request is not replayed blindly."),
                "indeterminate": ("dispatch-observation-indeterminate",
                                  "The receiver run evidence is unavailable or "
                                  "indeterminate; ownership never transfers on unknown "
                                  "transport."),
            }[state]
            decision = (
                "Inspect the receiver run and correct the caller authorization, "
                "workflow permissions or input contract, then retry manually or "
                "decompose the work.")
            if state == "timed-out" and receiver.get("age_seconds") is not None \
                    and receiver["age_seconds"] < DISPATCH_LEASE_SECONDS:
                return {"action": "no-op", "key": key, "record": latest,
                        "reason": "receiver-observation-pending",
                        "receiver": receiver}
            run_note = ""
            if type(receiver.get("run")) is int:
                run_note = f" Receiver run: {receiver['run']}."
                if str(receiver.get("run_url") or "").startswith("https://"):
                    run_note += f" Evidence: {receiver['run_url']}."
            escalated = escalation_classification(
                classification, reason[0],
                f"{reason[1]}{run_note} {decision}")
            return {"action": "escalate", "key": key, "previous": latest,
                    "changed": changed, "attempt": latest["attempt"],
                    "receiver": receiver,
                    "escalation_reason": "escalated-" + reason[0],
                    "body": episode_body(escalated, changed,
                                         outcome="escalated",
                                         attempt=latest["attempt"])}
        if attempt is None and dispatch_lease_expired(
                classification, latest, comments, p, now):
            # The dispatched mechanism recorded nothing within the lease: a
            # silent gate denial or a lost dispatch is not a permanent no-op
            # (#677). Spend one more bounded attempt, or escalate by name
            # once the cap is reached.
            if latest["attempt"] >= attempt_cap(classification):
                escalated = escalation_classification(
                    classification, "dispatch-lease-expired",
                    "A dispatched recovery mechanism recorded nothing within "
                    "its lease and the bounded retry budget is exhausted: "
                    "decide whether to retry manually, decompose the work, or "
                    "accept this pull request.")
                return {"action": "escalate", "key": key, "previous": latest,
                        "changed": changed, "attempt": latest["attempt"],
                        "escalation_reason": "escalated-dispatch-lease-expired",
                        "body": episode_body(escalated, changed,
                                             outcome="escalated",
                                             attempt=latest["attempt"])}
            attempt = latest["attempt"] + 1
            lease_retry = True
        if attempt is None:
            # A failed or ambiguous dispatch must not stay a silent no-op: the
            # same episode converts once into an explicit owner escalation
            # naming the decision that is now required.
            if latest["outcome"] == "ambiguous":
                escalated = escalation_classification(
                    classification, "dispatch-ambiguous-outcome",
                    "A recovery dispatch response was lost: verify whether the "
                    "worker started, then retry manually, decompose the work, or "
                    "accept this pull request.")
                return {"action": "escalate", "key": key, "previous": latest,
                        "changed": changed, "attempt": latest["attempt"],
                        "escalation_reason": "escalated-ambiguous-dispatch",
                        "body": episode_body(escalated, changed,
                                             outcome="escalated",
                                             attempt=latest["attempt"])}
            if (latest["outcome"] == "failed"
                    and latest["attempt"] >= attempt_cap(classification)):
                escalated = escalation_classification(
                    classification, "dispatch-retries-exhausted",
                    "Recovery dispatch failed and the bounded retry budget is "
                    "exhausted: decide whether to retry manually, decompose the "
                    "work, or accept this pull request.")
                return {"action": "escalate", "key": key, "previous": latest,
                        "changed": changed, "attempt": latest["attempt"],
                        "escalation_reason": "escalated-retries-exhausted",
                        "body": episode_body(escalated, changed,
                                             outcome="escalated",
                                             attempt=latest["attempt"])}
            return {"action": "no-op", "key": key, "record": latest}
        return {"action": "create", "key": key, "previous": latest,
                "changed": changed, "attempt": attempt,
                "retry_reason": ("dispatch-lease-expired" if lease_retry
                                 else classification["reason"]),
                "body": episode_body(classification, changed,
                                     outcome=_episode_intent(classification),
                                     attempt=attempt)}
    records = episode_records(comments, p)
    previous = records[-1] if records else None
    changed = material_changes(previous, classification)
    return {"action": "create", "key": key, "previous": previous,
            "changed": changed, "attempt": 1,
            "body": episode_body(classification, changed,
                                 outcome=_episode_intent(classification), attempt=1)}


def _episode_intent(classification):
    return "escalated" if classification["class"] == "escalated" else "dispatched"


def dispatch_request(classification):
    """The single bounded mechanism request for this classification.

    Every request names a real workflow entrypoint and only inputs that
    workflow declares (or the PR_NUMBER the reconciliation env supplies), plus
    explicitly deferred inputs the caller adds after a trusted reservation. The
    slice-5 caller enforces the episode record before any revision dispatch.
    """
    template = TRANSITION_REQUESTS.get(classification.get("transition"))
    if not template:
        return None
    material = classification["episode"]["material"]
    inputs = {"pr_number": str(classification["number"]), **template.get("inputs", {})}
    if classification.get("transition") == "conflict":
        inputs.update({"conflict_head": material["head"],
                       "conflict_base": material["base"]})
    elif template.get("requires_reservation"):
        # reservation_id is minted from a durable reservation immediately
        # before dispatch; the caller adds it to these exact-head inputs.
        inputs.update({"expected_head": material["head"],
                       "expected_base": material["base"]})
    return {"episode": classification["episode"]["key"],
            "base_sha": material["base"],
            "class": classification["class"],
            "transition": classification["transition"],
            "mechanism": template["mechanism"],
            "workflow": template["workflow"],
            "entrypoint": template["entrypoint"],
            "followup": template.get("followup", ""),
            # reconcile-review.yml supplies these through the step env, not
            # workflow_dispatch inputs; the episode record is written before
            # any revision dispatch.
            "env": ["PR_NUMBER"] if template["workflow"] == "reconcile-review.yml" else [],
            "episode_before_dispatch": True,
            "requires_reservation": bool(template.get("requires_reservation")),
            # Inputs the caller must add after its trusted reservation step.
            "deferred_inputs": ({"reservation_id":
                                 "minted from a durable reservation immediately before dispatch"}
                                if template.get("requires_reservation") else {}),
            "inputs": inputs}


def terminal_decision(classification, comments, p):
    """The one terminal outcome this classification asks for.

    Handover may arm native auto-merge while policy is pending and terminates
    in bounded completion when the PR is already clean (auto_merge.arm owns
    that fallback). Any held or escalated PR that is armed is disarmed first so
    GitHub cannot merge past the owner gate. A genuine escalation carries
    exactly one named owner decision, and its body is returned only until the
    episode is recorded.
    """
    kind = classification.get("class")
    key = classification["episode"]["key"]
    # Live arming counts even when the durable marker is missing or pruned:
    # a held or escalated PR must never stay armed on GitHub's side.
    armed = _armed_record(comments, p) is not None or p.get("auto_merge") is not None
    recorded = key in episode_ledger(comments, p) or classification.get("reason") == "policy-pending-timeout"

    def disarm():
        return {**DISARM_REQUEST,
                "inputs": {"pr_number": str(p["number"])}} if armed else None

    if kind == "handover":
        request = dispatch_request(classification)
        return {"outcome": "handover", "request": request,
                "on_clean": "bounded-completion", "disarm_required": False,
                "owner_decision": "", "record_key": key, "recorded": recorded}
    if kind == "clean-completion":
        return {"outcome": "completion", "request": dispatch_request(classification),
                "on_clean": "", "disarm_required": False,
                "owner_decision": "", "record_key": key, "recorded": recorded}
    if kind == "escalated":
        return {"outcome": "escalated", "request": disarm(),
                "on_clean": "", "disarm_required": bool(armed),
                "owner_decision": classification.get("owner_decision") or
                "Decide whether to retry, decompose or accept this work manually.",
                "record_key": key, "recorded": recorded,
                "body": None if recorded else episode_body(
                    classification, ["initial"], outcome="escalated")}
    if kind == "held":
        return {"outcome": "held", "request": disarm(), "on_clean": "",
                "disarm_required": bool(armed),
                "owner_decision": "", "record_key": key, "recorded": recorded}
    if kind == "completed":
        return {"outcome": "completed", "request": None, "on_clean": "",
                "disarm_required": False, "owner_decision": "",
                "record_key": key, "recorded": recorded}
    return {"outcome": "none", "request": None, "on_clean": "",
            "disarm_required": False, "owner_decision": "",
            "record_key": key, "recorded": recorded}


def terminal_observation(observation, now=None, policy_revision="",
                         review_mode=assessments.CONSUMER_POLICY, base_contains=None):
    """Terminal decision for every open AI PR in one observation.

    Pure adapter for the slice-5 recovery pass: it classifies with the durable
    ledger and returns one terminal outcome per PR. It performs no writes and
    dispatches nothing.
    """
    now = now or liveness.parse_time(observation.get("now")) \
        or datetime.now(timezone.utc)
    rows = []
    for pr in observation.get("pull_requests") or []:
        if not pr.get("number") or not open_pr(pr) \
                or not liveness.is_automation_pr(pr, observation):
            continue
        comments = pr.get("comments") or []
        classification = classify_with_ledger(
            pr, comments, observation, now, policy_revision=policy_revision,
            review_mode=review_mode, base_contains=base_contains)
        rows.append({"number": pr["number"], "class": classification["class"],
                     **terminal_decision(classification, comments, pr)})
    return rows


def dispatch_evidence(request, classification, intent_id):
    """Use the same immutable feedback inputs for dispatch and validation."""
    if classification.get("class") == "revision":
        inputs = request.setdefault("inputs", {})
        material = (classification.get("episode") or {}).get("material") or {}
        owner = material.get("owner") or ""
        if re.fullmatch(r"[a-z]+:[1-9][0-9]*:.*", owner):
            inputs.setdefault("owner_evidence", owner)
        elif intent_id is not None and not inputs.get("comment_id"):
            inputs["continuation_handoff_id"] = str(intent_id)
            inputs["comment_id"] = str(intent_id)
    return request


def execute_episode(pr, classification, decision, read_comments, write, dispatch):
    """Reserve one episode attempt, then dispatch exactly one transition.

    The durable record is written before the dispatch, so a lost response
    consumes the attempt instead of replaying it. After writing, the earliest
    record for the key wins: an interleaved concurrent execution loses the race
    and does not dispatch. A definite pre-dispatch rejection (``ValueError``) is
    recorded as a failed attempt so it can be retried within the bound. A
    transport error or timeout is ambiguous: it is recorded as an ambiguous
    attempt (visible, bounded) but never replayed blindly, because the POST may
    have started a worker. The final definite attempt records one explicit
    owner escalation instead of leaving an absorbing record.
    """
    if decision.get("action") == "escalate":
        # The bounded attempts are spent (or the outcome is unverifiable):
        # write the one escalation that names the owner decision, and never
        # dispatch the exhausted transition.
        latest = episode_ledger(read_comments(), pr).get(decision["key"])
        if latest is not None and latest["outcome"] == "escalated":
            return {"dispatched": False, "reason": "no-op", "record": latest}
        record = write(decision["body"])
        return {"dispatched": False,
                "reason": decision.get("escalation_reason")
                or "escalated-retries-exhausted",
                "record": record}
    if decision.get("action") != "create":
        return {"dispatched": False, "reason": decision.get("action") or "skip"}
    ledger = episode_ledger(read_comments(), pr)
    previous_id = (decision.get("previous") or {}).get("id") or 0
    if decision["key"] in ledger and ledger[decision["key"]]["id"] > previous_id:
        return {"dispatched": False, "reason": "concurrent-episode"}
    request = dispatch_request(classification)
    if request is None and classification["class"] != "escalated":
        return {"dispatched": False, "reason": "no-transition"}
    record = write(decision["body"])
    mine = record.get("id") if isinstance(record, dict) else record
    # The race is only among records written after the decision's previous
    # record: an earlier attempt of this same episode must not defeat its retry.
    rows = [row for row in episode_records(read_comments(), pr)
            if row["key"] == decision["key"] and row["id"] > previous_id]
    winner = min(rows, key=lambda row: row["id"]) if rows else None
    if winner is not None and mine is not None and winner["id"] != mine:
        return {"dispatched": False, "reason": "lost-race", "record": record,
                "winner": winner["id"]}
    if request is None:
        return {"dispatched": False,
                "reason": "escalated" if classification["class"] == "escalated"
                          else "no-transition",
                "record": record}
    # Authenticated continuation handoff (#601): an automatic revision dispatch
    # uses the durable trusted episode comment written above as its immutable
    # feedback record. Owner-driven revisions keep their owner evidence.
    dispatch_evidence(request, classification, mine)
    attempt = decision.get("attempt") or 1
    changed = decision.get("changed") or []
    try:
        result = dispatch(request)
    except ValueError as exc:
        detail = str(exc)
        if attempt >= attempt_cap(classification):
            escalated = escalation_classification(
                classification, "dispatch-retries-exhausted",
                "Recovery dispatch failed and the bounded retry budget is "
                "exhausted: decide whether to retry manually, decompose the "
                "work, or accept this pull request.")
            failed = write(episode_body(escalated, changed, outcome="escalated",
                                        attempt=attempt, failure_reason=detail))
            return {"dispatched": False, "reason": "dispatch-exhausted",
                    "error": detail, "record": record, "failed_record": failed}
        failed = write(episode_body(classification, changed, outcome="failed",
                                    attempt=attempt, failure_reason=detail))
        return {"dispatched": False, "reason": "dispatch-rejected",
                "error": detail, "record": record, "failed_record": failed}
    except (OSError, subprocess.SubprocessError) as exc:
        # The request may have reached GitHub. Record the attempt so it is
        # visible and counted, but do not replay it: the next sweep escalates
        # unless a material change proves this dispatch is no longer current.
        detail = str(exc) if isinstance(exc, OSError) else type(exc).__name__
        failed = write(episode_body(classification, changed, outcome="ambiguous",
                                    attempt=attempt, failure_reason=detail))
        return {"dispatched": False, "reason": "dispatch-ambiguous",
                "error": detail, "record": record, "failed_record": failed}
    # Bind the authoritative receiver run id and installed caller contract
    # digest to this attempt. The intent record above precedes the POST; this
    # binding record lets the next pass observe only this attempt's receiver.
    run_id = result.get("run") if isinstance(result, dict) else None
    caller = result.get("caller") if isinstance(result, dict) else None
    run_id = run_id if type(run_id) is int and run_id > 0 else None
    caller = (caller if isinstance(caller, str)
              and re.fullmatch(r"[0-9a-f]{64}|unknown", caller) else None)
    bound = None
    if run_id is not None or caller is not None:
        bound = write(episode_body(classification, changed, outcome="dispatched",
                                   attempt=attempt, receiver_run=run_id,
                                   caller=caller))
    outcome = {"dispatched": True, "record": record, "result": result}
    if bound is not None:
        outcome["binding_record"] = bound
    return outcome


def dispatch_observation(observation, read_comments, write, dispatch, now=None,
                         policy_revision="", review_mode=assessments.CONSUMER_POLICY,
                         base_contains=None, policy_identity=None):
    """Classify and execute at most one bounded transition per fresh episode.

    The production-callable sweep entrypoint. ``read_comments(pr)`` and
    ``write(pr, body)`` are per-PR so one sweep can cover many pull requests;
    ``dispatch(request)`` is shared. The caller owns credentials, repository
    scoping and per-PR serialisation. It returns one row per PR.
    """
    now = now or liveness.parse_time(observation.get("now")) \
        or datetime.now(timezone.utc)
    rows = []
    for pr in observation.get("pull_requests") or []:
        if not pr.get("number"):
            continue
        if open_pr(pr) and not central_owned(pr, observation):
            # Not Central's work (#677): no episode comment and no dispatch.
            # Recorded episodes from before the ownership gate are released
            # with one superseding terminal record each, exactly once.
            released = release_episodes(
                pr,
                lambda pr=pr: read_comments(pr),
                lambda body, pr=pr: write(pr, body))
            rows.append({"number": pr["number"], "class": "not-owned",
                         "action": "release" if released else "skip",
                         "skip": "" if released else "not-central-owned",
                         "reason": "not-central-owned", "dispatched": False,
                         "released": released})
            continue
        comments = pr.get("comments") or []
        classification = classify_with_ledger(
            pr, comments, observation, now, policy_revision=policy_revision,
            review_mode=review_mode, base_contains=base_contains,
            policy_identity=policy_identity)
        decision = episode_decision(classification, comments, pr, now,
                                    observation=observation)
        rows.append({"number": pr["number"], "class": classification["class"],
                     "action": decision["action"],
                     **execute_episode(pr, classification, decision,
                                       lambda pr=pr: read_comments(pr),
                                       lambda body, pr=pr: write(pr, body),
                                       dispatch)})
    return rows


def ensure_episode(pr, decision, read_comments, write):
    """Write an episode record once; duplicate triggers converge on one winner.

    ``read_comments`` and ``write`` are injected so this is provably a no-op
    without a writer. Two concurrent triggers can both write, so the earliest
    record for the key wins: every writer re-reads after writing and only the
    earliest id proceeds. Later records are harmless duplicates.
    """
    if decision.get("action") != "create":
        return {"created": False, "action": decision.get("action"),
                "key": decision.get("key")}
    if decision["key"] in episode_ledger(read_comments(), pr):
        return {"created": False, "action": "no-op", "duplicate": True,
                "key": decision["key"]}
    created = write(decision["body"])
    mine = created.get("id") if isinstance(created, dict) else created
    rows = [row for row in episode_records(read_comments(), pr)
            if row["key"] == decision["key"]]
    winner = min(rows, key=lambda row: row["id"]) if rows else None
    if winner is not None and mine is not None and winner["id"] != mine:
        return {"created": False, "action": "no-op", "duplicate": True,
                "lost_race": True, "key": decision["key"], "winner": winner["id"]}
    return {"created": True, "action": "created", "key": decision["key"],
            "id": mine}


def pending_releases(comments, p):
    """Recorded episodes on this pull request that still claim activity.

    A record whose latest outcome is planned, dispatched or failed claims
    recovery work. On a pull request Central does not own (#677) that claim
    is false and must be released; terminal outcomes stay as history.
    """
    return [record for record in episode_ledger(comments, p).values()
            if record["outcome"] in RELEASEABLE_OUTCOMES]


def release_body(record):
    """One superseding terminal record for an episode Central no longer claims.

    The marker keeps the exact episode identity (key, class, snapshot and
    attempt) and changes only the outcome, so the ledger collapses onto the
    release and later sweeps prove the key is closed. The original record is
    never deleted: it stays below as audit history.
    """
    original = first(record["comment"])
    marker = original.replace(f"outcome={record['outcome']}",
                              f"outcome={RELEASED_OUTCOME}", 1)
    lines = [marker,
             "### AI recovery episode released",
             "",
             "Central recorded this recovery episode before proving it owns "
             "the pull request. The pull request does not carry Central's "
             "provenance (automation author, AI branch, same-repository head, "
             "approved base or generated marker), so the claim is superseded.",
             "",
             f"- Outcome: {RELEASED_OUTCOME}",
             f"- Attempt: {record['attempt']}",
             "- Reason: not-central-owned",
             f"- Episode key: `{record['key'][:16]}`",
             "- Original record: retained in this thread as audit history",
             "- Next action: none from Central; no episode comment or "
             "dispatch is produced for this pull request"]
    return "\n".join(lines)


def release_episodes(pr, read_comments, write, records=None):
    """Release active recorded episodes on a pull request Central does not own.

    Each release is one durable comment, written once per episode key: a
    repeated pass reads the released outcome back and writes nothing.
    ``records`` bounds the pass to a caller-planned subset (the sweep budget
    drains a larger backlog over successive passes). The caller owns
    repository scoping and credentials; the original records are never
    modified or deleted.
    """
    pending = pending_releases(read_comments(), pr) if records is None \
        else [record for record in records
              if record["outcome"] in RELEASEABLE_OUTCOMES]
    rows = []
    for record in pending:
        created = write(release_body(record))
        mine = created.get("id") if isinstance(created, dict) else created
        later = [row for row in episode_records(read_comments(), pr)
                 if row["key"] == record["key"]
                 and row["outcome"] == RELEASED_OUTCOME]
        winner = min(later, key=lambda row: row["id"]) if later else None
        if winner is not None and mine is not None and winner["id"] != mine:
            rows.append({"key": record["key"], "released": False,
                         "duplicate": True, "winner": winner["id"]})
            continue
        rows.append({"key": record["key"], "released": True, "id": mine})
    return rows


def classify_with_ledger(pr, comments, observation, now=None, policy_revision="",
                         work=None, review_mode=assessments.CONSUMER_POLICY,
                         base_contains=None, policy_identity=None):
    """Classify while feeding durable episode keys back as recorded state.

    An applicable escalation is absorbed only when its exact key is already
    recorded; otherwise the underlying class is re-evaluated. This is the
    two-pass caller that makes re-evaluation happen without an owner comment
    and without minting a new episode on every sweep.
    """
    recorded = set(episode_ledger(comments or [], pr))
    return classify(pr, comments, observation, now,
                    policy_revision=policy_revision, work=work,
                    review_mode=review_mode, recorded=recorded,
                    base_contains=base_contains, policy_identity=policy_identity)


def classify_observation(observation, now=None, policy_revision="", recorded=None,
                         review_mode=assessments.CONSUMER_POLICY, base_contains=None,
                         policy_identity=None):
    """Classify every open AI PR in one collected observation.

    Pure adapter over ``watchdog.collect`` output. Without an explicit
    ``recorded`` ledger it uses each PR's durable episode keys, so an already
    escalated PR re-evaluates exactly when its material inputs changed. It
    performs no writes and is not wired into delivery in this slice.
    """
    now = now or liveness.parse_time(observation.get("now")) \
        or datetime.now(timezone.utc)
    rows = []
    for pr in observation.get("pull_requests") or []:
        if not pr.get("number"):
            continue
        comments = pr.get("comments") or []
        if recorded is None:
            rows.append(classify_with_ledger(
                pr, comments, observation, now, policy_revision=policy_revision,
                review_mode=review_mode, base_contains=base_contains,
                policy_identity=policy_identity))
        else:
            rows.append(classify(pr, comments, observation, now,
                                 policy_revision=policy_revision, recorded=recorded,
                                 review_mode=review_mode, base_contains=base_contains,
                                 policy_identity=policy_identity))
    return rows
