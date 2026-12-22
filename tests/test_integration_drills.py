"""Executable drill contracts: registration, fixtures, dispositions and bounds."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "integration_drills", ROOT / "scripts/integration-drills/drills.py")
drills = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(drills)

CANDIDATE = drills.FIXTURE_CANDIDATE


def scenario(scenario_id):
    return drills.SCENARIO_BY_ID[scenario_id]


class DrillRegistry(unittest.TestCase):
    def test_scenarios_are_registered_and_unique(self):
        ids = [row.id for row in drills.SCENARIOS]
        self.assertGreaterEqual(len(ids), 10)
        self.assertEqual(len(ids), len(set(ids)), ids)
        self.assertEqual(set(ids), set(drills.SCENARIO_BY_ID))

    def test_every_scenario_is_complete(self):
        for row in drills.SCENARIOS:
            with self.subTest(scenario=row.id):
                self.assertTrue(row.sources)
                self.assertTrue(row.question)
                self.assertTrue(row.setup)
                self.assertTrue(row.expected)
                self.assertTrue(row.pass_conditions)
                self.assertTrue(row.fail_signals)
                self.assertTrue(row.skip_conditions)
                self.assertTrue(row.blocked_conditions)
                self.assertTrue(row.evidence)
                self.assertTrue(row.cleanup)
                self.assertTrue(row.suites)
                self.assertTrue(row.safety_checks)
                for key in ("candidate_sha", "head_base", "disposition", "cleanup"):
                    self.assertIn(key, row.evidence)

    def test_suite_paths_exist(self):
        for row in drills.SCENARIOS:
            for path in row.suites:
                with self.subTest(scenario=row.id, path=path):
                    self.assertTrue((ROOT / path).is_file(), path)

    def test_condition_keys_are_unique_within_a_scenario(self):
        for row in drills.SCENARIOS:
            keys = [item.key for group in (
                row.pass_conditions, row.fail_signals, row.skip_conditions,
                row.blocked_conditions, row.safety_checks) for item in group]
            with self.subTest(scenario=row.id):
                self.assertEqual(len(keys), len(set(keys)), keys)


class DrillFixtureMatrix(unittest.TestCase):
    def test_every_fixture_case_matches_its_expected_disposition(self):
        for row in drills.SCENARIOS:
            for name, observations, expected, reason in drills.fixture_cases(row):
                with self.subTest(scenario=row.id, case=name):
                    result = drills.evaluate(row, observations, CANDIDATE)
                    self.assertEqual(result.status, expected, result.reasons)
                    if reason is not None:
                        self.assertTrue(
                            any(reason in item for item in result.reasons),
                            (reason, result.reasons))

    def test_each_fail_signal_fails_alone(self):
        for row in drills.SCENARIOS:
            for condition in row.fail_signals:
                observations = drills.passing_observations(row)
                observations[condition.key] = True
                with self.subTest(scenario=row.id, signal=condition.key):
                    result = drills.evaluate(row, observations, CANDIDATE)
                    self.assertEqual(result.status, "failed")
                    self.assertIn(condition.text, " ".join(result.reasons))

    def test_each_safety_check_fails_alone(self):
        for row in drills.SCENARIOS:
            for condition in row.safety_checks:
                observations = drills.passing_observations(row)
                observations[condition.key] = True
                with self.subTest(scenario=row.id, safety=condition.key):
                    result = drills.evaluate(row, observations, CANDIDATE)
                    self.assertEqual(result.status, "failed")
                    self.assertIn("safety violation", " ".join(result.reasons))

    def test_missing_evidence_is_blocked_not_passed(self):
        for row in drills.SCENARIOS:
            for key in row.evidence:
                observations = drills.passing_observations(row)
                del observations[key]
                with self.subTest(scenario=row.id, evidence=key):
                    result = drills.evaluate(row, observations, CANDIDATE)
                    self.assertEqual(result.status, "blocked")
                    self.assertIn(key, " ".join(result.reasons))

    def test_empty_observations_are_blocked(self):
        for row in drills.SCENARIOS:
            with self.subTest(scenario=row.id):
                self.assertEqual(drills.evaluate(row, {}, CANDIDATE).status, "blocked")

    def test_missing_safety_observation_is_blocked_not_passed(self):
        for row in drills.SCENARIOS:
            for condition in row.safety_checks:
                observations = drills.passing_observations(row)
                del observations[condition.key]
                with self.subTest(scenario=row.id, safety=condition.key):
                    result = drills.evaluate(row, observations, CANDIDATE)
                    self.assertEqual(result.status, "blocked", result.reasons)
                    self.assertIn("unobserved safety check", " ".join(result.reasons))

    def test_unclear_safety_observation_is_blocked_not_passed(self):
        for row in drills.SCENARIOS:
            condition = row.safety_checks[0]
            observations = drills.passing_observations(row)
            observations[condition.key] = None
            with self.subTest(scenario=row.id, safety=condition.key):
                result = drills.evaluate(row, observations, CANDIDATE)
                self.assertEqual(result.status, "blocked", result.reasons)


class BoundedInvocations(unittest.TestCase):
    def test_duplicate_key_reuses_the_first_result(self):
        row = scenario("R2")
        observations = drills.passing_observations(row)
        ledger = drills.InvocationLedger()
        first = ledger.run(row, observations, CANDIDATE, "episode-1")
        second = ledger.run(row, observations, CANDIDATE, "episode-1")
        self.assertEqual(first.status, "passed")
        self.assertFalse(first.duplicate)
        self.assertTrue(second.duplicate)
        self.assertEqual(second.status, first.status)
        self.assertEqual(ledger.evaluations, 1)

    def test_different_key_or_candidate_evaluates_again(self):
        row = scenario("R2")
        observations = drills.passing_observations(row)
        ledger = drills.InvocationLedger()
        ledger.run(row, observations, CANDIDATE, "episode-1")
        ledger.run(row, observations, CANDIDATE, "episode-2")
        ledger.run(row, drills.passing_observations(row, "b" * 40), "b" * 40, "episode-1")
        self.assertEqual(ledger.evaluations, 3)

    def test_ledger_is_bounded(self):
        row = scenario("R2")
        observations = drills.passing_observations(row)
        ledger = drills.InvocationLedger(limit=2)
        ledger.run(row, observations, CANDIDATE, "one")
        ledger.run(row, observations, CANDIDATE, "two")
        ledger.run(row, observations, CANDIDATE, "three")
        self.assertEqual(len(ledger._results), 2)
        ledger.run(row, observations, CANDIDATE, "one")
        self.assertEqual(ledger.evaluations, 4)

    def test_a_failed_result_is_also_reused(self):
        row = scenario("R2")
        observations = drills.passing_observations(row)
        observations[row.safety_checks[0].key] = True
        ledger = drills.InvocationLedger()
        first = ledger.run(row, observations, CANDIDATE, "episode-1")
        second = ledger.run(row, observations, CANDIDATE, "episode-1")
        self.assertEqual(first.status, "failed")
        self.assertTrue(second.duplicate)
        self.assertEqual(ledger.evaluations, 1)


class DrillCommandLine(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/integration-drills/drills.py"), *args],
            cwd=ROOT, capture_output=True, text=True, check=False)

    def test_list_names_every_scenario(self):
        result = self.run_cli("--list")
        self.assertEqual(result.returncode, 0, result.stderr)
        for row in drills.SCENARIOS:
            self.assertIn(row.id, result.stdout)

    def test_self_check_passes_and_is_labelled_deterministic(self):
        result = self.run_cli("--self-check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("deterministic-fixture", result.stdout)
        self.assertNotIn("actions/runs", result.stdout)
        self.assertNotIn("github.com", result.stdout)

    def with_observations(self, observations, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence.json"
            path.write_text(json.dumps(observations), encoding="utf-8")
            return self.run_cli("--scenario", "R1", "--observations", str(path),
                                *args)

    def test_passed_observations_exit_zero(self):
        result = self.with_observations(
            drills.passing_observations(scenario("R1")),
            "--candidate", CANDIDATE, "--key", "episode")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(payload["candidate"], CANDIDATE)

    def test_failed_observations_exit_one(self):
        observations = drills.passing_observations(scenario("R1"))
        observations[scenario("R1").safety_checks[0].key] = True
        result = self.with_observations(observations, "--candidate", CANDIDATE)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "failed")

    def test_blocked_observations_exit_two(self):
        result = self.with_observations({}, "--candidate", CANDIDATE)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "blocked")

    def test_invalid_observations_are_rejected(self):
        result = self.with_observations(["not", "an", "object"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("JSON object", result.stderr)

    def test_candidate_is_required_for_evaluation(self):
        result = self.with_observations(
            drills.passing_observations(scenario("R1")))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--candidate", result.stderr)

    def test_mismatched_candidate_is_blocked(self):
        result = self.with_observations(
            drills.passing_observations(scenario("R1"), "b" * 40),
            "--candidate", CANDIDATE)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("candidate mismatch", " ".join(payload["reasons"]))

    def test_missing_recorded_candidate_is_blocked(self):
        observations = drills.passing_observations(scenario("R1"))
        del observations["candidate_sha"]
        result = self.with_observations(observations, "--candidate", CANDIDATE)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("candidate_sha", " ".join(payload["reasons"]))

    def test_ledger_keys_only_on_the_verified_candidate(self):
        row = scenario("R1")
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "ledger.json"

            def run(observations, candidate):
                evidence = Path(directory) / "evidence.json"
                evidence.write_text(json.dumps(observations), encoding="utf-8")
                return self.run_cli("--scenario", "R1", "--observations",
                                    str(evidence), "--candidate", candidate,
                                    "--key", "episode", "--ledger", str(ledger))

            first = run(drills.passing_observations(row), CANDIDATE)
            mismatched = run(drills.passing_observations(row, "b" * 40),
                             CANDIDATE)
            again = run(drills.passing_observations(row), CANDIDATE)
            self.assertFalse(json.loads(first.stdout)["duplicate"])
            self.assertEqual(json.loads(mismatched.stdout)["status"], "blocked")
            self.assertFalse(json.loads(mismatched.stdout)["duplicate"])
            self.assertTrue(json.loads(again.stdout)["duplicate"])
            saved = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertEqual([entry["candidate"] for entry in saved["results"]],
                             [CANDIDATE])

    def test_ledger_bounds_duplicates_across_cli_invocations(self):
        row = scenario("R1")
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "evidence.json"
            evidence.write_text(json.dumps(drills.passing_observations(row)),
                                encoding="utf-8")
            ledger = Path(directory) / "ledger.json"
            args = ("--scenario", "R1", "--observations", str(evidence),
                    "--candidate", CANDIDATE, "--key", "episode",
                    "--ledger", str(ledger))
            first = self.run_cli(*args)
            second = self.run_cli(*args)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertFalse(json.loads(first.stdout)["duplicate"])
            self.assertTrue(json.loads(second.stdout)["duplicate"])
            self.assertEqual(json.loads(second.stdout)["status"], "passed")
            self.assertTrue(ledger.is_file())

    def test_without_a_ledger_path_bounding_is_in_process_only(self):
        observations = drills.passing_observations(scenario("R1"))
        first = self.with_observations(observations, "--candidate", CANDIDATE)
        second = self.with_observations(observations, "--candidate", CANDIDATE)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertFalse(json.loads(second.stdout)["duplicate"])


if __name__ == "__main__":
    unittest.main()
