import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "scripts/adversarial-review/review.py"
spec = importlib.util.spec_from_file_location("review", path)
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)

class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.p = {"state": "open", "merged": False, "draft": False, "number": 42,
                  "head": {"sha": self.sha, "ref": "ai/issue-3",
                           "repo": {"full_name": "r0w4n/example"}},
                  "base": {"ref": "main", "sha": "b" * 40},
                  "user": {"login": "central-ai-publisher[bot]"},
                  "body": "<!-- central-ai-generated-pr -->"}
        self.env = {"GITHUB_REPOSITORY": "r0w4n/example", "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
                    "APPROVED_BASE": "main", "PR_NUMBER": "42", "COMMENT_ID": "123",
                    "TRIGGER_ACTOR": "r0w4n", "EVENT_HEAD": self.sha,
                    "REQUIRED_CHECKS": '["CI"]'}
        self.issue = {"state": "open", "user": {"login": "r0w4n"}, "body": "test",
                      "status": {"category": "started"}}
        self.comment = {"user": {"login": "r0w4n", "type": "User"},
                        "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                        "body": "/ai review " + self.sha, "created_at": "a", "updated_at": "a"}
        self.valid = {"verdict": "pass", "coverage": ["a.py"], "findings": [], "limitations": []}

    def test_pass(self):
        self.assertEqual(review.result(json.dumps(self.valid), ["a.py"])["verdict"], "pass")

    def test_incomplete_and_blocking_cannot_pass(self):
        for change in ({"coverage": []}, {"limitations": ["missing context"]},
                       {"findings": [{"severity": "high", "path": "a.py", "line": 1,
                                      "evidence": "bug", "impact": "crash", "correction": "fix"}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                review.result(json.dumps({**self.valid, **change}), ["a.py"])

    def test_malformed_and_unknown_file(self):
        for value in ("not JSON", json.dumps({**self.valid, "coverage": ["b.py"]}),
                      json.dumps({**self.valid, "verdict": "changes_required"})):
            with self.subTest(value=value), self.assertRaises(ValueError):
                review.result(value, ["a.py"])

    def test_human_acceptance_exact_head(self):
        with patch.dict(os.environ, self.env), patch.object(review, "api", return_value=self.comment):
            self.assertEqual(review.assert_comment(self.p), "123")
            for bad in ({"body": "/ai review extra"}, {"body": "/ai review " + "b" * 40},
                        {"user": {"login": "bot", "type": "Bot"}}, {"updated_at": "b"},
                        {"issue_url": "https://api.github.com/repos/r0w4n/example/issues/43"}):
                with self.subTest(bad=bad), patch.object(review, "api", return_value={**self.comment, **bad}):
                    with self.assertRaises(ValueError):
                        review.assert_comment(self.p)

    def gate_note(self, sha=None, **updates):
        sha = sha or self.sha
        return {"id": 100, "user": {"login": "github-actions[bot]", "type": "Bot"},
                "created_at": "2026-12-03T10:00:00Z", "updated_at": "2026-12-03T10:00:00Z",
                "body": f"<!-- adversarial-review-head: {sha} -->\n"
                        "When the functionality and CI pass, comment `/ai review` to request independent code review.\n\n"
                        f"Accepted preview commit: `{sha}`. A new commit requires fresh acceptance. The review does not merge the PR.",
                **updates}

    def test_short_acceptance_is_bound_to_trusted_notice(self):
        c = {**self.comment, "body": "/ai review", "created_at": "2026-12-03T10:01:00Z",
             "updated_at": "2026-12-03T10:01:00Z"}
        old = self.gate_note("b" * 40, id=99, created_at="2026-12-03T09:00:00Z", updated_at="2026-12-03T09:00:00Z")
        with patch.dict(os.environ, self.env), patch.object(review, "api", return_value=c):
            with patch.object(review, "pages", return_value=[[old], [self.gate_note()]]):
                self.assertEqual(review.assert_comment(self.p), "123")
                with self.assertRaises(ValueError):
                    review.assert_comment({**self.p, "head": {**self.p["head"], "sha": "b" * 40}})
            legacy = self.gate_note(body="When the functionality and CI pass, request independent code review of this exact commit:\n\n"
                                        f"`/ai review {self.sha}`\n\nA new commit requires fresh acceptance. The review does not merge the PR.")
            with patch.object(review, "pages", return_value=[[legacy]]):
                self.assertEqual(review.assert_comment(self.p), "123")
            for notes in ([], [old], [self.gate_note(user={"login": "attacker", "type": "User"})],
                          [self.gate_note(updated_at="2026-12-03T10:00:01Z")],
                          [self.gate_note(created_at=c["created_at"], updated_at=c["created_at"])],
                          [self.gate_note(), self.gate_note("b" * 40, id=101, created_at="2026-12-03T10:02:00Z",
                                                           updated_at="2026-12-03T10:02:00Z")]):
                with self.subTest(notes=notes), patch.object(review, "pages", return_value=[notes]), self.assertRaises(ValueError):
                    review.assert_comment(self.p)

    def test_provenance(self):
        with patch.dict(os.environ, self.env), patch.object(review, "api", return_value=self.issue):
            self.assertEqual(review.check_pr(self.p), self.issue)
            for bad in ({"draft": True}, {"state": "closed"}, {"body": ""},
                        {"user": {"login": "attacker"}}, {"head": {**self.p["head"], "repo": {"full_name": "fork/example"}}}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    review.check_pr({**self.p, **bad})

    def test_missing_pending_and_failed_ci(self):
        p = {**self.p, "mergeable": True}
        with patch.dict(os.environ, self.env):
            for rows in ([], [{"name": "CI", "status": "in_progress", "conclusion": None}],
                         [{"name": "CI", "status": "completed", "conclusion": "failure"}]):
                with patch.object(review, "pages", return_value=[{"check_runs": rows}]):
                    with self.assertRaises(ValueError):
                        review.checks_green(p)
            with patch.object(review, "pages", return_value=[{"check_runs": [{"name": "CI", "status": "completed", "conclusion": "success"}]}]):
                review.checks_green(p)

    def test_gate_ai_pending_and_fork_cannot_pass(self):
        with patch.dict(os.environ, self.env), patch.object(review, "previous", return_value=[]), \
                patch.object(review, "comment") as comment, patch.object(review, "latest_notice", return_value=None), \
                patch.object(review, "status") as status:
            with patch.object(review, "pr", return_value=self.p):
                review.gate()
                self.assertEqual(status.call_args.args[1], "pending")
                self.assertIn("comment `/ai review`", comment.call_args.args[0])
                self.assertIn(self.sha, comment.call_args.args[0])
            status.reset_mock()
            fork = {**self.p, "user": {"login": "attacker"}, "head": {**self.p["head"], "ref": "other", "repo": {"full_name": "fork/example"}}}
            with patch.object(review, "pr", return_value=fork), self.assertRaises(ValueError):
                review.gate()
            status.assert_not_called()

if __name__ == "__main__":
    unittest.main()
