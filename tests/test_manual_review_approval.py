"""Slice 11: manual review approves a clean exact head, blocks on findings."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import review  # noqa: E402

SHA = "a" * 40
BASE = "b" * 40
ENV = {"APPROVED_BASE": "main", "GITHUB_REPOSITORY": "r0w4n/example",
       "AUTO_ROUND": "0", "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
       "PR_NUMBER": "42", "COMMENT_ID": "123", "TRIGGER_ACTOR": "r0w4n",
       "GITHUB_EVENT_NAME": "issue_comment"}
PR = {"number": 42, "state": "open", "merged": False,
      "base": {"ref": "main", "sha": BASE, "repo": {"full_name": "r0w4n/example"}},
      "head": {"ref": "topic", "sha": SHA, "repo": {"full_name": "r0w4n/example"}},
      "user": {"login": "r0w4n"}, "body": "Manual change requirements."}
PASS = {"verdict": "pass", "coverage": ["a.py"],
        "requirements": [{"requirement": "Feature", "source": "PR description",
                          "status": "met", "evidence": "a.py:1 adds it",
                          "correction": ""}],
        "findings": [], "limitations": []}
FINDING = {"severity": "high", "path": "a.py", "line": 1,
           "evidence": "unsafe input", "impact": "failure", "correction": "validate"}
BLOCKING = {**PASS, "verdict": "changes_required", "findings": [FINDING]}


def run_publish(obj, saved_state, head=SHA, threads=None, prior_reviews=None):
    manual = {**PR, "head": {**PR["head"], "sha": head}}
    command = {"id": 123, "user": {"login": "r0w4n", "type": "User"},
               "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
               "body": "/ai review", "created_at": "a", "updated_at": "a"}
    saved = {"id": 9, "commit_id": head, "state": saved_state,
             "body": f"<!-- central-ai-manual-review comment=123 head={head} -->",
             "user": {"login": "github-actions[bot]"}}
    graphql = {"repository": {"pullRequest": {"reviewThreads": {
        "nodes": threads or [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}
    writes, resolved = [], []
    def graphql_api(query, fields):
        if "resolveReviewThread" in query:
            resolved.append(fields["threadId"])
            return {"resolveReviewThread": {"thread": {
                "id": fields["threadId"], "isResolved": True}}}
        return graphql
    def gh(endpoint, *args, **kwargs):
        if endpoint.endswith("/pulls/42/reviews"):
            writes.append(json.loads(kwargs["input_data"]))
            return json.dumps(saved)
        return "{}"
    with patch.dict(os.environ, ENV), \
         patch.object(review, "pr", return_value=manual), \
         patch.object(review, "api", return_value=command), \
         patch.object(review, "pages", return_value=[prior_reviews or []]), \
         patch.object(review, "review_graphql", side_effect=graphql_api), \
         patch.object(review, "gh", side_effect=gh) as write:
        issue = review.check_manual_pr(manual)
        digest = review.context_digest(review.review_context(manual, issue, "123"))
        result = review.publish_manual_review(
            "123", SHA, BASE, obj,
            [{"filename": "a.py", "patch": "@@ -0,0 +1 @@\n+content\n"}], digest)
    return result, writes, write, resolved


class ManualReviewApprovalTests(unittest.TestCase):
    def test_clean_pass_posts_real_approve_at_exact_head(self):
        result, writes, _, _ = run_publish(PASS, "APPROVED")
        self.assertTrue(result)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["event"], "APPROVE")
        self.assertEqual(writes[0]["commit_id"], SHA)
        self.assertEqual(review.native_review_event(PASS), "APPROVE")

    def test_blocking_findings_post_request_changes_with_inline_thread(self):
        result, writes, _, _ = run_publish(BLOCKING, "CHANGES_REQUESTED")
        self.assertTrue(result)
        self.assertEqual(writes[0]["event"], "REQUEST_CHANGES")
        self.assertEqual(len(writes[0]["comments"]), 1)
        self.assertEqual(writes[0]["comments"][0]["path"], "a.py")
        self.assertIn("central-ai-finding", writes[0]["comments"][0]["body"])

    def test_stale_head_is_refused_without_native_review_post(self):
        result, writes, _, _ = run_publish(PASS, "APPROVED", head="c" * 40)
        self.assertFalse(result)
        self.assertEqual(writes, [])

    def test_fixed_thread_is_resolved_by_next_passing_review(self):
        from review import assessments
        finding_id = assessments.finding_identity({**FINDING, "line": 1})
        fixed_thread = {"id": "THREAD1", "isResolved": False, "isOutdated": False,
                        "comments": {"nodes": [{"author": {"login": "github-actions[bot]"},
                                                "body": f"<!-- central-ai-finding id={finding_id} head={SHA} -->\nold"}]}}
        result, writes, _, resolved = run_publish(PASS, "APPROVED", threads=[fixed_thread])
        self.assertTrue(result)
        self.assertEqual(writes[0]["event"], "APPROVE")
        self.assertEqual(resolved, ["THREAD1"])

    def test_incomplete_review_does_not_approve(self):
        incomplete = {**PASS, "verdict": "incomplete", "coverage": []}
        self.assertEqual(review.native_review_event(incomplete), "COMMENT")

    def test_legacy_comment_pass_is_upgraded_to_approval(self):
        legacy = {"id": 8, "commit_id": SHA, "state": "COMMENTED",
                  "body": f"<!-- central-ai-manual-review comment=123 head={SHA} -->",
                  "user": {"login": "github-actions[bot]"}}
        result, writes, _, _ = run_publish(PASS, "APPROVED", prior_reviews=[legacy])
        self.assertTrue(result)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["event"], "APPROVE")

    def test_conflicting_prior_marker_still_blocks(self):
        blocking = {"id": 8, "commit_id": SHA, "state": "CHANGES_REQUESTED",
                    "body": f"<!-- central-ai-manual-review comment=123 head={SHA} -->",
                    "user": {"login": "github-actions[bot]"}}
        with self.assertRaises(review.ReviewPreSubmissionError):
            run_publish(PASS, "APPROVED", prior_reviews=[blocking])

    def test_exact_ai_review_on_manual_pr_routes_to_advisory(self):
        workflow = (ROOT / ".github/workflows/central-ai-review.yml").read_text()
        chain = workflow.split("  chain:\n", 1)[1].split("\n  advisory:\n", 1)[0]
        advisory = workflow.split("  advisory:\n", 1)[1].split("\n  wake_policy:\n", 1)[0]
        # Owned chain does not take owner-authored PR exact commands.
        self.assertIn("github.event.issue.user.login != 'r0w4n'", chain)
        # Advisory accepts exact /ai review on owner-authored manual PRs.
        self.assertIn("github.event.comment.body == '/ai review'", advisory)
        self.assertIn("github.event.issue.user.login == 'r0w4n'", advisory)
        self.assertIn("startsWith(github.event.comment.body, '/ai review ')", advisory)
        # No forbidden candidate trigger was added to the trusted caller.
        self.assertNotIn("pull_request_target:", workflow.split("permissions:", 1)[0])


if __name__ == "__main__":
    unittest.main()
