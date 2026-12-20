#!/usr/bin/env python3
"""Recheck a durable independent review before the App-authored handover."""
import json
import os
import re
import subprocess
import sys

import assessments
import event_scope
import review
from recovery_policy import REVIEW_READY, assessment_state, pending_handover, trusted


def comments_for(p):
    return [c for page in review.pages(f"{review.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]


def candidates():
    """Read-only discovery; each candidate is rechecked under its branch lock."""
    endpoint = review.repo()
    base = os.environ["APPROVED_BASE"]
    author = os.environ["AUTOMATION_PR_AUTHOR"]
    from recovery_policy import eligible
    scope = event_scope.scope_for(os.environ.get("GITHUB_EVENT_NAME", ""),
                                  event_scope.load_event())
    rows = [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page]
    rows = event_scope.filter_pulls(rows, scope)
    print(f"Handover discovery: {scope.describe()}; {len(rows)} candidate pull request(s)")
    found = []
    merge = []
    for p in rows:
        if not eligible(p, os.environ["GITHUB_REPOSITORY"], base, author):
            continue
        comments = comments_for(p)
        metadata = pending_handover(p, comments)
        if metadata and assessment_state(
                p, comments, metadata, os.environ.get("CENTRAL_SHA"), historical=True,
                current_identity=assessments.review_policy_identity()) == "stale-policy":
            continue  # The review reconciler owns the fresh-review obligation.
        if metadata and (p.get("draft") or metadata["merge"] == "1"):
            found.append(p["number"])
            if metadata["merge"] == "1":
                merge.append(p["number"])
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("prs=" + json.dumps(found, separators=(",", ":")) + "\n")
        output.write("merge_prs=" + json.dumps(merge, separators=(",", ":")) + "\n")


HANDOVER_HEAD = re.compile(r"<!-- central-ai-handover-pending head=([0-9a-f]{40}) base=([0-9a-f]{40}) ")
REVIEW_READY_HEAD = re.compile(r"<!-- central-ai-review-ready head=([0-9a-f]{40}) base=([0-9a-f]{40}) ")


def stale_pending(rows, p):
    """Every trusted handover marker belongs to an incompatible snapshot.

    Discovery is advisory: a push, remediation or newer review can move the PR
    before the matrix job runs. An untrusted lookalike, or a trusted marker for
    the current snapshot that no longer parses as a valid handover, is not stale
    and must fail closed. A marker for the same head on an earlier base is not
    stale when that base is contained in the current one.
    """
    current = (p["head"]["sha"], p["base"]["sha"])

    def compatible(marker):
        return (marker == current
                or (marker[0] == current[0]
                    and review.base_contains(marker[1], current[1])))

    markers = []
    for c in rows:
        body = c.get("body") or ""
        for pattern in (HANDOVER_HEAD, REVIEW_READY_HEAD):
            match = pattern.search(body)
            if not match:
                continue
            if not trusted(c, p):
                return False
            markers.append((match[1], match[2]))
    return bool(markers) and all(not compatible(marker) for marker in markers)


def recover():
    p = review.pr()
    rows = comments_for(p)
    metadata = pending_handover(p, rows)
    if metadata is None:
        if stale_pending(rows, p):
            print(f"Pending handover no longer matches PR #{p['number']} at "
                  f"{p['head']['sha']}; nothing to recover")
            return
        review.require(False, "No trusted pending handover for current snapshot")
    if assessment_state(p, rows, metadata, os.environ.get("CENTRAL_SHA"), historical=True,
                        current_identity=assessments.review_policy_identity()) == "stale-policy":
        print("Central review policy changed; fresh independent review required")
        return
    os.environ.update({
        "EXPECTED_HEAD": metadata["head"], "EXPECTED_BASE": metadata["base"],
        "EXPECTED_REQUEST_ID": metadata["request"], "EXPECTED_CLAIM_ID": metadata["claim"],
        "EXPECTED_ROUND": metadata["round"], "EXPECTED_CONTEXT_DIGEST": metadata["digest"],
        "EXPECTED_AUTO_MERGE": metadata["merge"],
    })
    if p.get("draft"):
        handover()


def ensure_native_auto_merge_disarmed(reason):
    """A hold must never inherit a previously armed native auto-merge.

    An earlier run may have armed the PR. A later manual acceptance, hold or
    merge=0 handover has to remove that arming before the PR can be marked
    ready, or GitHub could merge immediately and bypass the owner gate. This
    runs unconditionally: native auto-merge is the only mechanism and there is
    no opt-in switch to check.
    """
    import auto_merge
    p = review.pr()
    current = auto_merge.native(p)
    if current.get("autoMergeRequest"):
        auto_merge.disarm(p, current, reason)
        print(f"Disarmed native auto-merge: {reason}")


def arm_native_auto_merge(sha, base, auto_merge_flag, manual_acceptance):
    """Arm native auto-merge only for an authorised automatic handover."""
    if auto_merge_flag != "1" or manual_acceptance:
        # Only an authorised automatic handover may be armed. A manual
        # acceptance or merge=0 handover belongs to the owner.
        return
    import auto_merge
    try:
        auto_merge.arm(sha, base)
    except auto_merge.AutoMergeDeclined as exc:
        print(f"Native auto-merge not armed: {exc}")


def handover():
    p = review.pr()
    issue = review.check_pr(p)
    sha, base = os.environ["EXPECTED_HEAD"], os.environ["EXPECTED_BASE"]
    request_id, claim_id = os.environ["EXPECTED_REQUEST_ID"], os.environ["EXPECTED_CLAIM_ID"]
    round_number, digest = os.environ["EXPECTED_ROUND"], os.environ["EXPECTED_CONTEXT_DIGEST"]
    auto_merge = os.environ["EXPECTED_AUTO_MERGE"]
    review.require(review.SHA.fullmatch(sha) and review.SHA.fullmatch(base)
                   and re.fullmatch(r"[0-9a-f]{64}", digest) and round_number in ("1", "2", "3")
                   and re.fullmatch(r"[1-9][0-9]*", request_id)
                   and re.fullmatch(r"[1-9][0-9]*", claim_id)
                   and auto_merge in ("0", "1"), "Invalid handover evidence")
    review.require(review.snapshot_valid(p, sha, base), "PR changed after final review")
    manual_acceptance = bool(review.manual_acceptance_criteria(issue))
    if manual_acceptance:
        review.require(auto_merge == "0", "Manual acceptance cannot authorize auto-merge")
        review.require(p.get("mergeable") is True, "Manual handover requires a mergeable PR")
    rows = comments_for(p)
    review.require(pending_handover(p, rows) == {"head": sha, "base": base, "request": request_id,
                   "claim": claim_id, "round": round_number, "digest": digest, "merge": auto_merge},
                   "Trusted handover record changed")
    request = review.api(f"{review.repo()}/issues/comments/{request_id}")
    claim = review.api(f"{review.repo()}/issues/comments/{claim_id}")
    request_body = request.get("body") or ""
    expected_request = (rf"<!-- central-ai-chain-review run=[1-9][0-9]* attempt=1 round={round_number} "
                        rf"head={sha} base={base} -->\nIndependent review requested by the trusted workflow\.")
    review.require(trusted(request, p) and bool(request.get("created_at"))
                   and request.get("created_at") == request.get("updated_at")
                   and re.fullmatch(expected_request, request_body), "Review request is not immutable and trusted")
    review.require(trusted(claim, p) and (claim.get("body") or "").startswith(
                   f"<!-- central-ai-advisory-review comment={request_id} -->\n"
                   f"### Independent AI review: pass\nReviewed commit: `{sha}` (base `{base}`).\n")
                   and "\n```text\nCoverage:" in (claim.get("body") or ""),
                   "No trusted passing independent review for handover")
    ready = REVIEW_READY.fullmatch((claim.get("body") or "").splitlines()[-1])
    review.require((ready and ready.groups() == (sha, base, round_number, digest, auto_merge))
                   or (not ready and auto_merge == "0" and any(
                       "central-ai-handover-pending" in (c.get("body") or "") for c in rows if trusted(c, p))),
                   "Passing claim lacks the authorised handover decision")
    # One shared supersession predicate with the armer, required policy and
    # merge gate: newer owner feedback, claims or non-passing handovers revoke
    # this handover even when the head and issue text are unchanged.
    review.require(not review.review_superseded(p, rows, request_id, claim_id),
                   "A newer owner request or independent review superseded this handover")
    context = review.review_context(p, issue, request_id)
    review.require(review.context_matches(context, digest),
                   "Owner requirements or PR discussion changed after independent review")
    # A legacy digest accepted for pre-existing evidence is never carried into
    # the handover record; only the already-published assessment may still use it.
    record = review.rebind_context({"claim": claim_id, "head": sha, "base": base,
                                    "digest": digest}, context)
    review.require(assessment_state(p, rows, record, os.environ.get("CENTRAL_SHA"),
                                    current_identity=assessments.review_policy_identity()) == "current",
                   "Trusted current acceptance record is missing or stale")
    review.require(review.required_checks_green(sha, json.loads(os.environ["REQUIRED_CHECKS"])),
                   "Required checks changed after final review")
    review.require(review.snapshot_valid(review.pr(), sha, base), "PR changed before handover")
    if manual_acceptance or auto_merge == "0":
        ensure_native_auto_merge_disarmed(
            "manual-acceptance" if manual_acceptance else "merge-not-authorised")
    if not p.get("draft"):
        print("PR is already ready for human review")
        return
    if review.owner_draft_hold(p):
        print("Owner draft hold remains in place")
        return
    subprocess.check_call(["gh", "pr", "ready", os.environ["PR_NUMBER"],
                           "--repo", os.environ["GITHUB_REPOSITORY"]], timeout=40,
                          env={**os.environ, "GH_TOKEN": os.environ["HANDOVER_TOKEN"]})
    updated = review.pr()
    review.require(review.snapshot_valid(updated, sha, base) and updated.get("draft") is False,
                   "Handover result is uncertain")
    arm_native_auto_merge(sha, base, auto_merge, manual_acceptance)
    print("PR marked ready for human review")


if __name__ == "__main__":
    try:
        {"discover": candidates, "recover": recover, "handover": handover}[sys.argv[1] if len(sys.argv) > 1 else "handover"]()
    finally:
        review.budget_report(query=True)
