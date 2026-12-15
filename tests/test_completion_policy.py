"""Deterministic tests for deployment-aware completion and recovery."""
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "completion", ROOT / "scripts/adversarial-review/completion.py")
completion = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(completion)

REPO = "r0w4n/example"
A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
BASE = datetime(2026, 12, 15, 10, tzinfo=timezone.utc)


def stamp(minutes):
    return (BASE + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def deploy(identifier, sha, minutes, environment="production"):
    return {"id": identifier, "sha": sha, "environment": environment,
            "created_at": stamp(minutes), "updated_at": stamp(minutes)}


def status(identifier, state, minutes, deployment_id):
    return {"id": identifier, "state": state, "deployment_id": deployment_id,
            "created_at": stamp(minutes), "updated_at": stamp(minutes)}


def delivery(issue, commit, minutes=0):
    return {"issue": issue, "commit": commit, "merged_at": stamp(minutes)}


class CompletionPolicy(unittest.TestCase):
    def test_merge_is_the_default_and_deployment_must_be_explicit(self):
        self.assertEqual(completion.parse_policy(), {"mode": "merge", "environments": ()})
        self.assertEqual(completion.parse_policy("merge", "production"),
                         {"mode": "merge", "environments": ()})
        self.assertEqual(completion.parse_policy("deployment"),
                         {"mode": "deployment", "environments": ("production",)})
        self.assertEqual(completion.parse_policy("deployment", "production, preview"),
                         {"mode": "deployment", "environments": ("production", "preview")})
        for mode, environments in (("auto", None), ("deployment", ""),
                                   ("deployment", "a,a"), ("deployment", "bad env")):
            with self.subTest(mode=mode, environments=environments), \
                    self.assertRaises(ValueError):
                completion.parse_policy(mode, environments)


class DeploymentEvidence(unittest.TestCase):
    def evaluate(self, deliveries, deployments, statuses, environments=("production",),
                 contains=None):
        return completion.evaluate(deliveries, deployments, statuses,
                                   environments, contains)

    def test_successful_deployment_closes_every_contained_merged_issue(self):
        evidence = self.evaluate(
            [delivery(3, A, 0), delivery(4, B, 1), delivery(5, C, 30)],
            [deploy(10, D, 20)],
            {10: [status(100, "success", 25, 10)]},
            contains={D: {A, B, C}})
        self.assertEqual(evidence["state"], "satisfied")
        # Issue 5 merged after the deployment was created, so it awaits a newer one.
        self.assertEqual(evidence["issues"], {3: "close", 4: "close", 5: "await"})
        self.assertEqual(evidence["close_issues"], [3, 4])

    def test_stale_success_cannot_clear_a_newer_failure(self):
        evidence = self.evaluate(
            [delivery(3, A)],
            [deploy(10, A, 0), deploy(11, B, 10)],
            {10: [status(100, "success", 5, 10)],
             11: [status(101, "failure", 15, 11)]})
        self.assertEqual(evidence["state"], "failed")
        self.assertEqual(evidence["issues"], {3: "blocked"})
        self.assertEqual(evidence["close_issues"], [])

    def test_late_success_of_a_superseded_deployment_is_ignored(self):
        evidence = self.evaluate(
            [delivery(3, A)],
            [deploy(10, A, 0), deploy(11, B, 10)],
            {10: [status(100, "success", 20, 10)],
             11: [status(101, "queued", 11, 11)]})
        self.assertEqual(evidence["state"], "awaiting")
        self.assertEqual(evidence["issues"], {3: "await"})

    def test_cancelled_or_duplicate_statuses_create_no_failure(self):
        deployments = [deploy(10, A, 0)]
        cancelled = self.evaluate(
            [delivery(3, A)], deployments,
            {10: [status(100, "success", 5, 10), status(101, "cancelled", 6, 10)]})
        self.assertEqual(cancelled["state"], "superseded")
        # The newest status wins even when an older success exists.
        duplicate = self.evaluate(
            [delivery(3, A)], deployments,
            {10: [status(100, "success", 5, 10), status(100, "success", 5, 10)]})
        self.assertEqual(duplicate["state"], "satisfied")

    def test_every_required_environment_must_succeed(self):
        evidence = self.evaluate(
            [delivery(3, A)],
            [deploy(10, A, 0), deploy(11, A, 1, "preview")],
            {10: [status(100, "success", 2, 10)],
             11: [status(101, "failure", 3, 11)]},
            environments=("production", "preview"))
        self.assertEqual(evidence["state"], "failed")
        self.assertEqual(evidence["issues"], {3: "blocked"})

    def test_missing_deployment_waits_without_an_incident(self):
        evidence = self.evaluate([delivery(3, A)], [], {})
        self.assertEqual(evidence["state"], "awaiting")
        self.assertEqual(evidence["issues"], {3: "await"})

    def test_lineage_requires_the_delivered_commit_not_just_a_green_deploy(self):
        evidence = self.evaluate(
            [delivery(3, A)], [deploy(10, B, 0)],
            {10: [status(100, "success", 1, 10)]},
            contains={B: {C}})
        self.assertEqual(evidence["state"], "satisfied")
        self.assertEqual(evidence["issues"], {3: "await"})
        self.assertEqual(evidence["close_issues"], [])


class IncidentPlan(unittest.TestCase):
    def failed(self, deployment=11, sha=B, environment="production"):
        return {"state": "failed", "environments": {
            environment: {"state": "failed", "deployment": deployment, "sha": sha}},
            "issues": {3: "blocked"}, "close_issues": []}

    def success(self, deployment=12, sha=C, close=(3,)):
        return {"state": "satisfied", "environments": {
            "production": {"state": "satisfied", "deployment": deployment, "sha": sha}},
            "issues": {number: "close" for number in close},
            "close_issues": list(close)}

    def test_failure_creates_one_p0_incident_and_holds_delivery(self):
        plan = completion.plan(REPO, self.failed(), [], [deploy(11, B, 10)])
        self.assertTrue(plan["hold"])
        actions = [row["action"] for row in plan["actions"]]
        self.assertEqual(actions, ["create-incident", "prioritise-fix-forward", "hold"])
        self.assertEqual(plan["actions"][0]["priority"], "P0")
        self.assertEqual(plan["incident"],
                         completion.incident_key(REPO, "production", 11))

    def test_duplicate_failure_reuses_the_incident(self):
        key = completion.incident_key(REPO, "production", 11)
        incidents = [{"key": key, "state": "open", "deployment": 11,
                      "environment": "production", "incident_issue": 90}]
        plan = completion.plan(REPO, self.failed(), incidents, [deploy(11, B, 10)])
        self.assertEqual([row["action"] for row in plan["actions"]],
                         ["reuse-incident", "hold"])
        self.assertEqual(plan["actions"][0]["issue"], 90)

    def test_concurrent_environment_failures_create_only_one_incident(self):
        evidence = {"state": "failed", "environments": {
            "production": {"state": "failed", "deployment": 11, "sha": B},
            "preview": {"state": "failed", "deployment": 12, "sha": C}},
            "issues": {3: "blocked"}, "close_issues": []}
        plan = completion.plan(REPO, evidence, [],
                               [deploy(11, B, 10), deploy(12, C, 12, "preview")])
        actions = [row["action"] for row in plan["actions"]]
        self.assertEqual(actions.count("create-incident"), 1)
        self.assertEqual(actions.count("prioritise-fix-forward"), 1)
        self.assertEqual(actions.count("suppress-competing"), 1)
        self.assertTrue(plan["hold"])

    def test_a_second_failure_never_starts_a_competing_fix(self):
        key = completion.incident_key(REPO, "production", 11)
        incidents = [{"key": key, "state": "open", "deployment": 11,
                      "environment": "production"}]
        plan = completion.plan(REPO, self.failed(deployment=12, sha=C),
                               incidents, [deploy(11, B, 10), deploy(12, C, 20)])
        self.assertEqual([row["action"] for row in plan["actions"]],
                         ["suppress-competing", "hold"])
        self.assertTrue(plan["hold"])

    def test_newer_success_closes_the_incident_and_resumes_delivery(self):
        key = completion.incident_key(REPO, "production", 11)
        incidents = [{"key": key, "state": "open", "deployment": 11,
                      "environment": "production", "incident_issue": 90}]
        deployments = [deploy(11, B, 10), deploy(12, C, 20)]
        plan = completion.plan(REPO, self.success(), incidents, deployments)
        self.assertFalse(plan["hold"])
        self.assertTrue(plan["resume"])
        self.assertEqual(plan["close_issues"], [3])
        self.assertEqual([row["action"] for row in plan["actions"]],
                         ["close-incident", "resume"])

    def test_an_older_success_cannot_recover_a_newer_failure(self):
        key = completion.incident_key(REPO, "production", 12)
        incidents = [{"key": key, "state": "open", "deployment": 12,
                      "environment": "production"}]
        deployments = [deploy(11, B, 10), deploy(12, C, 20)]
        plan = completion.plan(REPO, self.success(deployment=11, sha=B), incidents,
                               deployments)
        self.assertTrue(plan["hold"])
        self.assertFalse(plan["resume"])
        self.assertEqual(plan["actions"], [])

    def test_cancelled_or_superseded_evidence_creates_no_incident(self):
        evidence = {"state": "superseded", "environments": {
            "production": {"state": "superseded", "deployment": 11, "sha": B}},
            "issues": {3: "await"}, "close_issues": []}
        plan = completion.plan(REPO, evidence, [], [deploy(11, B, 10)])
        self.assertFalse(plan["hold"])
        self.assertEqual(plan["actions"], [])
        self.assertEqual(plan["close_issues"], [])


if __name__ == "__main__":
    unittest.main()
