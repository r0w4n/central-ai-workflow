#!/usr/bin/env python3
"""Publish AI-specific review and delivery policy without GitHub merge checks."""
import json
import os
import re
import subprocess
import sys

import assessments
import disposition
import event_scope
import issue_reference
import merge
import review
import recovery_policy
from recovery_policy import assessment_state, pending_handover, remediation_active, review_claim_active

ENGINEERING = "central-ai/engineering-review"
DELIVERY = "central-ai/merge-eligibility"


def candidate(p):
    """Route changed AI PRs even when mutable body or base has become invalid."""
    head = p.get("head") or {}
    ref = head.get("ref")
    return (p.get("state") == "open" and not p.get("merged")
            and (p.get("user") or {}).get("login") == os.environ["AUTOMATION_PR_AUTHOR"]
            and (head.get("repo") or {}).get("full_name") == os.environ["GITHUB_REPOSITORY"]
            and isinstance(ref, str) and re.fullmatch(r"ai/issue-[1-9][0-9]*", ref) is not None)


def comments_for(p):
    return [c for page in review.pages(f"{review.repo()}/issues/{p['number']}/comments?per_page=100")
            for c in page]


def engineering(p, comments):
    """Revalidate an independent bounded review, including its assessment record."""
    issue = review.check_pr(p)
    body = p.get("body") or ""
    number = issue.get("number")
    # The publisher intentionally uses a non-closing reference until it
    # publishes the implementation. Defer only a verified empty early draft,
    # never a populated draft or a PR with an unexpected closing reference.
    if (p.get("draft") is True and type(p.get("changed_files")) is int
            and p["changed_files"] == 0
            and type(number) is int and number > 0
            and p["head"]["ref"] == f"ai/issue-{number}"
            and "<!-- central-ai-generated-pr -->" in body
            and "<!-- central-ai-implementation-pending -->" in body
            and body.rstrip().split("\n")[-1] == f"Related to #{number}"
            and not issue_reference.CLOSING.search(body)):
        return "pending", "Awaiting implementation publication and independent review", None
    merge.linked_issue_number(p, issue)
    record = pending_handover(p, comments)
    if record is None:
        latest = assessments.latest(comments, f"https://api.github.com/{review.repo()}/issues/{p['number']}")
        if (latest and latest["head"] == p["head"]["sha"]
                and review.base_contains(latest["base"], p["base"]["sha"])):
            if any(row.get("status") == review.CLARIFICATION_STATUS
                   for row in latest.get("criteria", [])):
                return "failure", "Owner clarification required for acceptance criteria", None
            return "failure", "Independent review found blockers or incomplete acceptance", None
        # No assessment at this snapshot: pending is correct while bounded
        # recovery can still run, but a terminal disposition must be explicit
        # non-success, never a fabricated pass or an absorbing pending.
        try:
            typed = recovery_policy.final_report(comments, p, review.base_contains)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            typed = ""
        if typed.startswith(f"[{disposition.TERMINAL_OWNER_ESCALATION}]"):
            return ("failure", typed.split("]", 1)[1].strip()[:140] or
                    "Bounded recovery is exhausted", None)
        return "pending", "Awaiting an independent review of the current snapshot", None
    os.environ["MERGE_RECOVERY"] = "true"
    os.environ["REQUIRE_AUTO_MERGE"] = "true" if record["merge"] == "1" else "false"
    latest = assessments.latest(comments, f"https://api.github.com/{review.repo()}/issues/{p['number']}")
    state = assessments.passing_state(latest, record, os.environ["CENTRAL_SHA"],
                                      assessments.review_policy(),
                                      current_identity=assessments.review_policy_identity())
    if state == "stale-policy" or assessment_state(
            p, comments, record, os.environ["CENTRAL_SHA"], historical=True,
            current_identity=assessments.review_policy_identity()) == "stale-policy":
        if (latest and latest.get("claim") != record["claim"]
                and latest.get("head") == record["head"] and latest.get("base") == record["base"]
                and latest.get("policy") == os.environ["CENTRAL_SHA"]):
            if any(row.get("status") == review.CLARIFICATION_STATUS for row in latest.get("criteria", [])):
                return "failure", "Owner clarification required for acceptance criteria", None
            if latest.get("verdict") == "changes_required":
                return "failure", "Independent review found blockers", None
        return "pending", "Central review policy changed; fresh independent review required", None
    review.require(state == "current", "Trusted current acceptance record is missing")
    merge.verify_context(p, issue, int(record["round"]), record["head"], record["base"],
                         record["digest"], record["claim"], record["request"])
    live_base = review.api(f"{review.repo()}/git/ref/heads/{os.environ['APPROVED_BASE']}")
    live_base_sha = ((live_base or {}).get("object") or {}).get("sha") or ""
    review.require(review.base_contains(record["base"], live_base_sha)
                   and review.snapshot_valid(review.pr(), record["head"], record["base"]),
                   "Reviewed head changed or reviewed base is not contained in the live base")
    if review.manual_acceptance_criteria(issue):
        return "success", "Engineering passed; manual acceptance remains required", record
    return "success", "Independent review and mandatory acceptance passed", record


def delivery(p, engineering_state, record):
    if engineering_state != "success":
        return engineering_state, "Engineering review or evidence is not current"
    if record["merge"] != "1" or os.environ.get("AUTO_MERGE_ENABLED") != "true":
        return "failure", "Human acceptance or explicit auto-merge opt-in required"
    try:
        current = review.pr()
        issue = merge.assert_delivery_policy(current, record["head"], record["base"])
        merge.linked_issue_number(current, issue)
        merge.verify_context(current, issue, int(record["round"]), record["head"],
                             record["base"], record["digest"], record["claim"], record["request"])
        merge.human_veto(current)
    except merge.MergeDeferred as exc:
        return "pending", str(exc)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return "failure", "Current AI policy blocks unattended delivery"
    return "success", "AI policy passes; GitHub merge requirements are assessed separately"


def publish(sha, context, state, description):
    endpoint = f"{review.repo()}/commits/{sha}/statuses?per_page=100"
    rows = [r for page in review.pages(endpoint) for r in page]
    latest = next((r for r in rows if r.get("context") == context), None)
    if (latest and latest.get("state") == state and latest.get("description") == description
            and (latest.get("creator") or {}).get("login") == "github-actions[bot]"):
        return
    review.gh(f"{review.repo()}/statuses/{sha}", "-X", "POST", "-f", "context=" + context,
              "-f", "state=" + state, "-f", "description=" + description[:140],
              "-f", "target_url=" + os.environ["GITHUB_SERVER_URL"] + "/"
              + os.environ["GITHUB_REPOSITORY"] + "/actions/runs/" + os.environ["GITHUB_RUN_ID"])


def report_lifecycle(p, engineering_result, delivery_result):
    """Read exact-head metadata in the existing trusted reconciliation job."""
    try:
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "delivery-report"))
        import report
        sha = p["head"]["sha"]
        rows = [r for page in review.pages(
            f"{review.repo()}/commits/{sha}/check-runs?per_page=100&filter=latest")
                for r in page["check_runs"]]
        comments = comments_for(p)
        hold = ""
        issue_number = int(p["head"]["ref"].split("-")[-1])
        issue = review.api(f"{review.repo()}/issues/{issue_number}")
        if any(label.get("name") == "ai-no-merge" for label in issue.get("labels", [])):
            hold = "Owner auto-merge hold on linked issue; remove only when delivery is intended."
        elif merge.policy.owner_draft_hold(p):
            hold = "Owner draft hold; mark ready only when delivery is intended."
        recovery = ""
        if remediation_active(comments, p):
            recovery = "Trusted CI-remediation lifecycle is active; await its outcome."
        elif review_claim_active(comments, p):
            # A review claim is observational; do not infer successful review.
            if engineering_result[0] == "pending":
                engineering_result = ("pending", "Independent review claim is active")
        report.refresh_lifecycle(p, json.loads(os.environ["REQUIRED_CHECKS"]), rows,
                                 os.environ["GITHUB_REPOSITORY"], engineering_result,
                                 delivery_result, hold, recovery)
    except Exception:
        # The observational adapter is isolated from native status decisions.
        print("::warning::Lifecycle comment reconciliation failed", file=sys.stderr)


def one(p):
    if not candidate(p):
        return
    sha = p["head"]["sha"]
    try:
        engineering_state, description, record = engineering(p, comments_for(p))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        engineering_state, description, record = "error", "Review provenance or current evidence could not be verified", None
    delivery_state, delivery_description = delivery(p, engineering_state, record)
    # Recheck the head before writing. A subsequent head needs its own statuses.
    current = review.pr()
    if (current["head"]["sha"] != sha or current["state"] != "open"
            or current.get("merged")):
        return
    # The decision stays valid across an additive base advance but never across
    # a force-push or base switch: re-prove containment before publishing.
    # A racing divergence is published as pending so an older success status
    # cannot remain the last word for this head.
    record_base = (record or {}).get("base")
    contained = False
    if record_base and current["base"]["ref"] == p["base"]["ref"]:
        try:
            contained = review.base_contains(record_base, current["base"]["sha"])
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            contained = False
    if record_base and not contained:
        engineering_state, description = "pending", "Reviewed base is not contained in the current base"
        delivery_state, delivery_description = "pending", "Reviewed base is not contained in the current base"
    publish(sha, ENGINEERING, engineering_state, description)
    publish(sha, DELIVERY, delivery_state, delivery_description)
    if os.environ.get("REPORT_DELIVERY_LIFECYCLE") == "true":
        report_lifecycle(p, (engineering_state, description), (delivery_state, delivery_description))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            out.write(f"### AI delivery status for PR #{p['number']}\n\n"
                      f"Head: `{sha}`\n\n"
                      f"- `{ENGINEERING}`: {engineering_state} — {description}\n"
                      f"- `{DELIVERY}`: {delivery_state} — {delivery_description}\n")
    print(f"PR #{p['number']}: engineering={engineering_state}, delivery={delivery_state}")


def discover():
    rows = [p for page in review.pages(f"{review.repo()}/pulls?state=open&per_page=100")
            for p in page]
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    event = event_scope.load_event()
    issue_number = (event.get("issue") or {}).get("number") if event_name in ("issues", "issue_comment") else None
    if event_name in ("issues", "issue_comment"):
        review.require(type(issue_number) is int and issue_number > 0, "Missing changed issue number")
    scope = event_scope.scope_for(event_name, event)
    numbers = [p["number"] for p in event_scope.filter_pulls(rows, scope) if candidate(p)]
    print(f"Status publication discovery: {scope.describe()}; {len(numbers)} pull request(s)")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write("prs=" + json.dumps(numbers, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    try:
        discover() if sys.argv[1:] == ["discover"] else one(review.pr())
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print("Status publication failed:", review.diagnostic(exc), file=sys.stderr)
        sys.exit(1)
    finally:
        review.budget_report(query=True)
