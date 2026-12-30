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
         assignees=(), policy=None, wip_active=None, author=None,
         marker_authorised=None, title_dependency=None):
    entry = {"number": number, "title": title or f"Issue {number}", "labels": list(labels),
             "assignees": list(assignees),
             "createdAt": created, "state": state, "blocked_by": list(blocked_by),
             "branch_exists": branch, "open_pr": pr, "active_claim": claim,
             "attempts": attempts}
    if policy is not None:
        entry["policy_authorised"] = policy
    if wip_active is not None:
        entry["wip_active"] = wip_active
    if author is not None:
        entry["author"] = author
    if marker_authorised is not None:
        entry["marker_authorised"] = marker_authorised
    if title_dependency is not None:
        entry["title_dependency"] = title_dependency
    return entry


def dependency(number, state="open", state_reason=None, cycle=None, error=None,
               marker=None, chain_error=None):
    record = {"marker": marker or f"[#{number}]", "number": number,
              "state": state, "state_reason": state_reason}
    if cycle is not None:
        record["cycle"] = cycle
    if chain_error is not None:
        record["chain_error"] = chain_error
    if error is not None:
        record = {"marker": marker or f"[#{number}]", "error": error}
    return record


def backlog(issues, max_dispatch=1, max_attempts=3, max_concurrent=None,
            owner=None):
    limits = {"max_dispatch": max_dispatch, "max_attempts": max_attempts}
    if max_concurrent is not None:
        limits["max_concurrent_admissions"] = max_concurrent
    document = {"repository": REPO, "now": NOW, "limits": limits, "issues": issues}
    if owner is not None:
        document["owner"] = owner
    return document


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
        draft.update({"open_pr_draft": True, "open_pr_updated_at": fresh,
                      "pr_evidence_complete": True,
                      "pr_progress_at": stale,
                      "pr_progress_reason": "no trusted PR progress evidence",
                      "pr_empty_draft": True})
        # updatedAt churn alone is not trusted progress.
        self.assertFalse(schedule.wip_active(draft, now))
        # A fresh content commit or current review keeps the draft active.
        draft["pr_progress_at"] = fresh
        draft["pr_progress_reason"] = "content commit"
        self.assertTrue(schedule.wip_active(draft, now))
        # A stale admission must not hide a current review.
        draft["last_claim_at"] = stale
        self.assertTrue(schedule.wip_active(draft, now))
        # Missing evidence fails closed instead of releasing the slot.
        draft["pr_evidence_complete"] = False
        self.assertTrue(schedule.wip_active(draft, now))
        branch = item(6, branch=True)
        branch["last_claim_at"] = fresh
        self.assertTrue(schedule.wip_active(branch, now))
        branch["last_claim_at"] = stale
        self.assertFalse(schedule.wip_active(branch, now))

    def test_invalid_wip_limit_fails_closed(self):
        for limit in (0, 6, "1"):
            document = backlog([item(1)])
            document["limits"]["max_concurrent_admissions"] = limit
            with self.assertRaises(ValueError):
                schedule.decide(document)

    def test_priority_only_titles_keep_their_existing_behaviour(self):
        for title in ("[P1] Limb independence 1/3: parser",
                      "[P0] Fix [docs] navigation",
                      "[P2][Bug] second bracket is descriptive"):
            self.assertIsNone(schedule.dependency_marker(
                {"number": 10, "title": title}))
            self.assertEqual(schedule.priority({"title": title}), int(title[2]))

    def test_second_bracket_dependency_marker_is_parsed(self):
        self.assertEqual(
            schedule.dependency_marker(
                {"number": 10, "title": "[P1][#475] Limb independence 2/3"}),
            {"marker": "[#475]", "number": 475})
        self.assertEqual(
            schedule.dependency_marker({"number": 10, "title": "[P0][#569] follow-up"}),
            {"marker": "[#569]", "number": 569})
        # A bracket later in descriptive text is not a second-bracket marker.
        self.assertIsNone(schedule.dependency_marker(
            {"number": 10, "title": "[P1] Document [#475] in the guide"}))

    def test_invalid_dependency_markers_are_named_and_never_parse(self):
        cases = {
            "[P1][#abc]": "expected exactly",
            "[P1][#]": "expected exactly",
            "[P1][#475, #476]": "exactly one",
            "[P1][#475][#476]": "exactly one",
            "[P1][r0w4n/other#475]": "cross-repository",
            "[P1][https://github.com/r0w4n/other/issues/475]": "cross-repository",
            "[P1][#0]": "expected exactly",
            "[P1] [#475]": "immediately follow",
        }
        for title, reason in cases.items():
            parsed = schedule.dependency_marker({"number": 10, "title": title})
            self.assertIn(reason, parsed["error"], title)
            self.assertIn(parsed["marker"], parsed["error"] + parsed["marker"])
        self.assertIn("cannot depend on itself", schedule.dependency_marker(
            {"number": 475, "title": "[P1][#475] self"})["error"])

    def test_open_title_dependency_holds_and_backfills_the_next_issue(self):
        decision = schedule.decide(backlog([
            item(1, "[P0][#9] blocked head", title_dependency=dependency(9)),
            item(2, "[P2] next eligible"),
        ]))
        self.assertEqual(decision["selected"], [2])
        first = {entry["number"]: entry for entry in decision["items"]}[1]
        self.assertEqual(first["state"], "blocked")
        self.assertIn("#9 is open", first["reason"])

    def test_completed_dependency_unblocks_but_other_closures_stay_held(self):
        completed = schedule.decide(backlog([
            item(1, "[P1][#9] ready",
                 title_dependency=dependency(9, "closed", "completed"))]))
        self.assertEqual(completed["selected"], [1])
        for outcome in ("not_planned", "duplicate", None):
            decision = schedule.decide(backlog([
                item(1, "[P1][#9] held",
                     title_dependency=dependency(9, "closed", outcome))]))
            self.assertEqual(decision["selected"], [])
            entry = decision["items"][0]
            self.assertEqual(entry["state"], "blocked")
            self.assertIn("#9 closed as", entry["reason"])
            self.assertIn(outcome or "unknown", entry["reason"])

    def test_manual_ai_task_does_not_bypass_the_dependency_hold(self):
        decision = schedule.decide(backlog([
            item(1, "[P1][#9] manually labelled",
                 labels=("ai-task",), title_dependency=dependency(9))]))
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["items"][0]["state"], "blocked")

    def test_public_authored_markers_have_no_priority_or_dependency_effect(self):
        decision = schedule.decide(backlog([
            item(1, "[P0][#9] public", labels=("ai-task",), author="stranger",
                 title_dependency=dependency(9)),
            item(2, "[P2] owner"),
        ], owner="r0w4n"))
        self.assertEqual(decision["selected"], [1])
        self.assertEqual(decision["items"][0]["priority"], "P2")
        self.assertEqual(decision["items"][0]["state"], "selected")

    def test_cycle_and_invalid_records_block_with_a_visible_reason(self):
        cycle = schedule.decide(backlog([
            item(1, "[P1][#2] first", title_dependency=dependency(
                2, cycle=[2, 1, 2])),
            item(2, "[P1][#1] second", title_dependency=dependency(
                1, cycle=[1, 2, 1])),
        ], max_dispatch=2, max_concurrent=2))
        self.assertEqual(cycle["selected"], [])
        for entry in cycle["items"]:
            self.assertEqual(entry["state"], "blocked")
            self.assertIn("cycle", entry["reason"])
        invalid = schedule.decide(backlog([
            item(3, "[P1][#abc] broken",
                 title_dependency=dependency(
                     0, error="expected exactly [#<issue>]", marker="[#abc]"))]))
        self.assertEqual(invalid["selected"], [])
        self.assertIn("[#abc]", invalid["items"][0]["reason"])

    def test_invalid_marker_deeper_in_the_chain_is_visible_in_the_reason(self):
        decision = schedule.decide(backlog([
            item(1, "[P1][#9] chain head", title_dependency=dependency(
                9, chain_error="#9: expected exactly [#<issue>]"))]))
        self.assertEqual(decision["selected"], [])
        entry = decision["items"][0]
        self.assertEqual(entry["state"], "blocked")
        self.assertIn("#9 is open", entry["reason"])
        self.assertIn("#9: expected exactly [#<issue>]", entry["reason"])

    def test_markdown_names_the_selected_work(self):
        decision = schedule.decide(backlog([
            item(7, "fix", labels=("ai-task", "P1"))]))
        text = schedule.markdown(decision)
        self.assertIn("Selected: #7 [P1] fix", text)
        self.assertIn("| #7 | P1 | selected |", text)


if __name__ == "__main__":
    unittest.main()
