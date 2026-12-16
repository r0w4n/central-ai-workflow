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
        self.assertTrue(any("run_id and exact head" in error for error in errors))
        row["before"], row["after"] = "stalled", "dispatched-verified"
        row["evidence"] = [{"url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/1",
                            "run_id": 1, "head": "a" * 40}]
        errors = validation.validate(doc)
        self.assertFalse(any("lost-dispatch" in error for error in errors))

    def test_partial_requires_evidence_and_blocked_requires_a_reason(self):
        doc = load()
        scenario(doc, "event-driven-wakeup")["evidence"] = []
        self.assertTrue(any("partial requires" in error
                            for error in validation.validate(doc)))
        doc = load()
        scenario(doc, "stranded-admitted-issue").pop("blocked_by")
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

    def test_independent_observation_passed_needs_the_reported_outcome(self):
        doc = load()
        row = scenario(doc, "independent-observation")
        row["status"] = "passed"
        errors = validation.validate(doc)
        self.assertTrue(any("reported recovery outcome" in error for error in errors))
        row["reported_outcome"] = "dispatched-verified:123"
        self.assertFalse(any("independent-observation" in error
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
