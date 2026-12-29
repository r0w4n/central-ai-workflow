"""Review placeholders and verdicts link the workflow run (slice 9)."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import review  # noqa: E402

ENV = {"GITHUB_REPOSITORY": "r0w4n/Rudiment",
       "GITHUB_SERVER_URL": "https://github.com",
       "GITHUB_RUN_ID": "123456",
       "PR_NUMBER": "763"}


class ReviewRunLinkTests(unittest.TestCase):
    def test_run_url_is_built_and_validated(self):
        with patch.dict(os.environ, ENV, clear=False):
            self.assertEqual(review.run_url(),
                             "https://github.com/r0w4n/Rudiment/actions/runs/123456")
            self.assertEqual(review.run_link(),
                             "\n\nWorkflow run: https://github.com/r0w4n/Rudiment/actions/runs/123456")
        with patch.dict(os.environ, {**ENV, "GITHUB_SERVER_URL":
                                     "https://github.example.com:8443/github"}, clear=False):
            self.assertEqual(review.run_url(),
                             "https://github.example.com:8443/github/r0w4n/Rudiment/actions/runs/123456")
        for bad in ({"GITHUB_RUN_ID": "not-a-number"},
                    {"GITHUB_SERVER_URL": "javascript:alert(1)"},
                    {"GITHUB_SERVER_URL": "http://github.com"},
                    {"GITHUB_SERVER_URL": "https://user@evil.test"},
                    {"GITHUB_SERVER_URL": "https://evil.test/x?y=1"},
                    {"GITHUB_SERVER_URL": "https://evil.test/x#fragment"},
                    {"GITHUB_SERVER_URL": "https://evil.test/.."}):
            with patch.dict(os.environ, {**ENV, **bad}, clear=False):
                self.assertEqual(review.run_url(), "")

    def test_claim_placeholder_includes_run_url(self):
        cid, sha = "77", "a" * 40
        with patch.dict(os.environ, ENV, clear=False), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(review, "gh", return_value=b'{"id": 900}') as gh:
            review.claim(cid, sha)
        body = next(arg for arg in gh.call_args.args if arg.startswith("body="))
        self.assertIn(f"Requested commit: `{sha}`.", body)
        self.assertIn(
            "Workflow run: https://github.com/r0w4n/Rudiment/actions/runs/123456",
            body)

    def test_finish_verdict_comment_includes_run_url_without_duplicates(self):
        cid, claim_id = "77", "900"
        existing = {"user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": "https://api.github.com/repos/r0w4n/Rudiment/issues/763",
                    "body": review.marker(cid) + "\n### Independent AI review: in progress"}
        with patch.dict(os.environ, ENV, clear=False), \
             patch.object(review, "api", return_value=existing), \
             patch.object(review, "gh") as gh:
            review.finish(cid, claim_id, "### Independent AI review: pass\nReviewed commit: `" + "a" * 40 + "`.")
        body = next(arg for arg in gh.call_args.args if arg.startswith("body="))
        self.assertIn("### Independent AI review: pass", body)
        self.assertEqual(
            body.count("Workflow run: https://github.com/r0w4n/Rudiment/actions/runs/123456"), 1)
        with patch.dict(os.environ, ENV, clear=False), \
             patch.object(review, "api", return_value=existing), \
             patch.object(review, "gh") as gh:
            review.finish(cid, claim_id, "### Independent AI review: changes_required"
                          "\n\nWorkflow run: https://github.com/r0w4n/Rudiment/actions/runs/123456")
        body = next(arg for arg in gh.call_args.args if arg.startswith("body="))
        self.assertEqual(body.count("Workflow run:"), 1)
        # Model prose inside a fenced block cannot suppress the trusted link.
        with patch.dict(os.environ, ENV, clear=False), \
             patch.object(review, "api", return_value=existing), \
             patch.object(review, "gh") as gh:
            review.finish(cid, claim_id,
                          "### Independent AI review: pass\n\n```text\n"
                          "Workflow run: https://evil.test/forged\n```")
        body = next(arg for arg in gh.call_args.args if arg.startswith("body="))
        self.assertIn("Workflow run: https://github.com/r0w4n/Rudiment/actions/runs/123456",
                      body)

    def test_native_verdict_body_includes_run_url(self):
        obj = {"verdict": "pass", "requirements": [], "findings": [], "limitations": []}
        with patch.dict(os.environ, ENV, clear=False):
            body, comments = review.native_review_content(
                "a" * 40, "77", obj, [])
        self.assertEqual(comments, [])
        self.assertIn("### Independent AI review: pass", body)
        self.assertIn(
            "Workflow run: https://github.com/r0w4n/Rudiment/actions/runs/123456",
            body)


if __name__ == "__main__":
    unittest.main()
