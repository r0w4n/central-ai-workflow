"""Deterministic tests for the opt-in integration-slot reservation."""
import importlib.util
import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "integration_queue", ROOT / "scripts/adversarial-review/integration_queue.py")
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
HEAD_A, HEAD_B, HEAD_C = "a" * 40, "b" * 40, "c" * 40
BASE = "d" * 40


def candidate(number, head, *, priority="P2", age=0, **extra):
    return {"number": number, "head": head, "base": BASE, "priority": priority,
            "state": "open", "waiting_since": (NOW - timedelta(hours=age)).isoformat(),
            **extra}


def comment(row, ident):
    return {"id": ident, "body": row, "created_at": NOW.isoformat()}


def comment_at(row, ident, when):
    return {"id": ident, "body": row, "created_at": when.isoformat()}


class IntegrationQueueTests(unittest.TestCase):
    def test_priority_labels_default_and_order(self):
        self.assertEqual(queue.parse_priority([]), "P2")
        self.assertEqual(queue.parse_priority([{"name": "P1"}]), "P1")
        self.assertEqual(queue.parse_priority(["priority: p0", "P3"]), "P0")
        self.assertEqual(queue.parse_priority(["unrelated"]), "P2")

    def test_marker_round_trip_and_validation(self):
        row = queue.marker(7, HEAD_A, BASE, "P1", 3, "released", "owner-hold")
        self.assertEqual(queue.parse_marker(row), {
            "pr": 7, "head": HEAD_A, "base": BASE, "priority": "P1",
            "epoch": 3, "state": "released", "reason": "owner-hold"})
        self.assertIsNone(queue.parse_marker("ordinary comment"))
        for bad in ((0, HEAD_A, BASE, "P1", 1), (1, "x", BASE, "P1", 1),
                    (1, HEAD_A, BASE, "P9", 1), (1, HEAD_A, BASE, "P1", 0)):
            with self.assertRaises(ValueError):
                queue.marker(*bad)

    def test_concurrent_prs_get_exactly_one_reservation(self):
        rows = [candidate(1, HEAD_A, age=1), candidate(2, HEAD_B, age=2)]
        first = queue.decide(rows, [], now=NOW)
        self.assertEqual(first["action"], "reserve")
        self.assertEqual(first["owner"], 2)  # same priority, older wins
        published = [comment(first["marker"], 10)]
        second = queue.decide(rows, published, now=NOW)
        self.assertEqual(second["action"], "keep")
        self.assertEqual(second["owner"], 2)
        self.assertIsNone(second["marker"])

    def test_ordering_is_stable_under_input_order(self):
        rows = [candidate(1, HEAD_A, age=3), candidate(2, HEAD_B, age=3),
                candidate(3, HEAD_C, age=3)]
        chosen = {queue.decide(list(rows), [], now=NOW)["owner"]
                  for _ in range(5)}
        self.assertEqual(chosen, {1})

    def test_priority_precedes_waiting_age(self):
        rows = [candidate(1, HEAD_A, priority="P3", age=5),
                candidate(2, HEAD_B, priority="P0", age=0)]
        self.assertEqual(queue.decide(rows, [], now=NOW)["owner"], 2)

    def test_starvation_promotes_a_long_waiting_pr(self):
        rows = [candidate(1, HEAD_A, priority="P3", age=19),
                candidate(2, HEAD_B, priority="P0", age=0)]
        self.assertEqual(queue.decide(rows, [], now=NOW)["owner"], 1)
        # A short wait is not an immediate promotion.
        rows[0] = candidate(1, HEAD_A, priority="P3", age=1)
        self.assertEqual(queue.decide(rows, [], now=NOW)["owner"], 2)

    def test_duplicate_events_do_not_create_a_competing_reservation(self):
        rows = [candidate(1, HEAD_A)]
        one = queue.decide(rows, [], now=NOW)
        two = queue.decide(rows, [], now=NOW)
        self.assertEqual(one["marker"], two["marker"])
        self.assertEqual(one["epoch"], two["epoch"])
        events = [comment(one["marker"], 10), comment(two["marker"], 11)]
        self.assertEqual(queue.current_reservation(queue.events(events))["epoch"], 1)

    def test_out_of_order_lower_epoch_is_ignored(self):
        newer = queue.marker(2, HEAD_B, BASE, "P2", 5)
        older = queue.marker(1, HEAD_A, BASE, "P0", 4)
        rows = [comment(older, 20), comment(newer, 21)]
        self.assertEqual(queue.current_reservation(queue.events(rows))["pr"], 2)

    def test_interrupted_reservation_is_released_and_resumed(self):
        stale = {**queue.parse_marker(queue.marker(1, HEAD_A, BASE, "P2", 1)),
                 "id": 10, "created_at": (NOW - timedelta(hours=2)).isoformat()}
        result = queue.decide([candidate(1, HEAD_A), candidate(2, HEAD_B)], [stale], now=NOW)
        self.assertEqual(result["action"], "reserve")
        self.assertEqual(result["owner"], 1)  # reselected with a new epoch
        self.assertEqual(result["epoch"], 2)
        self.assertIn("reason=expired", result["release"])

    def test_live_owner_past_ttl_keeps_the_slot(self):
        old = comment_at(queue.marker(1, HEAD_A, BASE, "P2", 1), 10,
                         NOW - timedelta(hours=3))
        live = queue.decide([candidate(1, HEAD_A, integration_live=True),
                             candidate(2, HEAD_B)], [old], now=NOW)
        self.assertEqual(live["action"], "keep")
        self.assertEqual(live["owner"], 1)
        self.assertIsNone(live["release"])
        dead = queue.decide([candidate(1, HEAD_A), candidate(2, HEAD_B)],
                            [old], now=NOW)
        self.assertEqual(dead["owner"], 1)
        self.assertIn("reason=expired", dead["release"])

    def test_renewal_extends_the_reservation(self):
        original = comment_at(queue.marker(1, HEAD_A, BASE, "P2", 1), 10,
                              NOW - timedelta(hours=3))
        renewed = comment_at(queue.marker(1, HEAD_A, BASE, "P2", 1), 11,
                             NOW - timedelta(minutes=10))
        result = queue.decide([candidate(1, HEAD_A), candidate(2, HEAD_B)],
                              [original, renewed], now=NOW)
        self.assertEqual(result["action"], "keep")
        self.assertEqual(result["owner"], 1)

    def test_live_owner_gets_a_renewal_before_the_ttl(self):
        old = comment_at(queue.marker(1, HEAD_A, BASE, "P2", 1), 10,
                         NOW - timedelta(minutes=45))
        result = queue.decide([candidate(1, HEAD_A, integration_live=True)],
                              [old], now=NOW)
        self.assertEqual(result["action"], "keep")
        self.assertEqual(result["renew"], queue.marker(1, HEAD_A, BASE, "P2", 1))
        # A fresh owner is not renewed yet.
        fresh = comment_at(queue.marker(1, HEAD_A, BASE, "P2", 1), 10,
                           NOW - timedelta(minutes=5))
        self.assertIsNone(queue.decide(
            [candidate(1, HEAD_A, integration_live=True)], [fresh], now=NOW)["renew"])

    def test_held_conflicting_and_blocked_prs_cannot_take_or_block_the_slot(self):
        rows = [candidate(1, HEAD_A, held=True), candidate(2, HEAD_B, mergeable=False,
                                                          mergeable_state="dirty"),
                candidate(3, HEAD_C, blocked=True), candidate(4, HEAD_A, age=1)]
        result = queue.decide(rows, [], now=NOW)
        self.assertEqual(result["owner"], 4)
        # A held owner releases the slot to the next eligible PR.
        owner = comment(queue.marker(1, HEAD_A, BASE, "P2", 1), 10)
        after = queue.decide(rows, [owner], now=NOW)
        self.assertEqual(after["action"], "reserve")
        self.assertEqual(after["owner"], 4)
        self.assertIn("reason=owner-hold", after["release"])
        # Held-only work waits without holding a runner.
        self.assertEqual(queue.decide([rows[0]], [], now=NOW)["action"], "wait")

    def test_active_writer_is_not_selected(self):
        rows = [candidate(1, HEAD_A, active_writer=True), candidate(2, HEAD_B, age=1)]
        self.assertEqual(queue.decide(rows, [], now=NOW)["owner"], 2)
        self.assertEqual(queue.decide([rows[0]], [], now=NOW)["action"], "wait")

    def test_changed_head_or_base_releases_the_old_snapshot(self):
        owner = comment(queue.marker(1, HEAD_A, BASE, "P2", 1), 10)
        moved_head = queue.decide([candidate(1, HEAD_B)], [owner], now=NOW)
        self.assertEqual(moved_head["owner"], 1)
        self.assertIn("reason=changed-snapshot", moved_head["release"])
        self.assertIn(f"head={HEAD_B}", moved_head["marker"])
        moved_base = queue.decide(
            [candidate(1, HEAD_A, base_tip="e" * 40)], [owner], now=NOW)
        self.assertIn("reason=changed-snapshot", moved_base["release"])

    def test_genuine_ci_or_review_failure_releases_the_slot(self):
        owner = comment(queue.marker(1, HEAD_A, BASE, "P2", 1), 10)
        result = queue.decide([candidate(1, HEAD_A, blocked=True),
                               candidate(2, HEAD_B)], [owner], now=NOW)
        self.assertEqual(result["owner"], 2)
        self.assertIn("reason=blocked", result["release"])

    def test_owner_veto_before_merge_releases(self):
        owner = comment(queue.marker(1, HEAD_A, BASE, "P2", 1), 10)
        for field, reason in (("held", "owner-hold"), ("human_veto", "human-veto")):
            result = queue.decide([candidate(1, HEAD_A, **{field: True})], [owner], now=NOW)
            self.assertEqual(result["action"], "wait")
            self.assertIn(f"reason={reason}", result["release"])

    def test_competing_recovery_paths_reconstruct_one_owner(self):
        rows = [candidate(1, HEAD_A)]
        left = queue.decide(rows, [], now=NOW)
        right = queue.decide(rows, [], now=NOW)
        self.assertEqual(left, right)
        # A release for another PR never clears this owner.
        events = queue.events([comment(left["marker"], 10),
                               comment(queue.marker(2, HEAD_B, BASE, "P2", 1, "released",
                                                    "expired"), 11)])
        self.assertEqual(queue.current_reservation(events)["pr"], 1)

    def test_cli_emits_one_decision(self):
        document = {"now": NOW.isoformat(), "base": "main",
                    "candidates": [candidate(1, HEAD_A)], "comments": []}
        out = io.StringIO()
        self.assertEqual(queue.cli(io.StringIO(json.dumps(document)), out), 0)
        self.assertEqual(json.loads(out.getvalue())["owner"], 1)


if __name__ == "__main__":
    unittest.main()
