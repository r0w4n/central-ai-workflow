#!/usr/bin/env python3
"""Trusted opt-in merge gate. No consumer code, model, direct push or bypass."""
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

import review as policy

require = policy.require


def selected_review():
    # A failed or missing later round must never inherit an earlier pass.
    for number in (3, 2, 1):
        row = json.loads(os.environ[f"REVIEW{number}"])
        require(row.get("result") in ("success", "failure", "cancelled", "skipped"),
                "Missing review round status")
        if row["result"] == "skipped":
            continue
        outputs = row.get("outputs") or {}
        require(row["result"] == "success" and outputs.get("decision") == "ready",
                "Latest independent review did not pass")
        sha, base = outputs.get("reviewed_head", ""), outputs.get("reviewed_base", "")
        digest = outputs.get("reviewed_context_digest", "")
        claim = outputs.get("review_claim_id", "")
        request = os.environ[f"REQUEST{number}"]
        require(policy.SHA.fullmatch(sha) and policy.SHA.fullmatch(base)
                and re.fullmatch(r"[0-9a-f]{64}", digest)
                and re.fullmatch(r"[1-9][0-9]*", claim)
                and re.fullmatch(r"[1-9][0-9]*", request), "Incomplete review provenance")
        require(sha == os.environ["FINAL_HEAD"] and base == os.environ["FINAL_BASE"],
                "Final candidate differs from latest review")
        return number, sha, base, digest, claim, request
    raise ValueError("No independent review completed")


def app_api(endpoint, *args):
    token = os.environ.get("MERGE_TOKEN", "")
    require(bool(token), "Merge App token unavailable")
    raw = subprocess.check_output(["gh", "api", endpoint, *args],
                                  env={**os.environ, "GH_TOKEN": token}, timeout=60)
    return json.loads(raw)


def native_pr():
    owner, name = os.environ["GITHUB_REPOSITORY"].split("/", 1)
    result = app_api("graphql", "-f", "query=" + """
      query($owner:String!, $name:String!, $number:Int!) {
        repository(owner:$owner, name:$name) {
          pullRequest(number:$number) {
            headRefOid baseRefOid isDraft merged mergeStateStatus reviewDecision
            viewerCanMergeAsAdmin
            baseRef { branchProtectionRule {
              requiresStatusChecks requiresStrictStatusChecks requiredStatusCheckContexts
            } }
          }
        }
      }
    """, "-f", "owner=" + owner, "-f", "name=" + name,
                     "-F", "number=" + os.environ["PR_NUMBER"])
    require(not result.get("errors"), "GitHub merge permission query failed")
    return result["data"]["repository"]["pullRequest"]


def native_strict_checks(native, required):
    # The native merge SHA is a head-only precondition. Native strict
    # protection is needed to reject a concurrent base update.
    branch = quote(os.environ["APPROVED_BASE"], safe="")
    rules = [r for page in policy.pages(f"{policy.repo()}/rules/branches/{branch}?per_page=100")
             for r in page]
    contexts = set()
    for rule in rules:
        params = rule.get("parameters") or {}
        if rule.get("type") == "required_status_checks" and params.get("strict_required_status_checks_policy") is True:
            contexts.update(c["context"] for c in params.get("required_status_checks", []))
    legacy = (native.get("baseRef") or {}).get("branchProtectionRule") or {}
    if legacy.get("requiresStatusChecks") is True and legacy.get("requiresStrictStatusChecks") is True:
        contexts.update(legacy.get("requiredStatusCheckContexts") or [])
    require(set(required) <= contexts,
            "Native strict up-to-date protection does not cover all configured checks")


def check_native(native, sha, base):
    require(native.get("headRefOid") == sha and native.get("baseRefOid") == base,
            "Native PR snapshot changed")
    require(native.get("isDraft") is False and native.get("merged") is False,
            "Draft or merged PR")
    require(native.get("mergeStateStatus") == "CLEAN", "GitHub merge state is not clean")
    require(native.get("viewerCanMergeAsAdmin") is False,
            "Merge App can bypass protections or bypass permission is unverified")
    require(native.get("reviewDecision") != "CHANGES_REQUESTED", "Human review requests changes")


def assert_live_candidate(p, sha, base):
    issue = policy.check_pr(p)
    policy.assert_chain_origin(p)
    require(p.get("draft") is False and p.get("user", {}).get("type") == "Bot",
            "Only non-draft, approved AI App PRs may auto-merge")
    require(p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"],
            "Unexpected base repository")
    require(policy.same_snapshot(p, sha, base), "Reviewed PR snapshot changed")
    require(p.get("mergeable") is True and p.get("mergeable_state") == "clean",
            "GitHub mergeability is not clean")
    require(isinstance(p.get("labels"), list) and all(label.get("name", "").lower() != "ai-no-merge"
                for label in p["labels"]), "Owner placed an auto-merge hold or labels unavailable")
    branch = quote(os.environ["APPROVED_BASE"], safe="/")
    live = policy.api(f"{policy.repo()}/git/ref/heads/{branch}")
    require(live["object"]["sha"] == base, "Approved base moved since review")
    return issue


def verify_context(p, issue, number, sha, base, digest, claim, request):
    req = policy.api(f"{policy.repo()}/issues/comments/{request}")
    expected = policy.chain_marker("review", number, sha, base) + "\nIndependent review requested by the trusted workflow."
    require(policy.bot_comment(req) and req.get("body") == expected, "Untrusted final review request")
    verdict = policy.api(f"{policy.repo()}/issues/comments/{claim}")
    prefix = policy.marker(request) + "\n### Independent AI review: pass\nReviewed commit: `" + sha + "` (base `" + base + "`)."
    require(policy.trusted_claim(verdict, request) and verdict.get("body", "").startswith(prefix + "\n"),
            "Final review comment is missing, changed or not a pass")
    require(policy.context_digest(policy.review_context(p, issue, request)) == digest,
            "Requirements or PR discussion changed since review")
    # Review commands are intentionally excluded from the requirements digest.
    # A later command or published claim supersedes this verdict even when it
    # leaves the issue text and PR head unchanged.
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100")
                for c in page]
    require(any(c.get("id") == int(claim) and policy.trusted_claim(c, request)
                for c in comments), "Final review claim is absent from PR discussion")
    for comment in comments:
        if type(comment.get("id")) is not int or comment["id"] <= int(claim):
            continue
        user = comment.get("user") or {}
        owner_command = (user.get("login") == policy.OWNER and user.get("type") == "User"
                         and (comment.get("body") or "").strip().startswith("/ai review"))
        newer_claim = (user.get("login") == "github-actions[bot]" and user.get("type") == "Bot"
                       and (comment.get("body") or "").startswith(
                           "<!-- central-ai-advisory-review comment="))
        require(not owner_command and not newer_claim, "A newer independent review superseded this verdict")


def human_veto(p):
    rows = [r for page in policy.pages(f"{policy.repo()}/pulls/{p['number']}/reviews?per_page=100")
            for r in page]
    latest = {}
    for row in sorted(rows, key=lambda r: r["id"]):
        user = row.get("user") or {}
        if user.get("type") == "User" and row.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user["login"]] = row["state"]
    require("CHANGES_REQUESTED" not in latest.values(), "Outstanding human change request")


def merge_candidate():
    require(os.environ.get("AUTO_MERGE_ENABLED") == "true", "Auto-merge is not enabled")
    require(os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "A rerun cannot auto-merge")
    number, sha, base, digest, claim, request = selected_review()
    p = policy.pr()
    issue = assert_live_candidate(p, sha, base)
    verify_context(p, issue, number, sha, base, digest, claim, request)
    required = json.loads(os.environ["REQUIRED_CHECKS"])
    require(policy.required_checks_green(sha, required), "Mandatory CI is not green on the reviewed head")
    comparison = policy.api(f"{policy.repo()}/compare/{base}...{sha}")
    require(comparison.get("status") == "ahead" and comparison.get("behind_by") == 0
            and comparison.get("merge_base_commit", {}).get("sha") == base,
            "Reviewed head does not contain the reviewed base")
    human_veto(p)
    native = native_pr()
    check_native(native, sha, base)
    native_strict_checks(native, required)
    # Re-read mutable evidence immediately before the native head-conditional
    # squash merge. GitHub also enforces its own strict up-to-date checks.
    p = policy.pr()
    issue = assert_live_candidate(p, sha, base)
    verify_context(p, issue, number, sha, base, digest, claim, request)
    require(policy.required_checks_green(sha, required), "Mandatory CI changed before merge")
    human_veto(p)
    comparison = policy.api(f"{policy.repo()}/compare/{base}...{sha}")
    require(comparison.get("status") == "ahead" and comparison.get("behind_by") == 0
            and comparison.get("merge_base_commit", {}).get("sha") == base,
            "Reviewed head no longer contains the approved base")
    native = native_pr()
    native_strict_checks(native, required)
    check_native(native, sha, base)
    answer = app_api(f"{policy.repo()}/pulls/{p['number']}/merge", "-X", "PUT",
                     "-f", "sha=" + sha, "-f", "merge_method=squash")
    require(answer.get("merged") is True and policy.SHA.fullmatch(answer.get("sha", "")),
            "GitHub did not confirm the merge")
    return answer["sha"], sha, base


def report(body):
    prefix = f"<!-- central-ai-chain-status run={os.environ['GITHUB_RUN_ID']} -->\n"
    policy.gh(f"{policy.repo()}/issues/{os.environ['PR_NUMBER']}/comments", "-X", "POST",
              "-f", "body=" + prefix + body)


def main():
    try:
        commit, sha, base = merge_candidate()
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # A timeout may be ambiguous; never retry a merge blindly.
        reason = policy.diagnostic(exc)
        print("Automatic merge stopped:", reason, file=sys.stderr)
        report("### Automatic merge stopped — manual review required\n\n"
               + reason + ". Verify current PR state and checks; no automatic merge retry was requested.")
        return 1
    report(f"### Automatically squash-merged\n\nGitHub confirmed merge commit `{commit}` "
           f"after independent review and mandatory CI on head `{sha}` (base `{base}`).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
