"""The hosted delivery-liveness validation record stays evidence-honest."""
import copy
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/delivery-liveness-validation.md"
SPEC = importlib.util.spec_from_file_location(
    "liveness_validation", ROOT / "scripts/check-delivery-liveness-validation.py")
validation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validation)


def load():
    return validation.load(DOC)


def scenario(doc, identifier):
    return next(row for row in doc["scenarios"] if row["id"] == identifier)


class DeliveryLivenessValidation(unittest.TestCase):
    def test_repository_record_is_valid(self):
        self.assertEqual(validation.validate(load()), [])

    def test_record_extraction_requires_markers_and_json(self):
        text = DOC.read_text(encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "markers"):
            validation.extract("no record here")
        broken = text.replace("```json", "```text", 1)
        with self.assertRaisesRegex(ValueError, "fenced json"):
            validation.extract(broken)

    def test_missing_and_unknown_scenarios_are_rejected(self):
        doc = load()
        doc["scenarios"].pop()
        self.assertTrue(any("missing required scenario" in error
                            for error in validation.validate(doc)))
        doc = load()
        doc["scenarios"].append(copy.deepcopy(doc["scenarios"][0]))
        errors = validation.validate(doc)
        self.assertTrue(any("duplicate scenario id" in error for error in errors))
        doc = load()
        doc["scenarios"][0]["id"] = "made-up"
        self.assertTrue(any("unknown scenario id" in error
                            for error in validation.validate(doc)))

    def test_passed_requires_state_and_run_evidence(self):
        doc = load()
        row = scenario(doc, "lost-dispatch")
        row["status"] = "passed"
        errors = validation.validate(doc)
        self.assertTrue(any("before state" in error for error in errors))
        self.assertTrue(any("after state" in error for error in errors))
        self.assertTrue(any("head/base" in error for error in errors))
        row["before"], row["after"] = "stalled", "dispatched-verified"
        row["evidence"] = [{"url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/1",
                            "run_id": 1, "head": "a" * 40}]
        errors = validation.validate(doc)
        self.assertTrue(any("head/base" in error for error in errors))
        row["evidence"][0]["base"] = "b" * 40
        errors = validation.validate(doc)
        self.assertFalse(any("lost-dispatch" in error for error in errors))

    def test_base_is_a_full_sha_and_required_for_recovery_evidence(self):
        doc = load()
        row = scenario(doc, "event-driven-wakeup")["evidence"][0]
        row["base"] = "main"
        self.assertTrue(any("base must be a full lowercase" in error
                            for error in validation.validate(doc)))
        doc = load()
        row = scenario(doc, "event-driven-wakeup")["evidence"][0]
        row["role"] = "recovery"
        errors = validation.validate(doc)
        self.assertTrue(any("base SHA" in error for error in errors))
        row["base"] = "b" * 40
        entry = scenario(doc, "event-driven-wakeup")
        entry["before"], entry["after"] = "stalled", "dispatched-verified:1"
        entry["reported_outcome"] = "dispatched-verified:1"
        self.assertFalse(any("recovery evidence requires" in error
                             for error in validation.validate(doc)))

    def test_wakeup_timing_is_complete_and_consistent(self):
        doc = load()
        rows = [row for row in scenario(doc, "event-driven-wakeup")["evidence"]
                if "wakeup_delay_seconds" in row]
        self.assertGreaterEqual(len(rows), 2)
        for row in rows:
            measured = int((validation.timestamp(row["started_at"])
                            - validation.timestamp(row["source_completed_at"])).total_seconds())
            self.assertEqual(row["wakeup_delay_seconds"], measured)
        rows[0]["wakeup_delay_seconds"] = 3
        self.assertTrue(any("wakeup_delay_seconds must equal" in error
                            for error in validation.validate(doc)))
        doc = load()
        row = scenario(doc, "event-driven-wakeup")["evidence"][1]
        row.pop("source_run_id")
        self.assertTrue(any("wake-up timing requires" in error
                            for error in validation.validate(doc)))
        doc = load()
        row = scenario(doc, "event-driven-wakeup")["evidence"][1]
        row["started_at"] = "yesterday"
        self.assertTrue(any("started_at must be a UTC timestamp" in error
                            for error in validation.validate(doc)))

    def test_passed_wakeup_requires_the_measured_timing_quartet(self):
        doc = load()
        row = scenario(doc, "event-driven-wakeup")
        row["status"] = "passed"
        row["before"], row["after"] = "obligation stalled", "obligation reconciled"
        row["evidence"] = [{
            "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/1",
            "run_id": 1, "head": "a" * 40, "base": "b" * 40}]
        self.assertTrue(any("wake-up row" in error
                            for error in validation.validate(doc)))
        row["evidence"][0].update({
            "source_run_id": 2,
            "source_completed_at": "2026-12-16T12:20:00Z",
            "started_at": "2026-12-16T12:20:02Z",
            "wakeup_delay_seconds": 2,
        })
        self.assertFalse(any("event-driven-wakeup" in error
                             for error in validation.validate(doc)))
        row["evidence"][0].pop("started_at")
        errors = validation.validate(doc)
        self.assertTrue(any("wake-up timing requires" in error for error in errors))
        self.assertTrue(any("wake-up row" in error for error in errors))

    def test_partial_requires_evidence_and_blocked_requires_a_reason(self):
        doc = load()
        scenario(doc, "event-driven-wakeup")["evidence"] = []
        self.assertTrue(any("partial requires" in error
                            for error in validation.validate(doc)))
        doc = load()
        row = scenario(doc, "stranded-admitted-issue")
        row["status"] = "blocked"
        row.pop("blocked_by", None)
        self.assertTrue(any("blocked requires blocked_by" in error
                            for error in validation.validate(doc)))

    def test_evidence_rows_must_be_exact_github_evidence(self):
        doc = load()
        row = scenario(doc, "event-driven-wakeup")["evidence"][0]
        row["url"] = "https://example.com/run"
        row["head"] = "main"
        row["run_id"] = "49794120864"
        errors = validation.validate(doc)
        self.assertTrue(any("GitHub URL" in error for error in errors))
        self.assertTrue(any("full lowercase" in error for error in errors))
        self.assertTrue(any("positive integer" in error for error in errors))

    def test_independent_observation_passed_needs_a_recovery_run_and_outcome(self):
        doc = load()
        row = scenario(doc, "independent-observation")
        row["status"] = "passed"
        errors = validation.validate(doc)
        self.assertTrue(any("reported recovery outcome" in error for error in errors))
        row["reported_outcome"] = "looks-fine"
        self.assertTrue(any("reported recovery outcome" in error
                            for error in validation.validate(doc)))
        row["reported_outcome"] = "dispatched-verified:123"
        errors = validation.validate(doc)
        self.assertTrue(any("recovery evidence" in error for error in errors))
        row["evidence"].append({
            "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/2",
            "run_id": 2, "head": "a" * 40, "base": "b" * 40, "role": "recovery"})
        self.assertFalse(any("independent-observation" in error
                             for error in validation.validate(doc)))

    def test_recovery_evidence_requires_state_and_a_reported_outcome(self):
        doc = load()
        row = scenario(doc, "event-driven-wakeup")
        row["evidence"].append({
            "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/3",
            "run_id": 3, "head": "a" * 40, "base": "b" * 40, "role": "recovery"})
        errors = validation.validate(doc)
        self.assertTrue(any("before state" in error for error in errors))
        self.assertTrue(any("after state" in error for error in errors))
        self.assertTrue(any("reported outcome" in error for error in errors))
        row["before"], row["after"] = "stalled", "dispatched-verified:3"
        row["reported_outcome"] = "dispatched-verified:3"
        self.assertFalse(any("event-driven-wakeup" in error
                             for error in validation.validate(doc)))

    def test_architecture_cannot_be_complete_with_unproven_scenarios(self):
        doc = load()
        doc["outcome"]["architecture_complete"] = True
        errors = validation.validate(doc)
        self.assertTrue(any("architecture_complete cannot be true" in error
                            for error in errors))

    def test_candidate_and_parent_are_bound(self):
        doc = load()
        doc["parent"] = 999
        doc["candidate"]["sha"] = "main"
        errors = validation.validate(doc)
        self.assertTrue(any("parent must be 239" in error for error in errors))
        self.assertTrue(any("candidate.sha" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
