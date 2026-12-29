"""Advisory review accepts a stacked base; owned delivery stays strict."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import review  # noqa: E402

ENV = {"APPROVED_BASE": "main", "GITHUB_REPOSITORY": "r0w4n/Rudiment",
       "AUTO_ROUND": "0", "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]"}
BASE = "feat/zero-to-hero-z04a"
PR = {"number": 786, "state": "open", "merged": False,
      "base": {"ref": BASE, "repo": {"full_name": "r0w4n/Rudiment"}},
      "head": {"ref": "stage/z04a", "sha": "a" * 40,
               "repo": {"full_name": "r0w4n/Rudiment"}},
      "user": {"login": "r0w4n"}, "body": "Stacked stage change."}
STACK_PARENT = {"number": 900, "state": "open",
                "head": {"ref": BASE, "repo": {"full_name": "r0w4n/Rudiment"}},
                "base": {"ref": "main", "repo": {"full_name": "r0w4n/Rudiment"}}}


class StackedBaseTests(unittest.TestCase):
    def test_advisory_review_accepts_base_that_is_open_pr_head(self):
        with patch.dict(os.environ, ENV), \
             patch.object(review, "pages", return_value=[[STACK_PARENT]]) as pages:
            issue = review.check_manual_pr(PR)
            review.check_review_pr(PR)
        self.assertTrue(issue["_manual_pr"])
        endpoint = pages.call_args.args[0]
        self.assertIn("/pulls?state=open", endpoint)
        self.assertIn("head=r0w4n%3Afeat%2Fzero-to-hero-z04a", endpoint)

    def test_advisory_review_accepts_approved_base_directly(self):
        direct = {**PR, "base": {**PR["base"], "ref": "main"}}
        with patch.dict(os.environ, ENV), \
             patch.object(review, "pages") as pages:
            review.check_manual_pr(direct)
        pages.assert_not_called()

    def test_advisory_review_requires_own_base_repository(self):
        direct = {**PR, "base": {"ref": "main", "repo": {"full_name": "other/repo"}}}
        stacked = {**PR, "base": {**PR["base"],
                                  "repo": {"full_name": "other/repo"}}}
        for candidate in (direct, stacked):
            with self.subTest(candidate=candidate), patch.dict(os.environ, ENV), \
                 patch.object(review, "pages", return_value=[[STACK_PARENT]]):
                with self.assertRaisesRegex(ValueError, "Unapproved base"):
                    review.check_manual_pr(candidate)

    def test_advisory_review_still_refuses_arbitrary_unapproved_base(self):
        for base in ("random-branch", "feat/not-an-open-pr", "../main"):
            with self.subTest(base=base), patch.dict(os.environ, ENV), \
                 patch.object(review, "pages", return_value=[[]]):
                with self.assertRaisesRegex(ValueError, "Unapproved base"):
                    review.check_manual_pr({**PR, "base": {**PR["base"], "ref": base}})

    def test_advisory_review_refuses_closed_or_foreign_base_pr(self):
        for row in ({**STACK_PARENT, "state": "closed"},
                    {**STACK_PARENT, "number": 786},
                    {**STACK_PARENT, "head": {"ref": BASE, "repo": {
                        "full_name": "someone/fork"}}},
                    {**STACK_PARENT, "head": {"ref": "other-branch", "repo": {
                        "full_name": "r0w4n/Rudiment"}}}):
            with self.subTest(row=row), patch.dict(os.environ, ENV), \
                 patch.object(review, "pages", return_value=[[row]]):
                with self.assertRaisesRegex(ValueError, "Unapproved base"):
                    review.check_manual_pr(PR)

    def test_owned_delivery_check_still_requires_approved_base(self):
        with patch.dict(os.environ, ENV), \
             patch.object(review, "pages") as pages:
            with self.assertRaisesRegex(ValueError, "Unapproved base"):
                review.check_pr(PR)
        pages.assert_not_called()


if __name__ == "__main__":
    unittest.main()
