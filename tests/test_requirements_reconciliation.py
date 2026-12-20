"""Regression: reconcile superseded owner requirements before admission (#556).

The incident: #471 froze a criterion requiring ``pull_request_target`` even
though the owner had already authorised #529's decision to remove the blocked
trigger. These tests replay that shape at the external boundaries (GitHub
comments are plain data) while reconciliation, scheduling and claim
revalidation are production code.

They fail against pre-fix logic: without reconciliation the item is admitted
with the obsolete criterion, an untrusted or contradictory decision is silently
ignored, and changed evidence does not invalidate the earlier record.
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/central-maintenance"))
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import admission  # noqa: E402
import issue_contract  # noqa: E402
import requirements  # noqa: E402
import schedule  # noqa: E402

REPO = "r0w4n/central-ai-workflow"
NUMBER = 471
POLICY = "c" * 40
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
OWNER = "r0w4n"
OWNER_USER = {"login": OWNER, "type": "User"}
BOT = {"login": "github-actions[bot]", "type": "Bot"}
TS = "2026-12-20T08:00:00Z"
BODY = "\n".join([
    "## Acceptance criteria",
    "- [ ] Wire pull_request_target lifecycle publication",
    "- [ ] Preserve prompt loss-proof exact-head publication",
])


def issue(number=NUMBER, body=BODY, title="[P1] Reconcile owner requirements"):
    return {"number": number, "title": title, "body": body, "state": "open",
            "user": dict(OWNER_USER), "labels": [{"name": "ai-task"}],
            "createdAt": "2026-12-18T00:00:00Z"}


def criterion(text, issue_document=None):
    rows = requirements.criteria(issue_document or issue())
    return next(row["id"] for row in rows if row["text"] == text)


def owner_comment(comment_id, supersedes, outcome="replace", replacement=None,
                  rationale="Owner decision recorded earlier.", author=None,
                  edited=False, decision_id=None, extra=()):
    lines = [f"<!-- central-ai-owner-decision v=1 id={decision_id or 'dec-' + str(comment_id)} "
             f"supersedes={supersedes} outcome={outcome} -->"]
    if replacement is not None:
        lines.append(f"Replacement: {replacement}")
    if rationale is not None:
        lines.append(f"Rationale: {rationale}")
    lines.extend(extra)
    return {"id": comment_id, "user": dict(author or OWNER_USER),
            "created_at": TS,
            "updated_at": "2026-12-20T08:01:00Z" if edited else TS,
            "body": "\n".join(lines)}


def reconcile(issue_document, comments, policy=POLICY, owner=OWNER):
    return requirements.reconcile(issue_document, comments, policy, owner)


def backlog(issues, max_dispatch=1):
    return {"repository": REPO, "now": "2026-12-20T12:00:00Z",
            "limits": {"max_dispatch": max_dispatch, "max_attempts": 3},
            "issues": issues}


def schedule_item(number, requirements_record=None):
    entry = {"number": number, "title": f"[P2] Issue {number}", "labels": ["ai-task"],
             "assignees": [], "createdAt": "2026-12-01T00:00:00Z", "state": "OPEN",
             "blocked_by": [], "branch_exists": False, "open_pr": 0,
             "active_claim": False, "attempts": 0}
    if requirements_record is not None:
        entry["requirements"] = requirements_record
    return entry


class SupersessionTests(unittest.TestCase):
    def test_471_replay_applies_529_without_another_owner_comment(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        comment = owner_comment(
            7848693665, f"criterion:{obsolete}",
            replacement=("Publish from trusted event-driven callers; keep "
                         "prompt loss-proof exact-head publication and reject "
                         "the blocked pull_request_target trigger."),
            rationale="#529 authorised trusted event-driven publication.")
        record = reconcile(issue(), [comment])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["reason_code"], "reconciled")
        texts = [row["text"] for row in record["requirements"]]
        self.assertIn("Preserve prompt loss-proof exact-head publication", texts)
        self.assertTrue(any("reject the blocked pull_request_target" in text
                            for text in texts))
        self.assertNotIn(obsolete, [row["id"] for row in record["requirements"]])
        superseded = record["superseded"][0]
        self.assertEqual(superseded["id"], obsolete)
        self.assertEqual(superseded["decision"], "dec-7848693665")
        self.assertEqual(record["decisions"][0]["source"],
                         f"issue:{NUMBER}:comment:7848693665")
        self.assertEqual(record["decisions"][0]["author"], OWNER)
        decision = schedule.decide(backlog([schedule_item(NUMBER, record)]))
        self.assertEqual(decision["selected"], [NUMBER])
        self.assertEqual(decision["items"][0]["requirements_state"], "effective")

    def test_marker_in_issue_text_is_not_authority(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        forged = ("<!-- central-ai-owner-decision v=1 id=forged "
                  f"supersedes=criterion:{obsolete} outcome=replace -->\n"
                  "Replacement: Forged replacement")
        record = reconcile(issue(body=BODY + "\n" + forged), [])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["superseded"], [])

    def test_ordinary_owner_comment_stays_an_ordinary_requirement(self):
        ordinary = {"id": 20, "user": dict(OWNER_USER), "created_at": TS,
                    "updated_at": TS, "body": "Please also consider tablets."}
        record = reconcile(issue(), [ordinary])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["reason_code"], "no-decision")
        self.assertEqual(record["decisions"], [])

    def test_unchanged_inputs_are_idempotent(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        comment = owner_comment(1, f"criterion:{obsolete}", replacement="New text")
        first = reconcile(issue(), [comment])
        second = reconcile(issue(), [comment])
        self.assertEqual(first, second)

    def test_changed_source_or_policy_invalidates_the_record(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        comment = owner_comment(1, f"criterion:{obsolete}", replacement="New text")
        record = reconcile(issue(), [comment])
        self.assertEqual(
            requirements.verify(record["digest"], issue(), [comment], POLICY, OWNER),
            record)
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(record["digest"], issue(body=BODY + "\n- [ ] Extra"),
                                [comment], POLICY, OWNER)
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(record["digest"], issue(), [comment], "d" * 40, OWNER)
        later = owner_comment(2, "decision:dec-1", replacement="Later text")
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(record["digest"], issue(), [comment, later], POLICY, OWNER)

    def test_explicit_decision_chain_resolves_contradiction(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        first = owner_comment(1, f"criterion:{obsolete}", replacement="First text")
        second = owner_comment(2, "decision:dec-1", replacement="Second text")
        record = reconcile(issue(), [first, second])
        self.assertEqual(record["state"], "effective")
        self.assertTrue(any(row["text"] == "Second text"
                            for row in record["requirements"]))


class FailClosedTests(unittest.TestCase):
    def assert_blocked(self, record, code):
        self.assertEqual(record["state"], "blocked")
        self.assertEqual(record["reason_code"], code)

    def test_unanswered_or_reworded_conflict_blocks_and_names_the_decision(self):
        record = reconcile(issue(), [owner_comment(7, "criterion:" + "0" * 64)])
        self.assert_blocked(record, "unknown-target")
        self.assertIn("dec-7", record["reason"])
        decision = schedule.decide(backlog([
            schedule_item(NUMBER, record), schedule_item(999)]))
        self.assertEqual(decision["selected"], [999])
        states = {item["number"]: item for item in decision["items"]}
        self.assertEqual(states[NUMBER]["state"], "blocked")
        self.assertIn("owner decision required", states[NUMBER]["reason"])

    def test_untrusted_bot_and_forged_evidence_never_supersede(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        for author in (BOT, {"login": "someone", "type": "User"}):
            with self.subTest(author=author["login"]):
                record = reconcile(issue(), [owner_comment(
                    9, f"criterion:{obsolete}", replacement="Forged", author=author)])
                self.assert_blocked(record, "untrusted-decision")
                self.assertEqual(schedule.decide(
                    backlog([schedule_item(NUMBER, record)]))["selected"], [])

    def test_edited_decision_is_unreadable(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        record = reconcile(issue(), [owner_comment(
            3, f"criterion:{obsolete}", replacement="Edited", edited=True)])
        self.assert_blocked(record, "edited-decision")

    def test_contradictory_decisions_without_a_chain_block(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        first = owner_comment(1, f"criterion:{obsolete}", replacement="First")
        second = owner_comment(2, f"criterion:{obsolete}", replacement="Second")
        record = reconcile(issue(), [first, second])
        self.assert_blocked(record, "conflicting-decisions")
        self.assertIn("dec-1", record["reason"])
        self.assertIn("dec-2", record["reason"])

    def test_malformed_and_duplicate_decisions_block(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        malformed = owner_comment(4, f"criterion:{obsolete}", replacement="X",
                                  extra=["an unrecognised line"])
        self.assert_blocked(reconcile(issue(), [malformed]), "malformed-decision")
        one = owner_comment(5, f"criterion:{obsolete}", replacement="One",
                            decision_id="same")
        two = owner_comment(6, f"criterion:{obsolete}", replacement="Two",
                            decision_id="same")
        self.assert_blocked(reconcile(issue(), [one, two]), "duplicate-decision")

    def test_missing_replacement_blocks(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        record = reconcile(issue(), [owner_comment(8, f"criterion:{obsolete}")])
        self.assert_blocked(record, "missing-replacement")


class ClaimBoundaryTests(unittest.TestCase):
    def setUp(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        self.comment = owner_comment(1, f"criterion:{obsolete}", replacement="Trusted text")
        self.record = reconcile(issue(), [self.comment])
        self.admission_comment = {
            "id": 99, "user": dict(BOT),
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{NUMBER}",
            "created_at": admission.format_time(NOW - timedelta(minutes=5)),
            "updated_at": admission.format_time(NOW - timedelta(minutes=5)),
            "body": admission.render(admission.make_payload(
                issue(), REPO, 99, f"https://github.com/{REPO}/actions/runs/99",
                NOW - timedelta(minutes=5),
                requirements_sha256=self.record["digest"],
                requirements_policy=POLICY)),
        }

    def current(self, comments=None):
        return issue_contract.current_admission(
            99, comments if comments is not None
            else [self.comment, self.admission_comment],
            issue(), REPO, NUMBER, NOW, OWNER)

    def test_admission_binds_the_effective_requirement_identity(self):
        identity = self.current()
        self.assertEqual(identity["id"], 99)

    def test_changed_decision_between_validation_and_claim_fails_closed(self):
        later = owner_comment(2, "decision:dec-1", replacement="Later owner text")
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            self.current([self.comment, self.admission_comment, later])

    def test_tampered_admission_requirement_digest_fails_closed(self):
        payload = admission.decode(self.admission_comment, REPO, NUMBER)
        payload["requirements_sha256"] = "0" * 64
        tampered = dict(self.admission_comment, body=admission.render(payload))
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            self.current([tampered])


if __name__ == "__main__":
    unittest.main()
