#!/usr/bin/env python3
"""Native auto-merge arming, invalidation and closure verification.

Native auto-merge is the only automatic delivery mechanism. There is no
opt-in switch and no direct-executor fallback: arming is governed by the
current trusted claim, the exact-head AI-policy check, the reviewed snapshot,
owner holds, manual acceptance, escalation and GitHub's own mergeability.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

import assessments
import event_scope
import review
from recovery_policy import ESCALATION, POLICY_RECOVERY, assessment_state, pending_handover, trusted, remediation_active, arm_policy_escalation

POLICY_CONTEXT = "AI_POLICY_CHECK_CONTEXT"
HOLD_LABEL = "ai-no-merge"
MERGE_METHOD = "SQUASH"
# Two hourly recovery opportunities before an unchanged pending policy becomes
# an owner-facing blocker. A new review claim starts a new obligation.
PENDING_POLICY_SECONDS = 2 * 60 * 60
# Same-head publication recovery is bounded separately from the review. Each
# attempt is a durable comment, so a restart or duplicate event neither resets
# nor multiplies the window. Recovery reuses valid evidence; it never reviews.
POLICY_RECOVERY_LIMIT = 2
POLICY_RECOVERY_INTERVAL_SECONDS = 30 * 60
PENDING_WAIT = re.compile(
    r"<!-- central-ai-auto-merge-policy-wait head=([0-9a-f]{40}) base=([0-9a-f]{40}) claim=([1-9][0-9]*) -->")


ARMED = re.compile(
    r"<!-- central-ai-auto-merge-armed head=([0-9a-f]{40}) base=([0-9a-f]{40}) "
    r"base_ref=([^ ]+) policy=([a-z]+) review=([A-Za-z-]+) manual=([01]) claim=([1-9][0-9]*) -->")
CLOSURE = re.compile(
    r"<!-- central-ai-auto-merge-closure pr=[1-9][0-9]* head=([0-9a-f]{40}) issue=([1-9][0-9]*) -->")

ARM_DETAIL = {
    "not-open": "The pull request is not open",
    "draft": "A draft pull request cannot be armed",
    "head-mismatch": "The expected head does not match the pull request",
    "base-mismatch": "The reviewed base is not contained in the live base",
    "base-not-approved": "The pull request does not target the approved base",
    "policy-check": "The AI-policy check has not passed on this head",
    "claim": "No current trusted review claim covers this snapshot",
    "hold": "An owner hold is present",
    "manual-acceptance": "Owner-declared manual acceptance prevents automatic merge",
    "changes-requested": "A human review requests changes",
    "untrusted-author": "The pull request is not a same-repository AI App PR",
    "mergeability": "GitHub mergeability is not clean",
    "completion-attempted": "A bounded completion was already reserved for this snapshot",
    "escalated": "A trusted escalation is recorded for this snapshot",
    "feedback": "Owner feedback or an active revision superseded the review",
    "pending-timeout": "The AI-policy context remained pending after bounded publication recovery",
    "unavailable": "Live state could not be revalidated after arming",
}


class AutoMergeDeclined(ValueError):
    """An expected policy state; report once and do not fail the run."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason


def has_hold(labels):
    """An owner hold label, case-insensitively, on either PR or linked issue."""
    review.require(isinstance(labels, list)
                   and all(isinstance(label, dict) and isinstance(label.get("name"), str)
                           for label in labels), "Pull request or issue labels unavailable")
    return any(label["name"].lower() == HOLD_LABEL for label in labels)


def arm_decision(state):
    """Decide whether this exact snapshot may be armed.

    Returns ``(True, "eligible")`` or ``(False, reason)``. Every refusal is a
    specific, testable state rather than a silent no-op.
    """
    if state.get("merged") is True or state.get("state") != "open":
        return False, "not-open"
    if state.get("draft") is not False:
        return False, "draft"
    if state.get("head") != state.get("expected_head"):
        return False, "head-mismatch"
    # The reviewed base must still be contained in the live base. Equality is
    # the common case; an additive advance to main is equally valid.
    if state.get("base_current") is not True:
        return False, "base-mismatch"
    if state.get("base_ref") != state.get("approved_base"):
        return False, "base-not-approved"
    # A pending AI-policy check is a legitimate wait: GitHub will not merge
    # until the required context passes. Arming while it is pending avoids the
    # deadlock where an already-clean PR can never be armed (Option C, #363).
    # A missing or failed context still refuses.
    if state.get("policy") not in ("success", "pending"):
        return False, "policy-check"
    if state.get("feedback") is True:
        return False, "feedback"
    if state.get("escalated") is True:
        return False, "escalated"
    if state.get("claim_current") is not True or state.get("merge", "1") != "1" or not re.fullmatch(
            r"[1-9][0-9]*", str(state.get("claim", ""))):
        return False, "claim"
    if state.get("hold") is True or state.get("owner_draft_hold") is True:
        return False, "hold"
    if state.get("manual_acceptance") is True:
        return False, "manual-acceptance"
    if state.get("review_decision") == "CHANGES_REQUESTED":
        return False, "changes-requested"
    if state.get("trusted_author") is not True:
        return False, "untrusted-author"
    return True, "eligible"


def invalidation(armed, current, base_contains=None):
    """Reason an armed request must be disarmed, or ``None`` if still valid.

    This is the event policy for head pushes (trusted or not), base changes and
    switches, draft conversion, hold labels, manual-acceptance changes and
    review-verdict changes. It is also the bounded reconciliation policy for
    missed events: compare the durable armed snapshot with live state.

    ``base_contains`` is the shared ancestry contract. Without it a changed
    base fails closed; callers with GitHub access pass ``review.base_contains``
    so an additive advance keeps the request while divergence disarms it.
    """
    if current.get("merged") is True:
        return "merged"  # Terminal; closure verification owns the next step.
    if current.get("state") != "open":
        return "closed"
    for field, reason in (("head", "head-changed"), ("base_ref", "base-switched")):
        if field not in armed or field not in current:
            return "unknown-state"
        if armed[field] != current[field]:
            return reason
    if "base" not in armed or "base" not in current:
        return "unknown-state"
    if armed["base"] != current["base"] and not (
            base_contains and base_contains(armed["base"], current["base"])):
        return "base-changed"
    if current.get("draft") is True:
        return "draft"
    if current.get("owner_draft_hold") is True:
        # An owner draft conversion is a hold the bot must never override.
        return "owner-draft-hold"
    if current.get("hold") is True:
        return "hold"
    if "manual_acceptance" not in armed or "manual_acceptance" not in current:
        return "unknown-state"
    if current.get("manual_acceptance") != armed.get("manual_acceptance"):
        return "manual-acceptance-changed"
    if current.get("manual_acceptance") is True:
        return "manual-acceptance"
    if "review_decision" not in armed or "review_decision" not in current:
        return "unknown-state"
    if current.get("review_decision") != armed.get("review_decision"):
        return "review-verdict-changed"
    if current.get("review_decision") == "CHANGES_REQUESTED":
        return "changes-requested"
    # A trusted terminal escalation is an owner gate: an armed request must be
    # removed before the PR can be marked ready or merged.
    if current.get("escalated") is True:
        return "escalated"
    # A pending required check is legitimate processing, not an invalidation:
    # GitHub still refuses to merge until it passes. Failed, missing,
    # unconfigured or errored evidence is invalidated.
    if current.get("policy") not in ("success", "pending"):
        return "policy-check"
    if current.get("feedback") is True:
        return "feedback"
    if "claim" in armed and "claim" in current and armed["claim"] != current["claim"]:
        return "claim"
    if current.get("claim_current") is not True or current.get("merge", "1") != "1":
        return "claim"
    return None


def disarm_required(reason):
    return reason not in (None, "merged")


def reconcile(armed_rows, current_rows, base_contains=None):
    """Apply invalidation to every armed PR, bounded by the input rows.

    Missed webhook events are repaired by this comparison. An unreadable PR is
    disarmed rather than assumed eligible.
    """
    current = {row.get("number"): row for row in current_rows}
    actions = []
    for armed in armed_rows:
        number = armed.get("number")
        row = current.get(number)
        if row is None:
            actions.append((number, "unavailable"))
            continue
        reason = invalidation(armed, row, base_contains)
        if disarm_required(reason):
            actions.append((number, reason))
    return actions


def closure_decision(state):
    """Exactly-once issue-closure fallback after a native auto-merge.

    The fallback runs only under the auto-merge actor and only when the release
    completion policy is merge-based. Deployment-based completion (#240) owns
    closure and must never be fought by this fallback.
    """
    if state.get("merged") is not True:
        return "not-merged"
    actor = (state.get("actor") or "").lower()
    if not actor or actor != (state.get("merged_by") or "").lower():
        return "actor-mismatch"
    if state.get("completion_policy") == "deployment":
        return "deployment-managed"
    if state.get("issue_state") == "closed":
        return "already-closed"
    if state.get("reserved") is True:
        return "reserved"
    return "close"


def comments_for(p):
    return [c for page in review.pages(f"{review.repo()}/issues/{p['number']}/comments?per_page=100")
            for c in page]


def review_decision(p):
    """Outstanding human verdict; only a human review can veto delivery."""
    return review.human_review_decision(p)


def arm_authority(state, fresh):
    """Reason a just-armed snapshot is no longer authorised, or ``None``.

    Enabling native auto-merge and the reads that authorise it are separate
    GitHub API calls, so a veto, hold or newer claim can land in between. This
    is the pure post-mutation convergence check: anything observed here must
    revoke the request instead of being reported as a successful arm.
    """
    allowed, reason = arm_decision(fresh)
    if not allowed:
        return reason
    for field, reason in (("claim", "claim"),
                          ("review_decision", "review-verdict-changed"),
                          ("manual_acceptance", "manual-acceptance-changed")):
        if fresh.get(field) != state.get(field):
            return reason
    return None


def revalidate_arm(p, state):
    """Post-arm live revalidation; unreadable state revokes, never authorises."""
    try:
        fresh = snapshot(review.pr(), state["head"], state.get("expected_base"))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return "unavailable"
    return arm_authority(state, fresh)


def policy_state(sha):
    """The Stage 3 AI-policy check on this exact head, fail closed if unknown."""
    context = os.environ.get(POLICY_CONTEXT, "").strip()
    if not context:
        return "unconfigured"
    checks = [r for page in review.pages(
        f"{review.repo()}/commits/{sha}/check-runs?per_page=100&filter=latest")
        for r in page["check_runs"] if r.get("name") == context and r.get("head_sha") == sha]
    statuses = [r for page in review.pages(f"{review.repo()}/commits/{sha}/statuses?per_page=100")
                for r in page if r.get("context") == context]
    if checks:
        if all(r.get("status") == "completed" and r.get("conclusion") == "success"
               for r in checks):
            return "success"
        if any(r.get("status") != "completed" for r in checks):
            return "pending"
        return "failure"
    if statuses:
        state = statuses[0].get("state")
        if state == "success":
            return "success"
        if state == "pending":
            return "pending"
        return "failure"
    # The context is configured but not yet published: GitHub still enforces it
    # before merging, so this is a wait, not a permission.
    return "missing"


def claim_current(p, comments, record):
    if record is None:
        return False
    if record["head"] != p["head"]["sha"] or not review.base_contains(
            record["base"], p["base"]["sha"]):
        return False
    return assessment_state(
        p, comments,
        {"claim": record["claim"], "head": record["head"], "base": record["base"],
         "digest": record["digest"]},
        os.environ.get("CENTRAL_SHA"),
        current_identity=assessments.review_policy_identity()) == "current"


def escalated(comments, p, record=None, policy_success=False):
    """A trusted terminal escalation for this head and a compatible base.

    Escalations are terminal records: a later event cannot revive them
    silently. A marker for another head does not block a fresh review, while an
    additive base advance does not revive the same work state. A
    publication-timeout receipt is moot once the required context succeeds on
    the same head; genuine holds and supersession are checked separately.
    """
    for c in comments:
        body = c.get("body") or ""
        match = ESCALATION.fullmatch(body.splitlines()[0]) if body and trusted(c, p) else None
        if (match and match[1] == p["head"]["sha"]
                and (match[2] == p["base"]["sha"]
                     or review.base_contains(match[2], p["base"]["sha"]))):
            return True
    return arm_policy_escalation(comments, p, record, review.base_contains,
                                policy_success=policy_success) is not None


def snapshot(p, expected_head=None, expected_base=None):
    """Normalised live state consumed by the pure policy functions."""
    comments = comments_for(p)
    record = pending_handover(p, comments)
    issue = review.check_pr(p)
    head, base = p["head"]["sha"], p["base"]["sha"]
    policy = policy_state(head)
    evidence_base = expected_base or (record or {}).get("base") or ""
    # One ancestry decision shared with policy, handover, status and recovery.
    # An empty or incompatible evidence base is never optimistically accepted.
    base_current = bool(evidence_base) and review.base_contains(evidence_base, base)
    feedback = bool(record and (
        review.review_superseded(p, comments, record["request"], record["claim"])
        or remediation_active(comments, p)
        or not review.context_matches(review.review_context(p, issue, record["request"]), record["digest"])))
    return {
        "number": p["number"], "id": p.get("node_id"),
        "head": head, "base": base, "base_ref": p["base"]["ref"],
        "approved_base": os.environ["APPROVED_BASE"],
        "expected_head": expected_head or (record or {}).get("head") or "",
        "expected_base": evidence_base,
        "base_current": base_current,
        "draft": p.get("draft"), "state": p.get("state"),
        "merged": p.get("merged") is True,
        "mergeable": p.get("mergeable") is True,
        "mergeable_state": p.get("mergeable_state"),
        "policy": policy,
        "claim_current": claim_current(p, comments, record),
        "hold": has_hold(p.get("labels")) or has_hold(issue.get("labels")),
        "owner_draft_hold": review.owner_draft_hold(p) is True,
        "review_decision": review_decision(p),
        "manual_acceptance": bool(review.manual_acceptance_criteria(issue)),
        "trusted_author": ((p.get("user") or {}).get("login") == os.environ["AUTOMATION_PR_AUTHOR"]
                           and (p.get("head") or {}).get("repo", {}).get("full_name")
                           == os.environ["GITHUB_REPOSITORY"]),
        "claim": (record or {}).get("claim", "0"),
        "merge": (record or {}).get("merge", "0"),
        "escalated": escalated(comments, p, record, policy_success=(policy == "success")),
        "feedback": feedback,
    }


def app_api(endpoint, *args):
    token = os.environ.get("AUTO_MERGE_TOKEN", "")
    review.require(bool(token), "Auto-merge App token unavailable")
    result = subprocess.run(["gh", "api", endpoint, *args],
                            env={**os.environ, "GH_TOKEN": token},
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        # Surface GitHub's own static diagnostic; never print the token.
        detail = " ".join((result.stderr or "").split())[:300]
        raise review.ReviewPolicyError(
            f"Auto-merge API request failed: {detail or 'no diagnostic'}")
    return json.loads(result.stdout or "null")


NATIVE_QUERY = """
query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    pullRequest(number:$number) {
      id headRefOid baseRefOid isDraft state merged
      autoMergeRequest { enabledAt mergeMethod }
      reviewDecision mergeStateStatus viewerCanMergeAsAdmin
    }
  }
}
"""

ARM_MUTATION = """
mutation($id:ID!, $oid:GitObjectID!) {
  enablePullRequestAutoMerge(input:{pullRequestId:$id, mergeMethod:SQUASH, expectedHeadOid:$oid}) {
    pullRequest { autoMergeRequest { enabledAt mergeMethod } }
  }
}
"""

DISARM_MUTATION = """
mutation($id:ID!) {
  disablePullRequestAutoMerge(input:{pullRequestId:$id}) {
    pullRequest { autoMergeRequest { enabledAt } }
  }
}
"""


def native(p):
    owner, name = os.environ["GITHUB_REPOSITORY"].split("/", 1)
    result = app_api("graphql", "-f", "query=" + NATIVE_QUERY,
                     "-f", "owner=" + owner, "-f", "name=" + name,
                     "-F", "number=" + str(p["number"]))
    review.require(not result.get("errors"), "GitHub native auto-merge query failed")
    return result["data"]["repository"]["pullRequest"]


BOUNDED_COMPLETION = re.compile(
    r"<!-- central-ai-bounded-completion head=([0-9a-f]{40}) base=([0-9a-f]{40}) "
    r"claim=([1-9][0-9]*) -->")


def completion_decision(state):
    """Whether an already-clean AI pull request may be squash-merged.

    Stricter than arming: the AI policy must be definitively successful (never
    pending), the trusted handover must authorise an automatic merge, and
    every owner gate must be clear. A pending policy keeps the native-arming
    path, which is the default.
    """
    if state.get("state") != "open" or state.get("merged") is True:
        return False, "not-open"
    if state.get("draft") is not False:
        return False, "draft"
    if state.get("head") != state.get("expected_head"):
        return False, "head-mismatch"
    if state.get("base_current") is not True:
        return False, "base-mismatch"
    if state.get("base_ref") != state.get("approved_base"):
        return False, "base-not-approved"
    if state.get("mergeable") is not True or state.get("mergeable_state") != "clean":
        return False, "mergeability"
    if state.get("policy") != "success":
        return False, "policy-check"
    if state.get("feedback") is True:
        return False, "feedback"
    if state.get("claim_current") is not True or state.get("merge") != "1":
        return False, "claim"
    if state.get("escalated") is True:
        return False, "escalated"
    if state.get("hold") is True or state.get("owner_draft_hold") is True:
        return False, "hold"
    if state.get("manual_acceptance") is True:
        return False, "manual-acceptance"
    if state.get("review_decision") == "CHANGES_REQUESTED":
        return False, "changes-requested"
    if state.get("trusted_author") is not True:
        return False, "untrusted-author"
    return True, "eligible"


def assert_completion_native(native, state):
    """GitHub's own snapshot must still be clean, unarmed and mergeable."""
    review.require(native.get("merged") is not True, "Pull request is already merged")
    review.require(native.get("headRefOid") == state["head"]
                   and native.get("baseRefOid") == state["base"],
                   "Native pull request snapshot changed")
    review.require(native.get("isDraft") is False, "Pull request is a draft")
    if native.get("mergeStateStatus") != "CLEAN":
        raise AutoMergeDeclined("mergeability", "GitHub merge state is not clean")
    # Arming was refused because the PR is clean; an armed request means the
    # native mechanism owns delivery and this bounded path must not race it.
    review.require(native.get("autoMergeRequest") is None,
                   "Native auto-merge is armed; it owns delivery")
    review.require(native.get("viewerCanMergeAsAdmin") is False,
                   "Merge App can bypass protections or bypass permission is unverified")
    if native.get("reviewDecision") == "CHANGES_REQUESTED":
        raise AutoMergeDeclined("changes-requested", "Human review requests changes")


def reserve_completion(p, state):
    """Write the durable reservation before the final live revalidation.

    The marker is evidence distinguishing bounded completion from native
    auto-merge and from the retired direct executor. Because it precedes the
    mutation, an ambiguous outcome is never replayed; a later scan leaves the
    pull request to manual inspection.
    """
    marker = (f"<!-- central-ai-bounded-completion head={state['head']} "
              f"base={state['base']} claim={state['claim']} -->")
    comments = comments_for(p)
    if any(trusted(c, p) and (c.get("body") or "").splitlines()[0] == marker
           for c in comments if c.get("body")):
        raise AutoMergeDeclined("completion-attempted",
                                "A bounded completion was already reserved for this snapshot")
    match = re.fullmatch(r"ai/issue-([1-9][0-9]*)", p["head"]["ref"])
    review.require(match, "Bounded completion requires an AI delivery branch")
    review.gh(f"{review.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
              "body=" + marker + "\nTrusted gate reserved one bounded squash merge for "
              "an already-clean AI pull request.\n")
    return match[1]


def merge_reserved(p, state, issue):
    """The single bounded merge call, made after the final live revalidation."""
    answer = app_api(f"{review.repo()}/pulls/{p['number']}/merge", "-X", "PUT",
                     "-f", "sha=" + state["head"], "-f", "merge_method=squash",
                     "-f", f"commit_message=Closes #{issue}")
    review.require(answer.get("merged") is True
                   and re.fullmatch(r"[0-9a-f]{40}", answer.get("sha") or ""),
                   "GitHub did not confirm the bounded merge")
    return answer["sha"]


def clean_completion_snapshot(expected_head, expected_base):
    """One live revalidation of every bounded-completion condition."""
    p = review.pr()
    if p.get("state") != "open" or p.get("merged"):
        raise AutoMergeDeclined("not-open", ARM_DETAIL["not-open"])
    state = snapshot(p, expected_head, expected_base)
    ok, reason = completion_decision(state)
    if not ok:
        raise AutoMergeDeclined(reason, ARM_DETAIL.get(reason, reason))
    assert_completion_native(native(p), state)
    return p, state


def clean_completion(expected_head=None, expected_base=None):
    """Bounded completion after arming was refused because the PR is clean.

    Reserve first, then re-read and re-verify every condition once more
    immediately before the single merge call: the merge API's ``sha`` pins
    only the head, so a hold, manual acceptance, escalation or armed request
    appearing in the reservation window must still be observed. A decline
    after reservation is sticky and is never replayed automatically.
    """
    p, state = clean_completion_snapshot(expected_head, expected_base)
    issue = reserve_completion(p, state)
    p, state = clean_completion_snapshot(expected_head, expected_base)
    return merge_reserved(p, state, issue)


def armed_marker(state):
    return (f"<!-- central-ai-auto-merge-armed head={state['head']} base={state['base']} "
            f"base_ref={state['base_ref']} policy={state['policy']} "
            f"review={state['review_decision']} manual={int(bool(state['manual_acceptance']))} "
            f"claim={state['claim']} -->")


def armed_record(comments, p):
    rows = []
    for c in comments:
        if not trusted(c, p):
            continue
        match = ARMED.fullmatch((c.get("body") or "").splitlines()[0] if c.get("body") else "")
        if match:
            rows.append((c.get("id", 0), {
                "head": match[1], "base": match[2], "base_ref": match[3],
                "policy": match[4], "review_decision": match[5],
                "manual_acceptance": match[6] == "1", "claim": match[7]}))
    return max(rows, key=lambda row: row[0])[1] if rows else None


def arm_history(p, state):
    for c in comments_for(p):
        if not trusted(c, p):
            continue
        lines = (c.get("body") or "").splitlines()
        match = ARMED.fullmatch(lines[0]) if lines else None
        if (match and match[1] == state["head"] and match[3] == state["base_ref"]
                and match[7] == state["claim"]
                and review.base_contains(match[2], state["base"])):
            yield c, match


def record_arm(state):
    # The branch-concurrency domain covers every production arm caller.
    # GitHub already owns an existing native request; do not write a new
    # comment for every observation or when only a check's state changed.
    p = review.pr()
    if any(match[5] == state["review_decision"] and match[6] == str(int(bool(state["manual_acceptance"])))
           for _, match in arm_history(p, state)):
        return
    review.gh(f"{review.repo()}/issues/{state['number']}/comments", "-X", "POST",
              "-f", "body=" + armed_marker(state)
              + "\nTrusted workflow armed native squash auto-merge for this exact snapshot.")


def pending_waits(p, state):
    """Durable pending reservations survive lost/failed mutation responses."""
    for c in comments_for(p):
        match = PENDING_WAIT.fullmatch((c.get("body") or "").split("\n", 1)[0]) if trusted(c, p) else None
        if (match and match[1] == state["head"] and match[3] == state["claim"]
                and review.base_contains(match[2], state["base"])):
            yield c


def recovery_stamp(comment):
    value = comment.get("created_at") or ""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def policy_recovery_history(p, state):
    """Durable same-head recovery attempts, oldest first."""
    rows = []
    for c in comments_for(p):
        if not trusted(c, p):
            continue
        match = POLICY_RECOVERY.fullmatch((c.get("body") or "").split("\n", 1)[0])
        if (match and match[1] == state["head"] and match[2] == state["base"]
                and match[3] == state["claim"]):
            rows.append((c, match))
    return rows


def record_policy_recovery(p, state, attempt, outcome, detail=""):
    """One durable attempt record; an ambiguous duplicate POST is idempotent."""
    marker = (f"<!-- central-ai-auto-merge-policy-recovery head={state['head']} "
              f"base={state['base']} claim={state['claim']} attempt={attempt} "
              f"outcome={outcome} -->")
    try:
        existing = any(trusted(c, p) and (c.get("body") or "").split("\n", 1)[0] == marker
                       for c in comments_for(p))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # The observation failed, not the attempt: still leave the visible
        # record. A duplicate is harmless because the bound reads the maximum.
        print(f"AI-policy recovery record could not check duplicates: "
              f"{review.diagnostic(exc)}")
        existing = False
    if existing:
        return False
    text = (f"AI-policy publication recovery {attempt}/{POLICY_RECOVERY_LIMIT}: "
            f"{outcome}. The required context is re-evaluated from live trusted "
            "evidence; the independent review is not repeated.")
    if detail:
        text += " " + re.sub(r"[^A-Za-z0-9 _.,:;()\[\]/-]", "", detail)[:160]
    review.gh(f"{review.repo()}/issues/{p['number']}/comments", "-X", "POST",
              "-f", "body=" + marker + "\n" + text)
    return True


def note_policy_recovery(p, state, attempt, outcome, detail=""):
    """Best-effort durable record; a write failure never fails the armer."""
    try:
        return record_policy_recovery(p, state, attempt, outcome, detail)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(f"AI-policy recovery record unavailable: {review.diagnostic(exc)}")
        return False


def recover_policy_state(p, state, expected_head=None, expected_base=None, now=None):
    """Bounded republication of valid same-head policy evidence.

    Returns ``(state, outcome)`` with outcome ``not-needed``, ``waiting``,
    ``recovered``, ``moved`` or ``exhausted``. Attempts are durable comments, so
    a restart or a duplicate event neither resets nor multiplies the bound. The
    publisher re-derives its decision from live evidence and only writes a pass:
    a changed snapshot, superseded review, owner veto or hold stays fail-closed.
    """
    now = now or datetime.now(timezone.utc)
    if state.get("policy") not in ("pending", "missing", "failure"):
        return state, "not-needed"
    if state.get("claim_current") is not True:
        return state, "not-needed"
    import policy_status
    if not policy_status.shadow_enabled():
        # Publication is opt-in per caller. Without it the armer keeps its
        # previous wait/escalation behaviour instead of quietly writing a new
        # required context on the consumer surface.
        return state, "disabled"
    configured = (os.environ.get(POLICY_CONTEXT) or "").strip()
    if configured and configured != policy_status.CONTEXT:
        # Never publish a different required context than the armer reads.
        print(f"AI-policy recovery skipped: configured context {configured!r} is not "
              f"the publisher's {policy_status.CONTEXT!r}")
        return state, "not-needed"
    try:
        history = policy_recovery_history(p, state)
        attempts = max((int(match[4]) for _, match in history), default=0)
        if attempts >= POLICY_RECOVERY_LIMIT:
            return state, "exhausted"
        if history:
            stamps = [stamp for c, _ in history if (stamp := recovery_stamp(c))]
            if stamps and (now - max(stamps)).total_seconds() < POLICY_RECOVERY_INTERVAL_SECONDS:
                return state, "waiting"
        if state.get("policy") == "pending":
            waiting = list(pending_waits(p, state)) + [
                c for c, match in arm_history(p, state) if match[4] == "pending"]
            stamps = [stamp for c in waiting if (stamp := recovery_stamp(c))]
            if not stamps or (now - min(stamps)).total_seconds() < PENDING_POLICY_SECONDS:
                return state, "not-needed"
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # Cannot prove the attempt is due; the next event retries. Recovery
        # must never turn an unreadable bound into a repeated write.
        print(f"AI-policy recovery state unavailable: {review.diagnostic(exc)}")
        return state, "not-needed"
    try:
        decision = policy_status.recover(p, expected_head=state["head"])
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        note_policy_recovery(p, state, attempts + 1, "unavailable",
                               review.diagnostic(exc))
        return state, "waiting"
    if decision is None:
        return state, "moved"
    if decision.state == "success":
        note_policy_recovery(p, state, attempts + 1, "published",
                               "The required context now reports success.")
        try:
            fresh = snapshot(review.pr(), expected_head or state["head"],
                             expected_base or state["base"])
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            # The required context is published; a later event re-reads the
            # rest instead of failing the whole arming matrix for one PR.
            print(f"AI-policy recovery published but live state could not be "
                  f"re-read: {review.diagnostic(exc)}")
            return {**state, "policy": "success"}, "recovered"
        return fresh, "recovered"
    note_policy_recovery(p, state, attempts + 1, "blocked", decision.description)
    return state, "waiting"


def pending_timeout(p, state, current, now=None):
    if state["policy"] != "pending":
        return False
    now = now or datetime.now(timezone.utc)
    waiting = list(pending_waits(p, state)) + [c for c, match in arm_history(p, state) if match[4] == "pending"]
    stamps = [datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
              for c in waiting if c.get("created_at")]
    if not stamps or (now - min(stamps)).total_seconds() < PENDING_POLICY_SECONDS:
        return False
    # Caller holds the branch lock. Disarm before recording the terminal
    # obligation, and never escalate a newly superseded or passed snapshot.
    fresh = snapshot(review.pr(), state["head"], state.get("expected_base"))
    if not arm_decision(fresh)[0] or fresh["policy"] != "pending" or fresh["claim"] != state["claim"]:
        return False
    fresh, outcome = recover_policy_state(p, fresh, state["head"], state["base"], now)
    if outcome not in ("exhausted", "disabled"):
        # Recovery was attempted, is still inside its durable interval, or the
        # snapshot moved: the context, not the review, remains the blocker.
        return False
    disarm(p, current, "policy-pending-timeout")
    marker = (f"<!-- central-ai-auto-merge-policy-escalated head={state['head']} "
              f"base={state['base']} claim={state['claim']} -->")
    if not any(trusted(c, p) and (c.get("body") or "").split("\n", 1)[0] == marker
               for c in comments_for(p)):
        review.gh(f"{review.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
                  "body=" + marker + "\nAI policy remained pending after the wait and "
                  f"{POLICY_RECOVERY_LIMIT} bounded publication recovery attempts. "
                  "Native auto-merge was disarmed. A later successful publication clears "
                  "this receipt automatically; otherwise inspect the policy publisher for this exact head.")
    return True


def arm(expected_head=None, expected_base=None):
    """Arm native squash auto-merge for one eligible, ready AI PR."""
    p = review.pr()
    try:
        state = snapshot(p, expected_head, expected_base)
    except review.ReviewPolicyError as exc:
        # No longer an active authorised AI delivery (for example its linked
        # issue closed). That is not a candidate, and it must never fail the
        # reconciliation matrix for every other PR.
        print(f"Native auto-merge not applicable: {exc}")
        return None
    # Recover a missed/stale publication from durable review evidence before
    # arming or invalidating. The attempt is bounded by comment records, so a
    # restart cannot loop it; a genuine invalidation stays pending/failure.
    state, _ = recover_policy_state(p, state, expected_head, expected_base)
    ok, reason = arm_decision(state)
    if not ok:
        # A live veto must remove any existing native request even when this
        # run's REST row predates another run's arming. A stale caller holding
        # an older expected head/base must not touch the live snapshot.
        if reason not in ("head-mismatch", "not-open"):
            current = native(p)
            if current.get("autoMergeRequest"):
                disarm(p, current, reason)
        raise AutoMergeDeclined(reason, ARM_DETAIL.get(reason, reason))
    current = native(p)
    review.require(isinstance(state.get("id"), str) and state["id"],
                   "Pull request node identity unavailable")
    review.require(current.get("headRefOid") == state["head"]
                   and current.get("baseRefOid") == state["base"]
                   and current.get("isDraft") is False,
                   "Native PR snapshot changed before arming")
    if current.get("reviewDecision") == "CHANGES_REQUESTED":
        disarm(p, current, "changes-requested")
        raise AutoMergeDeclined("changes-requested", ARM_DETAIL["changes-requested"])
    if pending_timeout(p, state, current):
        raise AutoMergeDeclined("pending-timeout", ARM_DETAIL["pending-timeout"])
    # Re-read after the native query: owner feedback or a branch-writing
    # revision can arrive between our REST and GraphQL observations.
    fresh = snapshot(review.pr(), state["head"], state.get("expected_base"))
    allowed, reason = arm_decision(fresh)
    if not allowed or fresh["claim"] != state["claim"]:
        disarm(p, current, reason if not allowed else "claim")
        raise AutoMergeDeclined(reason if not allowed else "claim", ARM_DETAIL.get(reason, reason))
    state = fresh
    if current.get("autoMergeRequest"):
        review.require(current["autoMergeRequest"].get("mergeMethod") == MERGE_METHOD,
                       "A different auto-merge method is already armed")
        reason = revalidate_arm(p, state)
        if reason:
            disarm(p, current, reason)
            raise AutoMergeDeclined(reason, ARM_DETAIL.get(reason, reason))
        record_arm(state)
        return state["head"]
    if state["policy"] == "pending":
        if any(pending_waits(p, state)) or any(arm_history(p, state)):
            # The unchanged pending request disappeared or a prior mutation
            # was refused/ambiguous. Wait for a policy transition or timeout.
            raise AutoMergeDeclined("policy-check", "Already attempted arming while policy is pending")
        # Reserve before the first mutation (under the shared branch queue).
        marker = (f"<!-- central-ai-auto-merge-policy-wait head={state['head']} "
                  f"base={state['base']} claim={state['claim']} -->")
        review.gh(f"{review.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f", "body=" + marker)
        fresh = snapshot(review.pr(), state["head"], state.get("expected_base"))
        allowed, reason = arm_decision(fresh)
        if not allowed or fresh["claim"] != state["claim"]:
            raise AutoMergeDeclined(reason if not allowed else "claim", ARM_DETAIL.get(reason, reason))
        state = fresh
    try:
        result = app_api("graphql", "-f", "query=" + ARM_MUTATION,
                         "-f", "id=" + state["id"], "-f", "oid=" + state["head"])
    except review.ReviewPolicyError as exc:
        if "clean status" in str(exc):
            # GitHub cannot enable auto-merge on an already-clean PR. The
            # trusted gate may complete it bounded (#477), which re-verifies
            # every condition live twice before its single merge call.
            commit = clean_completion(state["expected_head"], state["expected_base"])
            print(f"Bounded completion squash-merged {state['head']} as {commit}")
            return state["head"]
        raise
    review.require(not result.get("errors"), "GitHub refused to arm auto-merge")
    invalidated = None
    try:
        after = native(p)
        request = after.get("autoMergeRequest") or {}
        if (request.get("mergeMethod") != MERGE_METHOD
                or after.get("headRefOid") != state["head"]):
            raise review.ReviewPolicyError(
                "Auto-merge arming was not confirmed on the expected head")
        # The mutation is not atomic with the reads that authorised it. If the
        # live base no longer contains the evidence base, revoke instead of
        # reporting a successful arm.
        if not review.base_contains(state.get("expected_base") or state["base"],
                                    after.get("baseRefOid") or ""):
            invalidated = "base-mismatch"
        else:
            # Converge after the non-atomic mutation: a veto, hold or newer
            # claim that arrived during the arm must revoke it, never be
            # reported as an armed success.
            invalidated = revalidate_arm(p, state)
    finally:
        # A successful mutation is recorded even when the confirmation read
        # fails; a failed mutation records nothing, and an invalidated arm is
        # not recorded as armed.
        if invalidated is None:
            record_arm(state)
    if invalidated:
        disarm(p, after, invalidated)
        raise AutoMergeDeclined(invalidated, ARM_DETAIL.get(invalidated, invalidated))
    print(f"Armed squash auto-merge for {state['head']} on base {state['base']}")
    return state["head"]


def disarm(p, current, reason):
    if current.get("autoMergeRequest"):
        node = current.get("id") or p.get("node_id")
        review.require(isinstance(node, str) and node, "Pull request node identity unavailable")
        result = app_api("graphql", "-f", "query=" + DISARM_MUTATION,
                         "-f", "id=" + node)
        review.require(not result.get("errors"), "GitHub refused to disarm auto-merge")
        review.require((native(p).get("autoMergeRequest")) is None,
                       "Auto-merge disarm was not confirmed")
    print(f"Disarmed native auto-merge for PR #{p['number']}: {reason}")


def disarm_live():
    """Explicit disarm for a held or escalated PR.

    ``invalidate`` only disarms when a live invalidation reason exists. A hold
    or escalation must never leave an armed request behind even when the PR
    otherwise still looks eligible, so the recovery driver requests this
    command directly before handing the PR to its owner.
    """
    p = review.pr()
    current = native(p)
    if current.get("autoMergeRequest"):
        disarm(p, current, "recovery-hold")
    else:
        print(f"Native auto-merge is not armed for PR #{p['number']}")


def invalidate():
    """Invalidate one armed PR from live state, repairing a missed event."""
    p = review.pr()
    comments = comments_for(p)
    current = native(p)
    try:
        state = snapshot(p)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        # An unreadable PR is never assumed eligible.
        disarm(p, current, "unavailable")
        return
    armed = armed_record(comments, p)
    if armed is None:
        # No durable arming record: never guess what was authorised.
        disarm(p, current, "unrecorded")
        return
    # A stale required context is recoverable from the same valid evidence;
    # only a genuine invalidation or hold may disarm it.
    state, _ = recover_policy_state(p, state)
    # Prove ancestry at the GitHub boundary; an API failure fails closed.
    def contains(reviewed, live):
        try:
            return review.base_contains(reviewed, live)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            return False
    reason = invalidation(armed, state, contains)
    if not disarm_required(reason):
        print(f"Native auto-merge for PR #{p['number']} remains valid")
        return
    disarm(p, current, reason)


def closure():
    """Verify and perform at most one closure fallback under the merge actor."""
    p = review.pr()
    issue = review.check_pr(p, require_active=False)
    comments = comments_for(p)
    number = issue["number"]
    reserved = any(trusted(c, p) and CLOSURE.fullmatch(
        (c.get("body") or "").splitlines()[0]) for c in comments if c.get("body"))
    state = {
        "merged": p.get("merged") is True,
        "merged_by": (p.get("merged_by") or {}).get("login", ""),
        "actor": os.environ.get("AUTOMATION_PR_AUTHOR", ""),
        "completion_policy": os.environ.get("COMPLETION_POLICY", "merge"),
        "issue_state": issue.get("state"),
        "reserved": reserved,
    }
    action = closure_decision(state)
    print(f"Native auto-merge closure for PR #{p['number']}: {action}")
    if action != "close":
        return action
    marker = (f"<!-- central-ai-auto-merge-closure pr={p['number']} "
              f"head={p['head']['sha']} issue={number} -->")
    review.gh(f"{review.repo()}/issues/{p['number']}/comments", "-X", "POST",
              "-f", "body=" + marker + "\nTrusted closure fallback reserved once.")
    # Reuse the single trusted issue-closure writer instead of duplicating it.
    import merge
    merge.patch_issue_closed(f"{review.repo()}/issues/{number}")
    review.require(review.api(f"{review.repo()}/issues/{number}").get("state") == "closed",
                   "Issue closure could not be verified")
    return "closed"


def candidate(p):
    """An open AI delivery pull request this matrix may arm."""
    head = p.get("head") or {}
    return (p.get("state") == "open" and not p.get("merged")
            and (p.get("user") or {}).get("login") == os.environ.get("AUTOMATION_PR_AUTHOR")
            and isinstance(head.get("ref"), str)
            and re.fullmatch(r"ai/issue-[1-9][0-9]*", head["ref"]) is not None)


def discover():
    """Event-scoped arming targets; the scheduled sweep is the only full scan.

    The ``workflow_run``/``pull_request`` payload names the pull requests that
    can have changed, so one completion does not fan out one arming job per
    open AI pull request. An unattributable event targets nothing and waits
    for the sweep. Each target is still revalidated live by ``arm``.
    """
    rows = [p for page in review.pages(f"{review.repo()}/pulls?state=open&per_page=100")
            for p in page]
    scope = event_scope.scope_for(os.environ.get("GITHUB_EVENT_NAME", ""),
                                  event_scope.load_event())
    numbers = [p["number"] for p in event_scope.filter_pulls(rows, scope) if candidate(p)]
    print(f"Auto-merge discovery: {scope.describe()}; {len(numbers)} pull request(s)")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("prs=" + json.dumps(numbers, separators=(",", ":")) + "\n")


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    entry = {"discover": discover, "arm": arm, "invalidate": invalidate,
             "closure": closure, "disarm": disarm_live}.get(command)
    if entry is None:
        print("usage: auto_merge.py discover|arm|invalidate|closure|disarm",
              file=sys.stderr)
        return 2
    try:
        entry()
    except AutoMergeDeclined as exc:
        print(f"Native auto-merge declined: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
