"""#541: same-head AI-policy recovery and truthful merge diagnostics.

Only the GitHub API/CLI boundary is faked. Claim verification, review context,
digest, policy assessment, recovery bounds and publication are production code.
"""
import base64
import json
import os
import re
import subprocess
import sys
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import auto_merge
import issue_contract
import merge
import policy_status
import recovery_policy
import review

HEAD, BASE, POLICY = "a" * 40, "b" * 40, "c" * 40
REPO = "example/repo"
APP = "central-ai-publisher[bot]"
ENV = {
    "GITHUB_REPOSITORY": REPO, "AUTOMATION_PR_AUTHOR": APP, "APPROVED_BASE": "main",
    "PR_NUMBER": "42", "CENTRAL_SHA": POLICY, "AI_POLICY_SHADOW": "true",
    "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "123",
    "AI_POLICY_CHECK_CONTEXT": policy_status.CONTEXT, "AUTO_MERGE_TOKEN": "app-token",
}


def stamp(moment):
    return moment.isoformat().replace("+00:00", "Z")


class Hub:
    """Fake GitHub REST/GraphQL boundary shared by every production caller."""

    def __init__(self):
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.comments = []
        self.issue = {"number": 3, "state": "open", "body": "Implement it", "labels": [],
                      "user": {"login": "r0w4n", "type": "User"},
                      "html_url": f"https://github.com/{REPO}/issues/3"}
        value = {"issue": 3, "repository": REPO, "title": "Requirement",
                 "body": "Implement it", "author": "r0w4n", "comments": [], "labels": []}
        checksum = issue_contract.digest(value)
        payload = base64.b64encode(
            zlib.compress(issue_contract.canonical(value), level=9)).decode()
        self.claim = {
            "id": 11, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/3",
            "created_at": stamp(self.now), "updated_at": stamp(self.now),
            "body": f"<!-- central-ai-issue-claim v=1 issue=3 sha256={checksum} -->\n"
                    f"<!-- payload={payload} -->\ncentral-ai claim"}
        self.pr = {
            "number": 42, "state": "open", "merged": False, "draft": False,
            "labels": [], "node_id": "node", "mergeable": True,
            "mergeable_state": "blocked",
            "user": {"login": APP, "type": "Bot"},
            "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
            "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
            "body": ("<!-- central-ai-generated-pr -->\n"
                     f"<!-- central-ai-issue-claim id=11 sha256={checksum} -->\n\nCloses #3"),
        }
        context = {"issue": "Implement it", "issue_number": 3,
                   "requirements_owner": review.OWNER, "issue_comments": [],
                   "pr_comments": [], "pr_reviews": [], "pr_review_comments": []}
        self.digest = review.context_digest(context)
        self.comments = [
            self.comment(
                "<!-- central-ai-chain-review run=10 attempt=1 round=1 "
                f"head={HEAD} base={BASE} -->\nIndependent review requested by the trusted workflow."),
            self.comment(
                "<!-- central-ai-advisory-review comment=1 -->\n"
                "### Independent AI review: pass\n"
                f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                "```text\nCoverage: 1 file\n```\n"
                f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 "
                f"digest={self.digest} merge=1 -->"),
        ]
        result = {"requirements": [{"requirement": "Implement it", "source": "issue #3",
                                    "status": "met", "evidence": "a.py verified",
                                    "correction": ""}],
                  "coverage": ["a.py"], "findings": [], "limitations": [], "verdict": "pass"}
        self.comments.append(self.comment(
            assessments.record(result, "2", HEAD, BASE, self.digest, POLICY,
                               "d" * 40, {"a.py": "e" * 40}, chain_ready=True)))
        self.statuses, self.reviews, self.writes, self.dispatches = [], [], [], []
        self.native_armed = False

    def comment(self, body, owner=False, age=0, number=42):
        moment = self.now - timedelta(seconds=age)
        identifier = len(self.comments) + 1
        row = {"id": identifier,
               "body": body,
               "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
               "user": {"login": "r0w4n" if owner else "github-actions[bot]",
                        "type": "User" if owner else "Bot"},
               "html_url": f"https://github.com/{REPO}/pull/{number}"
                           f"#issuecomment-{identifier}",
               "created_at": stamp(moment), "updated_at": stamp(moment)}
        self.comments.append(row)
        return row

    def status(self, state, description, age=0):
        return {"context": policy_status.CONTEXT, "state": state,
                "description": description,
                "creator": {"login": "github-actions[bot]"},
                "created_at": stamp(self.now - timedelta(seconds=age)),
                "updated_at": stamp(self.now - timedelta(seconds=age)),
                "target_url": f"https://github.com/{REPO}/actions/runs/1"}

    def status_writes(self):
        return [command for endpoint, command in self.writes
                if endpoint == f"repos/{REPO}/statuses/{HEAD}"]

    def check_output(self, command, **kwargs):
        assert command[:2] == ["gh", "api"], command
        endpoint = command[2]
        method = command[command.index("-X") + 1] if "-X" in command else "GET"
        if method == "POST":
            self.writes.append((endpoint, list(command)))
            if endpoint == f"repos/{REPO}/statuses/{HEAD}":
                values = {x.split("=", 1)[0]: x.split("=", 1)[1]
                          for x in command if "=" in x}
                self.statuses.insert(0, {
                    "context": values.get("context"), "state": values.get("state"),
                    "description": values.get("description"),
                    "target_url": values.get("target_url"),
                    "creator": {"login": "github-actions[bot]"},
                    "created_at": stamp(self.now)})
                return b"{}"
            if endpoint.endswith("/comments"):
                body = next(x[5:] for x in command if x.startswith("body="))
                return json.dumps(self.comment(body)).encode()
            if endpoint.endswith("/dispatches"):
                self.dispatches.append(command)
                return b""
            raise AssertionError(endpoint)
        value = self.read(endpoint)
        return json.dumps(value).encode()

    def read(self, endpoint):
        if endpoint == f"repos/{REPO}/pulls/42":
            return self.pr
        if endpoint == f"repos/{REPO}":
            return {"default_branch": "main"}
        if endpoint == f"repos/{REPO}/issues/3":
            return self.issue
        if endpoint == f"repos/{REPO}/issues/comments/11":
            return self.claim
        if endpoint == f"repos/{REPO}/issues/42/comments?per_page=100":
            return [self.comments]
        if endpoint in (f"repos/{REPO}/issues/3/comments?per_page=100",
                        f"repos/{REPO}/pulls/42/comments?per_page=100",
                        f"repos/{REPO}/issues/42/timeline?per_page=100"):
            return [[]]
        if endpoint == f"repos/{REPO}/pulls/42/reviews?per_page=100":
            return [self.reviews]
        if endpoint == f"repos/{REPO}/commits/{HEAD}/statuses?per_page=100":
            return [self.statuses]
        if endpoint == f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&filter=latest":
            return [{"check_runs": []}]
        raise AssertionError(endpoint)

    def run(self, command, **kwargs):
        assert command[:3] == ["gh", "api", "graphql"], command
        joined = " ".join(command)
        if "enablePullRequestAutoMerge" in joined:
            self.writes.append(("arm", "graphql", list(command)))
            self.native_armed = True
            return subprocess.CompletedProcess(command, 0, "{}", "")
        if "disablePullRequestAutoMerge" in joined:
            self.writes.append(("disarm", "graphql", list(command)))
            self.native_armed = False
            return subprocess.CompletedProcess(command, 0, "{}", "")
        value = {"data": {"repository": {"pullRequest": {
            "id": "node", "headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
            "state": "OPEN", "merged": False,
            "autoMergeRequest": ({"enabledAt": "now", "mergeMethod": "SQUASH"}
                                 if self.native_armed else None),
            "reviewDecision": "APPROVED", "mergeStateStatus": "BLOCKED",
            "viewerCanMergeAsAdmin": False}}}}
        return subprocess.CompletedProcess(command, 0, json.dumps(value), "")


class RecoveryCase(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()
        for patcher in (
                patch.dict(os.environ, ENV),
                patch.object(subprocess, "check_output", side_effect=self.hub.check_output),
                patch.object(subprocess, "run", side_effect=self.hub.run)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def wait_marker(self, age):
        moment = self.hub.now - timedelta(seconds=age)
        row = {"id": 900, "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
               "body": (f"<!-- central-ai-auto-merge-policy-wait head={HEAD} "
                        f"base={BASE} claim=2 -->"),
               "created_at": stamp(moment), "updated_at": stamp(moment)}
        self.hub.comments.append(row)
        return row

    def recovery_marker(self, attempt, outcome="blocked", age=0):
        moment = self.hub.now - timedelta(seconds=age)
        row = {"id": 950 + attempt, "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
               "body": (f"<!-- central-ai-auto-merge-policy-recovery head={HEAD} "
                        f"base={BASE} claim=2 attempt={attempt} outcome={outcome} -->"),
               "created_at": stamp(moment), "updated_at": stamp(moment)}
        self.hub.comments.append(row)
        return row


class SameHeadPublication(RecoveryCase):
    def test_missing_context_is_republished_from_valid_evidence_once(self):
        decision = policy_status.recover(self.hub.pr, HEAD)
        self.assertEqual(decision.state, "success")
        self.assertEqual(len(self.hub.status_writes()), 1)
        self.assertIn("state=success", self.hub.status_writes()[0])
        # Duplicate and out-of-order events are idempotent.
        policy_status.recover(self.hub.pr, HEAD)
        self.assertEqual(len(self.hub.status_writes()), 1)

    def test_stale_pending_context_is_replaced_by_the_authoritative_pass(self):
        self.hub.statuses = [self.hub.status(
            "pending", "Requirements or PR discussion changed since review", age=7200)]
        policy_status.recover(self.hub.pr, HEAD)
        self.assertEqual(self.hub.statuses[0]["state"], "success")

    def test_owner_veto_is_not_republished_as_success(self):
        self.hub.reviews = [{"id": 1, "user": {"login": "r0w4n", "type": "User"},
                             "state": "CHANGES_REQUESTED", "commit_id": HEAD}]
        self.hub.statuses = [self.hub.status("pending", "Awaiting review")]
        decision = policy_status.recover(self.hub.pr, HEAD)
        self.assertNotEqual(decision.state, "success")
        self.assertFalse(any("state=success" in command
                             for command in self.hub.status_writes()))

    def test_changed_requirements_or_discussion_invalidates_recovery(self):
        self.hub.comments.append(self.hub.comment("Please change the requirement",
                                                 owner=True))
        decision = policy_status.recover(self.hub.pr, HEAD)
        self.assertNotEqual(decision.state, "success")
        self.assertEqual(self.hub.status_writes(), [])

    def test_changed_head_is_never_republished_under_the_old_key(self):
        self.assertIsNone(policy_status.recover(self.hub.pr, "0" * 40))
        self.assertEqual(self.hub.status_writes(), [])

    def test_long_description_is_not_republished_every_time(self):
        description = "x" * 200
        with patch.object(policy_status.review, "pages",
                          return_value=[[{"context": policy_status.CONTEXT,
                                          "state": "pending",
                                          "description": description[:140],
                                          "creator": {"login": "github-actions[bot]"}}]]), \
                patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.publish(HEAD, "pending", description))
            gh.assert_not_called()


class ArmerRecovery(RecoveryCase):
    def test_missing_context_is_recovered_by_the_armer(self):
        self.hub.statuses = []
        state = auto_merge.snapshot(self.hub.pr)
        self.assertEqual(state["policy"], "missing")
        state, outcome = auto_merge.recover_policy_state(self.hub.pr, state)
        self.assertEqual(outcome, "recovered")
        self.assertEqual(state["policy"], "success")
        self.assertEqual(self.hub.statuses[0]["state"], "success")

    def test_timeout_receipt_does_not_block_a_later_context_success(self):
        timeout = self.hub.comment(
            f"<!-- central-ai-auto-merge-policy-escalated head={HEAD} base={BASE} claim=2 -->\n"
            "AI policy remained pending.")
        self.assertIn("central-ai-auto-merge-policy-escalated", timeout["body"])
        self.hub.statuses = [self.hub.status("success", "Independent review passed")]
        self.assertEqual(policy_status.assess(self.hub.pr).state, "success")
        self.hub.statuses = [self.hub.status("pending", "Awaiting review")]
        self.assertEqual(policy_status.assess(self.hub.pr).state, "pending")

    def test_recovery_respects_the_existing_shadow_guard(self):
        self.hub.statuses = [self.hub.status("pending", "Awaiting review", age=8000)]
        self.wait_marker(auto_merge.PENDING_POLICY_SECONDS + 60)
        state = auto_merge.snapshot(self.hub.pr)
        with patch.dict(os.environ, {"AI_POLICY_SHADOW": "false"}):
            self.assertIsNone(policy_status.recover(self.hub.pr, HEAD))
            self.assertEqual(self.hub.status_writes(), [])
            _, outcome = auto_merge.recover_policy_state(self.hub.pr, state)
            self.assertEqual(outcome, "disabled")

    def test_pending_timeout_still_escalates_when_recovery_is_not_enabled(self):
        self.hub.statuses = [self.hub.status("pending", "Awaiting review", age=8000)]
        self.wait_marker(auto_merge.PENDING_POLICY_SECONDS + 60)
        state = auto_merge.snapshot(self.hub.pr)
        with patch.dict(os.environ, {"AI_POLICY_SHADOW": "false"}):
            self.assertTrue(auto_merge.pending_timeout(self.hub.pr, state, {}))
        self.assertTrue(any("central-ai-auto-merge-policy-escalated" in c["body"]
                            for c in self.hub.comments))

    def test_pending_timeout_reuses_evidence_before_disarming(self):
        self.hub.native_armed = True
        self.hub.statuses = [self.hub.status("pending", "Awaiting review", age=8000)]
        self.wait_marker(auto_merge.PENDING_POLICY_SECONDS + 60)
        state = auto_merge.snapshot(self.hub.pr)
        self.assertEqual(state["policy"], "pending")
        self.assertFalse(auto_merge.pending_timeout(
            self.hub.pr, state, {"autoMergeRequest": {"mergeMethod": "SQUASH"}}))
        self.assertTrue(self.hub.native_armed)
        self.assertEqual(self.hub.statuses[0]["state"], "success")
        self.assertFalse(any("policy-escalated" in c["body"] for c in self.hub.comments))
        self.assertTrue(any("policy-recovery" in c["body"] and "attempt=1" in c["body"]
                            for c in self.hub.comments))

    def test_recovery_is_bounded_by_durable_attempts_across_restarts(self):
        self.hub.statuses = [self.hub.status("pending", "Awaiting review", age=8000)]
        self.wait_marker(auto_merge.PENDING_POLICY_SECONDS + 60)
        self.recovery_marker(1, age=3600)
        self.recovery_marker(2, age=3000)
        state = auto_merge.snapshot(self.hub.pr)
        _, outcome = auto_merge.recover_policy_state(self.hub.pr, state)
        self.assertEqual(outcome, "exhausted")
        self.assertEqual(len([c for c in self.hub.comments
                              if "policy-recovery" in c["body"]]), 2)

    def test_transient_failure_is_one_visible_attempt_then_wait(self):
        self.hub.statuses = [self.hub.status("pending", "Awaiting review", age=8000)]
        self.wait_marker(auto_merge.PENDING_POLICY_SECONDS + 60)
        state = auto_merge.snapshot(self.hub.pr)
        with patch.object(policy_status, "recover",
                          side_effect=subprocess.TimeoutExpired("gh", 40)):
            _, outcome = auto_merge.recover_policy_state(self.hub.pr, state)
        self.assertEqual(outcome, "waiting")
        markers = [c for c in self.hub.comments if "policy-recovery" in c["body"]]
        self.assertEqual(len(markers), 1)
        self.assertIn("outcome=unavailable", markers[0]["body"])
        # Inside the interval a duplicate event is a no-op, not another write.
        _, outcome = auto_merge.recover_policy_state(self.hub.pr, state)
        self.assertEqual(outcome, "waiting")
        self.assertEqual(len([c for c in self.hub.comments
                              if "policy-recovery" in c["body"]]), 1)

    def test_pending_timeout_escalates_once_after_exhaustion(self):
        self.hub.native_armed = True
        self.hub.statuses = [self.hub.status("pending", "Awaiting review", age=8000)]
        self.wait_marker(auto_merge.PENDING_POLICY_SECONDS + 60)
        self.recovery_marker(1, age=3600)
        self.recovery_marker(2, age=3000)
        state = auto_merge.snapshot(self.hub.pr)
        self.assertTrue(auto_merge.pending_timeout(
            self.hub.pr, state, {"autoMergeRequest": {"mergeMethod": "SQUASH"}}))
        self.assertFalse(self.hub.native_armed)
        self.assertEqual(sum("central-ai-auto-merge-policy-escalated" in c["body"]
                             for c in self.hub.comments), 1)
        # A published success makes the timeout receipt moot, not absorbing.
        escalated = next(c for c in self.hub.comments
                         if "central-ai-auto-merge-policy-escalated" in c["body"])
        self.assertIsNotNone(recovery_policy.arm_policy_escalation(
            self.hub.comments, self.hub.pr))
        self.assertIsNone(recovery_policy.arm_policy_escalation(
            self.hub.comments, self.hub.pr, policy_success=True))
        self.assertTrue(escalated["body"].startswith(
            "<!-- central-ai-auto-merge-policy-escalated"))


class Diagnostics(RecoveryCase):
    def test_transient_timeout_retries_with_defined_backoff(self):
        with patch.object(subprocess, "check_output",
                          side_effect=[subprocess.TimeoutExpired("gh", 40), b"[]"]), \
                patch.object(review.time, "sleep") as sleep:
            self.assertEqual(review.gh("repos/example/repo"), b"[]")
            sleep.assert_called_once()

    def test_mergeability_names_the_required_context_not_a_generic_state(self):
        self.hub.statuses = [self.hub.status(
            "pending", "Awaiting an independent bounded review pass on this head")]
        detail = merge.policy_context_detail(HEAD)
        self.assertIn(policy_status.CONTEXT, detail)
        self.assertIn("pending", detail)
        self.assertIn(HEAD, detail)
        self.assertNotIn("opt-in", detail.lower())
        self.hub.statuses = []
        self.assertIn("has not been published", merge.policy_context_detail(HEAD))
        self.hub.statuses = [self.hub.status("success", "Independent review passed")]
        self.assertIn("another branch-protection requirement",
                      merge.policy_context_detail(HEAD))

    def test_direct_parity_never_invents_an_opt_in_for_the_native_path(self):
        state, detail = policy_status.direct_decision(self.hub.pr, self.hub.comments)
        self.assertEqual(state, "not-applicable")
        self.assertNotIn("opt-in", detail.lower())
        self.assertIn("native auto-merge", detail)

    def test_legacy_generic_mergeability_record_is_corrected_once(self):
        marker = (f"<!-- central-ai-merge-deferred head={HEAD} base={BASE} "
                  "reason=mergeability -->")
        existing = {"id": 77, "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                    "body": marker + "\n### Automatic merge deferred\n\n"
                            "GitHub mergeability is not clean."}
        detail = "GitHub mergeability is not clean: required context pending"
        with patch.object(review, "pr", return_value=self.hub.pr), \
                patch.object(review, "pages", return_value=[[existing]]), \
                patch.object(review, "gh") as gh:
            merge.report_deferred("mergeability", detail)
            self.assertIn("PATCH", gh.call_args.args)
            self.assertIn(detail, gh.call_args.args[-1])
        existing["body"] += " " + detail
        with patch.object(review, "pr", return_value=self.hub.pr), \
                patch.object(review, "pages", return_value=[[existing]]), \
                patch.object(review, "gh") as gh:
            merge.report_deferred("mergeability", detail)
            gh.assert_not_called()

    def test_armer_recovery_uses_existing_status_publication_permission(self):
        text = (Path(__file__).resolve().parents[1]
                / ".github/workflows/reconcile-review.yml").read_text()
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if line == "  reconcile_auto_merge:")
        end = next((j for j in range(start + 1, len(lines))
                    if re.match(r"^  [A-Za-z0-9_-]+:$", lines[j])), len(lines))
        block = "\n".join(lines[start:end])
        self.assertIn("statuses: write", block)
        self.assertIn("AI_POLICY_SHADOW: ${{ inputs.publish_ai_policy_shadow }}", block)
        self.assertNotIn("policy_recovery_opt_in", text)


if __name__ == "__main__":
    unittest.main()
