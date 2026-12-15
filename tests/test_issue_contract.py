"""Claim creation, immutable reuse, and downstream contract binding."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import issue_contract
import review
import merge

REPO = "r0w4n/example"
NUMBER = 7
ISSUE = {"number": NUMBER, "state": "open", "title": "Original title", "body": "Original acceptance",
         "user": {"login": "r0w4n", "type": "User"}, "labels": [{"name": "ai-task"}],
         "status": {"category": "planned"}}
OWNER_COMMENT = {"id": 10, "body": "Add keyboard use", "html_url": "https://github.com/r0w4n/example/issues/7#issuecomment-10",
                 "created_at": "2026-12-11T12:00:00Z", "user": {"login": "r0w4n", "type": "User"}}


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.comments = [OWNER_COMMENT]
        self.live = dict(ISSUE)
        self.created = None

    def pages(self, path):
        self.assertEqual(path, f"repos/{REPO}/issues/{NUMBER}/comments?per_page=100")
        return [list(self.comments)]

    def api(self, path, *args):
        if path == f"repos/{REPO}/issues/{NUMBER}" and not args:
            return dict(self.live)
        if path == f"repos/{REPO}/issues/{NUMBER}/comments" and args[:2] == ("-X", "POST"):
            self.created = {"id": 11, "body": args[-1][5:], "user": {"login": "github-actions[bot]", "type": "Bot"},
                            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{NUMBER}",
                            "created_at": "2026-12-11T12:01:00Z", "updated_at": "2026-12-11T12:01:00Z"}
            self.comments.append(self.created)
            return dict(self.created)
        if path == f"repos/{REPO}/issues/comments/11" and not args:
            return dict(self.created)
        raise AssertionError((path, args))

    def test_claim_is_reused_and_later_edits_do_not_change_contract(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            claim_id, checksum, value = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.assertEqual((claim_id, value["body"], value["comments"][0]["body"]),
                             (11, "Original acceptance", "Add keyboard use"))
            self.live["body"] = "Later request"
            self.comments.append({**OWNER_COMMENT, "id": 12, "body": "Later comment"})
            self.assertEqual(issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")[:2], (claim_id, checksum))
            self.assertEqual(issue_contract.load(REPO, NUMBER, claim_id, checksum)[0], value)

    def test_edited_claim_and_duplicate_claim_fail_closed(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.created["updated_at"] = "2026-12-11T12:02:00Z"
            with self.assertRaisesRegex(ValueError, "unedited trusted"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.created["updated_at"] = self.created["created_at"]
            self.comments.append({**self.created, "id": 12})
            with self.assertRaisesRegex(ValueError, "Multiple issue claims"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")

    def test_uncertain_post_is_reconciled_without_second_claim(self):
        def uncertain(path, *args):
            value = self.api(path, *args)
            if path.endswith("/comments") and args[:2] == ("-X", "POST"):
                raise OSError("response lost after GitHub stored the comment")
            return value
        with patch.object(issue_contract, "api", side_effect=uncertain), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaises(OSError):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            claim_id, _, _ = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.assertEqual(claim_id, 11)
            self.assertEqual(len([c for c in self.comments if c.get("id") == 11]), 1)

    def test_labeled_trigger_keeps_existing_status_policy(self):
        self.live["status"] = {"category": "backlog"}
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            self.assertEqual(issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")[0], 11)
        self.comments = [OWNER_COMMENT]
        self.created = None
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "status is no longer valid"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")

    def test_verified_admission_replaces_the_owner_status_gate(self):
        self.live["status"] = {"category": "backlog"}
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "status is no longer valid"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "dispatch")
            self.assertEqual(issue_contract.claim(REPO, NUMBER, "r0w4n", "admitted")[0], 11)

    def test_admitted_trigger_accepts_a_trusted_bot_author(self):
        self.live["user"] = {"login": "github-actions[bot]"}
        self.live["status"] = {"category": "backlog"}
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "owner-authored"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "dispatch")
            claim_id, _, value = issue_contract.claim(REPO, NUMBER, "r0w4n", "admitted")
            self.assertEqual(claim_id, 11)
            self.assertEqual(value["author"], "github-actions[bot]")

    def test_invalid_payload_and_marker_fail_closed(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            claim_id, checksum, _ = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            with self.assertRaisesRegex(ValueError, "digest changed"):
                issue_contract.load(REPO, NUMBER, claim_id, "0" * 64)
            self.created["body"] = self.created["body"].splitlines()[0] + "\n<!-- payload=invalid! -->\n" + issue_contract.NOTICE
            with self.assertRaisesRegex(ValueError, "Invalid issue claim payload"):
                issue_contract.load(REPO, NUMBER, claim_id, checksum)
            with self.assertRaisesRegex(ValueError, "claim marker"):
                issue_contract.marker_from_pr("<!-- central-ai-issue-claim broken -->")

    def test_review_uses_claimed_body_and_comments(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            claim_id, checksum, value = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.live["body"] = "Later request"
            # Model labels are mutable operational policy, not frozen requirements.
            self.live["labels"] = [{"name": "ai-task"}, {"name": "ai-model:glm-5.3"}]
            pr = {"number": 8, "state": "open", "merged": False,
                  "body": f"<!-- central-ai-generated-pr -->\n<!-- central-ai-issue-claim id={claim_id} sha256={checksum} -->\n\nCloses #7",
                  "user": {"login": "central-ai-publisher[bot]"},
                  "head": {"ref": "ai/issue-7", "repo": {"full_name": REPO}},
                  "base": {"ref": "main"}}
            env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]"}
            with patch.dict(os.environ, env), patch.object(review, "api", return_value=self.live), \
                 patch.object(review, "discussion") as discussion:
                frozen = review.check_pr(pr)
                context = review.review_context(pr, frozen, "99")
                self.assertEqual(context["issue"], value["body"])
                self.assertEqual(context["issue_comments"], value["comments"])
                self.assertEqual(merge.delivery_body_digest(pr, self.live), merge.issue_body_digest(value["body"]))
                self.assertNotIn("Later request", context["issue"])
                self.assertEqual(frozen["labels"], self.live["labels"])
                # PR conversation remains live; issue comments are frozen.
                self.assertEqual(discussion.call_count, 3)

    def test_owner_draft_hold_survives_bot_ready_until_owner_releases_it(self):
        owner = {"login": "r0w4n", "type": "User"}
        bot = {"login": "central-ai-publisher[bot]", "type": "Bot"}
        events = [{"id": 1, "event": "convert_to_draft", "actor": owner, "created_at": "2026-12-11T12:00:00Z"},
                  {"id": 2, "event": "ready_for_review", "actor": bot, "created_at": "2026-12-11T12:01:00Z"}]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), patch.object(review, "pages", return_value=[events]):
            self.assertTrue(review.owner_draft_hold({"number": 8}))
            events.append({"id": 3, "event": "ready_for_review", "actor": owner,
                           "created_at": "2026-12-11T12:02:00Z"})
            self.assertFalse(review.owner_draft_hold({"number": 8}))


if __name__ == "__main__":
    unittest.main()
