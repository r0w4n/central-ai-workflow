"""Deterministic backlog selection for Central self-maintenance (#237)."""
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "schedule", ROOT / "scripts/central-maintenance/schedule.py")
schedule = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(schedule)

REPO = "r0w4n/central-ai-workflow"
NOW = "2026-12-14T12:00:00Z"


def item(number, title=None, labels=("ai-task",), created="2026-12-01T00:00:00Z",
         state="OPEN", blocked_by=(), branch=False, pr=0, claim=False, attempts=0,
         assignees=(), policy=None, wip_active=None):
    entry = {"number": number, "title": title or f"Issue {number}", "labels": list(labels),
             "assignees": list(assignees),
             "createdAt": created, "state": state, "blocked_by": list(blocked_by),
             "branch_exists": branch, "open_pr": pr, "active_claim": claim,
             "attempts": attempts}
    if policy is not None:
        entry["policy_authorised"] = policy
    if wip_active is not None:
        entry["wip_active"] = wip_active
    return entry


def backlog(issues, max_dispatch=1, max_attempts=3, max_concurrent=None):
    limits = {"max_dispatch": max_dispatch, "max_attempts": max_attempts}
    if max_concurrent is not None:
        limits["max_concurrent_admissions"] = max_concurrent
    return {"repository": REPO, "now": NOW, "limits": limits, "issues": issues}


def states(decision):
    return {entry["number"]: entry["state"] for entry in decision["items"]}


class BacklogSelection(unittest.TestCase):
    def test_higher_priority_defect_beats_older_optional_work(self):
        decision = schedule.decide(backlog([
            item(1, "[P3] polish", created="2026-11-01T00:00:00Z", labels=("ai-task", "enhancement")),
            item(2, "[P1] outage", created="2026-12-10T00:00:00Z", labels=("ai-task", "bug")),
        ]))
        self.assertEqual(decision["selected"], [2])

    def test_bug_beats_enhancement_at_equal_priority(self):
        decision = schedule.decide(backlog([
            item(1, "enhancement", labels=("ai-task", "enhancement")),
            item(2, "defect", labels=("ai-task", "bug")),
        ]))
        self.assertEqual(decision["selected"], [2])

    def test_oldest_eligible_wins_within_the_same_class(self):
        decision = schedule.decide(backlog([
            item(2, created="2026-12-02T00:00:00Z"),
            item(1, created="2026-11-01T00:00:00Z"),
        ]))
        self.assertEqual(decision["selected"], [1])

    def test_open_dependency_blocks_and_closed_dependency_releases(self):
        blocked = item(2, blocked_by=[{"number": 1, "state": "OPEN"}])
        decision = schedule.decide(backlog([blocked]))
        self.assertEqual(decision["selected"], [])
        self.assertEqual(states(decision)[2], "blocked")
        released = item(2, blocked_by=[{"number": 1, "state": "CLOSED"}])
        self.assertEqual(schedule.decide(backlog([released]))["selected"], [2])

    def test_in_progress_and_exhausted_items_are_skipped(self):
        decision = schedule.decide(backlog([
            item(1, branch=True), item(2, pr=9), item(3, claim=True),
            item(4, attempts=3), item(5, "unprioritised", labels=("bug",)),
        ], max_attempts=3))
        self.assertEqual(decision["selected"], [])
        self.assertEqual(states(decision), {1: "in-progress", 2: "in-progress",
                                            3: "in-progress", 4: "exhausted",
                                            5: "not-authorised"})

    def test_trusted_admission_policy_is_honoured_without_a_label(self):
        decision = schedule.decide(backlog([
            item(1, "[P1] owner work", labels=("bug",), policy=True)]))
        self.assertEqual(decision["selected"], [1])

    def test_unprioritised_policy_issue_needs_an_explicit_marker(self):
        self.assertFalse(schedule.has_priority(item(1, "plain", labels=())))
        self.assertTrue(schedule.has_priority(item(2, "[P0] urgent")))
        self.assertTrue(schedule.has_priority(item(3, "x", labels=("ai-task", "p2"))))

    def test_assignee_is_an_owner_hold(self):
        decision = schedule.decide(backlog([
            item(1, assignees=("r0w4n",)), item(2)]))
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(states(decision)[1], "assigned")

    def test_bounded_selection_is_ordered_and_reports_the_rest(self):
        decision = schedule.decide(backlog([
            item(3, "[P2]"), item(1, "[P0]"), item(2, "[P1]"),
        ], max_dispatch=2, max_concurrent=3))
        self.assertEqual(decision["selected"], [1, 2])
        self.assertEqual(states(decision)[3], "eligible")

    def test_owner_p0_precedes_an_older_ai_task_p1_obligation(self):
        # One queue: an unheld owner P0 always outranks a pending old
        # ai-task obligation, regardless of age or which path admitted it.
        decision = schedule.decide(backlog([
            item(10, "[P1] old obligation", created="2026-11-01T00:00:00Z"),
            item(11, "[P0] owner urgent", labels=(), policy=True,
                 created="2026-12-10T00:00:00Z"),
        ], max_dispatch=1, max_concurrent=1))
        self.assertEqual(decision["selected"], [11])
        self.assertNotIn(10, decision["selected"])

    def test_two_free_slots_select_two_eligible_p0s_and_repeat_is_stable(self):
        document = backlog([
            item(1, "[P0] first"), item(2, "[P0] second"), item(3, "[P0] third"),
        ], max_dispatch=2, max_concurrent=2)
        first = schedule.decide(document)
        self.assertEqual(first["selected"], [1, 2])
        self.assertEqual(states(first)[3], "wip")
        self.assertEqual(schedule.decide(document), first)

    def test_priority_can_come_from_a_label(self):
        decision = schedule.decide(backlog([
            item(1, "plain", labels=("ai-task", "priority: p0")),
            item(2, "[P1]"),
        ]))
        self.assertEqual(decision["selected"], [1])

    def test_empty_backlog_selects_nothing(self):
        decision = schedule.decide(backlog([]))
        self.assertEqual(decision["selected"], [])
        self.assertIn("nothing eligible", schedule.markdown(decision))

    def test_duplicate_and_malformed_items_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            schedule.decide(backlog([item(1), item(1)]))
        broken = item(1)
        del broken["createdAt"]
        with self.assertRaisesRegex(ValueError, "timestamp"):
            schedule.decide(backlog([broken]))

    def test_limits_are_bounded(self):
        for limits in ({"max_dispatch": 0}, {"max_dispatch": 6},
                       {"max_dispatch": 1, "max_attempts": 0}):
            document = backlog([])
            document["limits"] = limits
            with self.assertRaises(ValueError):
                schedule.decide(document)

    def test_wip_limit_holds_admission_at_the_limit(self):
        decision = schedule.decide({
            "repository": REPO, "now": NOW,
            "limits": {"max_dispatch": 1, "max_attempts": 3,
                       "max_concurrent_admissions": 1},
            "issues": [item(1, pr=9, wip_active=True), item(2)]})
        self.assertEqual(decision["selected"], [])
        self.assertEqual(states(decision)[2], "wip")
        self.assertIn("concurrent admission limit",
                      {entry["number"]: entry["reason"]
                       for entry in decision["items"]}[2])
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["max_concurrent_admissions"], 1)

    def test_wip_limit_source_is_reported_and_validated(self):
        document = backlog([])
        document["limits"].update(max_concurrent_admissions=2,
                                  max_concurrent_source="environment")
        decision = schedule.decide(document)
        self.assertEqual(decision["max_concurrent_source"], "environment")
        self.assertIn("limit source: environment", schedule.markdown(decision))
        document["limits"]["max_concurrent_source"] = \
            "repository-variable-unreadable"
        self.assertEqual(
            schedule.decide(document)["max_concurrent_source"],
            "repository-variable-unreadable")
        document["limits"]["max_concurrent_source"] = "guess"
        with self.assertRaisesRegex(ValueError, "max_concurrent_source"):
            schedule.decide(document)

    def test_admission_is_allowed_below_the_wip_limit(self):
        # Any number of admissions earlier the same day is irrelevant: only the
        # live active set binds. One active item with a limit of two still admits.
        decision = schedule.decide({
            "repository": REPO, "now": NOW,
            "limits": {"max_dispatch": 1, "max_attempts": 3,
                       "max_concurrent_admissions": 2},
            "issues": [item(1, pr=9, wip_active=True), item(2)]})
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(decision["active_admissions"], 1)

    def test_admission_resumes_when_an_item_leaves_the_active_set(self):
        document = {
            "repository": REPO, "now": NOW,
            "limits": {"max_dispatch": 1, "max_attempts": 3,
                       "max_concurrent_admissions": 1},
            "issues": [item(1, pr=9, wip_active=True), item(2)]}
        self.assertEqual(schedule.decide(document)["selected"], [])
        document["issues"][0]["wip_active"] = False
        decision = schedule.decide(document)
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(decision["active_admissions"], 0)

    def test_active_definition_counts_live_work_and_parks_idle_drafts(self):
        now = schedule.parse_time(NOW)
        fresh = "2026-12-14T11:00:00Z"
        stale = "2026-12-13T00:00:00Z"
        self.assertTrue(schedule.wip_active(item(1, claim=True), now))
        self.assertTrue(schedule.wip_active(item(2, pr=9), now))
        self.assertFalse(schedule.wip_active(
            item(3, pr=9, assignees=("r0w4n",)), now))
        self.assertFalse(schedule.wip_active(
            item(4, pr=9, labels=("ai-task", "ai-no-merge")), now))
        draft = item(5, pr=9)
        draft.update({"open_pr_draft": True, "open_pr_updated_at": fresh})
        # Continuous branch synchronization skips drafts, so a fresh pull
        # request update is real activity (review or revision), not sync noise.
        self.assertTrue(schedule.wip_active(draft, now))
        draft["open_pr_updated_at"] = stale
        self.assertFalse(schedule.wip_active(draft, now))
        # A stale admission must not hide a review that is still active.
        draft["last_claim_at"] = stale
        draft["open_pr_updated_at"] = fresh
        self.assertTrue(schedule.wip_active(draft, now))
        draft["last_claim_at"] = fresh
        draft["open_pr_updated_at"] = stale
        self.assertTrue(schedule.wip_active(draft, now))
        draft["last_claim_at"] = stale
        self.assertFalse(schedule.wip_active(draft, now))
        branch = item(6, branch=True)
        branch["last_claim_at"] = fresh
        self.assertTrue(schedule.wip_active(branch, now))
        branch["last_claim_at"] = stale
        self.assertFalse(schedule.wip_active(branch, now))

    def test_escalation_paths_keep_the_slot_worked_or_release_it(self):
        # #574: a continued/split escalation is actively worked (the re-drive
        # comments or pushes, so the draft's observable activity is fresh),
        # while an explicit owner gate stops automatic activity and the idle
        # lease releases the slot instead of holding it indefinitely.
        now = schedule.parse_time(NOW)
        fresh = "2026-12-14T11:00:00Z"
        stale = "2026-12-13T00:00:00Z"
        for path in ("escalation-continuation", "escalation-split"):
            worked = item(1, pr=9)
            worked.update({"open_pr_draft": True, "open_pr_updated_at": fresh})
            self.assertTrue(schedule.wip_active(worked, now), path)
        owner_gated = item(2, pr=9)
        owner_gated.update({"open_pr_draft": True, "open_pr_updated_at": stale})
        self.assertFalse(schedule.wip_active(owner_gated, now))
        # The released slot admits the next authorised item.
        decision = schedule.decide(backlog([
            item(1, pr=9, wip_active=False), item(2)]))
        self.assertEqual(decision["selected"], [2])

    def test_invalid_wip_limit_fails_closed(self):
        for limit in (0, 6, "1"):
            document = backlog([item(1)])
            document["limits"]["max_concurrent_admissions"] = limit
            with self.assertRaises(ValueError):
                schedule.decide(document)

    def test_markdown_names_the_selected_work(self):
        decision = schedule.decide(backlog([
            item(7, "fix", labels=("ai-task", "P1"))]))
        text = schedule.markdown(decision)
        self.assertIn("Selected: #7 [P1] fix", text)
        self.assertIn("| #7 | P1 | selected |", text)


if __name__ == "__main__":
    unittest.main()
