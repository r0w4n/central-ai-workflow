#!/usr/bin/env python3
"""Trusted opt-in merge gate. No consumer code, model, direct push or bypass."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import quote

import review as policy
import issue_reference
import issue_contract
import completion
from recovery_policy import assessment_state, pending_handover, trusted

require = policy.require


class MergeDeferred(ValueError):
    """A live prerequisite may be satisfied by CI, branch sync, or a new review."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason


class MergeDeclined(ValueError):
    """An expected owner or policy state: report once, do not fail the run."""

    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason


class MergeNoop(ValueError):
    """The PR already reached the intended state; nothing remains to do."""


class ClosureCapabilityUnavailable(MergeDeclined):
    """The App installation lacks issue permission; never expose a credential."""

    def __init__(self, detail):
        super().__init__("closure-capability", detail)


def selected_review():
    if os.environ.get("MERGE_RECOVERY") == "true":
        p = policy.pr()
        comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
        record = pending_handover(p, comments)
        if record is None or record["merge"] != "1":
            raise MergeDeclined("stale", "No trusted automatic merge opt-in")
        return int(record["round"]), record["head"], record["base"], record["digest"], record["claim"], record["request"]
    # A failed or missing later round must never inherit an earlier pass.
    for number in (3, 2, 1):
        row = json.loads(os.environ[f"REVIEW{number}"])
        require(row.get("result") in ("success", "failure", "cancelled", "skipped"),
                "Missing review round status")
        if row["result"] == "skipped":
            continue
        outputs = row.get("outputs") or {}
        if row["result"] != "success" or outputs.get("decision") != "ready":
            raise MergeDeclined("stale", "Latest independent review did not pass")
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
    raise MergeDeclined("stale", "No independent review completed")


def app_api(endpoint, *args):
    token = os.environ.get("MERGE_TOKEN", "")
    require(bool(token), "Merge App token unavailable")
    raw = subprocess.check_output(["gh", "api", endpoint, *args],
                                  env={**os.environ, "GH_TOKEN": token}, timeout=60)
    return json.loads(raw)


ISSUE_PERMISSION_HELP = (
    "Check that the publication GitHub App has Repository permissions > Issues: Read and write, "
    "the installation includes this repository, and the installation owner has approved the new permission. "
    "Use issue-closure recovery after fixing access; do not rerun the implementation or remerge the PR."
)


def patch_issue_closed(endpoint):
    token = os.environ.get("ISSUE_CLOSURE_TOKEN") or ""
    if not token:
        raise ClosureCapabilityUnavailable(ISSUE_PERMISSION_HELP)
    result = subprocess.run(
        ["gh", "api", endpoint, "-X", "PATCH", "-f", "state=closed", "-f", "state_reason=completed"],
        env={**os.environ, "GH_TOKEN": token}, capture_output=True, text=True, timeout=60,
    )
    if result.returncode:
        if re.search(r"\bHTTP (401|403|404)\b", result.stderr):
            raise ClosureCapabilityUnavailable(ISSUE_PERMISSION_HELP)
        raise policy.ReviewPolicyError(
            "GitHub issue closure request failed; inspect the verified issue before retrying recovery.")
    return json.loads(result.stdout)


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
    if native.get("merged") is True:
        raise MergeNoop("PR is already merged")
    require(native.get("headRefOid") == sha and native.get("baseRefOid") == base,
            "Native PR snapshot changed")
    require(isinstance(native.get("isDraft"), bool), "Native draft state unavailable")
    if native["isDraft"]:
        raise MergeDeclined("draft", "Draft PR")
    if native.get("mergeStateStatus") != "CLEAN":
        raise MergeDeferred("mergeability", "GitHub merge state is not clean")
    require(native.get("viewerCanMergeAsAdmin") is False,
            "Merge App can bypass protections or bypass permission is unverified")
    if native.get("reviewDecision") == "CHANGES_REQUESTED":
        raise MergeDeclined("human-veto", "Human review requests changes")


def assert_delivery_policy(p, sha, base):
    """Check current AI authorisation without interpreting GitHub mergeability."""
    issue = policy.check_pr(p)
    if policy.manual_acceptance_criteria(issue):
        raise MergeDeclined("manual-acceptance", "Owner-declared manual acceptance prevents automatic merge")
    if os.environ.get("MERGE_RECOVERY") == "true":
        comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
        record = pending_handover(p, comments)
        require(record is not None and record["merge"] == "1"
                and record["head"] == sha and record["base"] == base,
                "Trusted merge recovery record changed")
    else:
        policy.assert_chain_origin(p)
    if p.get("draft") is not False:
        raise MergeDeclined("draft", "The PR is still a draft")
    require(p.get("user", {}).get("type") == "Bot", "Only approved AI App PRs may auto-merge")
    require(p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"],
            "Unexpected base repository")
    if p["state"] == "open" and p["head"]["sha"] == sha and p["base"]["sha"] != base:
        raise MergeDeferred("base", "Approved base moved since review")
    if not policy.same_snapshot(p, sha, base):
        raise MergeDeclined("stale", "Reviewed PR snapshot changed")
    for source, candidate in (("PR", p), ("linked issue", issue)):
        labels = candidate.get("labels")
        require(isinstance(labels, list)
                and all(isinstance(label, dict) and isinstance(label.get("name"), str)
                        for label in labels), f"{source} labels unavailable")
        if any(label["name"].lower() == "ai-no-merge" for label in labels):
            raise MergeDeclined("owner-hold", f"Owner placed an auto-merge hold on {source}")
        if any(label["name"].lower() == completion.INCIDENT_LABEL for label in labels):
            raise MergeDeclined("deployment-hold",
                                f"A deployment incident holds delivery in {source}")
    # The label is a snapshot; an issue created after the incident may not carry
    # it yet. Re-read the live incident state and only let remediation through.
    if open_incidents() and not incident_remediation(issue):
        raise MergeDeclined(
            "deployment-hold",
            f"An open deployment incident holds ordinary delivery in {policy.repo()}")
    branch = quote(os.environ["APPROVED_BASE"], safe="/")
    live = policy.api(f"{policy.repo()}/git/ref/heads/{branch}")
    if live["object"]["sha"] != base:
        raise MergeDeferred("base", "Approved base moved since review")
    return issue


def assert_live_candidate(p, sha, base):
    issue = assert_delivery_policy(p, sha, base)
    if p.get("mergeable") is not True or p.get("mergeable_state") != "clean":
        raise MergeDeferred("mergeability", "GitHub mergeability is not clean")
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
        require(ready and ready.groups() == (sha, base, str(number), digest,
                    "1" if os.environ.get("REQUIRE_AUTO_MERGE", "true") == "true" else "0"),
                "Passing claim lacks the expected handover authorisation")
    if policy.context_digest(policy.review_context(p, issue, request)) != digest:
        raise MergeDeclined("stale", "Requirements or PR discussion changed since review")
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
        if owner_command or newer_claim:
            raise MergeDeclined("stale", "A newer independent review superseded this verdict")
    record = {"claim": claim, "head": sha, "base": base, "digest": digest}
    state = assessment_state(p, comments, record, os.environ.get("CENTRAL_SHA"))
    if state == "stale-policy":
        raise MergeDeclined("stale", "Central review policy changed; fresh independent review required")
    require(state == "current", "Trusted current acceptance record is missing")


def human_veto(p):
    if policy.owner_draft_hold(p):
        raise MergeDeclined("draft", "Owner draft hold remains in place")
    rows = [r for page in policy.pages(f"{policy.repo()}/pulls/{p['number']}/reviews?per_page=100")
            for r in page]
    latest = {}
    for row in sorted(rows, key=lambda r: r["id"]):
        user = row.get("user") or {}
        if user.get("type") == "User" and row.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user["login"]] = row["state"]
    if "CHANGES_REQUESTED" in latest.values():
        raise MergeDeclined("human-veto", "Outstanding human change request")


TRUST_PATHS = Path(__file__).resolve().parents[2] / ".github/maintenance-trust-paths.txt"


def trust_patterns(text=None):
    """Glob patterns for the maintenance authority boundary, from trusted main."""
    if text is None:
        text = TRUST_PATHS.read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")]


def changed_files(p):
    return [row.get("filename") or "" for page in
            policy.pages(f"{policy.repo()}/pulls/{p['number']}/files?per_page=100")
            for row in page]


def owner_approval(p, sha):
    """True only for the owner's latest review state approving this exact head."""
    rows = [r for page in policy.pages(f"{policy.repo()}/pulls/{p['number']}/reviews?per_page=100")
            for r in page]
    latest = None
    for row in sorted(rows, key=lambda r: r.get("id", 0)):
        user = row.get("user") or {}
        if ((user.get("login") or "").lower() == policy.OWNER
                and row.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")):
            latest = row
    return bool(latest and latest.get("state") == "APPROVED"
                and latest.get("commit_id") == sha)


def assert_trust_boundary(p, sha):
    """A candidate may not change its own authority without the owner's approval."""
    touched = sorted(path for path in changed_files(p)
                     if any(fnmatchcase(path, pattern) for pattern in trust_patterns()))
    if touched and not owner_approval(p, sha):
        raise MergeDeclined(
            "trust-boundary",
            "Maintenance trust-boundary paths changed without a current owner "
            "approval on the reviewed head: " + ", ".join(touched[:5]))



def linked_issue_number(p, issue):
    """Use the reviewed same-repository branch and issue, never arbitrary PR text."""
    match = re.fullmatch(r"ai/issue-([1-9][0-9]*)", p["head"]["ref"])
    require(match and issue.get("number") == int(match[1]) and not issue.get("pull_request"),
            "Reviewed issue does not match AI branch")
    require(issue_reference.valid(p.get("body"), int(match[1])),
            "PR description has missing or manipulated issue-closing references")
    return int(match[1])


def issue_body_digest(body):
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


INCIDENT_MARKER = re.compile(
    r"<!-- central-ai-deployment-incident key=(\S+) environment=(\S+) deployment=([1-9][0-9]*) sha=([0-9a-f]{40}) -->")
FIX_FORWARD_MARKER = re.compile(r"<!-- central-ai-fix-forward incident=(\S+) -->")


def central_reopen(event):
    """True only for the reopen Central itself performed after a native close.

    The publication App performs that reopen, so its bot identity is the
    evidence. A human reopen has no actor match and stays authoritative.
    """
    actor = (event.get("actor") or {}).get("login") or ""
    expected = os.environ.get("AUTOMATION_PR_AUTHOR") or ""
    return bool(expected) and actor.lower() == expected.lower()


def deliberate_reopen(events, merged_at):
    """Any reopened event after the merge that Central did not perform."""
    if not merged_at:
        return False
    return any(e.get("event") == "reopened"
               and (e.get("created_at") or "") >= merged_at
               and not central_reopen(e)
               for e in events)


def incident_remediation(issue):
    """The fix-forward issue owns recovery; ordinary work stays held."""
    return bool(FIX_FORWARD_MARKER.search(issue.get("body") or ""))


def completion_policy():
    return completion.parse_policy(os.environ.get("COMPLETION_POLICY"),
                                   os.environ.get("COMPLETION_ENVIRONMENTS"))


def merge_commit_message(linked):
    """Never use a closing keyword when deployment completion is required."""
    if completion_policy()["mode"] == "deployment":
        return f"Related to #{linked}"
    return f"Closes #{linked}"


def patch_issue_state(endpoint, state):
    token = os.environ.get("ISSUE_CLOSURE_TOKEN") or ""
    if not token:
        raise ClosureCapabilityUnavailable(ISSUE_PERMISSION_HELP)
    result = subprocess.run(
        ["gh", "api", endpoint, "-X", "PATCH", "-f", f"state={state}"],
        env={**os.environ, "GH_TOKEN": token}, capture_output=True, text=True, timeout=60,
    )
    if result.returncode:
        if re.search(r"\bHTTP (401|403|404)\b", result.stderr):
            raise ClosureCapabilityUnavailable(ISSUE_PERMISSION_HELP)
        raise policy.ReviewPolicyError(
            "GitHub issue state change failed; inspect the verified issue before retrying recovery.")
    return json.loads(result.stdout)


def issues_gh(endpoint, *args):
    """Issue/label writes use only the scoped issue token, never the merge token."""
    token = os.environ.get("ISSUE_CLOSURE_TOKEN") or ""
    if not token:
        raise ClosureCapabilityUnavailable(ISSUE_PERMISSION_HELP)
    return subprocess.check_output(
        ["gh", "api", endpoint, *args],
        env={**os.environ, "GH_TOKEN": token},
        stderr=subprocess.PIPE, timeout=60)


def add_label(number, label):
    issues_gh(f"{policy.repo()}/issues/{number}/labels", "-X", "POST",
              "-f", f"labels[]={label}")


def remove_label(number, label):
    issues_gh(f"{policy.repo()}/issues/{number}/labels/{quote(label, safe='')}",
              "-X", "DELETE")


def deployment_completion_recorded(events, number):
    """A prior deployment-mode delivery left this issue awaiting evidence.

    The status comment is durable per-issue state. Reconciliation that runs
    without COMPLETION_POLICY (the default merge mode) must resume the
    deployment policy rather than close the issue at protected merge.
    """
    prefix = f"<!-- central-ai-deployment-status issue={number} "
    return any((event.get("body") or "").startswith(prefix) for event in events)


def deployment_status(number, commit, state, detail):
    """One durable issue status; repeated reconciliation is a no-op."""
    marker = (f"<!-- central-ai-deployment-status issue={number} commit={commit} "
              f"state={state} -->")
    endpoint = f"{policy.repo()}/issues/{number}/comments"
    comments = [c for page in policy.pages(endpoint + "?per_page=100") for c in page]
    if any((c.get("body") or "").split("\n", 1)[0] == marker for c in comments):
        return
    issues_gh(endpoint, "-X", "POST", "-f", "body=" + marker +
              f"\n### Merged; {state}\n\n{detail}\n\n"
              "Completion is recorded only from trusted merge and deployment evidence.")


def deployment_snapshot(number, commit, merged_at, config=None):
    config = config or completion_policy()
    repository = policy.repo()
    deployments = [row for page in policy.pages(f"{repository}/deployments?per_page=100")
                   for row in page]
    statuses = {}
    for environment in config["environments"]:
        rows = [row for row in deployments if row.get("environment") == environment]
        if not rows:
            continue
        latest = max(rows, key=lambda row: (
            completion.parse_time(row.get("created_at") or row.get("updated_at")),
            int(row.get("id") or 0)))
        statuses[latest["id"]] = [
            row for page in policy.pages(
                f"{repository}/deployments/{latest['id']}/statuses?per_page=100")
            for row in page]
    cache = {}

    def contains(delivered, deployed):
        if delivered == deployed:
            return True
        if (delivered, deployed) not in cache:
            comparison = policy.api(f"{repository}/compare/{delivered}...{deployed}")
            cache[delivered, deployed] = (
                comparison.get("status") in ("ahead", "identical")
                and (comparison.get("merge_base_commit") or {}).get("sha") == delivered)
        return cache[delivered, deployed]

    evidence = completion.evaluate(
        [{"issue": number, "commit": commit,
          "merged_at": merged_at or "1970-01-01T00:00:00Z"}],
        deployments, statuses, config["environments"], contains)
    return evidence, deployments


def open_incidents():
    rows = []
    issues = [issue for page in policy.pages(
        f"{policy.repo()}/issues?state=open&labels={completion.INCIDENT_LABEL}&per_page=100")
        for issue in page if not issue.get("pull_request")]
    for issue in issues:
        match = INCIDENT_MARKER.search(issue.get("body") or "")
        if not match:
            continue
        rows.append({"key": match[1], "environment": match[2],
                     "deployment": int(match[3]), "state": "open",
                     "incident_issue": issue["number"]})
    return rows


def open_fix_forwards():
    rows = {}
    issues = [issue for page in policy.pages(
        f"{policy.repo()}/issues?state=open&labels=ai-task&per_page=100")
        for issue in page if not issue.get("pull_request")]
    for issue in issues:
        match = FIX_FORWARD_MARKER.search(issue.get("body") or "")
        if match:
            rows.setdefault(match[1], issue["number"])
    return rows


def ensure_fix_forward(key, environment, deployment, sha, existing=None):
    existing = existing or open_fix_forwards()
    if key in existing:
        return existing[key]
    title = f"[P0] Fix-forward: recover failed {environment} deployment {sha[:12]}"
    body = (f"<!-- central-ai-fix-forward incident={key} -->\n"
            f"Deployment `{deployment}` of `{sha}` in `{environment}` failed after the "
            "delivered merge. Restore the production path with a reviewed change; "
            "do not roll back automatically and do not bypass required gates.\n")
    row = json.loads(issues_gh(f"{policy.repo()}/issues", "-X", "POST", "-f",
                              "title=" + title, "-f", "body=" + body, "-f",
                              "labels[]=ai-task", "-f", "labels[]=bug"))
    require(type(row.get("number")) is int, "Fix-forward issue was not created")
    return row["number"]


def ensure_incident(action, existing, fix_forwards):
    key = action["key"]
    same = [row for row in existing if row["key"] == key]
    if same:
        incident = same[0]["incident_issue"]
    else:
        title = f"[P0] Deployment incident: {action['environment']} deployment failed"
        body = (f"<!-- central-ai-deployment-incident key={key} "
                f"environment={action['environment']} deployment={action['deployment']} "
                f"sha={action['sha']} -->\n"
                "A trusted production deployment of delivered code failed. Ordinary "
                "delivery in this repository is held until a newer verified deployment "
                "succeeds. One fix-forward task owns recovery; no automatic rollback is "
                "performed.\n")
        row = json.loads(issues_gh(f"{policy.repo()}/issues", "-X", "POST", "-f",
                                  "title=" + title, "-f", "body=" + body, "-f",
                                  f"labels[]={completion.INCIDENT_LABEL}"))
        require(type(row.get("number")) is int, "Deployment incident was not created")
        incident = row["number"]
    fix = ensure_fix_forward(key, action["environment"], action["deployment"],
                             action["sha"], fix_forwards)
    return incident, fix


def apply_hold(fix_forward):
    issues = [issue for page in policy.pages(
        f"{policy.repo()}/issues?state=open&labels=ai-task&per_page=100")
        for issue in page if not issue.get("pull_request")]
    for issue in issues:
        if issue["number"] == fix_forward:
            continue
        names = {label.get("name") for label in issue.get("labels") or []}
        if completion.INCIDENT_LABEL not in names:
            add_label(issue["number"], completion.INCIDENT_LABEL)


def release_hold(incident=None):
    issues = [issue for page in policy.pages(
        f"{policy.repo()}/issues?state=open&labels={completion.INCIDENT_LABEL}&per_page=100")
        for issue in page if not issue.get("pull_request")]
    for issue in issues:
        if incident is not None and issue["number"] == incident:
            continue
        remove_label(issue["number"], completion.INCIDENT_LABEL)
    if incident is not None:
        current = policy.api(f"{policy.repo()}/issues/{incident}")
        if current.get("state") == "open":
            patch_issue_state(f"{policy.repo()}/issues/{incident}", "closed")


def apply_deployment_plan(plan, existing, fix_forwards):
    for action in plan["actions"]:
        if action["action"] == "create-incident":
            apply_hold(ensure_incident(action, existing, fix_forwards)[1])
        elif action["action"] == "reuse-incident":
            fix = ensure_fix_forward(action["key"], action["environment"],
                                     action["deployment"], action["sha"], fix_forwards)
            # Reapply on every replay: issues created after the incident have no
            # label snapshot yet.
            apply_hold(fix)
        elif action["action"] == "close-incident":
            release_hold(action.get("issue"))


def complete_deployment_issue(p, number, commit, body_digest, issue, config=None):
    """Keep the issue open until trusted deployment evidence covers this merge."""
    endpoint = f"{policy.repo()}/issues/{number}"
    config = config or completion_policy()
    evidence, deployments = deployment_snapshot(number, commit, p.get("merged_at"), config)
    incidents = open_incidents()
    plan = completion.plan(os.environ["GITHUB_REPOSITORY"], evidence, incidents, deployments)
    reopened_native = False
    if issue["state"] == "closed":
        events = [e for page in policy.pages(endpoint + "/timeline?per_page=100") for e in page]
        closed_by_merge = any(e.get("event") == "closed" and e.get("commit_id") == commit
                              for e in events)
        if evidence["issues"].get(number) != "close" and closed_by_merge:
            issue = patch_issue_state(endpoint, "open")
            reopened_native = True
            deployment_status(number, commit, "awaiting-deployment",
                              "GitHub closed the issue from the merge keyword; no verified "
                              "deployment exists yet, so it was reopened.")
        elif evidence["issues"].get(number) == "close":
            # The issue may already be closed while an incident is still open
            # (for example a native close followed by a verified deployment).
            # Apply the same idempotent recovery plan so the incident closes and
            # the hold is released exactly once.
            if plan["actions"]:
                apply_deployment_plan(plan, incidents, open_fix_forwards())
            return "already closed"
        else:
            return "already closed"
    require(issue["state"] == "open" and delivery_body_digest(p, issue) == body_digest,
            "Issue contract changed after review")
    events = [e for page in policy.pages(endpoint + "/timeline?per_page=100") for e in page]
    require(reopened_native or not deliberate_reopen(events, p.get("merged_at")),
            "Issue was deliberately reopened after merge")
    state = evidence["issues"].get(number)
    if state != "close":
        if evidence["state"] == "failed":
            deployment_status(number, commit, "blocked",
                              "The newest trusted deployment failed; delivery is held "
                              "until a newer deployment succeeds.")
            apply_deployment_plan(plan, incidents, open_fix_forwards())
            return "merged; awaiting verified deployment (incident)"
        deployment_status(number, commit, "awaiting-deployment",
                          "The merged commit is not yet covered by a successful trusted deployment.")
        return "merged; awaiting deployment"
    deployment_status(number, commit, "delivered",
                      "A trusted deployment contains this merged commit.")
    updated = patch_issue_closed(endpoint)
    require(updated.get("state") == "closed" and updated.get("state_reason") == "completed",
            "GitHub did not confirm issue closure")
    apply_deployment_plan(plan, incidents, open_fix_forwards())
    return "closed as completed after verified deployment"


def delivery_body_digest(p, live_issue):
    """Use the claimed contract for new PRs; preserve legacy PR semantics."""
    claim = issue_contract.marker_from_pr(p.get("body"))
    if not claim:
        return issue_body_digest(live_issue.get("body"))
    frozen, _ = issue_contract.load(os.environ["GITHUB_REPOSITORY"], live_issue["number"], *claim)
    require(policy.trusted_issue_author(frozen["author"]),
            "Claimed issue author is not authorised")
    return issue_body_digest(frozen["body"])


def complete_issue(p, number, commit, body_digest):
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
            and policy.trusted_issue_author(issue["user"]["login"]),
            "Issue is not the authorised linked issue")
    config = completion_policy()
    if config["mode"] == "deployment":
        return complete_deployment_issue(p, number, commit, body_digest, issue, config)
    if issue["state"] == "closed":
        return "already closed"
    if os.environ.get("NATIVE_CLOSURE_GRACE") == "true":
        # Give GitHub's linked-issue event time to close the issue before the
        # verified fallback runs. Recovery scans do not wait.
        for _ in range(3):
            time.sleep(2)
            issue = policy.api(endpoint)
            if issue["state"] == "closed":
                return "already closed"
    require(issue["state"] == "open" and delivery_body_digest(current, issue) == body_digest,
            "Issue contract changed after review")
    events = [e for page in policy.pages(endpoint + "/timeline?per_page=100") for e in page]
    require(not any(e.get("event") == "reopened"
                    and (e.get("created_at") or "") >= current["merged_at"] for e in events),
            "Issue was deliberately reopened after merge")
    if deployment_completion_recorded(events, number):
        # A deployment-mode delivery recorded its status before this scan. The
        # caller did not pass COMPLETION_POLICY (the hourly reconciliation keeps
        # the merge default), so resume the recorded deployment policy with the
        # declared or default environment instead of closing at merge.
        return complete_deployment_issue(
            p, number, commit, body_digest, issue,
            completion.parse_policy("deployment", os.environ.get("COMPLETION_ENVIRONMENTS")))
    updated = patch_issue_closed(endpoint)
    require(updated.get("state") == "closed" and updated.get("state_reason") == "completed",
            "GitHub did not confirm issue closure")
    require(policy.api(endpoint).get("state") == "closed", "Issue closure could not be verified")
    return "closed as completed"


def merge_candidate():
    if os.environ.get("AUTO_MERGE_ENABLED") != "true":
        raise MergeDeclined("auto-merge-disabled", "Auto-merge is not enabled")
    if os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        raise MergeDeclined("rerun", "A rerun cannot auto-merge")
    p = policy.pr()
    if p.get("merged") is True or p.get("state") != "open":
        raise MergeNoop("PR is already merged or closed")
    number, sha, base, digest, claim, request = selected_review()
    p = policy.pr()
    issue = assert_live_candidate(p, sha, base)
    verify_context(p, issue, number, sha, base, digest, claim, request)
    required = json.loads(os.environ["REQUIRED_CHECKS"])
    if not policy.required_checks_green(sha, required):
        raise MergeDeferred("checks", "Mandatory CI is not green on the reviewed head")
    comparison = policy.api(f"{policy.repo()}/compare/{base}...{sha}")
    if not (comparison.get("status") == "ahead" and comparison.get("behind_by") == 0
            and comparison.get("merge_base_commit", {}).get("sha") == base):
        raise MergeDeferred("base", "Reviewed head does not contain the reviewed base")
    human_veto(p)
    assert_trust_boundary(p, sha)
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
    assert_trust_boundary(p, sha)
    comparison = policy.api(f"{policy.repo()}/compare/{base}...{sha}")
    if not (comparison.get("status") == "ahead" and comparison.get("behind_by") == 0
            and comparison.get("merge_base_commit", {}).get("sha") == base):
        raise MergeDeferred("base", "Reviewed head no longer contains the approved base")
    native = native_pr()
    native_strict_checks(native, required)
    check_native(native, sha, base)
    linked = linked_issue_number(p, issue)
    default_branch = policy.api(policy.repo())["default_branch"]
    if p["base"]["ref"] != default_branch:
        raise MergeDeclined("base-not-default", "Issue-closing merge must target the default branch")
    digest_body = issue_body_digest(issue.get("body"))
    attempt = f"<!-- central-ai-merge-attempt head={sha} base={base} claim={claim} -->"
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
    if any(trusted(c, p) and (c.get("body") or "").splitlines()[0] == attempt
           for c in comments if c.get("body")):
        raise MergeDeclined("merge-attempted", "A native merge was already attempted for this review")
    policy.gh(f"{policy.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
              "body=" + attempt + "\nTrusted merge gate reserved one native merge attempt.\n"
              + f"<!-- central-ai-issue-close issue={linked} body={digest_body} -->")
    commit_message = merge_commit_message(linked)
    answer = app_api(f"{policy.repo()}/pulls/{p['number']}/merge", "-X", "PUT",
                     "-f", "sha=" + sha, "-f", "merge_method=squash",
                     "-f", f"commit_message={commit_message}")
    require(answer.get("merged") is True and policy.SHA.fullmatch(answer.get("sha", "")),
            "GitHub did not confirm the merge")
    return answer["sha"], sha, base, p, linked, digest_body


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


DECLINE_NEXT = {
    "owner-hold": "Remove the `ai-no-merge` hold when automatic delivery is intended, or merge manually.",
    "deployment-hold": "Wait for verified deployment recovery, or remove the incident hold only after recovery is verified.",
    "manual-acceptance": "Complete the owner-declared manual acceptance, or merge manually.",
    "draft": "Mark the PR ready when it should be delivered.",
    "human-veto": "Resolve the human change request, or dismiss a stale review.",
    "stale": "A fresh independent review is required for the current snapshot.",
    "auto-merge-disabled": "Enable the consumer's explicit auto-merge input if unattended delivery is intended.",
    "rerun": "Start a new workflow run rather than rerunning this one.",
    "merge-attempted": "Inspect the PR state; a reserved merge is never replayed.",
    "base-not-default": "Target the default branch for issue-closing delivery.",
    "closure-capability": ISSUE_PERMISSION_HELP,
}


def report_declined(reason, detail):
    """One structured policy decline per state; never a false red run."""
    p = policy.pr()
    marker = (f"<!-- central-ai-merge-declined head={p['head']['sha']} "
              f"base={p['base']['sha']} reason={reason} -->")
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100")
                for c in page]
    if any(trusted(c, p) and first_line(c) == marker for c in comments):
        return
    policy.gh(f"{policy.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
              "body=" + marker + "\n### Automatic merge declined\n\n" + detail + ". "
              + DECLINE_NEXT.get(reason, "Owner attention is required before retrying."))


CLOSURE_BACKOFF_HOURS = 6


def capability_marker(p):
    return f"<!-- central-ai-closure-capability pr={p['number']} -->"


def closure_backoff_active(comments, p, now=None):
    """A persistent App-permission error is re-probed on a bounded interval."""
    now = now or datetime.now(timezone.utc)
    for c in comments:
        if not trusted(c, p) or first_line(c) != capability_marker(p) or not c.get("created_at"):
            continue
        stamp = datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
        if (now - stamp).total_seconds() < CLOSURE_BACKOFF_HOURS * 3600:
            return True
    return False


def report_capability(p, detail):
    """Record one actionable capability escalation; no credential is exposed."""
    marker = capability_marker(p)
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100")
                for c in page]
    if any(trusted(c, p) and first_line(c) == marker for c in comments):
        return
    policy.gh(f"{policy.repo()}/issues/{p['number']}/comments", "-X", "POST", "-f",
              "body=" + marker + "\n### Issue closure capability unavailable\n\n" + detail + "\n\n"
              "The merge result is preserved and is not replayed. Grant the App the required permission, "
              f"then the next probe (at most {CLOSURE_BACKOFF_HOURS} hours) resumes closure; delete this comment to retry now.")


def closure_gate():
    """Skip repeated App-token minting while a capability error is backed off."""
    p = policy.pr()
    comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100")
                for c in page]
    mint = not closure_backoff_active(comments, p)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("mint=" + ("true" if mint else "false") + "\n")


def merge_result(status, reason):
    """Expose the actual native merge outcome, independent of job exit status."""
    if os.environ.get("GITHUB_OUTPUT"):
        # Only fixed internal states/reasons are passed to this helper.
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"merge_status={status}\nmerge_reason={reason}\n")


def main():
    try:
        if (os.environ.get("CLOSURE_TOKEN_MINT") == "failure"
                and not os.environ.get("ISSUE_CLOSURE_TOKEN")):
            try:
                report_capability(policy.pr(), ISSUE_PERMISSION_HELP)
            except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
                print("Closure capability status unavailable:", policy.diagnostic(exc), file=sys.stderr)
        if os.environ.get("MERGE_RECOVERY") == "true":
            p = policy.pr()
            if p.get("state") != "open" or p.get("merged"):
                print("PR already closed; no merge recovery needed")
                merge_result("skipped", "PR already closed; no merge performed")
                return 0
            if p.get("draft"):
                print("Handover is incomplete; merge recovery waits for a ready PR")
                merge_result("waiting", "Awaiting verified handover")
                return 0
            comments = [c for page in policy.pages(f"{policy.repo()}/issues/{p['number']}/comments?per_page=100") for c in page]
            record = pending_handover(p, comments)
            if record is None:
                print("Review snapshot changed; no merge recovery needed")
                merge_result("waiting", "Awaiting current review evidence")
                return 0
            if assessment_state(p, comments, record, os.environ.get("CENTRAL_SHA"), historical=True) == "stale-policy":
                raise MergeDeclined("stale", "Central review policy changed; fresh independent review required")
            marker = (f"<!-- central-ai-merge-attempt head={record['head']} "
                      f"base={record['base']} claim={record['claim']} -->")
            if any(trusted(c, p) and first_line(c) == marker for c in comments):
                print("Native merge already attempted; manual inspection retains control")
                merge_result("blocked", "Native merge already attempted; inspect GitHub state")
                return 0
        commit, sha, base, p, linked, body_digest = merge_candidate()
    except MergeNoop as exc:
        print("No merge action:", exc)
        merge_result("skipped", "No native merge performed")
        return 0
    except MergeDeclined as exc:
        print("Automatic merge declined:", exc)
        report_declined(exc.reason, str(exc))
        merge_result("waiting" if exc.reason == "stale" else "blocked",
                     "Automatic merge declined; see policy decision in PR conversation")
        return 0
    except MergeDeferred as exc:
        reason = str(exc)
        print("Automatic merge deferred:", reason)
        report_deferred(exc.reason, reason)
        merge_result("waiting", "Automatic merge deferred; see prerequisite in PR conversation")
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # A timeout may be ambiguous; never retry a merge blindly.
        reason = policy.diagnostic(exc)
        print("Automatic merge stopped:", reason, file=sys.stderr)
        report("### Automatic merge stopped — owner attention required\n\n"
               + reason + ". Inspect the current PR state, checks, and review evidence before retrying.")
        return 1
    merge_result("succeeded", "GitHub confirmed native squash merge")
    report(f"### Automatically squash-merged\n\nGitHub confirmed merge commit `{commit}` "
           f"after independent review and mandatory CI on head `{sha}` (base `{base}`).")
    try:
        status = complete_issue(p, linked, commit, body_digest)
    except ClosureCapabilityUnavailable as exc:
        print("Post-merge issue closure capability unavailable:", exc, file=sys.stderr)
        report_capability(p, str(exc))
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        reason = policy.diagnostic(exc)
        print("Post-merge issue closure failed:", reason, file=sys.stderr)
        report(f"### Issue #{linked} closure needs attention\n\n"
               f"Merge `{commit}` succeeded; issue closure was not verified. " + reason)
        return 1
    report(f"### Issue #{linked} {status}\n\nVerified after merge `{commit}`.")
    return 0



def closure_candidates(endpoint, now=None):
    """Verified merges awaiting issue closure, respecting capability backoff."""
    now = now or datetime.now(timezone.utc)
    repository = policy.api(endpoint)
    if repository["default_branch"] != os.environ["APPROVED_BASE"]:
        return
    issues = [i for page in policy.pages(endpoint + "/issues?state=open&labels=ai-task&per_page=100") for i in page]
    for issue in issues:
        if issue.get("pull_request") or not policy.trusted_issue_author(
                issue.get("user", {}).get("login", "")):
            continue
        number = issue["number"]
        owner = os.environ["GITHUB_REPOSITORY"].split("/")[0]
        head = quote(f"{owner}:ai/issue-{number}", safe="")
        prs = [p for page in policy.pages(endpoint + f"/pulls?state=closed&head={head}&per_page=100") for p in page]
        for row in prs:
            p = policy.api(endpoint + f"/pulls/{row['number']}")
            if not (p.get("merged") is True
                    and p.get("merged_by", {}).get("login", "").lower() == os.environ["AUTOMATION_PR_AUTHOR"].lower()
                    and p.get("user", {}).get("login", "").lower() == os.environ["AUTOMATION_PR_AUTHOR"].lower()
                    and p["head"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"]
                    and p["head"]["ref"] == f"ai/issue-{number}"
                    and p["base"]["ref"] == repository["default_branch"]
                    and p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"]):
                continue
            comments = [c for page in policy.pages(endpoint + f"/issues/{p['number']}/comments?per_page=100") for c in page]
            try:
                expected = delivery_body_digest(p, issue)
            except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
                print(f"PR #{p['number']}: closure contract unavailable: {policy.diagnostic(exc)}",
                      file=sys.stderr)
                continue
            digest = None
            for comment in comments:
                if not trusted(comment, p):
                    continue
                lines = (comment.get("body") or "").splitlines()
                if len(lines) != 3 or not re.fullmatch(
                        rf"<!-- central-ai-merge-attempt head={p['head']['sha']} base=[0-9a-f]{{40}} claim=[1-9][0-9]* -->", lines[0]):
                    continue
                marker = re.fullmatch(rf"<!-- central-ai-issue-close issue={number} body=([0-9a-f]{{64}}) -->", lines[2])
                if marker and marker[1] == expected:
                    digest = marker[1]
                    break
            if digest is None:
                continue
            # Never override a deliberate reopening, even on a later scan. The
            # reopen Central performed after a native close is not deliberate.
            events = [e for page in policy.pages(endpoint + f"/issues/{number}/timeline?per_page=100") for e in page]
            if deliberate_reopen(events, p["merged_at"]):
                continue
            if closure_backoff_active(comments, p, now):
                print(f"PR #{p['number']}: issue closure capability backoff active")
                continue
            yield issue, p, digest


def discover_issues():
    """Cheap read-only preflight so a missing App permission is not re-minted."""
    rows = list(closure_candidates(policy.repo()))
    prs = sorted({p["number"] for _, p, _ in rows})
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("prs=" + json.dumps(prs, separators=(",", ":")) + "\n")
        output.write("needs_token=" + ("true" if prs else "false") + "\n")


def recover_issue_closures():
    """Scheduled recovery of interrupted post-merge closure, using trusted reservations."""
    wanted = set(json.loads(os.environ.get("RECOVERY_PRS", "[]")))
    failed = False
    for issue, p, digest in closure_candidates(policy.repo()):
        if wanted and p["number"] not in wanted:
            continue
        try:
            status = complete_issue(p, issue["number"], p["merge_commit_sha"], digest)
            print(f"Issue #{issue['number']}: {status} after PR #{p['number']}")
        except ClosureCapabilityUnavailable as exc:
            report_capability(p, str(exc))
            print(f"Issue #{issue['number']} closure capability unavailable; escalation recorded once",
                  file=sys.stderr)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            print(f"Issue #{issue['number']} closure recovery failed: {policy.diagnostic(exc)}",
                  file=sys.stderr)
            failed = True
    return int(failed)


def first_line(comment):
    return (comment.get("body") or "").split("\n", 1)[0]


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    entry = {"recover-issues": recover_issue_closures, "discover-issues": discover_issues,
             "closure-gate": closure_gate}.get(command, main)
    sys.exit(entry())
