"""Trusted admission contract for autonomous Central maintenance (#237)."""
import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "admission", ROOT / "scripts/central-maintenance/admission.py")
admission = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(admission)

REPO = "r0w4n/central-ai-workflow"
NOW = datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc)
RUN_URL = f"https://github.com/{REPO}/actions/runs/12345"
ISSUE = {"number": 7, "state": "open", "title": "Fix delivery",
         "body": "Acceptance criteria", "labels": ["bug", "ai-task"]}


def issue(**changes):
    value = json.loads(json.dumps(ISSUE))
    value.update(changes)
    return value


def payload(**changes):
    value = admission.make_payload(issue(), REPO, 12345, RUN_URL, NOW)
    value.update(changes)
    return value


def comment(value=None, **changes):
    result = {
        "id": 77,
        "user": {"login": "github-actions[bot]", "type": "Bot"},
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/7",
        "created_at": "2026-12-14T23:00:00Z",
        "updated_at": "2026-12-14T23:00:00Z",
        "body": admission.render(value or payload()),
    }
    result.update(changes)
    return result


class AdmissionContract(unittest.TestCase):
    def test_snapshot_is_order_independent_and_binds_content(self):
        base = admission.snapshot_sha256(issue())
        self.assertEqual(base, admission.snapshot_sha256(
            issue(labels=["ai-task", "bug"])))
        for changed in (issue(title="Other"), issue(body=""),
                        issue(labels=["ai-task"])):
            self.assertNotEqual(base, admission.snapshot_sha256(changed))

    def test_claim_round_trip(self):
        value = admission.verify(issue(), comment(), REPO, NOW + timedelta(minutes=1))
        self.assertEqual(value["attempt"], 1)
        self.assertEqual(value["snapshot_sha256"], admission.snapshot_sha256(issue()))

    def test_foreign_author_is_rejected(self):
        forged = comment(user={"login": "someone", "type": "User"})
        with self.assertRaisesRegex(ValueError, "automation identity"):
            admission.decode(forged, REPO, 7)

    def test_edited_claim_is_rejected(self):
        edited = comment(updated_at="2026-12-14T23:05:00Z")
        with self.assertRaisesRegex(ValueError, "edited"):
            admission.decode(edited, REPO, 7)

    def test_tampered_payload_is_rejected(self):
        valid = comment()
        other = admission.render(payload(attempt=2)).splitlines()[1]
        tampered = dict(valid, body="\n".join([valid["body"].splitlines()[0], other]))
        with self.assertRaisesRegex(ValueError, "content changed"):
            admission.decode(tampered, REPO, 7)

    def test_issue_change_after_admission_is_rejected(self):
        for changed in (issue(title="Changed"), issue(body="Changed"),
                        issue(labels=["bug", "ai-task", "enhancement"])):
            with self.assertRaisesRegex(ValueError, "changed after admission"):
                admission.verify(changed, comment(), REPO, NOW)

    def test_removed_ai_task_label_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "ai-task"):
            admission.verify(issue(labels=["bug"]), comment(), REPO, NOW)

    def test_closed_issue_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "not open"):
            admission.verify(issue(state="closed"), comment(), REPO, NOW)

    def test_expired_and_future_claims_are_rejected(self):
        for now in (NOW + timedelta(hours=3), NOW - timedelta(hours=1)):
            with self.assertRaisesRegex(ValueError, "not current"):
                admission.verify(issue(), comment(), REPO, now)

    def test_expected_comment_id_must_match(self):
        with self.assertRaisesRegex(ValueError, "comment id"):
            admission.verify(issue(), comment(), REPO, NOW, expected_id=78)
        admission.verify(issue(), comment(), REPO, NOW, expected_id=77)

    def test_repository_mismatch_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "another issue"):
            admission.decode(comment(), "r0w4n/other", 7)

    def test_attempt_is_bounded(self):
        for attempt in (0, admission.MAX_ATTEMPTS + 1):
            with self.assertRaisesRegex(ValueError, "Attempt"):
                admission.make_payload(issue(), REPO, 12345, RUN_URL, NOW,
                                       attempt=attempt)

    def test_release_revokes_claim_but_preserves_attempt_history(self):
        receipt = comment(body="<!-- central-ai-admission-released claim=77 -->\nReleased", id=78)
        with self.assertRaisesRegex(ValueError, "released"):
            admission.verify(issue(), comment(), REPO, NOW, comments=[receipt])
        claims = admission.claim_list([comment(), receipt], REPO, 7, NOW)
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["attempt"], 1)
        self.assertFalse(claims[0]["active"])
        for fake in (dict(receipt, user={"login": "stranger", "type": "User"}),
                     dict(receipt, updated_at="2026-12-15T00:00:00Z"),
                     dict(receipt, issue_url="https://api.github.com/repos/r0w4n/other/issues/7")):
            admission.verify(issue(), comment(), REPO, NOW, comments=[fake])

    def test_newer_admission_supersedes_older_claim_for_stale_writers(self):
        later = comment(body=admission.render(admission.make_payload(
            issue(), REPO, 12346, RUN_URL, NOW + timedelta(minutes=1))),
            id=88, created_at="2026-12-14T23:01:00Z",
            updated_at="2026-12-14T23:01:00Z")
        with self.assertRaisesRegex(ValueError, "superseded"):
            admission.verify(issue(), comment(), REPO, NOW + timedelta(minutes=2),
                             comments=[comment(), later])
        # The current claim still verifies.
        admission.verify(issue(), later, REPO, NOW + timedelta(minutes=2),
                         expected_id=88, comments=[comment(), later])

    def test_claim_list_marks_expiry_and_ignores_forged(self):
        old = admission.make_payload(
            issue(), REPO, 12345, RUN_URL, NOW - timedelta(hours=4))
        comments = [comment(), comment(old), comment(user={"login": "stranger", "type": "User"})]
        claims = admission.claim_list(comments, REPO, 7, NOW)
        self.assertEqual([entry["active"] for entry in claims], [False, True])


if __name__ == "__main__":
    unittest.main()
