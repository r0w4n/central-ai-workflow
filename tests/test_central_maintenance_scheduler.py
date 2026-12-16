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
         assignees=(), policy=None):
    entry = {"number": number, "title": title or f"Issue {number}", "labels": list(labels),
             "assignees": list(assignees),
             "createdAt": created, "state": state, "blocked_by": list(blocked_by),
             "branch_exists": branch, "open_pr": pr, "active_claim": claim,
             "attempts": attempts}
    if policy is not None:
        entry["policy_authorised"] = policy
    return entry


def backlog(issues, max_dispatch=1, max_attempts=3):
    return {"repository": REPO, "now": NOW,
            "limits": {"max_dispatch": max_dispatch, "max_attempts": max_attempts},
            "issues": issues}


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

    def test_deployment_incident_holds_ordinary_work_but_not_remediation(self):
        decision = schedule.decide(backlog([
            item(1, labels=("ai-task", "ai-deployment-incident")),
            item(2, "[P0] fix-forward", labels=("ai-task", "bug")),
        ]))
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(states(decision)[1], "held")

    def test_live_incident_holds_new_ordinary_work_but_not_fix_forward(self):
        ordinary, fix = item(1, "ordinary work"), item(2, "[P0] fix-forward", labels=("ai-task", "bug"))
        fix["body"] = "<!-- central-ai-fix-forward incident=k -->\nrestore production"
        document = backlog([ordinary, fix])
        document["deployment_incident"] = True
        decision = schedule.decide(document)
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(states(decision)[1], "held")
        self.assertTrue(decision["deployment_incident"])
        document["deployment_incident"] = "yes"
        with self.assertRaisesRegex(ValueError, "deployment_incident"):
            schedule.decide(document)

    def test_bounded_selection_is_ordered_and_reports_the_rest(self):
        decision = schedule.decide(backlog([
            item(3, "[P2]"), item(1, "[P0]"), item(2, "[P1]"),
        ], max_dispatch=2))
        self.assertEqual(decision["selected"], [1, 2])
        self.assertEqual(states(decision)[3], "eligible")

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

    def test_daily_admission_budget_stops_runaway_work(self):
        decision = schedule.decide({
            "repository": REPO, "now": NOW,
            "limits": {"max_dispatch": 1, "max_attempts": 3,
                       "max_admissions_per_day": 2},
            "recent_admissions": 2, "issues": [item(1)]})
        self.assertEqual(decision["selected"], [])
        self.assertEqual(states(decision)[1], "budget")
        self.assertEqual(decision["admissions_last_day"], 2)
        self.assertEqual(decision["max_admissions_per_day"], 2)

    def test_no_admission_cap_is_unlimited(self):
        decision = schedule.decide({
            "repository": REPO, "now": NOW,
            "limits": {"max_dispatch": 1, "max_attempts": 3},
            "recent_admissions": 99, "issues": [item(1)]})
        self.assertEqual(decision["selected"], [1])
        self.assertIsNone(decision["max_admissions_per_day"])

    def test_daily_admission_budget_allows_work_below_the_cap(self):
        decision = schedule.decide({
            "repository": REPO, "now": NOW,
            "limits": {"max_dispatch": 1, "max_attempts": 3,
                       "max_admissions_per_day": 2},
            "recent_admissions": 1, "issues": [item(1)]})
        self.assertEqual(decision["selected"], [1])

    def test_invalid_admission_budget_fails_closed(self):
        for recent, cap in ((-1, 3), (0, 0), (0, 21), ("1", 3)):
            document = backlog([item(1)])
            document["limits"]["max_admissions_per_day"] = cap
            document["recent_admissions"] = recent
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
