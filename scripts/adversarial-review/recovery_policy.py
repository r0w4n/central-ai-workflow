"""Pure policy for trusted bounded-review recovery; no PR code is executed."""
import bisect
import hashlib
import json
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
# Hosted acceptance evidence is bounded separately from the review episode: one
# trusted receipt may wake exactly one re-evaluation of the exact snapshot.
MAX_VERIFICATION_ATTEMPTS = 3
# A published obligation that receives no trusted receipt inside this window
# becomes one accurate capability escalation instead of waiting forever.
VERIFICATION_WAIT_SECONDS = 24 * 60 * 60
GRACE_SECONDS = 900
RESERVATION = re.compile(rf"<!-- central-ai-chain-recovery run=({NUM}) attempt=({NUM}) head=({SHA}) base=({SHA})(?: signature=({DIGEST}) scope=({DIGEST}))? -->")
ESCALATION = re.compile(rf"<!-- central-ai-chain-recovery-escalated head=({SHA}) base=({SHA})(?: signature=({DIGEST}) scope=({DIGEST}) reason=([a-z-]+))? -->")
ARM_POLICY_ESCALATION = re.compile(rf"<!-- central-ai-auto-merge-policy-escalated head=({SHA}) base=({SHA}) claim=({NUM}) -->")
# One bounded same-head AI-policy recovery attempt. The durable comment is the
# ledger entry, so a restart or a duplicate event can neither reset nor multiply
# the bound. Recovery only republishes already-valid evidence; it never reviews.
POLICY_RECOVERY = re.compile(
    rf"<!-- central-ai-auto-merge-policy-recovery head=({SHA}) base=({SHA}) "
    rf"claim=({NUM}) attempt=({NUM}) outcome=([a-z-]+) -->")
HANDOFF = re.compile(rf"<!-- central-ai-chain-handoff run={NUM} attempt={NUM} round=[1-3] head=({SHA}) base=({SHA}) -->")
# The revision worker's durable status. A failed status can carry the exact
# validation sub-check that rejected an otherwise well-formed handoff (#575).
REVISION_STATUS = re.compile(
    rf"<!-- central-ai-revision comment=({NUM}) status=([a-z-]+) run=({NUM}) -->")
HANDOFF_REJECTED = re.compile(r"^review handoff rejected: (.+)$", re.M)
# The validator's full diagnostic, when the trusted status carries it: the
# sub-check plus the expected and actual values that disagreed. Keeping them
# intact is what makes the next attempt and the final escalation specific
# instead of an opaque aggregate failure (#575).
HANDOFF_REJECTED_DETAIL = re.compile(
    r"^review handoff rejected: (?P<check>[A-Za-z0-9_.:-]+)"
    r"(?: expected=(?P<expected>.*?) actual=(?P<actual>.*))?$", re.M)
SCOPE_REJECTED = re.compile(r"^(Trusted scope validation rejected[^\n]*)$", re.M)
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
# A trusted hosted-verification receipt and the deduplicated obligation that
# requests it. The receipt names only validated identities: it is evidence that
# a scenario ran, never a merge or pass authorisation of its own.
EVIDENCE_RECEIPT = re.compile(
    rf"<!-- central-ai-verification-evidence obligation=({DIGEST}) "
    rf"scenario=([a-z0-9][a-z0-9-]{{0,63}}) result=(passed|failed|partial) "
    rf"head=({SHA}) base=({SHA}) run=({NUM}) -->")
VERIFICATION_OBLIGATION = re.compile(
    rf"<!-- central-ai-verification-obligation pr=({NUM}) obligation=({DIGEST}) "
    rf"head=({SHA}) base=({SHA}) signature=({DIGEST}|none) "
    rf"criteria=((?:AC-[0-9a-f]{{12}})(?:,AC-[0-9a-f]{{12}})*|none) -->")
VERIFICATION_BLOCKED = re.compile(
    rf"<!-- central-ai-verification-blocked pr=({NUM}) obligation=({DIGEST}) "
    rf"head=({SHA}) base=({SHA}) signature=({DIGEST}|none) reason=([a-z-]+) -->")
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


def trusted_prefix(body):
    """Claim text written by trusted publication, before the rendered review.

    The rendered review is inside a fenced block and may contain model-authored
    lookalike headings. Only the prefix is authority for verdict identity.
    """
    return (body or "").split("\n```text\n", 1)[0]


def accepted_ids(rows):
    """Comment IDs of trusted accepted verdicts, in publication order.

    An accepted verdict closes the review episode that preceded it: a later
    failure starts a new episode instead of inheriting the exhausted state of
    the closed one. Comment IDs order publication durably.
    """
    return sorted(c["id"] for c in rows
                  if type(c.get("id")) is int and CLAIM.fullmatch(first(c))
                  and PASSED_REVIEW.search(trusted_prefix(c.get("body"))))


def episode(comment_id, accepted):
    """Number of accepted verdicts published before this comment."""
    return bisect.bisect_left(accepted, comment_id)


def clean(text):
    """Keep only bounded static policy text; never model prose."""
    return re.sub(r"[^A-Za-z0-9 _.,:;()\[\]/-]", "", text or "")[:200].strip()


def bounded_detail(text, limit=500):
    """One line of trusted diagnostic text, bounded and control-free."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text or "").strip()[:limit]


def order(c):
    """Durable order of a comment's current state, not of its creation.

    Status comments are reused and PATCHed in place (``revision-status.sh``,
    ``remediation-status.sh``), so an immutable comment id records only when
    the comment was first created. The latest ``updated_at`` is the order of
    the state it now carries; the id breaks exact ties deterministically.
    """
    stamp = c.get("updated_at") or c.get("created_at")
    when = 0.0
    if isinstance(stamp, str) and stamp:
        try:
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            when = 0.0
    cid = c.get("id")
    return (when, cid if type(cid) is int else 0)


def diagnosis_rejection(body):
    """The static scope rejection inside a status's trusted Diagnosis section.

    A remediation status also republishes model-authored findings under a
    later heading (``Agent findings (no patch published)``). Scanning the whole
    body would let agent prose impersonate the trusted policy line and be
    injected into the next handoff and the owner escalation (#575). Only the
    first Diagnosis section is read: the next heading ends it, so agent text
    cannot re-open it.
    """
    in_diagnosis = False
    for line in (body or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            if in_diagnosis:
                break
            in_diagnosis = stripped.lstrip("#").strip().lower().startswith("diagnosis")
            continue
        if not in_diagnosis:
            continue
        match = SCOPE_REJECTED.match(stripped)
        if match:
            return match
    return None


def revision_rejection(comments, p):
    """The newest trusted mechanism rejection and its named reason, if any.

    A revision can fail after a perfectly well-formed handoff was published:
    the handoff gate then names the exact sub-check (provenance, reservation,
    base containment, ...) and the revision status records that reason. That
    named rejection is feedback for the next bounded review, not a terminal
    owner gate (#575).

    The remediation scope gate records its rejection in the separate
    ``central-ai-remediation`` status, not in a revision status. It is consumed
    here as well so the offending paths reach the next revision context
    instead of dying with the escalated remediation (#575).
    """
    rows = [c for c in comments or []
            if trusted(c, p) and type(c.get("id")) is int]
    candidates = []
    revisions = [c for c in rows if REVISION_STATUS.fullmatch(first(c))]
    if revisions:
        status = max(revisions, key=order)
        match = REVISION_STATUS.fullmatch(first(status))
        if match[2] == "failed":
            body = status.get("body") or ""
            handoff = HANDOFF_REJECTED.search(body)
            scope = SCOPE_REJECTED.search(body)
            if handoff or scope:
                candidates.append({"status": status, "rejected": handoff or scope,
                                   "handoff": handoff, "scope": not handoff,
                                   "comment": int(match[1])})
    # Only the current head's remediation describes this candidate; an older
    # escalation on a superseded head is not feedback for the live retry.
    remediations = [c for c in rows
                    if (m := REMEDIATION.fullmatch(first(c)))
                    and m[1] == str(p["number"])
                    and m[5] in ("escalated", "failed")
                    and m[7] == p["head"]["sha"]]
    if remediations:
        status = max(remediations, key=order)
        scope = diagnosis_rejection(status.get("body") or "")
        if scope:
            candidates.append({"status": status, "rejected": scope,
                               "handoff": None, "scope": True, "comment": 0})
    if not candidates:
        return None
    chosen = max(candidates, key=lambda row: order(row["status"]))
    status = chosen["status"]
    # A newer handoff is a fresh, narrower candidate: the old rejection has
    # already served as feedback and must not keep tainting the retry. The
    # reused status is ordered by its latest update, not by the id it was
    # created with, so a rejection PATCHed after the handoff still counts.
    if any(order(c) > order(status) and HANDOFF.fullmatch(first(c)) for c in rows):
        return None
    # Preserve the complete trusted rejection instead of clean()'s 200-char
    # static-text bound: a scope rejection can enumerate the offending paths
    # and expected/actual values, and that exact text is the only feedback the
    # next candidate receives (#575).
    reason = bounded_detail(chosen["rejected"][1], 700) or "unnamed rejection"
    detail = (HANDOFF_REJECTED_DETAIL.search(status.get("body") or "")
              if chosen["handoff"] else None)
    check = re.match(r"[A-Za-z0-9_.:-]+", reason)
    check = check[0] if check else "unnamed"
    if chosen["scope"]:
        check = "scope_validation"
    expected = bounded_detail(detail["expected"], 250) if detail and detail["expected"] else ""
    actual = bounded_detail(detail["actual"], 250) if detail and detail["actual"] else ""
    structured = (f"expected={expected}; actual={actual}"
                  if expected or actual else "")
    # The structured values are what the next attempt and the owner escalation
    # must see, so they are composed first and the reason takes the remainder.
    reason_budget = 700 - len(structured) - (2 if structured else 0)
    detail_text = bounded_detail(
        "; ".join(part for part in (structured, reason[:max(reason_budget, 0)])
                  if part), 700)
    return {"status": status["id"], "order": order(status),
            "comment": chosen["comment"],
            "reason": reason, "check": check,
            "expected": expected, "actual": actual,
            "detail": detail_text,
            "evidence": status.get("html_url")
            if isinstance(status.get("html_url"), str) else ""}


def work_identity(tree, context, policy, policy_identity=None):
    """Stable identity of the reviewed work, independent of the base commit.

    The signature changes only when the reviewed source, the owner
    requirements or the effective review policy change. A base advance, an
    empty revision or a duplicate event cannot reset the durable budget or
    revive an escalated chain. ``policy_identity`` is the verified content
    identity of the review-policy closure: an unrelated Central deployment
    keeps the same key, while a real policy change opens a fresh bounded
    episode. Without it the immutable Central SHA is the conservative key.
    """
    if policy_identity not in (None, "") and not re.fullmatch(DIGEST, policy_identity):
        return None
    if not (re.fullmatch(rf"(?:{SHA}|{DIGEST})", tree or "") and re.fullmatch(DIGEST, context or "")
            and re.fullmatch(SHA, policy or "")):
        return None
    policy_key = policy_identity or policy
    signature = hashlib.sha256(
        ("v3\0" + tree + "\0" + context + "\0" + policy_key).encode()).hexdigest()
    scope = hashlib.sha256(
        ("v3\0" + context + "\0" + policy_key).encode()).hexdigest()
    return {"signature": signature, "scope": scope}


FAILURE_LINE = re.compile(r"^Review validation failed at ([^.\n]{1,300})", re.M)


def latest_claim(comments, p):
    """Newest trusted review claim comment, if any."""
    claims = [c for c in comments or []
              if trusted(c, p) and type(c.get("id")) is int and CLAIM.fullmatch(first(c))]
    return max(claims, key=lambda c: c["id"]) if claims else None


def evidence_pending(comments, p, claim=None, base_contains=None):
    """A valid exact-snapshot assessment whose only gap is hosted evidence.

    This is a classification of a *published* assessment, not of a crashed
    worker. The assessment must be trusted, schema-valid and bound to this
    claim and head; the reviewed base must be contained in the live base
    (``base_contains`` is the shared ancestry contract). Findings, unmet or
    actionable unverified criteria, manual acceptance and owner clarification
    have their own routes; an incomplete coverage set means review execution is
    genuinely incomplete. Anything missing, malformed, stale or untrusted
    returns None so the caller keeps the fail-closed generic classification.
    """
    compatible = base_contains or (lambda reviewed, current: reviewed == current)
    endpoint = f"https://api.github.com/repos/{p['base']['repo']['full_name']}/issues/{p['number']}"
    latest = assessments.latest(comments, endpoint, claim=claim)
    if (latest is None or latest.get("head") != p["head"]["sha"]
            or not compatible(latest.get("base"), p["base"]["sha"])
            or latest.get("verdict") != "incomplete" or latest.get("findings")
            or latest.get("chain_ready")):
        return None
    rows = latest.get("criteria") or []
    if (set(latest.get("coverage") or []) != set((latest.get("changed_files") or {}).keys())
            or any(r.get("status") in ("unmet", "manual_required", "owner_clarification_required")
                   or (r.get("status") == "unverified" and (r.get("correction") or "").strip())
                   for r in rows)):
        return None
    awaiting = [r for r in rows if r.get("status") == "unverified"]
    limitations = [x for x in latest.get("limitations") or [] if isinstance(x, str) and x]
    # A limitation with no named criterion has no verifiable target: waiting
    # cannot establish what the reviewer could not even identify. Keep the
    # existing failure escalation for that case.
    if not awaiting:
        return None
    criteria = [{"id": r["id"], "source": r["source"], "requirement": r["requirement"],
                 "evidence": r["evidence"]} for r in awaiting]
    # Material identity for deduplication: criterion identities and the exact
    # snapshot, never the assessment or its evidence prose. A reworded gap in a
    # later assessment is the same outstanding obligation, so it can neither
    # mint another verification nor reset the receipt bound.
    identity = hashlib.sha256(json.dumps(
        {"pr": p["number"], "head": latest["head"], "base": p["base"]["sha"],
         "criteria": sorted(r["id"] for r in criteria)},
        sort_keys=True).encode()).hexdigest()
    comment = next((c for c in comments or [] if c.get("id") == latest["id"]), {})
    url = comment.get("html_url") if isinstance(comment.get("html_url"), str) else ""
    gaps = "; ".join(f"{r['id']} ({clean(r['source'])}) - {clean(r['evidence'])}"
                    for r in criteria[:5])
    detail = (f"A valid assessment was published; the review did not crash. "
              f"Hosted evidence is outstanding for {len(criteria)} criterion(s)"
              + (f": {gaps}" if gaps else "")
              + (f"; {len(limitations)} limitation(s) also remain" if limitations else "")
              + ".")
    return {"class": "evidence-pending", "stage": "acceptance evidence",
            "detail": detail[:600], "evidence": url, "assessment": latest["id"],
            "claim": latest["claim"], "obligation": identity,
            "criteria": criteria, "limitations": limitations}


def failure(comments, p, base_contains=None):
    """Classify the latest trusted review outcome from its immutable claim.

    Only marker lines and static policy diagnostics are read; model prose is
    never parsed or republished.
    """
    claims = [c for c in comments if trusted(c, p) and type(c.get("id")) is int
              and re.fullmatch(r"<!-- central-ai-advisory-review comment=[1-9][0-9]* -->", first(c))]
    # A failed revision is newer evidence than the review that produced its
    # handoff. Only a later review claim supersedes it.
    rejected = revision_rejection(comments, p)
    if rejected and (not claims or rejected["order"] > max(order(c) for c in claims)):
        return {"class": "deterministic", "stage": "revision handoff",
                "detail": rejected["detail"], "evidence": rejected["evidence"],
                "check": rejected["check"]}
    for c in sorted(claims, key=lambda row: row["id"], reverse=True):
        body = c.get("body") or ""
        prefix = trusted_prefix(body)
        evidence = c.get("html_url") if isinstance(c.get("html_url"), str) else ""
        if COMPLETED_REVIEW.search(prefix):
            # A completed verdict ends the failure episode it belongs to. An
            # older failed attempt must not describe a later accepted review.
            return None
        if "\n### Independent AI review: timed out" in prefix:
            return {"class": "transient", "stage": "review execution",
                    "detail": "timeout", "evidence": evidence}
        match = FAILURE_LINE.search(prefix)
        if match:
            stage, _, detail = match.group(1).partition(": ")
            raw = match.group(1)
            transient = re.search(r"timed out|timeout|rate limit|429|50[0234]|connection|temporar",
                                  raw, re.I)
            return {"class": "transient" if transient else "deterministic",
                    "stage": clean(stage) or "review validation",
                    "detail": clean(detail) or "invalid review evidence",
                    "evidence": evidence}
        if "\n### Independent AI review: stale" in prefix:
            return {"class": "stale", "stage": "snapshot",
                    "detail": "PR changed during review", "evidence": evidence}
        if "\n### Independent AI review: incomplete" in prefix:
            # A published, validated assessment that only lacks hosted evidence
            # is not an execution failure. Missing or untrusted evidence keeps
            # the original fail-closed classification.
            pending = evidence_pending(comments, p, claim=str(c["id"]),
                                       base_contains=base_contains)
            if pending is not None:
                return pending
            return {"class": "unknown", "stage": "review execution",
                    "detail": "workflow failed before a verdict", "evidence": evidence}
    return None


def attempt_limit(info):
    return ATTEMPT_LIMITS.get((info or {}).get("class"), MAX_ATTEMPTS)


def evidence_receipts(rows, p, obligation):
    """Trusted passing receipts for one obligation and exact snapshot.

    Trust is enforced here, not left to the caller. Receipts are deduplicated by
    scenario and run identity, so re-posting one run cannot spend an attempt.
    """
    found, seen = [], set()
    for c in rows:
        if not trusted(c, p) or type(c.get("id")) is not int:
            continue
        m = EVIDENCE_RECEIPT.fullmatch(first(c))
        if not (m and m[1] == obligation and m[3] == "passed"
                and m[4] == p["head"]["sha"] and m[5] == p["base"]["sha"]):
            continue
        identity = (m[2], m[6])
        if identity in seen:
            continue
        seen.add(identity)
        found.append((c["id"], m, c))
    return sorted(found, key=lambda row: row[0])


def obligation_record(comments, p, obligation):
    """Newest trusted obligation record for this identity, if any."""
    rows = [c for c in comments or []
            if (m := VERIFICATION_OBLIGATION.fullmatch(first(c)))
            and m[2] == obligation and trusted(c, p) and type(c.get("id")) is int]
    return max(rows, key=lambda c: c["id"]) if rows else None


def fresh_evidence(rows, p, info, work=None):
    """The newest receipt that has not yet been followed by a re-evaluation.

    A receipt is meaningful only after its obligation was published. One
    receipt wakes at most one review of the exact snapshot; a receipt with a
    later reservation was already consumed. Partial, failed, stale, mismatched
    or untrusted receipts never appear here at all.
    """
    record = obligation_record(rows, p, info["obligation"])
    receipts = evidence_receipts(rows, p, info["obligation"])
    if record is None or not receipts or len(receipts) > MAX_VERIFICATION_ATTEMPTS:
        return None
    latest = receipts[-1]
    if latest[0] <= record["id"]:
        return None
    for c in rows:
        m = RESERVATION.fullmatch(first(c))
        if not m or c["id"] <= latest[0]:
            continue
        same = m[3] == p["head"]["sha"] and m[4] == p["base"]["sha"]
        if (work and (m[5] == work["signature"] or (not m[5] and same))) or (not work and same):
            return None
    return latest[2]


def verification_blocked(rows, p, info, now=None):
    """Why a published obligation can no longer wait, or None.

    The review itself completed; this only reports that no trusted evidence
    arrived inside the bound or that the receipt bound is spent. Elapsed time
    never causes another review or revision.
    """
    receipts = evidence_receipts(rows, p, info["obligation"])
    fresh = fresh_evidence(rows, p, info)
    if receipts and fresh is not None:
        return None
    if len(receipts) > MAX_VERIFICATION_ATTEMPTS:
        return "receipt-cap"
    record = obligation_record(rows, p, info["obligation"])
    if record is None or now is None:
        return None
    if age_seconds(record, now) > VERIFICATION_WAIT_SECONDS:
        return "wait-exceeded"
    return None


def verification_state(comments, p, base_contains=None):
    """Trusted evidence-pending state for the newest review claim, if any."""
    claim = latest_claim(comments, p)
    if claim is None:
        return None
    return evidence_pending(comments, p, claim=str(claim["id"]),
                            base_contains=base_contains)


def obligation_recorded(comments, p, obligation):
    return any(trusted(c, p) and (m := VERIFICATION_OBLIGATION.fullmatch(first(c)))
               and m[2] == obligation for c in (comments or []))


def verification_obligation(info, p, work=None):
    """One deduplicated, static obligation record: no model prose is added.

    It names the outstanding criterion identities, their source and evidence
    gap, the delivery state and the one automation-owned next action. It asks
    the owner for nothing: a hosted scenario or explicit manual acceptance is
    the existing authorised way to establish the missing evidence.
    """
    signature = work["signature"] if work else "none"
    criteria = ",".join(row["id"] for row in info["criteria"]) or "none"
    lines = [
        f"<!-- central-ai-verification-obligation pr={p['number']} "
        f"obligation={info['obligation']} head={p['head']['sha']} base={p['base']['sha']} "
        f"signature={signature} criteria={criteria} -->",
        "### Independent AI review: awaiting hosted verification evidence",
        "",
        "The independent review completed and published a valid assessment for this "
        "exact snapshot. It did not crash, time out or fail to publish.",
        "",
    ]
    for row in info["criteria"][:10]:
        lines += [f"- **{row['id']}** ({clean(row['source'])}): {clean(row['requirement'])}",
                  f"  - Why not yet verified: {clean(row['evidence'])}"]
    for limitation in info["limitations"][:5]:
        lines.append(f"- Review limitation: {clean(limitation)}")
    lines += [
        "",
        "- Delivery state: no revision, no ready marker and no merge. Repeating the "
        "same review over unchanged evidence cannot change the outcome.",
        f"- Automation next action: when a trusted hosted-verification receipt for "
        f"obligation `{info['obligation'][:16]}` is published, re-evaluate this exact "
        "snapshot once. Repeated sweeps are no-ops.",
        f"- Bounded wait: if no trusted receipt arrives within "
        f"{VERIFICATION_WAIT_SECONDS // 3600} hours, one accurate capability escalation "
        "is recorded instead of waiting forever.",
        (f"- Assessment evidence: {info['evidence']}"
         if info["evidence"].startswith("https://github.com/")
         else "- Assessment evidence: the trusted acceptance record on this pull request."),
        "- Verification source: the consumer's authorised hosted integration scenario, an "
        "existing reconciliation or watchdog path, or explicit manual acceptance. If none "
        "covers a criterion, that missing capability is the obligation; do not ask the owner "
        "for a decision it does not require.",
        "- Owner action: none while an authorised hosted scenario or explicit manual "
        "acceptance can establish the missing evidence.",
    ]
    return "\n".join(lines)


def verification_blocked_recorded(comments, p, obligation, reason=None):
    return any(trusted(c, p) and (m := VERIFICATION_BLOCKED.fullmatch(first(c)))
               and m[2] == obligation and (reason is None or m[6] == reason)
               for c in (comments or []))


def verification_blocked_body(info, p, work, reason):
    """One accurate missing-capability escalation for a spent obligation wait."""
    signature = work["signature"] if work else "none"
    wait = ("the bounded receipt allowance was spent" if reason == "receipt-cap"
            else f"no trusted receipt arrived within {VERIFICATION_WAIT_SECONDS // 3600} hours")
    lines = [
        f"<!-- central-ai-verification-blocked pr={p['number']} "
        f"obligation={info['obligation']} head={p['head']['sha']} base={p['base']['sha']} "
        f"signature={signature} reason={reason} -->",
        "### AI review verification: missing hosted capability",
        "",
        f"The independent review completed and published a valid assessment; {wait}. "
        "No reviewer crash, timeout or retry is involved.",
        "",
    ]
    for row in info["criteria"][:10]:
        lines += [f"- **{row['id']}** ({clean(row['source'])}): {clean(row['requirement'])}",
                  f"  - Evidence gap: {clean(row['evidence'])}"]
    lines += [
        "",
        "- Delivery state: no revision, no ready marker and no merge.",
        "- Missing capability: a trusted hosted scenario or permission that can "
        "produce acceptance evidence for the criteria above.",
        "- Owner decision: provide or authorise that scenario, declare explicit "
        "manual acceptance, or waive the criterion. No further code review or "
        "revision can settle it.",
        (f"- Assessment evidence: {info['evidence']}"
         if info["evidence"].startswith("https://github.com/")
         else "- Assessment evidence: the trusted acceptance record on this pull request."),
    ]
    return "\n".join(lines)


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


def handover_records(p, comments):
    """Trusted passing records for this exact head, newest first.

    The reviewed base is recorded, not required to equal the live base: every
    evidence consumer validates it with the shared ancestry contract. Selection
    is head-bound so one source of truth serves the reviewer, handover, policy,
    arming and recovery.
    """
    rows = []
    for c in comments:
        if (not trusted(c, p) or type(c.get("id")) is not int or c["id"] <= 0
                or not c.get("created_at") or c.get("created_at") != c.get("updated_at")):
            continue
        lines = (c.get("body") or "").splitlines()
        if len(lines) < 2:
            continue
        if re.fullmatch(r"<!-- central-ai-chain-status run=[1-9][0-9]* -->", lines[0]):
            match = HANDOVER_PENDING.fullmatch(lines[1])
            if match and match[1] == p["head"]["sha"]:
                rows.append((c["id"], {"head": match[1], "base": match[2], "request": match[3],
                                       "claim": match[4], "round": match[5], "digest": match[6],
                                       "merge": match[7] or "0"}))
            continue
        claim = CLAIM.fullmatch(lines[0])
        match = REVIEW_READY.fullmatch(lines[-1]) if claim else None
        if (match and match[1] == p["head"]["sha"]
                and (c.get("body") or "").startswith(lines[0] + "\n### Independent AI review: pass\n")
                and "\n```text\nCoverage:" in (c.get("body") or "")):
            rows.append((c["id"], {"head": match[1], "base": match[2], "request": claim[1],
                                   "claim": str(c["id"]), "round": match[3],
                                   "digest": match[4], "merge": match[5]}))
    return [row for _, row in sorted(rows, key=lambda item: item[0], reverse=True)]


def pending_handover(p, comments):
    """Newest trusted final status or atomic passing claim for this head.

    Only the head is compared here. The reviewed base is validated against the
    live base by each consumer with the shared ancestry contract; an additive
    base advance keeps the record valid, while a diverged base fails closed.
    """
    records = handover_records(p, comments)
    return records[0] if records else None


def arm_policy_escalation(comments, p, record=None, base_contains=None, policy_success=False):
    """Exact reviewed snapshot timeout receipt, not a fresh review failure.

    A publication timeout is operational, not evidence that the review is
    invalid. Once the required context reports success on this exact head the
    receipt is moot and must not keep otherwise valid work blocked; a genuine
    hold or supersession is checked separately by every caller.

    The receipt is written against the live base at arm time, which may be an
    additive advance of the reviewed base. It stays terminal for the same head
    and claim while that base is contained; a diverged or unrelated base does
    not revive the work.
    """
    if policy_success:
        return None
    record = record or pending_handover(p, comments)
    if not record:
        return None
    for c in comments:
        m = ARM_POLICY_ESCALATION.fullmatch(first(c)) if trusted(c, p) else None
        if (m and m[1] == record["head"] and m[3] == record["claim"]
                and (m[2] == record["base"]
                     or (base_contains and base_contains(record["base"], m[2])))):
            return c
    return None


def assessment_state(p, comments, record, current_policy, *, historical=False,
                     current_identity=None):
    """Historical lookup is only for detecting stale obligations, never delivery."""
    endpoint = f"https://api.github.com/repos/{p['base']['repo']['full_name']}/issues/{p['number']}"
    latest = (assessments.latest(comments, endpoint, claim=record["claim"]) if historical
              else assessments.latest(comments, endpoint))
    return assessments.passing_state(latest, record, current_policy,
                                     assessments.review_policy(),
                                     current_identity=current_identity)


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


THROTTLE = re.compile(
    rf"<!-- central-ai-throttle stage=(reserve|publish) head=({SHA}) base=({SHA}) "
    rf"attempts=({NUM}) retry=({NUM}) signature=({DIGEST})"
    rf"(?: credential=([a-z0-9-]+) resource=([a-z0-9-]+))? -->")
MAX_THROTTLE_ATTEMPTS = 5
THROTTLE_BACKOFF_SECONDS = 60
THROTTLE_CAP_SECONDS = 3600
DEFAULT_CREDENTIAL = "workflow"
DEFAULT_RESOURCE = "core"


def throttle_row(comment):
    """Decode one trusted durable throttle record."""
    if not isinstance(comment, dict) or type(comment.get("id")) is not int:
        return None
    body = comment.get("body")
    if not isinstance(body, str):
        return None
    match = THROTTLE.fullmatch(body.split("\n", 1)[0])
    if not match:
        return None
    return {"comment": comment, "stage": match[1], "head": match[2],
            "base": match[3], "attempts": int(match[4]), "retry": int(match[5]),
            "signature": match[6],
            "credential": match[7] or DEFAULT_CREDENTIAL,
            "resource": match[8] or DEFAULT_RESOURCE}


def throttle_recorded(comments, p, stage, credential=None, resource=None):
    """Newest trusted throttle record for one stage and optional budget class.

    A record is bound to one credential/resource class: a separate token's
    core budget or a different API resource is not covered by its cooldown.
    """
    rows = []
    for c in comments:
        if not isinstance(c, dict) or not trusted(c, p):
            continue
        row = throttle_row(c)
        if row is None or row["stage"] != stage:
            continue
        if credential is not None and row["credential"] != credential:
            continue
        if resource is not None and row["resource"] != resource:
            continue
        rows.append(row)
    return max(rows, key=lambda row: row["comment"]["id"]) if rows else None


def retry_at(now, attempts, retry_after=None, reset=None, jitter=0):
    """Earliest retry: Retry-After, then reset evidence, then bounded backoff.

    ``now``, ``retry_after`` and ``reset`` are epoch seconds (the fake clock in
    tests makes this deterministic). A reset already in the past is not
    evidence of availability, so the bounded backoff applies instead. Every
    branch is capped: stale or hostile evidence must not suppress a review
    indefinitely.
    """
    def epoch(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
            return int(value.strip())
        return None

    now = int(now)
    retry_after, reset = epoch(retry_after), epoch(reset)
    if retry_after is not None and retry_after >= 0:
        return now + min(retry_after, THROTTLE_CAP_SECONDS)
    if reset is not None and reset > now:
        return now + min(reset - now + 5, THROTTLE_CAP_SECONDS)
    attempts = epoch(attempts) or 1
    jitter = epoch(jitter) or 0
    delay = min(THROTTLE_BACKOFF_SECONDS * (2 ** max(attempts - 1, 0)),
                THROTTLE_CAP_SECONDS)
    return now + min(delay + max(jitter, 0), THROTTLE_CAP_SECONDS)


def throttle_decision(comments, p, now, stage, signature,
                      credential=None, resource=None):
    """Resume decision for a throttled stage on this exact evidence identity.

    Identity is the current stage, exact head/base/work signature and, when
    given, credential/resource class. A record for another identity is
    history, not a cooldown: the new identity starts fresh. Duplicate wakes
    during a cooldown read the same record and must not write another one.
    Untrusted or malformed records never establish a cooldown and never
    override a trusted one.
    """
    row = throttle_recorded(comments, p, stage, credential, resource)
    if (row is None or row["signature"] != signature
            or row["head"] != p["head"]["sha"]
            or row["base"] != p["base"]["sha"]):
        return {"state": "new", "attempts": 0, "retry": 0, "comment": None,
                "at_cap": False, "credential": credential, "resource": resource}
    if int(now) < row["retry"]:
        return {**row, "state": "deferred", "at_cap": row["attempts"] >= MAX_THROTTLE_ATTEMPTS}
    # A healthy wake always resumes the original operation, even at the attempt
    # cap: the retry interval is capped instead of the work being stranded.
    return {**row, "state": "resume", "at_cap": row["attempts"] >= MAX_THROTTLE_ATTEMPTS}


def throttle_body(stage, p, retry, attempts, signature,
                  credential=DEFAULT_CREDENTIAL, resource=DEFAULT_RESOURCE):
    """One durable record; identical inputs produce the identical marker.

    A record names only safe credential/resource *classes* (never a token
    value), so a cooldown can be scoped to the exhausted budget without
    persisting secrets.
    """
    if stage not in ("reserve", "publish"):
        raise ValueError("Invalid throttle stage")
    if type(attempts) is not int or attempts <= 0:
        raise ValueError("Invalid throttle attempts")
    if type(retry) is not int or retry <= 0:
        raise ValueError("Invalid throttle retry")
    if (not isinstance(p, dict)
            or not isinstance(p.get("head"), dict)
            or not isinstance(p.get("base"), dict)):
        raise ValueError("Invalid throttle snapshot")
    for value, pattern in ((p["head"].get("sha"), SHA),
                           (p["base"].get("sha"), SHA),
                           (signature, DIGEST)):
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError("Invalid throttle identity")
    for label in (credential, resource):
        if not isinstance(label, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", label):
            raise ValueError("Invalid throttle budget class")
    return (f"<!-- central-ai-throttle stage={stage} head={p['head']['sha']} "
            f"base={p['base']['sha']} attempts={attempts} retry={retry} "
            f"signature={signature} credential={credential} resource={resource} -->\n"
            f"### Central AI deferred by GitHub API throttling\n\n"
            f"Stage `{stage}` was deferred as an infrastructure operation for the "
            f"`{credential}` credential and `{resource}` resource budget. It will resume "
            "after the earliest recorded retry. No model round is replayed: an "
            "authenticated assessment is reused for publication.")


def answered_clarification(comments, claim_id, owner):
    """Whether the owner replied after this clarification claim.

    Only an authenticated owner comment counts, and an explicit /ai command is
    a command, not an answer. The downstream review authorisation still
    revalidates the exact head, requirements and owner identity.
    """
    if not owner:
        return False
    for row in comments or []:
        user = row.get("user") or {}
        if (user.get("login") != owner or user.get("type") != "User"
                or type(row.get("id")) is not int or row["id"] <= claim_id):
            continue
        body = (row.get("body") or "").strip()
        if body.startswith("/ai"):
            continue
        return True
    return False


def no_change_after(rows, claim):
    """A completed no-change revision published after this claim.

    Status comments are PATCHed in place, so the durable state time is used
    when available and the comment id only as a fallback.
    """
    claim_time = claim.get("created_at") or ""
    claim_id = claim.get("id") or 0
    for c in rows:
        m = REVISION_STATUS.fullmatch(first(c))
        if not m or m[2] != "completed":
            continue
        body = c.get("body") or ""
        if ("without producing code changes" not in body
                and "No commit was pushed" not in body):
            continue
        stamp = c.get("updated_at") or c.get("created_at") or ""
        if claim_time and stamp:
            if stamp > claim_time:
                return True
        elif (c.get("id") or 0) > claim_id:
            return True
    return False


def clarification_terminal(rows, head, comments=None, owner=None):
    """An unresolved owner question is terminal for this source.

    A later completed review of the same head supersedes it; an older
    clarification for another head is irrelevant. Incomplete retries without a
    question do not silently clear a still-unanswered clarification. A newer
    authenticated owner answer makes the question no longer terminal, so one
    bounded reassessment can run without another owner command.
    """
    claims = [c for c in rows
              if re.fullmatch(r"<!-- central-ai-advisory-review comment=[1-9][0-9]* -->", first(c))]
    for c in sorted(claims, key=lambda row: row["id"], reverse=True):
        body = c.get("body") or ""
        reviewed = CLAIM_HEAD.search(body)
        if not reviewed or reviewed[1] != head:
            continue
        if CLARIFICATION.search(body):
            if answered_clarification(comments, c.get("id") or 0, owner):
                return False
            return True
        if COMPLETED_REVIEW.search(body) and "\n```text\nCoverage:" in body:
            return False
    return False


def terminal_evidence(comments, p, current_policy=None, base_contains=None,
                      current_identity=None, owner=None):
    """Never automatically repeat a chain with a published verdict for this
    snapshot, or any revision handoff (which may already have pushed).

    ``base_contains`` is the shared ancestry contract for callers that can prove
    an additive base advance; without it only an exact base matches. A verified
    ``current_identity`` rebinds evidence when the policy closure is unchanged.
    """
    compatible = base_contains or (lambda reviewed, current: reviewed == current)
    rows = [c for c in comments if trusted(c, p)]
    head, base = p["head"]["sha"], p["base"]["sha"]
    # A clarification question is terminal for this source, not for a moving
    # base: republishing the same question after a base advance is noise.
    if clarification_terminal(rows, head, comments, owner):
        return "owner-clarification"
    # Only a matching parsed assessment proves this specific invalidation.
    record = pending_handover(p, rows) if current_policy else None
    stale_claim = (int(record["claim"]) if record and
                   assessment_state(p, rows, record, current_policy, historical=True,
                                    current_identity=current_identity) == "stale-policy"
                   else 0)
    # An unfinished handoff may have pushed, even if its original snapshot is
    # old. Reconcile it before replay. Completed handoffs only cover their own
    # snapshot; they cannot suppress review after subsequent commits. A
    # terminal revision status closes its handoff: a later successful revision
    # produced a new head, which needs a fresh review rather than a replay.
    finished = {m[1] for c in rows if (m := re.fullmatch(
        r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->", first(c)))}
    finished |= {m[1] for c in rows if (m := re.fullmatch(
        r"<!-- central-ai-revision comment=[1-9][0-9]* "
        r"status=(?:completed|failed|rejected|checkpoint-pending-ci|"
        r"published-pending-reconciliation) run=([1-9][0-9]*) -->", first(c)))}
    handoffs = [c for c in rows if HANDOFF.fullmatch(first(c))]
    # A handoff whose revision failed at a named validation sub-check never
    # produced a patch: it is retryable feedback, not terminal evidence. Every
    # superseded rejection counts, not only the newest one: after a second
    # rejection the older handoff must not silently absorb the PR. The durable
    # reservation budget still bounds the retries and the escalation names the
    # final rejection.
    statuses = {}
    for c in rows:
        m = REVISION_STATUS.fullmatch(first(c))
        if m and type(c.get("id")) is int:
            statuses.setdefault(int(m[1]), []).append(c)
    rejected_handoffs = set()
    for handoff_id, entries in statuses.items():
        latest = max(entries, key=lambda row: row["id"])
        m = REVISION_STATUS.fullmatch(first(latest))
        body = latest.get("body") or ""
        # A completed retry for the same handoff supersedes its rejection.
        if m[2] == "failed" and (HANDOFF_REJECTED.search(body)
                                or SCOPE_REJECTED.search(body)):
            rejected_handoffs.add(handoff_id)

    def retryable(c):
        return c.get("id") in rejected_handoffs

    # A claim at or before a retryable rejection describes the handoff that was
    # rejected, not a verdict on the current candidate: counting it would
    # absorb the PR without any re-drive or named escalation. A newer claim is
    # fresh evidence and still counts.
    rejected_at = max((order(c) for c in handoffs if retryable(c)), default=None)

    if any(re.search(r"run=([0-9]+)", first(c))[1] not in finished
           and not retryable(c) for c in handoffs):
        return "revision-handoff"
    if any((m := HANDOFF.fullmatch(first(c))) and m[1] == head
           and compatible(m[2], base)
           and (not stale_claim or c.get("id", stale_claim) >= stale_claim)
           and not retryable(c) for c in handoffs):
        return "revision-handoff"
    ids = {str(c["id"]) for c in rows
           if (m := REQUEST.fullmatch(first(c))) and m[2] == head
           and compatible(m[3], base)}
    answered_at = max((c.get("id") or 0 for c in rows
                       if CLAIM.fullmatch(first(c))
                       and CLARIFICATION.search(c.get("body") or "")
                       and answered_clarification(comments, c.get("id") or 0, owner)),
                      default=0)
    for c in rows:
        m = CLAIM.fullmatch(first(c))
        if not m or m[1] not in ids:
            continue
        if stale_claim and type(c.get("id")) is int and c["id"] <= stale_claim:
            continue
        if rejected_at is not None and order(c) <= rejected_at:
            continue
        body = c.get("body") or ""
        # An incomplete worker result is not a code verdict. A fresh read-only
        # worker may safely retry it within the existing reservation budget.
        # Only the trusted prefix identifies the verdict; rendered model text
        # cannot mint one.
        if (re.search(r"^### Independent AI review: (?:pass|changes_required)$",
                      trusted_prefix(body), re.M)
                and "\n```text\nCoverage:" in body):
            lines = body.splitlines()
            ready = REVIEW_READY.fullmatch(lines[-1]) if lines else None
            if (ready and ready[1] == head and ready[2] == base and ready[5] == "0"
                    and len(lines) >= 2 and lines[-2] == "<!-- central-ai-human-acceptance-required -->"
                    and body.startswith(first(c) + "\n### Independent AI review: pass\n")):
                return "awaiting-human-acceptance"
            if (CLARIFICATION.search(body)
                    and re.search(r"^### Independent AI review: pass$",
                                  trusted_prefix(body), re.M)
                    and answered_clarification(comments, c.get("id") or 0, owner)):
                # The owner answered the outstanding question on a pass: one
                # bounded reassessment of this exact head is allowed. A
                # blocking verdict keeps its ordinary revision path.
                continue
            if answered_at > (c.get("id") or 0):
                # A newer clarification was answered: reassess that head.
                continue
            if no_change_after(rows, c):
                # A completed diagnostic revision pushed no commit: one fresh
                # exact-head review of the unchanged snapshot converges instead
                # of stranding the PR behind its blocking verdict.
                continue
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


def budget(comments, p, work, base_contains=None):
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
    info = failure(rows, p, base_contains)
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
    "evidence-pending": "Establish the missing evidence through the authorised hosted verification or explicit manual acceptance. Repeating the review over unchanged evidence cannot change the outcome; no owner decision is required while that verification can run.",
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
                   f"{state['total']} automatic attempt(s) for this requirements scope.")
    elif reason == "scope":
        stopped = (f"Automatic recovery stopped by the requirements scope "
                   f"safety limit after {state['total']} automatic attempt(s) across all review episodes.")
    else:
        stopped = (f"Automatic recovery stopped for this review episode after "
                   f"{state['used']} of {state['limit']} attempt(s); "
                   f"{state['total']} automatic attempt(s) for this requirements scope.")
    limit = ("ambiguous revision handoff" if abandoned else
             "requirements scope safety cap" if reason == "scope" else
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
        lines.append(f"- Work state: `{signature[:12]}` (PR source and requirements)")
    lines += [
        f"- Smallest next step: {next_step}",
        "",
        f"The PR was not merged. No further automatic review starts for "
        f"{'this requirements scope' if reason == 'scope' else 'this work state'} "
        "until it changes or an accepted verdict closes this episode. "
        "Change the source or issue contract, or post `/ai review` to retry explicitly.",
    ]
    return "\n".join(lines)


def final_report(comments, p, base_contains=None):
    """Truthful final status for a non-ready review (#557).

    The finalizer must not call every non-ready outcome a human escalation,
    and it must not contradict the durable escalation record. The text is
    static: model-authored assessment evidence is never republished. It claims
    no attempt count because the finalizer has no work identity.
    """
    import disposition as lifecycle
    rows = [c for c in comments if trusted(c, p)]
    head, base = p["head"]["sha"], p["base"]["sha"]
    compatible = base_contains or (lambda reviewed, current: reviewed == current)
    escalations = [c.get("id") or 0 for c in rows
                   if (m := ESCALATION.fullmatch(first(c)))
                   and m[1] == head and (m[2] == base or compatible(m[2], base))]
    newest_escalation = max(escalations, default=0)
    # An escalation is current only until newer recovery activity supersedes it.
    # Any newer recovery activity supersedes the marker: a reservation, a
    # recovery start, a fresh review request or an accepted assessment.
    newer_activity = any(
        (c.get("id") or 0) > newest_escalation
        and (RESERVATION.fullmatch(first(c))
             or "central-ai-chain-recovery-start" in (c.get("body") or "")
             or re.fullmatch(r"<!-- central-ai-chain-review run=[1-9][0-9]* "
                             r"attempt=[1-9][0-9]* round=[1-3] head=[0-9a-f]{40} "
                             r"base=[0-9a-f]{40} -->", first(c)))
        for c in rows)
    escalated = newest_escalation > 0 and not newer_activity
    reservations = [int(m[2]) for c in rows
                    if (m := RESERVATION.fullmatch(first(c)))
                    and m[3] == head and (m[4] == base or compatible(m[4], base))]
    if escalated:
        return (f"[{lifecycle.TERMINAL_OWNER_ESCALATION}] bounded recovery is exhausted "
                "and an escalation is recorded; inspect its named reason and evidence")
    reason = failure(comments, p, base_contains)
    if reason is None:
        terminal = terminal_evidence(comments, p, base_contains=base_contains)
        if terminal == "verdict":
            return (f"[{lifecycle.ACTIVE_REVIEW}] an independent assessment is published; "
                    "a bounded revision or owner decision is the next action, not an execution failure")
        return (f"[{lifecycle.ACTIVE_REVIEW}] no typed failure evidence; the bounded "
                "recovery path evaluates the next action")
    kind = reason.get("class")
    stage = reason.get("stage") or "review"
    if kind == "evidence-pending":
        return (f"[{lifecycle.ACTIVE_REVIEW}] review assessment accepted; hosted verification "
                "evidence is pending - no owner command is required while authorised verification can run")
    # budget() sums the newest attempt per episode/scope; the max attempt is
    # its conservative stand-in when no work identity is available.
    if reservations and max(reservations) >= MAX_SCOPE_ATTEMPTS:
        return (f"[{lifecycle.TERMINAL_OWNER_ESCALATION}] the scope attempt limit is "
                f"reached (attempt {max(reservations)}/{MAX_SCOPE_ATTEMPTS}); bounded "
                "recovery is exhausted and an owner decision follows")
    detail = (reason.get("detail") or "")[:200]
    if re.search(r"permission|forbidden|not accessible|\b40[13]\b", detail, re.I):
        return (f"[{lifecycle.TERMINAL_OWNER_ESCALATION}] permission failure at {stage}: "
                f"{detail}; an App or repository permission change is required, not code remediation")
    if kind == "deterministic":
        return (f"[{lifecycle.RETRY_PENDING}] deterministic failure at {stage}: {detail}; "
                "ordinary bounded remediation applies")
    if kind == "transient":
        return (f"[{lifecycle.RETRY_PENDING}] transient failure at {stage}: {detail}; "
                "the existing bounded recovery path re-drives after backoff")
    if kind == "stale":
        return f"[{lifecycle.SUPERSEDED}] superseded by a newer snapshot; automatic review re-drives"
    return (f"[{lifecycle.RETRY_PENDING}] review failure ({kind or 'unknown'}) at {stage}: "
            f"{detail}; the existing bounded recovery path evaluates the next action, and no "
            "owner command is required unless its budget is exhausted")


def decide(p, comments, runs, now, handoff_runs=None, work=None, current_policy=None,
           base_contains=None, current_identity=None, owner=None):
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
            if work and scope and m[4] == scope:
                return "escalated", 0
        elif m[5] == "handoff":
            if work and signature and m[3] == signature:
                return "escalated", 0
        elif (not m[3] and m[1] == head
              and (m[2] == base or (base_contains and base_contains(m[2], base)))):
            return "escalated", 0
    # terminal_evidence() filters trusted rows itself; the answered-clarification
    # check additionally needs the owner's User comments, which trusted() drops.
    terminal = terminal_evidence(comments, p, current_policy, base_contains,
                                 current_identity, owner)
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
            if m[5] == signature or (not m[5] and m[3] == head and m[4] == base):
                current.append(c)
        elif m[3] == head and m[4] == base:
            current.append(c)
    if current:
        latest = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c in current)
        if (now - latest).total_seconds() < GRACE_SECONDS:
            return "grace", 0
    state = budget(rows, p, work, base_contains)
    info = state["failure"] or {}
    if info.get("class") == "evidence-pending":
        # A published, valid assessment with only hosted-evidence gaps neither
        # spends the review retry budget nor escalates to the owner. Only a
        # fresh trusted receipt wakes one re-evaluation of this exact snapshot.
        receipt = fresh_evidence(rows, p, info, work)
        if receipt is not None:
            return "dispatch", len(evidence_receipts(rows, p, info["obligation"]))
        if verification_blocked(rows, p, info, now):
            return "verification-blocked", 0
        return "awaiting-verification", 0
    exhausted = ((state["used"] >= state["limit"] or state["total"] >= MAX_SCOPE_ATTEMPTS)
                 if work else state["used"] >= MAX_ATTEMPTS)
    if (exhausted and work and signature and exhaustion_reason(state) == "signature"
            and any((m := ESCALATION.fullmatch(first(c))) and m[5] == "signature"
                    and m[3] == signature for c in rows)):
        return "escalated", 0
    if exhausted:
        return "exhausted", state["used"]
    return "dispatch", state["used"] + 1
