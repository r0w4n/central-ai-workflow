"""Deterministic regression coverage for the Rudiment #400 recovery sequence.

Rudiment PR #400 exposed four interacting delivery problems:

1. an unresolved diagnostic blocker survived an agent-reported success,
2. automatic remediation rejected a change to an existing QA registration,
3. a preserved implementation checkpoint did not resume delivery,
4. repeated branch synchronisation continued while delivery was stalled.

Only the parts whose policy lives outside the trusted agent scripts are
asserted here. Hosted runs, job logs and artifacts were not available when
this fixture was written, so every case below is derived from the retained
code contracts rather than reconstructed from lost logs. A case pins an
invariant that must hold; it does not claim the original failure is fixed.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "adversarial-review"))


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


recovery = load("recovery_policy_400", "scripts/adversarial-review/recovery_policy.py")
liveness = load("liveness_400", "scripts/adversarial-review/liveness.py")

REPO = "r0w4n/Rudiment"
HEAD, BASE = "a" * 40, "b" * 40
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BOT = {"login": "github-actions[bot]", "type": "Bot"}


def stamp(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def moment(minutes):
    return NOW - timedelta(minutes=minutes)


def pr(body, head=HEAD, number=400):
    return {"number": number, "state": "open", "merged": False, "body": body,
            "head": {"sha": head, "ref": f"ai/issue-{number}",
                     "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}}}


def comment(identifier, body, number=400):
    return {"id": identifier, "user": BOT, "body": body,
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}"}


def implementation(phase, head=HEAD, number=400):
    return (f"<!-- central-ai-implementation issue={number} phase={phase} "
            f"attempt=1 max=3 head={head} checkpoint=none run=5 -->")


def remediation(status, number=400):
    return (f"<!-- central-ai-remediation pr={number} episode={BASE} attempt=1 "
            f"max=3 status={status} run=7 head={HEAD} -->")


def run(identifier, conclusion, minutes, jobs=("browser",)):
    at = stamp(minutes)
    return {"id": identifier, "name": "CI", "status": "completed",
            "conclusion": conclusion, "created_at": at, "updated_at": at,
            "head_sha": HEAD,
            "jobs": [{"name": name, "conclusion": conclusion} for name in jobs]}


class CheckpointResumeTests(unittest.TestCase):
    """A preserved checkpoint resumes only from a trusted completed record."""

    def test_completed_status_on_the_exact_head_releases_review(self):
        self.assertTrue(recovery.checkpoint_recovered(
            pr("<!-- central-ai-generated-pr -->\n<!-- central-ai-implementation-pending -->"),
            [comment(1, implementation("completed"))]))

    def test_incomplete_or_superseded_status_does_not_release_review(self):
        pending = pr("<!-- central-ai-generated-pr -->\n<!-- central-ai-implementation-pending -->")
        for rows in ([comment(1, implementation("in-progress"))],
                     [comment(1, implementation("completed", head="c" * 40))],
                     [comment(1, implementation("completed")),
                      comment(2, implementation("in-progress"))]):
            with self.subTest(rows=[row["body"] for row in rows]):
                self.assertFalse(recovery.checkpoint_recovered(pending, rows))

    def test_legacy_checkpoint_needs_a_trusted_completed_remediation(self):
        legacy = pr("<!-- central-ai-generated-pr -->\n<!-- central-ai-checkpoint-pending -->")
        self.assertFalse(recovery.checkpoint_recovered(legacy, []))
        self.assertFalse(recovery.checkpoint_recovered(
            legacy, [comment(1, remediation("in_progress"))]))
        self.assertTrue(recovery.checkpoint_recovered(
            legacy, [comment(1, remediation("ready-for-review"))]))

    def test_work_identity_survives_base_advance(self):
        # A base advance must not reset the durable attempt budget.
        first = recovery.work_identity("d" * 40, "e" * 64, "f" * 40)
        self.assertEqual(first, recovery.work_identity("d" * 40, "e" * 64, "9" * 40))
        self.assertNotEqual(first, recovery.work_identity("0" * 40, "e" * 64, "f" * 40))


class ProgressClockTests(unittest.TestCase):
    """Repeated identical failures and sync comments cannot mask a stall."""

    def test_identical_failure_streak_keeps_its_oldest_stamp(self):
        command_at = moment(60)
        progress = liveness.progress_time(
            command_at, [], [run(2, "failure", 30), run(1, "failure", 40)])
        self.assertEqual(progress, moment(40))

    def test_branch_sync_comment_is_not_progress(self):
        command_at = moment(60)
        sync = comment(9, "<!-- central-ai-branch-sync pr=400 head=" + HEAD + " -->")
        progress = liveness.progress_time(
            command_at, [sync], [run(1, "failure", 40)])
        self.assertEqual(progress, moment(40))

    def test_a_real_success_after_the_stall_does_advance(self):
        command_at = moment(60)
        progress = liveness.progress_time(
            command_at, [], [run(1, "failure", 40), run(2, "success", 5)])
        self.assertEqual(progress, moment(5))

    def test_success_with_every_job_skipped_is_not_progress(self):
        skipped = run(1, "success", 5)
        skipped["jobs"] = [{"name": "browser", "conclusion": "skipped"}]
        self.assertTrue(liveness.run_skipped(skipped))
        self.assertEqual(liveness.progress_time(moment(60), [], [skipped]), moment(60))


if __name__ == "__main__":
    unittest.main()
