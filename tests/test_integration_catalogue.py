"""The hosted integration catalogue stays complete and evidence-honest."""
import copy
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "integration_catalogue", ROOT / "scripts/check-integration-catalogue.py")
catalogue = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalogue)


def load():
    return json.loads((ROOT / "integration/scenarios.json").read_text(encoding="utf-8"))


class IntegrationCatalogue(unittest.TestCase):
    def test_repository_catalogue_is_valid(self):
        self.assertEqual(catalogue.validate(load()), [])

    def test_duplicate_identifier_is_rejected(self):
        doc = load()
        doc["scenarios"].append(copy.deepcopy(doc["scenarios"][0]))
        self.assertTrue(any("duplicate id" in error for error in catalogue.validate(doc)))

    def test_unknown_area_and_status_are_rejected(self):
        doc = load()
        doc["scenarios"][0]["area"] = "made-up"
        doc["scenarios"][1]["status"] = "probably"
        errors = catalogue.validate(doc)
        self.assertTrue(any("unknown area" in error for error in errors))
        self.assertTrue(any("invalid status" in error for error in errors))

    def test_passed_requires_candidate_and_evidence(self):
        doc = load()
        row = next(row for row in doc["scenarios"] if row["status"] == "untested")
        row.pop("candidate_sha", None)
        row.pop("evidence_links", None)
        row["status"] = "passed"
        errors = catalogue.validate(doc)
        self.assertTrue(any("candidate_sha" in error for error in errors))
        self.assertTrue(any("evidence_links" in error for error in errors))
        row["candidate_sha"] = "a" * 40
        row["evidence_links"] = ["https://github.com/r0w4n/central-integration/actions/runs/1"]
        row["status"] = "untested"
        self.assertEqual(catalogue.validate(doc), [])

    def test_blocked_requires_a_reason_and_github_evidence(self):
        doc = load()
        doc["scenarios"][0].update(status="blocked")
        self.assertTrue(any("blocked_by" in error for error in catalogue.validate(doc)))
        doc["scenarios"][0]["blocked_by"] = "owner authorisation"
        doc["scenarios"][0]["status"] = "partial"
        doc["scenarios"][0]["candidate_sha"] = "a" * 40
        doc["scenarios"][0]["evidence_links"] = ["https://example.com/not-github"]
        self.assertTrue(any("GitHub evidence_links" in error for error in catalogue.validate(doc)))

    def test_missing_required_field_and_bad_candidate_are_rejected(self):
        doc = load()
        del doc["scenarios"][0]["cleanup"]
        doc["candidate"]["sha"] = "main"
        errors = catalogue.validate(doc)
        self.assertTrue(any("missing cleanup" in error for error in errors))
        self.assertTrue(any("candidate.sha" in error for error in errors))

    def test_every_documented_area_is_covered(self):
        doc = load()
        doc["scenarios"] = [row for row in doc["scenarios"] if row["area"] != "security"]
        self.assertTrue(any("no scenario covers area security" in error
                            for error in catalogue.validate(doc)))


if __name__ == "__main__":
    unittest.main()
