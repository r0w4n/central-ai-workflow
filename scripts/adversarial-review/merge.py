#!/usr/bin/env python3
"""Trusted opt-in merge gate. No consumer code, model, direct push or bypass."""
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

import review as policy
from recovery_policy import pending_handover, trusted

require = policy.require


class MergeDeferred(ValueError):
    """A live prerequisite may be satisfied by CI, branch sync, or a new review."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason


def selected_review():
    if os.environ.get("MERGE_RECOVERY") == "true":
        p = policy.pr()
        comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
        record = pending_handover(p, comments)
        require(record is not None and record["merge"] == "1", "No trusted automatic merge opt-in")
        return int(record["round"]), record["head"], record["base"], record["digest"], record["claim"], record["request"]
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
    if native.get("mergeStateStatus") != "CLEAN":
        raise MergeDeferred("mergeability", "GitHub merge state is not clean")
    require(native.get("viewerCanMergeAsAdmin") is False,
            "Merge App can bypass protections or bypass permission is unverified")
    require(native.get("reviewDecision") != "CHANGES_REQUESTED", "Human review requests changes")


def assert_live_candidate(p, sha, base):
    issue = policy.check_pr(p)
    if os.environ.get("MERGE_RECOVERY") == "true":
        comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
        record = pending_handover(p, comments)
        require(record is not None and record["merge"] == "1"
                and record["head"] == sha and record["base"] == base,
                "Trusted merge recovery record changed")
    else:
        policy.assert_chain_origin(p)
    require(p.get("draft") is False and p.get("user", {}).get("type") == "Bot",
            "Only non-draft, approved AI App PRs may auto-merge")
    require(p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"],
            "Unexpected base repository")
    if p["state"] == "open" and p["head"]["sha"] == sha and p["base"]["sha"] != base:
        raise MergeDeferred("base", "Approved base moved since review")
    require(policy.same_snapshot(p, sha, base), "Reviewed PR snapshot changed")
    if p.get("mergeable") is not True or p.get("mergeable_state") != "clean":
        raise MergeDeferred("mergeability", "GitHub mergeability is not clean")
    require(isinstance(p.get("labels"), list) and all(label.get("name", "").lower() != "ai-no-merge"
                for label in p["labels"]), "Owner placed an auto-merge hold or labels unavailable")
    branch = quote(os.environ["APPROVED_BASE"], safe="/")
    live = policy.api(f"{policy.repo()}/git/ref/heads/{branch}")
    if live["object"]["sha"] != base:
        raise MergeDeferred("base", "Approved base moved since review")
    return issue


def verify_context(p, issue, number, sha, base, digest, claim, request):
    req = policy.api(f"{policy.repo()}/issues/comments/{request}")
    expected = (rf"<!-- central-ai-chain-review run=[1-9][0-9]* attempt=1 round={number} "
                rf"head={sha} base={base} -->\nIndependent review requested by the trusted workflow\.")
    if os.environ.get("MERGE_RECOVERY") != "true":
        expected = re.escape(policy.chain_marker("review", number, sha, base) +
                             "\nIndependent review requested by the trusted workflow.")
    require(trusted(req, p) and bool(req.get("created_at"))
            and req.get("created_at") == req.get("updated_at")
            and re.fullmatch(expected, req.get("body") or ""), "Untrusted final review request")
    verdict = policy.api(f"{policy.repo()}/issues/comments/{claim}")
    prefix = policy.marker(request) + "\n### Independent AI review: pass\nReviewed commit: `" + sha + "` (base `" + base + "`)."
    require(policy.trusted_claim(verdict, request) and verdict.get("body", "").startswith(prefix + "\n"),
            "Final review comment is missing, changed or not a pass")
    if os.environ.get("MERGE_RECOVERY") == "true":
        from recovery_policy import REVIEW_READY
        ready = REVIEW_READY.fullmatch((verdict.get("body") or "").splitlines()[-1])
        require(ready and ready.groups() == (sha, base, str(number), digest, "1"),
                "Passing claim lacks automatic merge authorisation")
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



def linked_issue_number(p, issue):
    """Use the reviewed same-repository branch and issue, never arbitrary PR text."""
    match = re.fullmatch(r"ai/issue-([1-9][0-9]*)", p["head"]["ref"])
    require(match and issue.get("number") == int(match[1]) and not issue.get("pull_request"),
            "Reviewed issue does not match AI branch")
    return int(match[1])


def complete_issue(p, number, commit, original_body):
    """Only close the verified issue after a confirmed default-branch merge."""
    current = policy.api(f"{policy.repo()}/pulls/{p['number']}")
    repository = policy.api(policy.repo())
    require(current.get("merged") is True and current.get("merge_commit_sha") == commit
            and current["base"]["ref"] == repository["default_branch"]
            and current["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"]
            and current["head"]["sha"] == p["head"]["sha"],
            "Cannot verify default-branch merge for issue closure")
    endpoint = f"{policy.repo()}/issues/{number}"
    issue = policy.api(endpoint)
    require(linked_issue_number(current, issue) == number
            and issue["user"]["login"].lower() == policy.OWNER,
            "Issue is not the authorised linked issue")
    if issue["state"] == "closed":
        return "already closed"
    require(issue["state"] == "open" and issue.get("body") == original_body,
            "Issue requirements changed after review")
    events = [e for page in policy.pages(endpoint + "/timeline?per_page=100") for e in page]
    require(not any(e.get("event") == "reopened"
                    and (e.get("created_at") or "") >= current["merged_at"] for e in events),
            "Issue was deliberately reopened after merge")
    updated = app_api(endpoint, "-X", "PATCH", "-f", "state=closed", "-f", "state_reason=completed")
    require(updated.get("state") == "closed" and updated.get("state_reason") == "completed",
            "GitHub did not confirm issue closure")
    require(policy.api(endpoint).get("state") == "closed", "Issue closure could not be verified")
    return "closed as completed"


def merge_candidate():
    require(os.environ.get("AUTO_MERGE_ENABLED") == "true", "Auto-merge is not enabled")
    require(os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "A rerun cannot auto-merge")
    number, sha, base, digest, claim, request = selected_review()
    p = policy.pr()
    issue = assert_live_candidate(p, sha, base)
    verify_context(p, issue, number, sha, base, digest, claim, request)
    required = json.loads(os.environ["REQUIRED_CHECKS"])
    if not policy.required_checks_green(sha, required):
        raise MergeDeferred("checks", "Mandatory CI is not green on the reviewed head")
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
    if not policy.required_checks_green(sha, required):
        raise MergeDeferred("checks", "Mandatory CI changed before merge")
    human_veto(p)
    comparison = policy.api(f"{policy.repo()}/compare/{base}...{sha}")
    require(comparison.get("status") == "ahead" and comparison.get("behind_by") == 0
            and comparison.get("merge_base_commit", {}).get("sha") == base,
            "Reviewed head no longer contains the approved base")
    native = native_pr()
    native_strict_checks(native, required)
    check_native(native, sha, base)
    attempt = f"<!-- central-ai-merge-attempt head={sha} base={base} claim={claim} -->"
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
    require(not any(trusted(c, p) and (c.get("body") or "").splitlines()[0] == attempt
                    for c in comments if c.get("body")), "Automatic merge already attempted for this review")
    policy.gh(f"{policy.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
              "body=" + attempt + "\nTrusted merge gate reserved one native merge attempt.")
    linked = linked_issue_number(p, issue)
    default_branch = policy.api(policy.repo())["default_branch"]
    require(p["base"]["ref"] == default_branch, "Issue-closing merge must target the default branch")
    answer = app_api(f"{policy.repo()}/pulls/{p['number']}/merge", "-X", "PUT",
                     "-f", "sha=" + sha, "-f", "merge_method=squash",
                     "-f", f"commit_message=Closes #{linked}")
    require(answer.get("merged") is True and policy.SHA.fullmatch(answer.get("sha", "")),
            "GitHub did not confirm the merge")
    return answer["sha"], sha, base, p, linked, issue.get("body")


def report(body):
    prefix = f"<!-- central-ai-chain-status run={os.environ['GITHUB_RUN_ID']} -->\n"
    policy.gh(f"{policy.repo()}/issues/{os.environ['PR_NUMBER']}/comments", "-X", "POST",
              "-f", "body=" + prefix + body)


def report_deferred(reason, detail):
    p = policy.pr()
    marker = (f"<!-- central-ai-merge-deferred head={p['head']['sha']} "
              f"base={p['base']['sha']} reason={reason} -->")
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100")
                for c in page]
    if any(trusted(c, p) and first_line(c) == marker for c in comments):
        return
    next_step = {"checks": "Wait for the consumer's required checks on this exact head; reconciliation will retry.",
                 "base": "Synchronize the AI branch with the new base, rerun CI, and obtain a fresh independent review.",
                 "mergeability": "Check branch protection, CI, and conflicts. The next consumer event or scheduled scan will recheck the PR."}[reason]
    policy.gh(f"{policy.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
              "body=" + marker + "\n### Automatic merge deferred\n\n" + detail + ". " + next_step)


def main():
    try:
        if os.environ.get("MERGE_RECOVERY") == "true":
            p = policy.pr()
            if p.get("state") != "open" or p.get("merged"):
                print("PR already closed; no merge recovery needed")
                return 0
            if p.get("draft"):
                print("Handover is incomplete; merge recovery waits for a ready PR")
                return 0
            comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
            record = pending_handover(p, comments)
            if record is None:
                print("Review snapshot changed; no merge recovery needed")
                return 0
            marker = (f"<!-- central-ai-merge-attempt head={record['head']} "
                      f"base={record['base']} claim={record['claim']} -->")
            if any(trusted(c, p) and first_line(c) == marker for c in comments):
                print("Native merge already attempted; manual inspection retains control")
                return 0
        commit, sha, base, p, linked, original_body = merge_candidate()
    except MergeDeferred as exc:
        reason = str(exc)
        print("Automatic merge deferred:", reason)
        report_deferred(exc.reason, reason)
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # A timeout may be ambiguous; never retry a merge blindly.
        reason = policy.diagnostic(exc)
        print("Automatic merge stopped:", reason, file=sys.stderr)
        report("### Automatic merge stopped — owner attention required\n\n"
               + reason + ". Inspect the current PR state, checks, and review evidence before retrying.")
        return 1
    report(f"### Automatically squash-merged\n\nGitHub confirmed merge commit `{commit}` "
           f"after independent review and mandatory CI on head `{sha}` (base `{base}`).")
    try:
        status = complete_issue(p, linked, commit, original_body)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        reason = policy.diagnostic(exc)
        print("Post-merge issue closure failed:", reason, file=sys.stderr)
        report(f"### Issue #{linked} closure needs attention\n\n"
               f"Merge `{commit}` succeeded; issue closure was not verified. " + reason)
        return 1
    report(f"### Issue #{linked} {status}\n\nVerified after merge `{commit}`.")
    return 0


def first_line(comment):
    return (comment.get("body") or "").split("\n", 1)[0]


if __name__ == "__main__":
    sys.exit(main())
