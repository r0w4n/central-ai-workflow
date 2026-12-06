#!/usr/bin/env python3
"""Recheck a durable independent review before the App-authored handover."""
import json
import os
import re
import subprocess
import sys

import review
from recovery_policy import pending_handover, trusted


def comments_for(p):
    return [c for page in review.pages(f"{review.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]


def candidates():
    """Read-only discovery; each candidate is rechecked under its branch lock."""
    endpoint = review.repo()
    base = os.environ["APPROVED_BASE"]
    author = os.environ["AUTOMATION_PR_AUTHOR"]
    from recovery_policy import eligible
    rows = [p for page in review.pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100") for p in page]
    found = []
    for p in rows:
        if (p.get("draft") and eligible(p, os.environ["GITHUB_REPOSITORY"], base, author)
                and pending_handover(p, comments_for(p))):
            found.append(p["number"])
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("prs=" + json.dumps(found, separators=(",", ":")) + "\n")


def recover():
    p = review.pr()
    if not p.get("draft"):
        return
    metadata = pending_handover(p, comments_for(p))
    review.require(metadata is not None, "No trusted pending handover for current snapshot")
    os.environ.update({
        "EXPECTED_HEAD": metadata["head"], "EXPECTED_BASE": metadata["base"],
        "EXPECTED_REQUEST_ID": metadata["request"], "EXPECTED_CLAIM_ID": metadata["claim"],
        "EXPECTED_ROUND": metadata["round"], "EXPECTED_CONTEXT_DIGEST": metadata["digest"],
    })
    handover()


def handover():
    p = review.pr()
    issue = review.check_pr(p)
    sha, base = os.environ["EXPECTED_HEAD"], os.environ["EXPECTED_BASE"]
    request_id, claim_id = os.environ["EXPECTED_REQUEST_ID"], os.environ["EXPECTED_CLAIM_ID"]
    round_number, digest = os.environ["EXPECTED_ROUND"], os.environ["EXPECTED_CONTEXT_DIGEST"]
    review.require(review.SHA.fullmatch(sha) and review.SHA.fullmatch(base)
                   and re.fullmatch(r"[0-9a-f]{64}", digest) and round_number in ("1", "2", "3")
                   and re.fullmatch(r"[1-9][0-9]*", request_id)
                   and re.fullmatch(r"[1-9][0-9]*", claim_id), "Invalid handover evidence")
    review.require(review.same_snapshot(p, sha, base), "PR changed after final review")
    rows = comments_for(p)
    review.require(pending_handover(p, rows) == {"head": sha, "base": base, "request": request_id,
                   "claim": claim_id, "round": round_number, "digest": digest},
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
    review.require(not any((c.get("user") or {}).get("login") == review.OWNER
                           and (c.get("user") or {}).get("type") == "User"
                           and (c.get("body") or "").strip() == "/ai review"
                           and c.get("created_at", "") > request.get("created_at", "") for c in rows),
                   "A newer owner review request superseded this handover")
    review.require(review.context_digest(review.review_context(p, issue, request_id)) == digest,
                   "Owner requirements or PR discussion changed after independent review")
    review.require(review.required_checks_green(sha, json.loads(os.environ["REQUIRED_CHECKS"])),
                   "Required checks changed after final review")
    review.require(review.same_snapshot(review.pr(), sha, base), "PR changed before handover")
    if not p.get("draft"):
        print("PR is already ready for human review")
        return
    subprocess.check_call(["gh", "pr", "ready", os.environ["PR_NUMBER"],
                           "--repo", os.environ["GITHUB_REPOSITORY"]], timeout=40,
                          env={**os.environ, "GH_TOKEN": os.environ["HANDOVER_TOKEN"]})
    updated = review.pr()
    review.require(review.same_snapshot(updated, sha, base) and updated.get("draft") is False,
                   "Handover result is uncertain")
    print("PR marked ready for human review")


if __name__ == "__main__":
    {"discover": candidates, "recover": recover, "handover": handover}[sys.argv[1] if len(sys.argv) > 1 else "handover"]()
