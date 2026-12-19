"""#537/#538: one frozen requirements view and a targeted policy wake."""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import issue_contract
import policy_status
import review

REPO = "example/repo"
APP = "central-ai-publisher[bot]"
OWNER = "r0w4n"
HEAD, BASE, POLICY = "a" * 40, "b" * 40, "c" * 40
ENDPOINT = f"https://api.github.com/repos/{REPO}/issues/42"
ENV = {"GITHUB_REPOSITORY": REPO, "AUTOMATION_PR_AUTHOR": APP, "APPROVED_BASE": "main",
       "PR_NUMBER": "42", "CENTRAL_SHA": POLICY, "AI_POLICY_SHADOW": "true",
       "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "123"}

PR = {"number": 42, "state": "open", "merged": False, "draft": False, "labels": [],
      "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
      "user": {"login": APP, "type": "Bot"},
      "body": ("<!-- central-ai-generated-pr -->\n"
               "<!-- central-ai-issue-claim id=11 sha256=" + "e" * 64 + " -->\n\nCloses #3")}
LIVE_ISSUE = {"number": 3, "state": "open", "user": {"login": OWNER, "type": "User"},
              "labels": [], "title": "Frozen title", "body": "Frozen requirement",
              "html_url": f"https://github.com/{REPO}/issues/3"}
FROZEN = {
    "issue": 3, "repository": REPO, "title": "Frozen title", "author": OWNER,
    "body": "Frozen requirement",
    "comments": [{"id": 7864311790, "body": "Owner clarification", "author": OWNER,
                  "author_type": "User", "created_at": "2026-12-19T10:00:00Z",
                  "html_url": f"https://github.com/{REPO}/issues/3#issuecomment-7864311790"}],
    "labels": [],
}
LIVE_COMMENT = {
    "id": 7864311790, "body": "Owner clarification", "created_at": "2026-12-19T10:00:00Z",
    "updated_at": "2026-12-19T10:00:00Z", "author_association": "OWNER", "commit_id": None,
    "in_reply_to_id": None, "line": None, "original_line": None, "path": None,
    "state": None, "submitted_at": None,
    "html_url": f"https://github.com/{REPO}/issues/3#issuecomment-7864311790",
    "user": {"login": OWNER, "type": "User"},
}


def trusted_comment(cid, body, age=0):
    return {"id": cid, "body": body, "issue_url": ENDPOINT,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "created_at": f"2026-12-19T18:0{age}:00Z",
            "updated_at": f"2026-12-19T18:0{age}:00Z"}


class FrozenRequirementsTests(unittest.TestCase):
    """Only the GitHub boundary is faked; review_context and digest are real."""

    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.request_id, self.claim_id = 100, 200
        self.live_issue = dict(LIVE_ISSUE)

    def pages(self, endpoint):
        if endpoint.endswith("/issues/3/comments?per_page=100"):
            return [[LIVE_COMMENT]]
        if endpoint.endswith("/pulls/42/reviews?per_page=100"):
            return [self.reviews]
        return [[]]

    def evidence(self, frozen=None):
        frozen = FROZEN if frozen is None else frozen
        view = issue_contract.frozen_issue(self.live_issue, frozen, 11)
        self.reviews = []
        with patch.object(review, "pages", side_effect=self.pages):
            digest = review.context_digest(review.review_context(PR, view, self.request_id))
        request = trusted_comment(self.request_id,
                                  f"<!-- central-ai-chain-review run=1 attempt=1 round=1 "
                                  f"head={HEAD} base={BASE} -->\n"
                                  "Independent review requested by the trusted workflow.")
        claim = trusted_comment(
            self.claim_id,
            f"<!-- central-ai-advisory-review comment={self.request_id} -->\n"
            f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
            f"```text\nCoverage: 1 file\n```\n"
            f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 "
            f"digest={digest} merge=1 -->")
        result = {"requirements": [{"requirement": "Frozen requirement", "source": "issue #3",
                                    "status": "met", "evidence": "a.py verified",
                                    "correction": ""}],
                  "coverage": ["a.py"], "findings": [], "limitations": [], "verdict": "pass"}
        assessment = trusted_comment(
            300, assessments.record(result, self.claim_id, HEAD, BASE, digest, POLICY,
                                    "d" * 40, {"a.py": "e" * 40}, chain_ready=True))
        return [request, claim, assessment]

    def assess(self, comments):
        with patch.object(policy_status.review, "api", return_value=self.live_issue), \
             patch.object(policy_status.issue_contract, "load",
                          return_value=(FROZEN, "e" * 64)), \
             patch.object(policy_status.review, "pages", side_effect=self.pages), \
             patch.object(policy_status.review, "owner_draft_hold", return_value=False):
            self.reviews = []
            return policy_status.assess(PR, comments=comments)

    def test_live_comment_metadata_does_not_invalidate_a_frozen_pass(self):
        decision = self.assess(self.evidence())
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "success"),
                         decision.description)

    def test_post_claim_issue_edits_do_not_change_the_frozen_scope(self):
        self.live_issue["title"] = "Owner edited the issue later"
        self.live_issue["body"] = "A completely different later request"
        decision = self.assess(self.evidence())
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "success"),
                         decision.description)

    def test_authorised_pr_feedback_after_the_request_still_invalidates(self):
        comments = self.evidence()
        comments.append({"id": 150, "body": "Please strengthen the test.",
                         "issue_url": ENDPOINT,
                         "user": {"login": OWNER, "type": "User"},
                         "created_at": "2026-12-19T18:05:00Z",
                         "updated_at": "2026-12-19T18:05:00Z"})
        decision = self.assess(comments)
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "pending"))
        self.assertIn("superseded", decision.description)

    def test_a_formal_change_request_remains_a_fail_closed_hold(self):
        comments = self.evidence()
        with patch.object(policy_status.review, "api", return_value=self.live_issue), \
             patch.object(policy_status.issue_contract, "load",
                          return_value=(FROZEN, "e" * 64)), \
             patch.object(policy_status.review, "pages", side_effect=self.pages), \
             patch.object(policy_status.review, "owner_draft_hold", return_value=False):
            self.reviews = [{"id": 1, "user": {"login": OWNER, "type": "User"},
                             "state": "CHANGES_REQUESTED"}]
            decision = policy_status.assess(PR, comments=comments)
        self.assertEqual(decision.kind, "ai-valid")
        # The review is part of the owner context, so the stale pass is
        # rejected before the explicit veto would even be consulted.
        self.assertNotEqual(decision.state, "success")
        self.assertIn("changed since review", decision.description)


class TargetedWakeTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_wake_dispatches_the_existing_policy_caller_for_the_live_pr(self):
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status.review, "api",
                          return_value={"default_branch": "main"}), \
             patch.object(policy_status.review, "gh") as gh, \
             patch.object(policy_status, "publish") as publish:
            self.assertTrue(policy_status.wake_policy("central-ai-policy.yml", HEAD))
        self.assertIn("/actions/workflows/central-ai-policy.yml/dispatches",
                      gh.call_args.args[0])
        self.assertIn("inputs[pr_number]=42", gh.call_args.args)
        self.assertNotIn("inputs[requeue_depth]", " ".join(gh.call_args.args))
        # A wake is a hint, never a second decision or a status write.
        publish.assert_not_called()

    def test_wake_without_a_handover_head_still_targets_the_live_pr(self):
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status.review, "api",
                          return_value={"default_branch": "main"}), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertTrue(policy_status.wake_policy("central-ai-policy.yml", ""))
        self.assertIn("inputs[pr_number]=42", gh.call_args.args)

    def test_wake_never_targets_a_moved_or_closed_pr(self):
        moved = {**PR, "head": {**PR["head"], "sha": "0" * 40}}
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.wake_policy("central-ai-policy.yml", HEAD))
            gh.assert_not_called()
        with patch.object(policy_status.review, "pr",
                          return_value={**PR, "state": "closed"}), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.wake_policy("central-ai-policy.yml"))
            gh.assert_not_called()

    def test_wake_requires_a_bounded_workflow_filename(self):
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.wake_policy(""))
            with self.assertRaises(ValueError):
                policy_status.wake_policy("../../evil")
            gh.assert_not_called()


def job(text, name):
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == f"  {name}:")
    end = next((j for j in range(start + 1, len(lines))
                if re.match(r"^  [A-Za-z0-9_-]+:$", lines[j])), len(lines))
    return "\n".join(lines[start:end])


class HandoffWiringTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_bounded_review_wakes_policy_in_a_least_privilege_job(self):
        text = (self.ROOT / ".github/workflows/bounded-review.yml").read_text()
        self.assertIn("      policy_wakeup_workflow:\n", text)
        wake = job(text, "wake_policy")
        self.assertIn("needs: final", wake)
        self.assertIn("needs.final.result == 'success'", wake)
        self.assertIn("inputs.policy_wakeup_workflow != ''", wake)
        self.assertIn("policy_status.py wake-policy", wake)
        self.assertIn("EXPECTED_HEAD: ${{ needs.final.outputs.head }}", wake)
        self.assertIn("actions: write", wake)
        self.assertNotIn("statuses: write", wake)
        # The status publisher keeps its existing, narrower grant.
        statuses = job(text, "publish_status")
        self.assertIn("statuses: write", statuses)
        self.assertNotIn("actions: write", statuses)
        self.assertNotIn("wake-policy", statuses)

    def test_central_review_passes_its_policy_caller(self):
        text = (self.ROOT / ".github/workflows/central-ai-review.yml").read_text()
        self.assertIn("      policy_wakeup_workflow: central-ai-policy.yml\n", text)

    def test_example_documents_the_optional_wake(self):
        text = (self.ROOT / "examples/bounded-review.yml").read_text()
        self.assertIn("# policy_wakeup_workflow:", text)

    def test_default_branch_run_completion_never_guesses_a_candidate(self):
        rows = [PR]
        event = {"workflow_run": {"head_sha": "0" * 40, "pull_requests": []}}
        self.assertEqual(policy_status.event_numbers("workflow_run", event, rows), set())


if __name__ == "__main__":
    unittest.main()
