"""Deterministic regressions for the deployment completion boundary (#240)."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "deployment_policy", ROOT / "scripts/adversarial-review/deployment.py")
deployment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployment)

A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
NOW = "2026-12-15T10:00:00Z"
LATER = "2026-12-15T11:00:00Z"
LATEST = "2026-12-15T12:00:00Z"


def row(number, commit, environment="production", created_at=NOW, state="success",
        status_id=None, ref="main"):
    return ({"id": number, "sha": commit, "environment": environment,
             "created_at": created_at, "ref": ref},
            {"id": status_id or number * 10, "state": state, "created_at": created_at})


def records(*rows):
    deployments = [r[0] for r in rows]
    statuses = {r[0]["id"]: [r[1]] for r in rows}
    return deployment.attempts(deployments, statuses)


def ancestry(known):
    """A finite ancestor map: descendant -> set of contained commits."""
    return lambda descendant, ancestor: ancestor in known.get(descendant, set())


POLICY = deployment.parse_policy({"mode": "deployment-required"})
MERGE_ONLY = deployment.parse_policy({})
PENDING = [{"commit": A, "issue": 3}, {"commit": B, "issue": 4}]


class PolicyTests(unittest.TestCase):
    def test_explicit_policy_and_default(self):
        self.assertEqual(MERGE_ONLY, {"mode": "merge-only", "environment": "production"})
        self.assertEqual(POLICY, {"mode": "deployment-required", "environment": "production"})
        self.assertEqual(deployment.parse_policy(
            {"mode": "deployment-required", "environment": "prod-eu"})["environment"],
            "prod-eu")
        for bad in ({"mode": "auto"}, {"environment": ""}, {"environment": "bad\nname"},
                    {"mode": "deployment-required", "extra": True}, [], "deployment"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                deployment.parse_policy(bad)

    def test_time_parsing_is_bounded(self):
        self.assertEqual(deployment.parse_time(NOW), (2026, 12, 15, 10, 0, 0))
        for bad in ("", "yesterday", "2026-12-15", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                deployment.parse_time(bad)


class AttemptTests(unittest.TestCase):
    def test_duplicate_events_collapse_and_newest_status_wins(self):
        dep = {"id": 1, "sha": A, "environment": "production", "created_at": NOW}
        old = {"id": 10, "state": "success", "created_at": NOW}
        new = {"id": 11, "state": "failure", "created_at": LATER}
        got = deployment.attempts([dep, {**dep}], {1: [old, new]})
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["status"]["state"], "failure")

    def test_concurrent_attempts_order_by_time_then_id(self):
        got = records(row(2, B, created_at=LATER), row(1, A, created_at=NOW),
                      row(3, C, created_at=LATER))
        self.assertEqual([r["id"] for r in got], [1, 2, 3])
        self.assertEqual(deployment.current(got, "production")["id"], 3)
        self.assertIsNone(deployment.current(got, "staging"))


class EvaluateTests(unittest.TestCase):
    def test_no_deployment_or_pending_keeps_issue_open(self):
        for evidence in ([], records(row(1, C, state="in_progress")),
                         records(row(1, C, state="queued")),
                         records(row(1, C, state="inactive"))):
            decision = deployment.evaluate(POLICY, PENDING, evidence,
                                           ancestry({C: {A, B}}))
            self.assertEqual(decision["state"], "awaiting")
            self.assertEqual(decision["status"], "merged/awaiting-deployment")
            self.assertIsNone(decision["incident"])

    def test_successful_deployment_completes_only_with_full_lineage(self):
        good = records(row(1, C))
        self.assertEqual(deployment.evaluate(POLICY, PENDING, good,
                                             ancestry({C: {A, B}}))["state"], "complete")
        # A stale success that predates one delivered commit cannot complete it.
        stale = deployment.evaluate(POLICY, PENDING, good, ancestry({C: {A}}))
        self.assertEqual(stale["state"], "awaiting")
        self.assertIn("#4", stale["reason"])
        # Without a proof of ancestry, equality is the only accepted lineage.
        self.assertEqual(deployment.evaluate(POLICY, PENDING, good)["state"], "awaiting")
        self.assertEqual(deployment.evaluate(
            POLICY, [{"commit": C, "issue": 9}], good)["state"], "complete")

    def test_failed_production_deployment_opens_p0_incident(self):
        failed = records(row(7, C, state="failure", status_id=70))
        decision = deployment.evaluate(POLICY, PENDING, failed, ancestry({C: {A, B}}))
        self.assertEqual(decision["state"], "failed")
        self.assertEqual(decision["status"], "blocked")
        self.assertEqual(decision["incident"]["priority"], "P0")
        self.assertEqual(decision["incident"]["sha"], C)
        self.assertEqual(decision["incident"]["issues"], [3, 4])

    def test_unrelated_or_superseded_failure_is_not_an_incident(self):
        unrelated = records(row(7, D, state="failure"))
        self.assertIsNone(deployment.evaluate(
            POLICY, PENDING, unrelated, ancestry({D: {}}))["incident"])
        superseded = records(row(7, C, state="inactive"))
        self.assertIsNone(deployment.evaluate(
            POLICY, PENDING, superseded, ancestry({C: {A, B}}))["incident"])
        cancelled = records(row(7, C, state="inactive", status_id=70))
        self.assertEqual(deployment.evaluate(
            POLICY, PENDING, cancelled, ancestry({C: {A, B}}))["state"], "awaiting")

    def test_an_older_success_cannot_clear_a_newer_failure(self):
        evidence = records(row(1, C, created_at=NOW, state="success"),
                           row(2, C, created_at=LATER, state="failure", status_id=20))
        decision = deployment.evaluate(POLICY, PENDING, evidence, ancestry({C: {A, B}}))
        self.assertEqual(decision["state"], "failed")

    def test_a_newer_success_recovers_an_older_failure(self):
        evidence = records(row(1, C, created_at=NOW, state="failure"),
                           row(2, D, created_at=LATER, state="success", status_id=20))
        decision = deployment.evaluate(POLICY, PENDING, evidence,
                                       ancestry({C: {A, B}, D: {A, B}}))
        self.assertEqual(decision["state"], "complete")
        self.assertIsNone(decision["incident"])

    def test_a_newer_failure_of_unrelated_code_does_not_block(self):
        evidence = records(row(1, C, created_at=NOW, state="success"),
                           row(2, D, created_at=LATER, state="failure", status_id=20))
        decision = deployment.evaluate(POLICY, PENDING, evidence,
                                       ancestry({C: {A, B}, D: {}}))
        self.assertEqual(decision["state"], "complete")
        self.assertIsNone(decision["incident"])

    def test_a_newer_cancelled_or_pending_unrelated_attempt_does_not_strand(self):
        for newer in (row(2, D, created_at=LATER, state="inactive"),
                      row(2, D, created_at=LATER, state="in_progress")):
            with self.subTest(newer=newer[1]["state"]):
                evidence = records(row(1, C, created_at=NOW, state="success"), newer)
                decision = deployment.evaluate(POLICY, PENDING, evidence,
                                               ancestry({C: {A, B}, D: {}}))
                self.assertEqual(decision["state"], "complete")

    def test_a_relevant_pending_attempt_still_waits(self):
        evidence = records(row(1, C, created_at=NOW, state="success"),
                           row(2, C, created_at=LATER, state="in_progress"))
        decision = deployment.evaluate(POLICY, PENDING, evidence,
                                       ancestry({C: {A, B}}))
        self.assertEqual(decision["state"], "awaiting")

    def test_malformed_delivery_fails_closed(self):
        for pending in ([], [{"commit": "not-a-sha", "issue": 3}],
                        [{"commit": A, "issue": 0}], "nope"):
            with self.subTest(pending=pending), self.assertRaises(ValueError):
                deployment.evaluate(POLICY, pending, [])


class IncidentTests(unittest.TestCase):
    def incident(self, commit=C):
        return {"repository": "r0w4n/example", "environment": "production",
                "sha": commit, "deployment": 7, "status_id": 70,
                "priority": "P0", "issues": [3, 4]}

    def test_marker_round_trip_and_deduplication(self):
        marker = deployment.incident_marker(self.incident())
        comments = [{"id": 5, "body": marker + "\n### P0 deployment incident"},
                    {"id": 6, "body": "ordinary comment"}]
        existing = deployment.existing_incidents(comments)
        self.assertEqual(existing, [{"comment": 5, "repository": "r0w4n/example",
                                     "environment": "production", "sha": C}])
        failed = {"state": "failed", "status": "blocked", "attempt": {"environment": "production"},
                  "incident": self.incident()}
        self.assertEqual(deployment.incident_action(failed, [], "r0w4n/example")["action"],
                         "create")
        self.assertEqual(deployment.incident_action(failed, existing,
                                                    "r0w4n/example")["action"], "none")

    def test_recovery_marker_resolves_an_incident(self):
        incident = self.incident()
        comments = [{"id": 5, "body": deployment.incident_marker(incident)}]
        self.assertEqual(len(deployment.unresolved_incidents(comments)), 1)
        comments.append({"id": 6, "body": deployment.recovery_marker(incident)})
        self.assertEqual(deployment.unresolved_incidents(comments), [])
        # A recovery marker for a different deployment cannot resolve it.
        other = {**incident, "sha": D}
        self.assertEqual(len(deployment.unresolved_incidents(
            comments[:1] + [{"id": 7, "body": deployment.recovery_marker(other)}])), 1)

    def test_recovery_closes_only_older_incidents(self):
        success = {"state": "complete", "status": "complete",
                   "attempt": {"environment": "production", "sha": D}, "incident": None}
        existing = [{"repository": "r0w4n/example", "environment": "production", "sha": C}]
        action = deployment.incident_action(success, existing, "r0w4n/example")
        self.assertEqual(action["action"], "close")
        self.assertEqual(action["close"], existing)
        same = [{"repository": "r0w4n/example", "environment": "production", "sha": D}]
        self.assertEqual(deployment.incident_action(success, same,
                                                    "r0w4n/example")["action"], "close")

    def test_hold_is_scoped_and_lets_remediation_progress(self):
        incidents = [self.incident()]
        self.assertTrue(deployment.hold(incidents, "r0w4n/example")["held"])
        self.assertTrue(deployment.hold(incidents, "r0w4n/dependent",
                                        ["r0w4n/dependent"])["held"])
        self.assertFalse(deployment.hold(incidents, "r0w4n/unrelated")["held"])
        self.assertFalse(deployment.hold(incidents, "r0w4n/example",
                                         remediation=True)["held"])
        self.assertEqual(deployment.affected_scope(incidents, ["r0w4n/dependent"]),
                         ["r0w4n/dependent", "r0w4n/example"])

    def test_fix_forward_preempts_and_competing_fixes_are_suppressed(self):
        incidents = [self.incident()]
        items = [{"issue": 9, "repository": "r0w4n/example", "priority": 1},
                 {"issue": 3, "repository": "r0w4n/example", "priority": 2},
                 {"issue": 8, "repository": "r0w4n/unrelated", "priority": 3}]
        ordered = deployment.prioritise(items, incidents)
        self.assertEqual([row["issue"] for row in ordered], [3, 8, 9])
        by_issue = {row["issue"]: row for row in ordered}
        self.assertEqual(by_issue[3]["priority"], 0)
        self.assertFalse(by_issue[3]["held"])
        self.assertTrue(by_issue[9]["held"])
        self.assertFalse(by_issue[8]["held"])

    def test_one_deployment_aggregates_every_delivered_issue(self):
        attempt = {"sha": C, "environment": "production"}
        pending = [{"commit": A, "issue": 3}, {"commit": B, "issue": 4},
                   {"commit": D, "issue": 5}]
        self.assertEqual(
            deployment.delivered_issues(attempt, pending, ancestry({C: {A, B}})),
            [3, 4])
        # An unknown attempt or unproven lineage never aggregates optimistically.
        self.assertEqual(deployment.delivered_issues(None, pending), [])
        self.assertEqual(deployment.delivered_issues(attempt, pending), [])


class LifecycleTests(unittest.TestCase):
    def test_merge_only_consumer_is_unchanged(self):
        decision = {"state": "awaiting", "status": "merged/awaiting-deployment"}
        self.assertEqual(deployment.issue_state(MERGE_ONLY, decision), "complete")
        self.assertTrue(deployment.closure_action(MERGE_ONLY, decision, "complete")["close"])

    def test_deployment_required_issue_stays_open_until_verified(self):
        awaiting = {"state": "awaiting", "status": "merged/awaiting-deployment"}
        failed = {"state": "failed", "status": "blocked"}
        complete = {"state": "complete", "status": "complete"}
        self.assertEqual(deployment.issue_state(POLICY, awaiting),
                         "merged/awaiting-deployment")
        self.assertFalse(deployment.closure_action(
            POLICY, awaiting, "merged/awaiting-deployment")["close"])
        self.assertFalse(deployment.closure_action(POLICY, failed, "blocked")["close"])
        self.assertTrue(deployment.closure_action(POLICY, complete, "complete")["close"])
        self.assertFalse(deployment.closure_action(POLICY, complete, "complete",
                                                   closed=True)["close"])


if __name__ == "__main__":
    unittest.main()
