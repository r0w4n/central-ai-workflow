"""Trusted terminal worker status reconciliation and idempotence."""
import sys
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import reconcile

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
HEAD = "a" * 40
PR = {"number": 42, "head": {"sha": HEAD}, "base": {"repo": {"full_name": "example/repo"}}}
URL = "https://api.github.com/repos/example/repo/issues/42"


def comment(marker, age=1000):
    at = (NOW - timedelta(seconds=age)).isoformat()
    return {"id": 9, "body": marker + "\nStill running", "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": URL, "created_at": at, "updated_at": at}


class StatusReconciliation(unittest.TestCase):
    def test_candidate_waits_for_observation_window(self):
        row = comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 status=in_progress run=11 head={HEAD} -->")
        self.assertEqual(reconcile.stale_status_run_ids(PR, [row], NOW), {"11"})
        recent = {**row, "updated_at": (NOW - timedelta(seconds=10)).isoformat()}
        self.assertEqual(reconcile.stale_status_run_ids(PR, [recent], NOW), set())
        self.assertEqual(reconcile.stale_status_run_ids(PR,
                         [{**row, "user": {"login": "attacker", "type": "User"}}], NOW), set())

    def test_active_or_recent_worker_is_never_escalated(self):
        row = comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 status=in_progress run=11 head={HEAD} -->")
        for observed, age in (({"11": {"status": "in_progress"}}, 1000),
                              ({"11": {"status": "completed"}}, 10),
                              ({"11": {"status": "unknown"}}, 1000)):
            item = {**row, "updated_at": (NOW - timedelta(seconds=age)).isoformat()}
            with patch.object(reconcile.review, "repo", return_value="repos/example/repo"), \
                 patch.object(reconcile.review, "gh") as write:
                self.assertFalse(reconcile.reconcile_terminal_statuses(PR, [item], observed, NOW))
                write.assert_not_called()

    def test_completed_stale_status_is_closed_once(self):
        row = comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 status=in_progress run=11 head={HEAD} -->")
        with patch.object(reconcile.review, "repo", return_value="repos/example/repo"), \
             patch.object(reconcile.review, "api", return_value=row), \
             patch.object(reconcile.review, "gh") as write:
            self.assertTrue(reconcile.reconcile_terminal_statuses(PR, [row],
                            {"11": {"status": "completed", "html_url": "https://example.test/run/11"}}, NOW))
            self.assertIn("status=escalated", write.call_args.args[-1])
            self.assertIn("exact-head CI", write.call_args.args[-1])
            terminal = {**row, "body": write.call_args.args[-1][5:]}
            self.assertFalse(reconcile.reconcile_terminal_statuses(PR, [terminal],
                             {"11": {"status": "completed"}}, NOW))
            self.assertEqual(write.call_count, 1)

    def test_changed_comment_and_untrusted_marker_fail_closed(self):
        row = comment("<!-- central-ai-revision comment=7 status=accepted run=11 -->")
        with patch.object(reconcile.review, "repo", return_value="repos/example/repo"), \
             patch.object(reconcile.review, "api", return_value={**row, "body": "updated elsewhere"}), \
             patch.object(reconcile.review, "gh") as write:
            self.assertFalse(reconcile.reconcile_terminal_statuses(PR, [row],
                             {"11": {"status": "completed"}}, NOW))
            self.assertFalse(reconcile.reconcile_terminal_statuses(PR,
                             [{**row, "user": {"login": "human", "type": "User"}}],
                             {"11": {"status": "completed"}}, NOW))
            write.assert_not_called()


    def test_owner_pr_review_moves_the_requirements_digest(self):
        # #533: an owner APPROVED review is part of the review context, so it
        # must also move the requirements digest; otherwise a pinned review goes
        # stale without changing the recovery scope.
        pull = {"number": 42, "head": {"ref": "ai/issue-3"}}
        issue = {"title": "Deliver the feature", "body": "Acceptance criteria"}
        endpoint = "https://api.github.com/repos/example/repo"
        reviews = [[]]
        rows = {
            f"{endpoint}/pulls/42/reviews?per_page=100": reviews,
            f"{endpoint}/issues/3/comments?per_page=100": [[]],
        }

        def digest():
            with patch.object(reconcile.review, "pages",
                              side_effect=lambda url: rows.get(url, [[]])):
                return reconcile.requirements_digest(issue, [], endpoint, pull, {})

        baseline = digest()
        reviews[:] = [[{"user": {"login": "r0w4n", "type": "User"},
                        "state": "APPROVED", "body": ""}]]
        approved = digest()
        self.assertNotEqual(baseline, approved)
        self.assertEqual(approved, digest())
        reviews[:] = [[{"user": {"login": "r0w4n", "type": "User"},
                        "state": "CHANGES_REQUESTED", "body": "Please narrow scope"}]]
        self.assertNotEqual(approved, digest())
        # Bot reviews are automation, not owner requirements.
        reviews[:] = [[{"user": {"login": "github-actions[bot]", "type": "Bot"},
                        "state": "COMMENTED", "body": "status"}]]
        self.assertEqual(baseline, digest())

    def test_verification_obligation_is_recorded_once(self):
        head, base = "a" * 40, "b" * 40
        pull = {"number": 42, "head": {"sha": head},
                "base": {"sha": base, "repo": {"full_name": "example/repo"}}}
        stamp = (NOW - timedelta(seconds=1000)).isoformat()

        def row(body, cid):
            return {"id": cid, "body": body,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": URL, "created_at": stamp, "updated_at": stamp,
                    "html_url": f"https://github.com/example/repo/pull/42#issuecomment-{cid}"}

        claim = row("<!-- central-ai-advisory-review comment=7 -->\n"
                    f"### Independent AI review: incomplete\nReviewed commit: `{head}` "
                    f"(base `{base}`).\n\n```text\nCoverage: 1 file\n```", 70)
        obj = {"requirements": [{"requirement": "Live handover scenario",
                                 "source": "issue #460", "status": "unverified",
                                 "evidence": "hosted evidence unavailable", "correction": ""}],
               "findings": [], "verdict": "incomplete", "coverage": ["a.py"], "limitations": []}
        record = row(assessments.record(obj, "70", head, base, "d" * 64, "c" * 40,
                                        "f" * 40, {"a.py": "1" * 40}), 71)
        with patch.object(reconcile.review, "repo", return_value="repos/example/repo"), \
             patch.object(reconcile.review, "gh") as write:
            first = reconcile.record_verification_obligation(pull, [claim, record])
            self.assertIsNotNone(first)
            self.assertEqual(write.call_count, 1)
            written = row(write.call_args.args[-1][len("body="):], 72)
            second = reconcile.record_verification_obligation(pull, [claim, record, written])
            self.assertEqual(second["obligation"], first["obligation"])
            self.assertEqual(write.call_count, 1)
            # An untrusted assessment never creates an obligation.
            self.assertIsNone(reconcile.record_verification_obligation(
                pull, [{**claim, "user": {"login": "other", "type": "User"}}, record]))
            self.assertEqual(write.call_count, 1)


if __name__ == "__main__":
    unittest.main()
