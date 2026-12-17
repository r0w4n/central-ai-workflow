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


def aged(row, minutes):
    row["created_at"] = row["updated_at"] = stamp(minutes)
    return row


def reservation(identifier, attempt, work, head=HEAD, base=BASE, minutes=120):
    return aged(comment(identifier,
        f"<!-- central-ai-chain-recovery run=10 attempt={attempt} head={head} base={base} "
        f"signature={work['signature']} scope={work['scope']} -->"), minutes)


def failed_review(identifier, head=HEAD):
    row = comment(identifier,
        "<!-- central-ai-advisory-review comment=6 -->\n"
        "### Independent AI review: incomplete\n"
        f"Reviewed commit: `{head}`.\n\n"
        "Review validation failed at review result schema: Invalid review schema. "
        "No code-quality verdict was accepted.")
    row["html_url"] = f"https://github.com/{REPO}/pull/400#issuecomment-{identifier}"
    return row


def passing_review(identifier, head=HEAD, base=BASE):
    return comment(identifier,
        "<!-- central-ai-advisory-review comment=6 -->\n"
        "### Independent AI review: pass\n"
        f"Reviewed commit: `{head}` (base `{base}`).\n\n"
        "```text\nCoverage: 1 file\n```\n"
        f"<!-- central-ai-review-ready head={head} base={base} round=1 "
        f"digest={'d' * 64} merge=0 -->")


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


class RepeatedSyncTests(unittest.TestCase):
    """Repeated sync and duplicate workers cannot extend a stalled delivery."""

    def test_sync_and_duplicate_workers_do_not_extend_the_budget(self):
        work = recovery.work_identity("d" * 40, "e" * 64, "f" * 40)
        rows = [failed_review(1), reservation(10, 1, work), reservation(11, 2, work)]
        state = recovery.budget(rows, pr(""), work)
        self.assertEqual((state["used"], state["total"]), (2, 2))
        # A duplicate worker reservation for the same attempt is not a new one.
        rows.append(reservation(12, 2, work))
        self.assertEqual(recovery.budget(rows, pr(""), work)["used"], 2)
        # Branch sync advances the base but never resets the durable budget.
        for index, base in enumerate(("1" * 40, "2" * 40, "3" * 40), start=1):
            synced = pr(f"<!-- central-ai-branch-sync pr=400 base={base} -->")
            synced["base"]["sha"] = base
            rows.append(comment(100 + index,
                                f"<!-- central-ai-branch-sync pr=400 head={HEAD} -->"))
            self.assertEqual(recovery.budget(rows, synced, work)["used"], 2)
            self.assertEqual(recovery.decide(synced, rows, [], NOW, work=work),
                             ("exhausted", 2))

    def test_only_a_fresh_remediation_worker_owns_the_branch(self):
        fresh = aged(comment(20, remediation("in_progress")), 30)
        stale = aged(comment(21, remediation("in_progress")), 9000)
        self.assertTrue(recovery.remediation_active([fresh], pr(""), NOW))
        self.assertFalse(recovery.remediation_active([stale], pr(""), NOW))
        self.assertFalse(recovery.remediation_active([], pr(""), NOW))


class TerminalDispositionTests(unittest.TestCase):
    """An exhausted obligation ends in one explicit, actionable record."""

    def test_exhaustion_publishes_one_actionable_disposition(self):
        work = recovery.work_identity("d" * 40, "e" * 64, "f" * 40)
        rows = [failed_review(1), reservation(10, 1, work), reservation(11, 2, work)]
        state = recovery.budget(rows, pr(""), work)
        self.assertEqual(recovery.exhaustion_reason(state), "signature")
        text = recovery.escalation(HEAD, BASE, work, state, "signature")
        markers = [line for line in text.splitlines()
                   if line.startswith("<!-- central-ai-chain-recovery-escalated ")]
        self.assertEqual(len(markers), 1)
        self.assertIn("- Smallest next step:", text)
        self.assertIn("No further automatic review starts", text)
        # Publishing the record is terminal; a later event cannot duplicate it.
        self.assertEqual(
            recovery.decide(pr(""), rows + [comment(90, markers[0])], [], NOW, work=work),
            ("escalated", 0))


class PolicyRevisionReevaluationTests(unittest.TestCase):
    """A trusted policy fix reopens a work-state stop without resetting budget."""

    def work(self):
        return recovery.work_identity("d" * 40, "e" * 64, "f" * 40)

    def test_old_work_state_stop_is_reevaluated_under_the_current_revision(self):
        work = self.work()
        old, new = "c" * 40, "1" * 40
        rows = [failed_review(1), reservation(10, 1, work), reservation(11, 2, work)]
        state = recovery.budget(rows, pr(""), work)
        old_stop = comment(90, recovery.escalation(
            HEAD, BASE, work, state, "signature",
            policy_revision=old).split("\n", 1)[0])
        self.assertEqual(recovery.decide(
            pr(""), rows + [old_stop], [], NOW, work=work, current_policy=old), ("escalated", 0))
        # The new revision re-reads the stop instead of trusting it forever, but
        # the durable budget is unchanged: exhausted work is re-escalated.
        self.assertEqual(recovery.decide(
            pr(""), rows + [old_stop], [], NOW, work=work, current_policy=new), ("exhausted", 2))
        # One attempt of budget left: the same revision safely reopens dispatch.
        self.assertEqual(recovery.decide(
            pr(""), rows[:2] + [old_stop], [], NOW, work=work, current_policy=new), ("dispatch", 2))
        # A pre-upgrade stop (no recorded revision) is likewise re-evaluated
        # rather than treated as permanently terminal.
        legacy = {**old_stop, "id": 94, "body": old_stop["body"].replace(f" policy={old}", "")}
        self.assertEqual(recovery.decide(
            pr(""), rows + [legacy], [], NOW, work=work, current_policy=old), ("exhausted", 2))
        # The new stop records its revision, so it is terminal under that one...
        current = comment(91, recovery.escalation(
            HEAD, BASE, work, state, "signature",
            policy_revision=new).split("\n", 1)[0])
        self.assertEqual(recovery.decide(
            pr(""), rows + [current], [], NOW, work=work, current_policy=new), ("escalated", 0))
        # ...and is re-evaluated only by a still newer trusted revision.
        self.assertEqual(recovery.decide(
            pr(""), rows + [current], [], NOW, work=work, current_policy="2" * 40), ("exhausted", 2))

    def test_scope_and_handoff_stops_are_not_reopened_by_a_policy_revision(self):
        work = self.work()
        state = {"total": 6, "used": 6, "limit": 2, "failure": None}
        scope = comment(92, recovery.escalation(
            HEAD, BASE, work, state, "scope",
            policy_revision="c" * 40).split("\n", 1)[0])
        handoff = comment(93, recovery.escalation(
            HEAD, BASE, work, state, "handoff", abandoned=True,
            policy_revision="c" * 40).split("\n", 1)[0])
        for row in (scope, handoff):
            with self.subTest(marker=row["body"]):
                self.assertEqual(recovery.decide(
                    pr(""), [row], [], NOW, work=work,
                    current_policy="1" * 40), ("escalated", 0))


class CheckpointFreshValidationTests(unittest.TestCase):
    """A resumed checkpoint still needs exact-snapshot validation."""

    def test_base_advance_requires_fresh_exact_head_status_and_review(self):
        old_head, new_head = "a" * 40, "c" * 40
        body = "<!-- central-ai-generated-pr -->\n<!-- central-ai-implementation-pending -->"
        completed = comment(1, implementation("completed", head=old_head))
        self.assertTrue(recovery.checkpoint_recovered(pr(body, head=old_head), [completed]))
        moved = pr(body, head=new_head)
        # The preserved checkpoint alone is not fresh validation for the moved
        # snapshot: neither the status nor the earlier passing review carries.
        self.assertFalse(recovery.checkpoint_recovered(moved, [completed]))
        self.assertIsNone(recovery.pending_handover(
            moved, [passing_review(80, old_head, BASE)]))
        self.assertTrue(recovery.checkpoint_recovered(
            moved, [completed, comment(2, implementation("completed", head=new_head))]))
        self.assertIsNotNone(recovery.pending_handover(
            moved, [passing_review(80, new_head, BASE)]))


if __name__ == "__main__":
    unittest.main()
