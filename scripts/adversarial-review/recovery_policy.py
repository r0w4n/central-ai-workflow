"""Pure policy for trusted bounded-review recovery; no PR code is executed."""
import bisect
import hashlib
import re
from datetime import datetime, timezone

import assessments

SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
NUM = r"[1-9][0-9]*"
MAX_ATTEMPTS = 3
# Deterministic contract/schema failures do not become transient by retrying
# the same evidence. Transient execution failures keep the documented three.
# A scope (requirements + policy) is capped across every source revision so that
# cosmetic revisions cannot restart the budget indefinitely.
ATTEMPT_LIMITS = {"deterministic": 2, "transient": 3, "stale": 3, "unknown": 2}
MAX_SCOPE_ATTEMPTS = 6
GRACE_SECONDS = 900
RESERVATION = re.compile(rf"<!-- central-ai-chain-recovery run=({NUM}) attempt=({NUM}) head=({SHA}) base=({SHA})(?: signature=({DIGEST}) scope=({DIGEST}))? -->")
ESCALATION = re.compile(rf"<!-- central-ai-chain-recovery-escalated head=({SHA}) base=({SHA})(?: signature=({DIGEST}) scope=({DIGEST}) reason=([a-z-]+))? -->")
HANDOFF = re.compile(rf"<!-- central-ai-chain-handoff run={NUM} attempt={NUM} round=[1-3] head={SHA} base={SHA} -->")
REQUEST = re.compile(rf"<!-- central-ai-chain-review run=({NUM}) attempt={NUM} round=[1-3] head=({SHA}) base=({SHA}) -->")
CLAIM = re.compile(rf"<!-- central-ai-advisory-review comment=({NUM}) -->")
# The optional trailing fields scope an episode by lifecycle kind and, for a
# conflict, by the content identity of the exact conflict snapshot. Markers
# without them are CI episodes, including every marker written before the
# split, so existing state remains valid.
REMEDIATION = re.compile(rf"<!-- central-ai-remediation pr=({NUM}) episode=({SHA}) attempt=({NUM}) max=({NUM}) status=([a-z_-]+) run=({NUM}|0) head=({SHA})(?: kind=([a-z]+) identity=({DIGEST}))?(?: signature=({DIGEST}))?(?: signatures=([0-9a-f,]+))? -->")
HANDOVER_PENDING = re.compile(rf"<!-- central-ai-handover-pending head=({SHA}) base=({SHA}) request=({NUM}) claim=({NUM}) round=([1-3]) digest=({DIGEST})(?: merge=([01]))? -->")
REVIEW_READY = re.compile(rf"<!-- central-ai-review-ready head=({SHA}) base=({SHA}) round=([1-3]) digest=({DIGEST}) merge=([01]) -->")
IMPLEMENTATION_STATUS = re.compile(rf"<!-- central-ai-implementation issue=({NUM}) phase=([a-z-]+) attempt=({NUM}) max=({NUM}) head=([^ ]+) checkpoint=([^ ]+) run=({NUM}) -->")
CLARIFICATION = re.compile(rf"<!-- central-ai-owner-clarification head=({SHA}) base=({SHA}) -->")
CLAIM_HEAD = re.compile(rf"^Reviewed commit: `({SHA})`", re.M)
COMPLETED_REVIEW = re.compile(r"^### Independent AI review: (?:pass|changes_required)$", re.M)
PASSED_REVIEW = re.compile(r"^### Independent AI review: pass$", re.M)
TITLE = re.compile(r"^AI review PR #([1-9][0-9]*)(?: |$)")


def trusted(c, p):
    return ((c.get("user") or {}).get("login") == "github-actions[bot]"
            and (c.get("user") or {}).get("type") == "Bot"
            and c.get("issue_url") == f"https://api.github.com/repos/{p['base']['repo']['full_name']}/issues/{p['number']}")


def first(c):
    return (c.get("body") or "").split("\n", 1)[0]


def accepted_ids(rows):
    """Comment IDs of trusted accepted verdicts, in publication order.

    An accepted verdict closes the review episode that preceded it: a later
    failure starts a new episode instead of inheriting the exhausted state of
    the closed one. Comment IDs order publication durably.
    """
    return sorted(c["id"] for c in rows
                  if type(c.get("id")) is int and CLAIM.fullmatch(first(c))
                  and PASSED_REVIEW.search(c.get("body") or ""))


def episode(comment_id, accepted):
    """Number of accepted verdicts published before this comment."""
    return bisect.bisect_left(accepted, comment_id)


def clean(text):
    """Keep only bounded static policy text; never model prose."""
    return re.sub(r"[^A-Za-z0-9 _.,:;()\[\]/-]", "", text or "")[:200].strip()


def work_identity(tree, context, policy, legacy_policy=None, legacy_policies=None):
    """Stable identity of the reviewed work, independent of the base commit.

    The signature changes only when the reviewed source, the owner
    requirements or the review policy changes. A base advance, an empty
    revision or a duplicate event cannot reset the durable budget. When a
    verified policy identity replaces the raw Central SHA, the previous
    SHA-scoped budget remains attributable through every policy value recorded
    in trusted history. A single deployment cannot know the policy that wrote
    an older marker, so callers pass all candidates rather than only the
    current SHA.
    """
    if not (re.fullmatch(rf"(?:{SHA}|{DIGEST})", tree or "") and re.fullmatch(DIGEST, context or "")
            and re.fullmatch(rf"(?:{SHA}|{DIGEST})", policy or "")):
        return None
    signature = hashlib.sha256(("v1\0" + tree + "\0" + context + "\0" + policy).encode()).hexdigest()
    scope = hashlib.sha256(("v1\0" + context + "\0" + policy).encode()).hexdigest()
    work = {"signature": signature, "scope": scope}
    candidates = []
    for candidate in ([legacy_policy] if legacy_policy else []) + list(legacy_policies or []):
        if (candidate and candidate != policy and candidate not in candidates
                and re.fullmatch(rf"(?:{SHA}|{DIGEST})", candidate)):
            candidates.append(candidate)
    legacy = []
    for candidate in candidates:
        previous = work_identity(tree, context, candidate)
        if previous and {"signature": previous["signature"],
                         "scope": previous["scope"]} not in legacy:
            legacy.append({"signature": previous["signature"], "scope": previous["scope"]})
    if legacy:
        work["legacy"] = legacy
        # The singular fields keep existing marker and evidence consumers
        # working; budget and decide consult every legacy pair.
        work["legacy_signature"], work["legacy_scope"] = legacy[0]["signature"], legacy[0]["scope"]
    return work


def legacy_pairs(work):
    """(signature, scope) pairs from policies that preceded the current one."""
    work = work or {}
    pairs = {(row.get("signature"), row.get("scope"))
             for row in work.get("legacy", []) if isinstance(row, dict)}
    pairs.add((work.get("legacy_signature"), work.get("legacy_scope")))
    return {(signature, scope) for signature, scope in pairs if signature and scope}


def signatures(work):
    values = {(work or {}).get("signature"), (work or {}).get("legacy_signature")}
    values |= {row.get("signature") for row in (work or {}).get("legacy", [])
               if isinstance(row, dict)}
    return {value for value in values if value}


def scopes(work):
    values = {(work or {}).get("scope"), (work or {}).get("legacy_scope")}
    values |= {row.get("scope") for row in (work or {}).get("legacy", [])
               if isinstance(row, dict)}
    return {value for value in values if value}


FAILURE_LINE = re.compile(r"^Review validation failed at ([^.\n]{1,300})", re.M)


def failure(comments, p):
    """Classify the latest trusted review outcome from its immutable claim.

    Only marker lines and static policy diagnostics are read; model prose is
    never parsed or republished.
    """
    claims = [c for c in comments if trusted(c, p) and type(c.get("id")) is int
              and re.fullmatch(r"<!-- central-ai-advisory-review comment=[1-9][0-9]* -->", first(c))]
    for c in sorted(claims, key=lambda row: row["id"], reverse=True):
        body = c.get("body") or ""
        evidence = c.get("html_url") if isinstance(c.get("html_url"), str) else ""
        if COMPLETED_REVIEW.search(body):
            # A completed verdict ends the failure episode it belongs to. An
            # older failed attempt must not describe a later accepted review.
            return None
        if "\n### Independent AI review: timed out" in body:
            return {"class": "transient", "stage": "review execution",
                    "detail": "timeout", "evidence": evidence}
        match = FAILURE_LINE.search(body)
        if match:
            stage, _, detail = match.group(1).partition(": ")
            raw = match.group(1)
            transient = re.search(r"timed out|timeout|rate limit|429|50[0234]|connection|temporar",
                                  raw, re.I)
            return {"class": "transient" if transient else "deterministic",
                    "stage": clean(stage) or "review validation",
                    "detail": clean(detail) or "invalid review evidence",
                    "evidence": evidence}
        if "\n### Independent AI review: stale" in body:
            return {"class": "stale", "stage": "snapshot",
                    "detail": "PR changed during review", "evidence": evidence}
        if "\n### Independent AI review: incomplete" in body:
            return {"class": "unknown", "stage": "review execution",
                    "detail": "workflow failed before a verdict", "evidence": evidence}
    return None


def attempt_limit(info):
    return ATTEMPT_LIMITS.get((info or {}).get("class"), MAX_ATTEMPTS)


def eligible(p, repo, base, author):
    return (p.get("state") == "open" and not p.get("merged")
            and (p.get("user") or {}).get("login") == author
            and p["base"]["ref"] == base
            and (p["head"].get("repo") or {}).get("full_name") == repo
            and re.fullmatch(r"ai/issue-[1-9][0-9]*", p["head"]["ref"]) is not None
            and re.fullmatch(SHA, p["head"]["sha"]) is not None
            and re.fullmatch(SHA, p["base"]["sha"]) is not None
            and ("<!-- central-ai-generated-pr -->" in (p.get("body") or "")
                 or re.search(r"Created automatically by OpenCode from issue #[0-9]+", p.get("body") or "") is not None))


def checkpoint_recovered(p, comments):
    body = p.get("body") or ""
    if "<!-- central-ai-implementation-pending -->" in body:
        # The early draft PR exists before the agent starts. Only the trusted
        # implementation status can release review; a passing CI run on the
        # initial or checkpoint head is not evidence of a complete change.
        phases = [(c["id"], m) for c in comments
                  if trusted(c, p) and type(c.get("id")) is int
                  and (m := IMPLEMENTATION_STATUS.fullmatch(first(c)))
                  and int(m[1]) == p["number"]]
        if not phases:
            return False
        latest = max(phases, key=lambda row: row[0])[1]
        if latest[2] != "completed" or latest[5] != p["head"]["sha"]:
            return False
        # A trusted completed implementation supersedes an older checkpoint
        # marker that may still be present for a legacy PR.
        return True
    if "<!-- central-ai-checkpoint-pending -->" not in body and "**Incomplete recovery checkpoint.**" not in body:
        return True
    # A later exact-snapshot passing claim supersedes the historical draft
    # notice even when an older remediation status was left in_progress.
    if pending_handover(p, comments) is not None:
        return True
    # The original checkpoint marker is historical. A trusted completed
    # remediation clears the initial incomplete state for this PR.
    statuses = [(c["id"], m) for c in comments
                if (m := REMEDIATION.fullmatch(first(c))) and trusted(c, p)
                and int(m[1]) == p["number"] and type(c.get("id")) is int]
    if not statuses:
        return False
    m = max(statuses, key=lambda row: row[0])[1]
    # A successful repair clears the historical checkpoint condition for this
    # PR. Later trusted branch synchronization creates a new head, which must
    # receive fresh CI and review but is not an incomplete checkpoint again.
    return m[5] == "ready-for-review"


def pending_handover(p, comments):
    """Return a trusted final status or atomic passing claim for this snapshot."""
    records = []
    for c in comments:
        if (not trusted(c, p) or type(c.get("id")) is not int or c["id"] <= 0
                or not c.get("created_at") or c.get("created_at") != c.get("updated_at")):
            continue
        lines = (c.get("body") or "").splitlines()
        if len(lines) < 2 or not re.fullmatch(rf"<!-- central-ai-chain-status run={NUM} -->", lines[0]):
            continue
        m = HANDOVER_PENDING.fullmatch(lines[1])
        if m and m[1] == p["head"]["sha"] and m[2] == p["base"]["sha"]:
            records.append((c["id"], {"head": m[1], "base": m[2], "request": m[3], "claim": m[4],
                                     "round": m[5], "digest": m[6], "merge": m[7] or "0"}))
    for c in comments:
        if not trusted(c, p):
            continue
        claim = CLAIM.fullmatch(first(c))
        lines = (c.get("body") or "").splitlines()
        if not claim or not lines or not lines[-1]:
            continue
        m = REVIEW_READY.fullmatch(lines[-1])
        if (m and type(c.get("id")) is int and c["id"] > 0
                and m[1] == p["head"]["sha"] and m[2] == p["base"]["sha"]
                and (c.get("body") or "").startswith(first(c) + "\n### Independent AI review: pass\n")
                and "\n```text\nCoverage:" in (c.get("body") or "")):
            records.append((c["id"], {"head": m[1], "base": m[2], "request": claim[1],
                                     "claim": str(c["id"]), "round": m[3],
                                     "digest": m[4], "merge": m[5]}))
    return max(records, key=lambda row: row[0])[1] if records else None


def assessment_state(p, comments, record, current_policy, *, historical=False,
                     current_identity=None):
    """Historical lookup is only for detecting stale obligations, never delivery."""
    endpoint = f"https://api.github.com/repos/{p['base']['repo']['full_name']}/issues/{p['number']}"
    latest = (assessments.latest(comments, endpoint, claim=record["claim"]) if historical
              else assessments.latest(comments, endpoint))
    return assessments.passing_state(latest, record, current_policy, current_identity)


def verify_origin(p, event, env, reservation):
    """The dispatch must be issued by Actions on the trusted default branch,
    with an immutable, same-PR reservation. Later rounds can change head."""
    inputs = event.get("inputs") or {}
    sender = event.get("sender") or {}
    repo = env.get("GITHUB_REPOSITORY") or env.get("REPOSITORY")
    base = env.get("APPROVED_BASE") or env.get("APPROVED_BASE_BRANCH")
    author = env.get("AUTOMATION_PR_AUTHOR") or env.get("EXPECTED_PR_AUTHOR")
    n = str(p["number"])
    match = RESERVATION.fullmatch(first(reservation or {}))
    ok = (eligible(p, repo, base, author) and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
          and env.get("GITHUB_REF") == f"refs/heads/{base}"
          and env.get("GITHUB_RUN_ATTEMPT") == "1"
          and sender.get("login") == "github-actions[bot]" and sender.get("type") == "Bot"
          and inputs.get("pr_number") == n and match is not None
          and trusted(reservation, p)
          and bool(reservation.get("created_at"))
          and reservation.get("created_at") == reservation.get("updated_at")
          and str(reservation.get("id")) == inputs.get("reservation_id")
          and match[3] == inputs.get("expected_head") and match[4] == inputs.get("expected_base"))
    if not ok:
        raise ValueError("Invalid trusted recovery origin")


def reservation_consumed(comments, p, reservation_id):
    return any(trusted(c, p) and re.fullmatch(
        rf"<!-- central-ai-chain-recovery-start reservation={re.escape(reservation_id)} run={NUM} -->", first(c))
        for c in comments)


def clarification_terminal(rows, head):
    """An unresolved owner question is terminal for this source.

    A later completed review of the same head supersedes it; an older
    clarification for another head is irrelevant. Incomplete retries without a
    question do not silently clear a still-unanswered clarification.
    """
    claims = [c for c in rows
              if re.fullmatch(r"<!-- central-ai-advisory-review comment=[1-9][0-9]* -->", first(c))]
    for c in sorted(claims, key=lambda row: row["id"], reverse=True):
        body = c.get("body") or ""
        reviewed = CLAIM_HEAD.search(body)
        if not reviewed or reviewed[1] != head:
            continue
        if CLARIFICATION.search(body):
            return True
        if COMPLETED_REVIEW.search(body) and "\n```text\nCoverage:" in body:
            return False
    return False


def terminal_evidence(comments, p, current_policy=None, current_identity=None):
    """Never automatically repeat a chain with a published verdict for this
    snapshot, or any revision handoff (which may already have pushed)."""
    rows = [c for c in comments if trusted(c, p)]
    head, base = p["head"]["sha"], p["base"]["sha"]
    # A clarification question is terminal for this source, not for a moving
    # base: republishing the same question after a base advance is noise.
    if clarification_terminal(rows, head):
        return "owner-clarification"
    # Only a matching parsed assessment proves this specific invalidation.
    record = pending_handover(p, rows) if current_policy else None
    stale_claim = (int(record["claim"]) if record and
                   assessment_state(p, rows, record, current_policy, historical=True,
                                    current_identity=current_identity) == "stale-policy" else 0)
    # An unfinished handoff may have pushed, even if its original snapshot is
    # old. Reconcile it before replay. Completed handoffs only cover their own
    # snapshot; they cannot suppress review after subsequent commits.
    finished = {m[1] for c in rows if (m := re.fullmatch(
        r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->", first(c)))}
    handoffs = [c for c in rows if HANDOFF.fullmatch(first(c))]
    if any(re.search(r"run=([0-9]+)", first(c))[1] not in finished for c in handoffs):
        return "revision-handoff"
    if any(first(c).endswith(f"head={head} base={base} -->")
           and (not stale_claim or c.get("id", stale_claim) >= stale_claim) for c in handoffs):
        return "revision-handoff"
    ids = {str(c["id"]) for c in rows
           if (m := REQUEST.fullmatch(first(c))) and m[2] == head and m[3] == base}
    for c in rows:
        m = CLAIM.fullmatch(first(c))
        if not m or m[1] not in ids:
            continue
        if stale_claim and type(c.get("id")) is int and c["id"] <= stale_claim:
            continue
        body = c.get("body") or ""
        # An incomplete worker result is not a code verdict. A fresh read-only
        # worker may safely retry it within the existing reservation budget.
        if re.search(r"^### Independent AI review: (?:pass|changes_required)$", body, re.M) and "\n```text\nCoverage:" in body:
            lines = body.splitlines()
            ready = REVIEW_READY.fullmatch(lines[-1]) if lines else None
            if (ready and ready[1] == head and ready[2] == base and ready[5] == "0"
                    and len(lines) >= 2 and lines[-2] == "<!-- central-ai-human-acceptance-required -->"
                    and body.startswith(first(c) + "\n### Independent AI review: pass\n")):
                return "awaiting-human-acceptance"
            return "verdict"
    return ""


def active_for(runs, p):
    for r in runs:
        if r.get("status") == "completed":
            continue
        if r.get("event") == "pull_request_target":
            if r.get("head_branch") == p["head"]["ref"]:
                return True
            continue
        m = TITLE.match(r.get("display_title") or "")
        # Pre-upgrade or unknown manual run: defer instead of guessing its PR.
        if not m or int(m[1]) == p["number"]:
            return True
    return False


def age_seconds(comment, now):
    stamp = comment.get("created_at") or comment.get("updated_at")
    if not stamp or now is None:
        return 0
    return (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()


def remediation_active(comments, p, now=None, stale_seconds=7200):
    """A CI or conflict-remediation worker currently owns the branch for this PR.

    Both lifecycles share the branch queue but keep separate sticky records, so
    any fresh active record owns it; only the newest record would miss the
    other lifecycle's still-running worker.
    """
    rows = [c for c in comments if trusted(c, p)]
    for c in rows:
        m = REMEDIATION.fullmatch(first(c))
        if (m and int(m[1]) == p["number"] and m[5] in ("in_progress", "ci-retry")
                and age_seconds(c, now) < stale_seconds):
            return True
    return False


def review_claim_active(comments, p, now=None, stale_seconds=5400):
    """A read-only independent review is producing a verdict for this PR."""
    rows = [c for c in comments if trusted(c, p)]
    claims = [c for c in rows if re.fullmatch(
        r"<!-- central-ai-advisory-review comment=[1-9][0-9]* -->", first(c))]
    if not claims:
        return False
    c = max(claims, key=lambda row: row["id"])
    return ("\n### Independent AI review: in progress" in (c.get("body") or "")
            and age_seconds(c, now) < stale_seconds)


def handoff_run_ids(comments, p):
    """Run IDs of trusted revision handoffs without a terminal chain record."""
    rows = [c for c in comments if trusted(c, p)]
    finished = {m[1] for c in rows if (m := re.fullmatch(
        r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->", first(c)))}
    return {re.search(r"run=([0-9]+)", first(c))[1] for c in rows
            if HANDOFF.fullmatch(first(c))} - finished


def budget(comments, p, work):
    """Durable attempts for the current episode and the requirements/policy scope.

    ``used`` counts only reservations made after the latest accepted verdict,
    so an accepted review closes its failed episode even when handover or merge
    is deferred. ``total`` keeps counting every episode in the scope: base
    churn or empty revisions cannot reset the global safety limit.
    """
    rows = [c for c in comments if trusted(c, p)]
    signature = work.get("signature") if work else ""
    scope = work.get("scope") if work else ""
    head, base = p["head"]["sha"], p["base"]["sha"]
    accepted = accepted_ids(rows)
    attempts = {}
    for c in rows:
        m = RESERVATION.fullmatch(first(c))
        if not m:
            continue
        marker_signature, marker_scope = m[5], m[6]
        if scope:
            if marker_scope == scope:
                key = marker_signature
            elif (marker_signature, marker_scope) in legacy_pairs(work):
                # The same work recorded under any policy value recovered from
                # trusted history keeps its durable budget across deployments.
                key = signature
            elif not marker_scope and m[3] == head and m[4] == base:
                # A pre-upgrade reservation for this exact snapshot belongs to
                # the current work state; it cannot be attributed more widely.
                key = signature
            else:
                continue
        else:
            if m[3] != head or m[4] != base:
                continue
            key = "snapshot"
        group = (episode(c["id"], accepted), key)
        attempts[group] = max(attempts.get(group, 0), int(m[2]))
    info = failure(rows, p)
    current = (len(accepted), signature if scope else "snapshot")
    return {"used": attempts.get(current, 0), "total": sum(attempts.values()),
            "limit": attempt_limit(info), "failure": info}


def exhaustion_reason(state):
    """Why the durable budget stopped: the scope safety cap or this episode."""
    if state["total"] >= MAX_SCOPE_ATTEMPTS:
        return "scope"
    if state["used"] >= state["limit"]:
        return "signature"
    return "signature"


NEXT_STEP = {
    "deterministic": "Inspect the linked review run; the reviewer rejected its own evidence. Correct the review input or workflow, then post /ai review.",
    "transient": "Retry after the provider or API recovers; post /ai review to retry now.",
    "stale": "The PR changed during review; push the next change or post /ai review.",
    "unknown": "Inspect the linked run for the failure; post /ai review after correcting it.",
}


def escalation(head, base, work, state, reason, abandoned=False):
    """One specific terminal record; later events cannot revive it silently."""
    signature = work["signature"] if work else ""
    scope = work["scope"] if work else ""
    suffix = f" signature={signature} scope={scope} reason={reason}" if work else ""
    marker = f"<!-- central-ai-chain-recovery-escalated head={head} base={base}{suffix} -->"
    if abandoned:
        detail = ("The revision workflow completed without a final outcome on this head. "
                  "Replaying the coding handoff is unsafe.")
        stage, kind, evidence = "revision handoff", "handoff", ""
        next_step = ("Inspect the revision run and checkpoint. If its work is complete, push a "
                     "new commit or post /ai review; otherwise resume the revision.")
    else:
        info = state["failure"] or {}
        stage = info.get("stage") or "review recovery"
        kind = info.get("class") or "unknown"
        evidence = info.get("evidence") or ""
        detail = info.get("detail") or "no completed review verdict"
        next_step = NEXT_STEP.get(kind, NEXT_STEP["unknown"])
    if abandoned:
        stopped = (f"Automatic recovery stopped on an ambiguous revision handoff; "
                   f"{state['total']} automatic attempt(s) for this requirements and policy scope.")
    elif reason == "scope":
        stopped = (f"Automatic recovery stopped by the requirements and policy scope "
                   f"safety limit after {state['total']} automatic attempt(s) across all review episodes.")
    else:
        stopped = (f"Automatic recovery stopped for this review episode after "
                   f"{state['used']} of {state['limit']} attempt(s); "
                   f"{state['total']} automatic attempt(s) for this requirements and policy scope.")
    limit = ("ambiguous revision handoff" if abandoned else
             "requirements and policy scope safety cap" if reason == "scope" else
             "review episode attempt limit")
    lines = [
        marker,
        "### AI review recovery: owner attention required",
        "",
        stopped,
        f"- Stage: {stage}",
        f"- Failure class: {kind}",
        f"- Last evidence: {detail}",
        f"- Limit reached: {limit}",
    ]
    if evidence.startswith("https://github.com/"):
        lines.append(f"- Evidence: {evidence}")
    if work:
        lines.append(f"- Work state: `{signature[:12]}` (PR source, requirements and policy)")
    lines += [
        f"- Smallest next step: {next_step}",
        "",
        f"The PR was not merged. No further automatic review starts for "
        f"{'this requirements and policy scope' if reason == 'scope' else 'this work state'} "
        "until it changes or an accepted verdict closes this episode. "
        "Change the source or issue contract, or post `/ai review` to retry explicitly.",
    ]
    return "\n".join(lines)


def decide(p, comments, runs, now, handoff_runs=None, work=None, current_policy=None,
           current_identity=None):
    if active_for(runs, p):
        return "active", 0
    head, base = p["head"]["sha"], p["base"]["sha"]
    signature = work.get("signature") if work else ""
    scope = work.get("scope") if work else ""
    rows = [c for c in comments if trusted(c, p)]
    accepted = accepted_ids(rows)
    current_episode = len(accepted)
    for c in rows:
        m = ESCALATION.fullmatch(first(c))
        if not m:
            continue
        # The scope safety stop and an ambiguous coding handoff are terminal
        # regardless of later review activity. A work-state escalation is
        # revalidated against the live budget below: an accepted verdict closes
        # its episode, so the cached stop must not outlive the exhausted state.
        if m[5] == "scope":
            if work and scope and m[4] in scopes(work):
                return "escalated", 0
        elif m[5] == "handoff":
            if work and signature and m[3] in signatures(work):
                return "escalated", 0
        elif not m[3] and m.groups()[:2] == (head, base):
            return "escalated", 0
    terminal = terminal_evidence(rows, p, current_policy, current_identity)
    if terminal:
        # A handoff without a final outcome is ambiguous, never replay it.
        if terminal == "revision-handoff":
            pending = handoff_run_ids(rows, p)
            if pending:
                # An absent/failed API read is ambiguous. A still-running
                # chain must never be declared abandoned.
                if handoff_runs is None or any(r not in handoff_runs for r in pending):
                    return "grace", 0
                if any(handoff_runs[r].get("status") != "completed" for r in pending):
                    return "active", 0
                handoffs = [c for c in rows if HANDOFF.fullmatch(first(c)) and
                            re.search(r"run=([0-9]+)", first(c))[1] in pending]
                latest = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c in handoffs)
                if (now - latest).total_seconds() < GRACE_SECONDS:
                    return "grace", 0
                # A completed/interrupted chain may have pushed. A changed
                # head can receive fresh exact-head review; replaying the old
                # coding handoff would be unsafe.
                if any(first(c).endswith(f"head={head} base={base} -->") for c in handoffs):
                    return "abandoned-handoff", 0
            else:
                return terminal, 0
        else:
            return terminal, 0
    current = []
    for c in rows:
        m = RESERVATION.fullmatch(first(c))
        if not m:
            continue
        # A reservation from a closed episode cannot keep a fresh episode in
        # its visibility grace period.
        if episode(c["id"], accepted) != current_episode:
            continue
        if work:
            if m[5] in signatures(work) or (not m[5] and m[3] == head and m[4] == base):
                current.append(c)
        elif m[3] == head and m[4] == base:
            current.append(c)
    if current:
        latest = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c in current)
        if (now - latest).total_seconds() < GRACE_SECONDS:
            return "grace", 0
    state = budget(rows, p, work)
    exhausted = ((state["used"] >= state["limit"] or state["total"] >= MAX_SCOPE_ATTEMPTS)
                 if work else state["used"] >= MAX_ATTEMPTS)
    if (exhausted and work and signature and exhaustion_reason(state) == "signature"
            and any((m := ESCALATION.fullmatch(first(c))) and m[5] == "signature"
                    and m[3] in signatures(work) for c in rows)):
        return "escalated", 0
    if exhausted:
        return "exhausted", state["used"]
    return "dispatch", state["used"] + 1
