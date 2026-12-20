#!/usr/bin/env python3
"""Universal AI-policy check.

This module never authorises a merge and never reads GitHub's aggregate merge
state: the trusted merge gate remains authoritative. It publishes one
definitive exact-head result for every pull request class so a required context
is never left absent for ordinary PRs.

Publication is event-driven with a reconciliation sweep as missed-event
recovery, and is keyed by pull request and head. Positive AI provenance comes
only from the trusted App actor, the same repository and an ``ai/issue-<n>``
branch. Pull-request text can never establish provenance; a marker on an
untrusted actor only makes the result fail closed.
"""
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import assessments
import issue_contract
import review
import status
from recovery_policy import arm_policy_escalation, handover_records, remediation_active

CONTEXT = "central-ai/ai-policy"
GENERATED_MARKER = "<!-- central-ai-generated-pr -->"
CLAIM_MARKER = "central-ai-issue-claim"
SHA = re.compile(r"[0-9a-f]{40}")
AI_BRANCH = re.compile(r"ai/issue-([1-9][0-9]*)")
DEFAULT_STATUS_CREATOR = "github-actions[bot]"
# A burst of head moves can outrun one dispatched republish: the dispatched run
# discovers head H1, the head moves to H2 before its publish job starts, and
# without another hop H2 would wait for an unrelated event or the sweep. Each
# hop is still bounded and only dispatches for a live head with no trusted
# context, so this cannot loop indefinitely.
MAX_REQUEUE_DEPTH = 3


@dataclass(frozen=True)
class Decision:
    kind: str
    state: str
    description: str
    details: dict = field(default_factory=dict)


def comments_for(p):
    return [c for page in review.pages(f"{review.repo()}/issues/{p['number']}/comments?per_page=100")
            for c in page]


def provenance(p, repository, expected_app):
    head = p.get("head") or {}
    user = p.get("user") or {}
    login = user.get("login") or ""
    author_type = user.get("type") or ""
    branch = head.get("ref") or ""
    body = p.get("body") or ""
    match = AI_BRANCH.fullmatch(branch)
    return {
        "login": login,
        "author_type": author_type,
        "branch": branch,
        "issue_number": int(match[1]) if match else None,
        "ai_branch": match is not None,
        "same_repository": (head.get("repo") or {}).get("full_name") == repository,
        "claim_marker": CLAIM_MARKER in body,
        "generated_marker": GENERATED_MARKER in body,
        "bot": author_type == "Bot" or login.endswith("[bot]"),
        "trusted_app": (author_type == "Bot" and bool(expected_app)
                        and login.lower() == expected_app.lower()),
    }


def ordinary_kind(prov):
    if not prov["same_repository"]:
        return "fork"
    return "bot" if prov["bot"] else "ordinary"


def assess(p, comments=None, repository=None, expected_app=None):
    """Classify one pull request without reading aggregate merge readiness."""
    repository = repository or os.environ["GITHUB_REPOSITORY"]
    expected_app = expected_app or os.environ["AUTOMATION_PR_AUTHOR"]
    prov = provenance(p, repository, expected_app)
    ai_signal = prov["ai_branch"] or prov["claim_marker"] or prov["generated_marker"]

    # A fork cannot carry trusted Central provenance. Ordinary fork PRs are not
    # applicable; an AI-looking branch or marker there is ambiguous and fails
    # closed rather than being treated as an AI delivery.
    if not prov["same_repository"] and ai_signal:
        return Decision("ai-fork-provenance", "failure",
                        "Fork pull request claims AI provenance that cannot be trusted")
    if not prov["trusted_app"]:
        if prov["ai_branch"] or prov["claim_marker"] or prov["generated_marker"]:
            kind = "ai-branch-non-app" if prov["ai_branch"] else "ai-spoofed-marker"
            return Decision(kind, "failure",
                            "AI branch or marker is not backed by the trusted App actor")
        kind = ordinary_kind(prov)
        label = "fork" if kind == "fork" else ("bot" if kind == "bot" else "ordinary")
        return Decision(kind, "success", f"Not applicable to an {label} pull request")

    if not prov["ai_branch"]:
        return Decision("ai-app-other-branch", "failure",
                        "Trusted App pull request is not on an ai/issue-<n> branch")

    number = prov["issue_number"]
    try:
        marker = issue_contract.marker_from_pr(p.get("body"))
    except ValueError:
        return Decision("ai-invalid-claim", "failure", "Issue claim marker is malformed or ambiguous")
    if marker is None:
        kind = "ai-legacy-no-claim" if prov["generated_marker"] else "ai-app-no-claim"
        return Decision(kind, "failure",
                        "AI pull request has no frozen issue claim; the legacy path cannot satisfy this check")

    try:
        issue = review.api(f"{review.repo()}/issues/{number}")
        review.require(issue.get("state") == "open" and not issue.get("pull_request"),
                       "Linked issue is not active")
        frozen, _ = issue_contract.load(repository, number, *marker)
        review.require(review.trusted_issue_author(frozen.get("author")),
                       "Claimed issue author is not authorised")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return Decision("ai-invalid-claim", "failure", "Frozen issue claim could not be verified")

    if comments is None:
        comments = comments_for(p)
    # Reviewer, engineering and required policy hash the same frozen
    # requirements view. Evaluating the live issue here would hash different
    # comment metadata for identical requirements and falsely invalidate a
    # valid review. Holds below still read the live issue.
    try:
        requirements = issue_contract.frozen_issue(issue, frozen, marker[0])
        review_state, review_description, record = review_pass(p, comments, requirements)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return Decision("ai-valid", "pending", "Review evidence could not be verified",
                        {"claim": marker[0], "record": None})
    if review_state != "pass":
        return Decision("ai-valid", "pending", review_description,
                        {"claim": marker[0], "record": record})
    try:
        reasons = holds(p, issue)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return Decision("ai-valid", "pending", "Owner hold state could not be verified",
                        {"claim": marker[0], "record": record})
    if reasons:
        return Decision("ai-valid", "failure", "AI policy hold: " + "; ".join(reasons)[:100],
                        {"claim": marker[0], "record": record})
    return Decision("ai-valid", "success",
                    "Frozen claim, bounded review and no hold verified",
                    {"claim": marker[0], "record": record})


def base_contains(reviewed_base, current_base):
    """True when the current base only advanced past the reviewed base.

    Compatibility entry point: the one ancestry contract lives in
    ``review.base_contains`` and is shared by review, handover, policy, arming
    and recovery.
    """
    return review.base_contains(reviewed_base, current_base)


def review_pass(p, comments, issue):
    """Head-bound review validity, tolerant of additive base advancement."""
    endpoint = f"https://api.github.com/{review.repo()}/issues/{p['number']}"
    records = handover_records(p, comments)
    if not records:
        return "pending", "Awaiting an independent bounded review pass on this head", None
    # The newest record is authoritative: never fall back to an older pass when
    # a later review or handover for the same head is invalid or incomplete.
    record = records[0]
    if not base_contains(record["base"], p["base"]["sha"]):
        return "pending", "Reviewed base is not contained in the current base", record
    # One shared supersession predicate for the armer, the merge gate and this
    # required policy: owner feedback, newer claims and newer non-passing
    # handovers all revoke the pass.
    if (review.review_superseded(p, comments, record["request"], record["claim"])
            or remediation_active(comments, p)):
        return "pending", "A newer independent review or handover superseded this pass", record
    timeout = arm_policy_escalation(comments, p, record, review.base_contains)
    if timeout and not policy_success(p):
        return "pending", "Policy publication wait exhausted; fresh review required", record
    context = review.review_context(p, issue, record["request"])
    if not review.context_matches(context, record["digest"]):
        return "pending", "Requirements or PR discussion changed since review", record
    record = review.rebind_context(record, context)
    latest = assessments.latest(comments, endpoint, claim=record["claim"])
    state = assessments.passing_state(latest, record, os.environ.get("CENTRAL_SHA", ""),
                                      assessments.review_policy())
    if state == "current":
        return "pass", "Independent bounded review passed on this head", record
    if state == "stale-policy":
        return "pending", "Central review policy changed; fresh independent review required", record
    return "pending", "Awaiting an independent bounded review pass on this head", record


def human_veto(p):
    """Outstanding human change request, matching the direct merge gate."""
    return review.human_review_decision(p) == "CHANGES_REQUESTED"


def policy_success(p):
    """The exact-head required context is already successful.

    Read only when a timeout receipt exists, so an ordinary review pass does
    not add a status read. A timeout receipt must not outlive the condition it
    reported.
    """
    row = trusted_status(p["head"]["sha"])
    return bool(row and row.get("state") == "success")


def holds(p, issue):
    reasons = []
    # Automation publishes AI pull requests as drafts, so draft state alone is
    # not a hold. An owner's own conversion to draft is.
    if review.owner_draft_hold(p):
        reasons.append("owner draft hold")
    if human_veto(p):
        reasons.append("outstanding human change request")
    for source, row in (("pull request", p), ("linked issue", issue)):
        labels = row.get("labels") or []
        if any(isinstance(label, dict) and (label.get("name") or "").lower() == "ai-no-merge"
               for label in labels):
            reasons.append(f"ai-no-merge label on {source}")
    return reasons


def direct_decision(p, comments):
    """The existing direct executor's AI-policy decision, for parity only."""
    if not status.candidate(p):
        return "not-applicable", "Direct executor is scoped to approved AI App pull requests"
    if os.environ.get("AUTO_MERGE_ENABLED") != "true":
        # The direct executor is retired and this caller has no auto-merge
        # input. Re-running its delivery gate here would invent an opt-in
        # requirement that the native auto-merge path does not have.
        return "not-applicable", ("The legacy direct executor is not configured on this "
                                  "caller; native auto-merge owns delivery")
    saved = {key: os.environ.get(key) for key in ("MERGE_RECOVERY", "REQUIRE_AUTO_MERGE")}
    try:
        engineering_state, _, record = status.engineering(p, comments)
        state, description = status.delivery(p, engineering_state, record)
        return state, f"direct delivery says {state}: {description}"
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        return "error", "direct gate could not revalidate: " + review.diagnostic(exc)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def parity(kind, shadow_state, direct_state):
    """Explain every disagreement; never claim parity without a reason."""
    if shadow_state == direct_state:
        return True, "Both checks report the same state."
    if direct_state == "not-applicable":
        return True, ("The legacy direct executor is not configured; native auto-merge "
                      "owns delivery and needs no opt-in.")
    if direct_state == "error":
        return True, "The direct gate could not revalidate its evidence and fails closed."
    if kind == "ai-valid" and shadow_state == "pending":
        return True, ("Shadow is waiting for head-bound review evidence; the direct gate also "
                      "requires human acceptance and explicit auto-merge.")
    if kind == "ai-valid" and shadow_state == "failure" and direct_state == "pending":
        return True, ("Shadow found an AI-policy hold or invalid evidence while the direct gate is "
                      "still waiting for its snapshot, checks or acceptance.")
    if kind == "ai-valid" and shadow_state == "success":
        return True, ("Shadow applies only the AI-policy contract; the direct gate still "
                      "enforces human acceptance, auto-merge opt-in and live holds before merging.")
    return False, "Disagreement is not explained by the shadow policy; inspect both checks."


def report_parity(p, decision, direct_state, direct_detail):
    explained, explanation = parity(decision.kind, decision.state, direct_state)
    row = {"pr": p.get("number"), "class": decision.kind, "shadow": decision.state,
           "direct": direct_state, "agree": decision.state == direct_state,
           "explained": explained, "explanation": explanation, "direct_detail": direct_detail}
    print("AI-policy parity: " + json.dumps(row, sort_keys=True))
    if not explained:
        print("::warning::AI-policy shadow and direct gate disagree without an explanation",
              file=sys.stderr)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as out:
            out.write(f"| #{p.get('number')} | `{decision.kind}` | {decision.state} | "
                      f"{direct_state} | {explanation} |\n")
    return row


def verify_source(environ=None):
    """Bind publication to the trusted, pinned Central revision."""
    environ = os.environ if environ is None else environ
    central = environ.get("CENTRAL_SHA") or ""
    repository = environ.get("GITHUB_REPOSITORY") or ""
    review.require(SHA.fullmatch(central), "Missing trusted Central revision")
    review.require(re.fullmatch(r"[\w.-]+/[\w.-]+", repository), "Invalid repository")
    # GITHUB_WORKFLOW_SHA is deliberately not consulted: in a called workflow
    # GitHub always sets it to the caller's workflow revision, which downstream
    # is the consumer's own SHA, never the trusted Central revision. The
    # publishing job checks out this reusable workflow at CENTRAL_SHA
    # (job.workflow_sha) and asserts the checkout matches it.
    return central


def shadow_enabled(environ=None):
    return (os.environ if environ is None else environ).get("AI_POLICY_SHADOW") == "true"


def publish(sha, state, description, creator=None):
    """Publish idempotently; an untrusted same-name context never satisfies it."""
    creator = creator or os.environ.get("AI_POLICY_STATUS_CREATOR", DEFAULT_STATUS_CREATOR)
    # GitHub stores the truncated description. Compare the same value, or a
    # long description republishes an identical status on every wake-up.
    description = description[:140]
    rows = [r for page in review.pages(f"{review.repo()}/commits/{sha}/statuses?per_page=100")
            for r in page]
    same = [r for r in rows if r.get("context") == CONTEXT]
    untrusted = []
    for row in same:
        actual = (row.get("creator") or {}).get("login")
        if actual != creator:
            untrusted.append(row)
            print(f"::warning::Ignoring untrusted {CONTEXT} status from {actual}; "
                  "source restriction must bind the required context to the publisher",
                  file=sys.stderr)
    latest = next((r for r in same if (r.get("creator") or {}).get("login") == creator), None)
    if (not untrusted and latest and latest.get("state") == state
            and latest.get("description") == description):
        return False
    review.gh(f"{review.repo()}/statuses/{sha}", "-X", "POST", "-f", "context=" + CONTEXT,
              "-f", "state=" + state, "-f", "description=" + description,
              "-f", "target_url=" + os.environ["GITHUB_SERVER_URL"] + "/"
              + os.environ["GITHUB_REPOSITORY"] + "/actions/runs/" + os.environ["GITHUB_RUN_ID"])
    return True


def contained_decision(p, decision, current):
    """A success is only truthful while the reviewed base stays contained.

    A racing force-push or base switch downgrades to pending; the next event or
    sweep re-evaluates instead of leaving an optimistic status.
    """
    if decision.state != "success":
        return decision
    record = decision.details.get("record") or {}
    live = current.get("base") or {}
    contained = False
    if record.get("base") and live.get("ref") == (p.get("base") or {}).get("ref"):
        try:
            contained = review.base_contains(record["base"], live.get("sha") or "")
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            contained = False
    if record.get("base") and not contained:
        return Decision(decision.kind, "pending",
                        "Reviewed base is not contained in the current base",
                        decision.details)
    return decision


def evaluate(p, expected_head=None):
    """Assess one live exact head without writing.

    Returns ``(decision, provenance, comments)`` or ``None`` when the live
    snapshot is no longer the one this run was keyed for. The event is only a
    wake-up: nothing here is decided from the event payload.
    """
    verify_source()
    if p.get("state") != "open" or p.get("merged"):
        # Discovery listed it while open; it closed before this matrix job.
        return None
    # The concurrency key is the discovered head: never publish a different
    # head under it, or the newer head's own job races this one in parallel.
    if expected_head and (p.get("head") or {}).get("sha") != expected_head:
        print(f"PR #{p['number']}: live head is not the discovered head; "
              "the newer head publishes its own decision")
        return None
    prov = provenance(p, os.environ["GITHUB_REPOSITORY"], os.environ["AUTOMATION_PR_AUTHOR"])
    comments = (comments_for(p) if prov["trusted_app"] and prov["ai_branch"] else [])
    decision = assess(p, comments)
    # Recheck the head before writing: a newer head needs its own status run.
    current = review.pr()
    if (current.get("state") != "open" or current.get("merged")
            or (current.get("head") or {}).get("sha") != p["head"]["sha"]):
        print(f"PR #{p['number']}: head moved before publication; the newer head "
              "publishes its own decision")
        return None
    return contained_decision(p, decision, current), prov, comments


def report_decision(p, decision):
    """Name the required context separately from this workflow's job result."""
    print(f"PR #{p['number']}: required context {CONTEXT} on head {p['head']['sha']} is "
          f"{decision.state} - {decision.description}; the workflow job result does not "
          "replace that context")


def recover(p, expected_head=None):
    """Republish a passing exact-head decision without repeating review.

    Same-head recovery reuses the one publisher and the already durable review
    evidence. It writes only ``success``: pending/failure publication stays with
    the normal policy flow, so recovery can never race it by downgrading a newer
    authoritative result. A changed head, genuine invalidation or owner hold is
    therefore never turned into success.
    """
    if not shadow_enabled():
        print("AI-policy recovery skipped: shadow publication is not enabled")
        return None
    if os.environ.get("SHARED_AI_HEAD") == "true":
        print(f"PR #{p['number']}: ordinary PR shares its head with an AI PR; "
              "the AI assessment is the authoritative publisher")
        return None
    result = evaluate(p, expected_head)
    if result is None:
        return None
    decision, _, _ = result
    if decision.state != "success":
        print(f"PR #{p['number']}: AI-policy recovery cannot publish "
              f"{decision.state}: {decision.description}")
        return decision
    publish(p["head"]["sha"], decision.state, decision.description)
    print(f"PR #{p['number']}: republished required context {CONTEXT} for "
          f"{p['head']['sha']} from existing valid evidence")
    return decision


def one(p, expected_head=None):
    if not shadow_enabled():
        return None
    if os.environ.get("SHARED_AI_HEAD") == "true":
        print(f"PR #{p['number']}: ordinary PR shares its head with an AI PR; "
              "the AI assessment is the authoritative publisher")
        return None
    result = evaluate(p, expected_head)
    if result is None:
        return None
    decision, prov, comments = result
    publish(p["head"]["sha"], decision.state, decision.description)
    report_decision(p, decision)
    if prov["trusted_app"] and prov["ai_branch"]:
        direct_state, direct_detail = direct_decision(p, comments)
    else:
        direct_state, direct_detail = "not-applicable", "No direct-gate decision for this class"
    report_parity(p, decision, direct_state, direct_detail)
    print(f"PR #{p['number']}: class={decision.kind}, state={decision.state}, "
          f"direct={direct_state}")
    return decision


def open_pulls():
    return [row for page in review.pages(f"{review.repo()}/pulls?state=open&per_page=100")
            for row in page]


def target_rows(rows, numbers=None):
    """Open pull requests to publish for, each keyed by its live exact head.

    Commit statuses are per SHA. When an ordinary PR shares a head with an AI
    PR, only the AI PR's assessment may publish so the required context keeps
    one authoritative decision. ``numbers`` limits the rows to the pull
    requests an event named; ``None`` is the full recovery sweep.
    """
    ai_heads = {(row.get("head") or {}).get("sha") for row in rows
                if ((row.get("head") or {}).get("ref") or "").startswith("ai/issue-")}
    items = {}
    for row in rows:
        number = row.get("number")
        if type(number) is not int or number <= 0:
            continue
        if numbers is not None and number not in numbers:
            continue
        head = row.get("head") or {}
        is_ai = (head.get("ref") or "").startswith("ai/issue-")
        items[number] = {"pr": number, "head": head.get("sha") or "",
                         "shared_ai": bool(head.get("sha") in ai_heads and not is_ai)}
    return [items[n] for n in sorted(items)]


def load_event():
    """Read the workflow event payload, or an empty mapping when unavailable."""
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.exists(path):
        return {}
    with open(path) as handle:
        return json.load(handle) or {}


def event_pr_number(event_name, event):
    """Pull request number a pull-request event names, or ``None``.

    This is target discovery only: every caller re-reads the live pull request
    and trusted evidence before publishing or dispatching, so an event never
    authorises a decision by itself.
    """
    issue = event.get("issue") or {}
    if event_name == "issue_comment":
        value = issue.get("number") if "pull_request" in issue else None
    elif event_name in ("pull_request_target", "pull_request_review",
                        "pull_request_review_comment"):
        value = (event.get("pull_request") or {}).get("number")
    elif event_name == "workflow_dispatch":
        value = (event.get("inputs") or {}).get("pr_number")
    else:
        value = None
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return int(value)
    return None


def event_numbers(event_name, event, rows):
    """Pull request numbers an event wakes, or ``None`` for the full sweep.

    The event is only a wake-up hint: the publisher always re-reads live state
    for the exact head. Unknown or non-PR events sweep every open pull request,
    which is also the missed-event recovery path.
    """
    if event_name == "workflow_run":
        # The run's head SHA identifies its open pull request; the associated
        # pull request list is not populated for every workflow.
        head = (event.get("workflow_run") or {}).get("head_sha")
        return {row["number"] for row in rows
                if head and ((row.get("head") or {}).get("sha")) == head}
    if event_name in ("pull_request_target", "pull_request_review",
                      "pull_request_review_comment", "issue_comment"):
        number = event_pr_number(event_name, event)
        return {number} if number is not None else set()
    if event_name == "issues":
        issue = event.get("issue") or {}
        number = issue.get("number")
        if type(number) is not int or number <= 0:
            return set()
        # An AI issue's delivery PR lives on ai/issue-<n>. Ordinary PRs do not
        # depend on issue state, and claim validity is re-read live.
        return {row["number"] for row in rows
                if ((row.get("head") or {}).get("ref") or "") == f"ai/issue-{number}"}
    if event_name == "workflow_dispatch":
        value = (event.get("inputs") or {}).get("pr_number")
        if value in (None, ""):
            return None  # No target: sweep every open pull request.
        number = event_pr_number(event_name, event)
        return {number} if number is not None else set()
    return None


def targets():
    """Publish targets for this event, for the matrix of exact-head jobs."""
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    event = load_event()
    rows = open_pulls()
    items = target_rows(rows, event_numbers(event_name, event, rows))
    value = json.dumps(items, separators=(",", ":"))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as out:
            out.write("prs=" + value + "\n")
    else:
        print(value)


def trusted_status(sha, creator=None):
    """Latest status for this context written by the trusted creator."""
    creator = creator or os.environ.get("AI_POLICY_STATUS_CREATOR", DEFAULT_STATUS_CREATOR)
    rows = [r for page in review.pages(f"{review.repo()}/commits/{sha}/statuses?per_page=100")
            for r in page]
    return next((r for r in rows if r.get("context") == CONTEXT
                 and (r.get("creator") or {}).get("login") == creator), None)


def context_state(sha, creator=None):
    """Latest trusted required-context result, for truthful diagnostics.

    A workflow job can succeed while this context is pending, missing or
    failed; callers must report this state instead of the job conclusion or
    GitHub's aggregate mergeability.
    """
    row = trusted_status(sha, creator)
    if row is None:
        return {"state": "missing", "description": "not published",
                "url": "", "created_at": ""}
    return {"state": row.get("state") or "unknown",
            "description": row.get("description") or "",
            "url": row.get("target_url") or "",
            "created_at": row.get("created_at") or ""}


def requeue_exhausted(depth, expected_head):
    """Record a stopped requeue chain instead of returning silently.

    The publish job treats a zero exit as success, so exhaustion must leave
    evidence: an explicit error, and a fail-closed pending diagnostic when the
    live head still has no trusted context. Never overwrite an existing
    trusted result and never write the head this run was already keyed for.
    """
    message = (f"AI-policy republish chain exhausted at hop {depth}/"
               f"{MAX_REQUEUE_DEPTH}; the live head still needs a trusted decision")
    p = review.pr()
    head = (p.get("head") or {}).get("sha") or ""
    if p.get("state") != "open" or p.get("merged") or not head:
        print(f"::warning::{message}: the pull request is no longer open")
        return False
    if expected_head and head == expected_head:
        print(f"::warning::{message}: the live head is the expected head")
        return False
    if trusted_status(head) is not None:
        print(f"::warning::{message}: {head} already has a trusted status")
        return False
    fallback(message)
    return False


def requeue(depth, expected_head):
    """Dispatch one bounded republish when the live head moved past this run.

    The event for the new head may be missed or still queued; a bounded
    requeue makes publication definitive instead of assuming a future wake.
    The dispatched run re-discovers live state, so it carries no authority.
    A burst can move the head again while a dispatched run is starting, so a
    small bounded chain of hops is allowed; ``depth`` stops it. Each hop still
    requires a live head with no trusted context. Exhausting the chain records
    an explicit diagnostic rather than a silent green no-op.
    """
    try:
        depth = int(depth or 0)
    except (TypeError, ValueError):
        print("::error::AI-policy requeue depth is malformed; refusing to dispatch",
              file=sys.stderr)
        return False
    if depth < 0:
        print("::error::AI-policy requeue depth is negative; refusing to dispatch",
              file=sys.stderr)
        return False
    if depth >= MAX_REQUEUE_DEPTH:
        return requeue_exhausted(depth, expected_head)
    p = review.pr()
    head = (p.get("head") or {}).get("sha") or ""
    if p.get("state") != "open" or p.get("merged") or not expected_head or head == expected_head:
        return False
    if trusted_status(head) is not None:
        print(f"No requeue: {head} already has a trusted AI-policy status")
        return False
    workflow = (os.environ.get("CALLER_WORKFLOW") or "").strip()
    review.require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", workflow)),
                   "Targeted requeue needs a caller workflow filename")
    branch = review.api(review.repo()).get("default_branch") or ""
    review.require(bool(branch), "Default branch unavailable for requeue")
    review.gh(f"{review.repo()}/actions/workflows/{workflow}/dispatches", "-X", "POST",
              "-f", "ref=" + branch,
              "-f", f"inputs[pr_number]={p['number']}",
              "-f", f"inputs[requeue_depth]={depth + 1}")
    print(f"Requeued AI-policy publication for PR #{p['number']} at {head} "
          f"(hop {depth + 1}/{MAX_REQUEUE_DEPTH})")
    return True


def wake():
    """Dispatch one targeted publication for the pull request this event names.

    The review chain executes on the default branch, so its run head is not the
    candidate head and a ``workflow_run`` wake cannot target the pull request.
    The dispatch is a wake-up, never an authorisation: the dispatched run
    re-discovers live state and re-evaluates trusted evidence under the
    publisher's exact-head concurrency key.
    """
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    number = event_pr_number(event_name, load_event())
    review.require(number is not None, "No pull request target for AI-policy wake-up")
    workflow = (os.environ.get("CALLER_WORKFLOW") or "").strip()
    review.require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", workflow)),
                   "Wake-up needs a caller workflow filename")
    branch = review.api(review.repo()).get("default_branch") or ""
    review.require(bool(branch), "Default branch unavailable for wake-up")
    review.gh(f"{review.repo()}/actions/workflows/{workflow}/dispatches", "-X", "POST",
              "-f", "ref=" + branch, "-f", f"inputs[pr_number]={number}")
    print(f"Dispatched AI-policy publication for PR #{number}")


def fallback(message, expected_head=None):
    """Publish an explicit pending diagnostic only when nothing is published.

    Called only after publication failed every retry. A required context that
    is missing blocks a merge just like a pending one, but a missing context
    gives the owner no evidence. Never overwrite an existing trusted result (a
    retry failure does not invalidate an earlier decision) and never write a
    head this run was not keyed for.
    """
    p = review.pr()
    head = (p.get("head") or {}).get("sha") or ""
    if p.get("state") != "open" or p.get("merged"):
        print("AI-policy fallback skipped: the pull request is no longer open")
        return False
    if expected_head and head != expected_head:
        print(f"AI-policy fallback skipped: head moved to {head}; "
              "the newer head publishes its own decision")
        return False
    if trusted_status(head) is not None:
        print("AI-policy fallback skipped: a trusted status already exists for this head")
        return False
    publish(head, "pending", message[:140])
    print(f"::error::AI-policy publication failed; published a pending diagnostic "
          f"for {head}: {message}")
    return True


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "publish"
    try:
        if command == "targets":
            targets()
        elif command == "report":
            print(json.dumps(assess(review.pr()).__dict__, sort_keys=True))
        elif command == "publish":
            one(review.pr(), os.environ.get("EXPECTED_HEAD") or None)
        elif command == "recover":
            # Same-head republication from already valid evidence; bounded by
            # the caller's durable recovery ledger.
            recover(review.pr(), os.environ.get("EXPECTED_HEAD") or None)
        elif command == "fallback":
            fallback(sys.argv[2] if len(sys.argv) > 2
                     else "AI-policy evaluation failed; see the workflow run",
                     os.environ.get("EXPECTED_HEAD") or None)
        elif command == "requeue":
            requeue(os.environ.get("REQUEUE_DEPTH"), os.environ.get("EXPECTED_HEAD"))
        elif command == "wake":
            wake()
        else:
            raise SystemExit(f"unknown command: {command}")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print("AI-policy shadow check failed:", review.diagnostic(exc), file=sys.stderr)
        sys.exit(1)
