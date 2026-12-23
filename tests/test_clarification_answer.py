"""An owner answer to a clarification is not terminal (#558)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import recovery_policy as policy

HEAD, BASE = "a" * 40, "b" * 40
PR = {"number": 42, "head": {"sha": HEAD}, "base": {"sha": BASE, "repo": {"full_name": "r0w4n/example"}}}


def comment(cid, body, login="github-actions[bot]", kind="Bot"):
    return {"id": cid, "body": body, "user": {"login": login, "type": kind},
            "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
            "created_at": "2026-12-20T09:00:00Z", "updated_at": "2026-12-20T09:00:00Z"}


CLAIM = comment(20, "<!-- central-ai-advisory-review comment=10 -->\n"
                    f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                    f"<!-- central-ai-owner-clarification head={HEAD} base={BASE} -->")


class ClarificationAnswer(unittest.TestCase):
    def terminal(self, comments, owner="r0w4n"):
        rows = [c for c in comments if policy.trusted(c, PR)]
        return policy.clarification_terminal(rows, HEAD, comments, owner)

    def test_unanswered_clarification_stays_terminal(self):
        self.assertTrue(self.terminal([CLAIM]))

    def test_owner_answer_clears_terminality(self):
        self.assertFalse(self.terminal([CLAIM, comment(21, "It is documented in #529.", "r0w4n", "User")]))

    def test_ai_command_is_not_an_answer(self):
        self.assertTrue(self.terminal([CLAIM, comment(21, "/ai review", "r0w4n", "User")]))

    def test_non_owner_reply_is_not_an_answer(self):
        self.assertTrue(self.terminal([CLAIM, comment(21, "same here", "mallory", "User")]))

    def test_older_owner_comment_is_not_an_answer(self):
        self.assertTrue(self.terminal([CLAIM, comment(11, "earlier", "r0w4n", "User")]))

    def test_answered_clarification_is_not_a_terminal_verdict(self):
        request = comment(19, f"<!-- central-ai-chain-review run=1 attempt=1 round=1 "
                              f"head={HEAD} base={BASE} -->")
        claim = comment(20, "<!-- central-ai-advisory-review comment=19 -->\n"
                            f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                            "```text\nCoverage: 1 changed file(s) reviewed.\n```\n"
                            f"<!-- central-ai-owner-clarification head={HEAD} base={BASE} -->")
        rows = [request, claim]
        self.assertEqual(policy.terminal_evidence(rows, PR, owner="r0w4n"),
                         "owner-clarification")
        answer = comment(21, "It is documented in #529.", "r0w4n", "User")
        self.assertEqual(policy.terminal_evidence(rows + [answer], PR, owner="r0w4n"), "")


if __name__ == "__main__":
    unittest.main()
