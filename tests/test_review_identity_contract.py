"""Canonical optional prior identities, deterministic repair and first history.

The #557 incident shape is replayed through the real validator, repair and
acceptance-history transition. Fixtures are sanitised: no model reasoning,
credentials or private context, only the field shapes that failed.
"""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import review

FILE = "a.py"
HEAD, BASE, POLICY, TREE, CTX = ("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 64)
ISSUE_URL = "https://api.github.com/repos/r0w4n/central-ai-workflow/issues/559"


def criterion(name, status="met", correction="", evidence=None):
    return {"requirement": name, "source": "issue #559", "status": status,
            "evidence": evidence or f"{FILE}:1 satisfies {name}", "correction": correction}


def finding(impact, severity="low"):
    return {"severity": severity, "path": FILE, "line": 1,
            "evidence": "concrete code evidence", "impact": impact, "correction": "Fix it"}


def history(rows, findings=()):
    """A real v2 trusted record parsed from its immutable comment."""
    obj = {"verdict": "changes_required", "coverage": [FILE], "requirements": list(rows),
           "findings": list(findings), "limitations": []}
    body = assessments.record(obj, "7", HEAD, BASE, CTX, POLICY, TREE, {})
    comment = {"id": 8, "body": body,
               "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}
    parsed = assessments.parse(comment, ISSUE_URL)
    assert parsed is not None
    return parsed


def incident_rows():
    """Sanitised #557 shape: 14 criteria, 4 findings, mixed canonical absences."""
    rows = [criterion(f"Acceptance criterion {i}") for i in range(14)]
    rows[0]["prior_id"] = None
    rows[1]["prior_id"] = ""
    rows[2]["prior_id"] = "   "
    rows[5]["prior_id"] = None
    findings = [finding(f"Finding impact {i}", "high" if i == 0 else "low") for i in range(4)]
    findings[0]["prior_id"] = None
    findings[2]["prior_id"] = "  "
    return {"verdict": "changes_required", "coverage": [FILE], "requirements": rows,
            "findings": findings, "limitations": []}


class CanonicalAbsence(unittest.TestCase):
    def test_absent_null_blank_are_one_contract(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                payload = {**incident_rows(),
                           "requirements": [{**criterion("One"), "prior_id": value}],
                           "findings": [{**finding("One"), "prior_id": value}]}
                obj = review.result(json.dumps(payload), [FILE],
                                    repository="r0w4n/central-ai-workflow")
                self.assertNotIn("prior_id", obj["requirements"][0])
                self.assertNotIn("prior_id", obj["findings"][0])

    def test_other_types_are_rejected_not_coerced_to_absence(self):
        expected = [(False, "boolean"), (0, "number"), ([], "array"), ({}, "object")]
        for value, kind in expected:
            with self.subTest(value=value):
                payload = {**incident_rows(), "requirements": [{**criterion("One"),
                                                                 "prior_id": value}]}
                with self.assertRaises(ValueError) as caught:
                    review.result(json.dumps(payload), [FILE])
                self.assertIn("requirements[0].prior_id", str(caught.exception))
                self.assertIn(kind, str(caught.exception))

    def test_diagnostic_names_the_actual_type(self):
        self.assertEqual(review.safe_identity(None), "null")
        self.assertEqual(review.safe_identity(False), "boolean")
        self.assertEqual(review.safe_identity(0), "number")
        self.assertEqual(review.safe_identity([]), "array")
        self.assertEqual(review.safe_identity({}), "object")
        self.assertEqual(review.safe_identity(" AC-not-an-id "), "AC-not-an-id")

    def test_first_history_rejects_invented_valid_shaped_ids(self):
        fabricated = {**incident_rows(),
                      "requirements": [{**criterion("One"), "prior_id": "AC-" + "0" * 12}],
                      "findings": [{**finding("One"), "prior_id": "F-" + "0" * 12}]}
        # Ordinary schema validation cannot tell a fabricated claim from a real
        # one, so it is preserved for the history boundary to reject.
        obj = review.result(json.dumps(fabricated), [FILE])
        self.assertEqual(obj["requirements"][0]["prior_id"], "AC-" + "0" * 12)
        with self.assertRaisesRegex(ValueError, "no accepted prior assessment"):
            assessments.transition(None, obj, "", "")

    def test_local_validation_rejects_fabricated_first_round_id(self):
        fabricated = {**incident_rows(),
                      "requirements": [{**criterion("One"), "prior_id": "AC-" + "0" * 12}]}
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root, "manifest.json")
            manifest.write_text(json.dumps({"changed_paths": [FILE], "head": HEAD}))
            candidate = Path(root, "result.json")
            candidate.write_text(json.dumps(fabricated))
            with patch.object(sys, "argv", ["review.py", "validate-local",
                                           str(manifest), str(candidate)]), \
                 patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, "no accepted prior assessment"):
                    review.validate_local()


class IncidentReplay(unittest.TestCase):
    def test_null_only_correction_needs_no_model_retry(self):
        rejected = incident_rows()
        # Pre-fix this exact shape was rejected at findings[0].prior_id (null was
        # not a canonical absence). Post-fix ordinary validation accepts it...
        accepted = review.result(json.dumps(rejected), [FILE])
        self.assertEqual(len(accepted["requirements"]), 14)
        self.assertEqual(len(accepted["findings"]), 4)
        # ...and the deterministic repair that removes only those absences is
        # accepted without any model call.
        repaired = copy.deepcopy(rejected)
        for row in repaired["requirements"] + repaired["findings"]:
            row.pop("prior_id", None)
        obj = review.validate_repair(json.dumps(rejected), json.dumps(repaired), [FILE])
        self.assertEqual(len(obj["requirements"]), 14)
        self.assertEqual(len(obj["findings"]), 4)
        self.assertEqual(obj["verdict"], "changes_required")
        self.assertTrue(all("prior_id" not in row for row in obj["requirements"]))
        self.assertEqual([row["evidence"] for row in obj["requirements"]],
                         [row["evidence"] for row in rejected["requirements"]])

    def test_incident_shape_with_prior_history_retains_every_row(self):
        prior = history([criterion(f"Acceptance criterion {i}") for i in range(14)],
                        [finding(f"Finding impact {i}", "high" if i == 0 else "low")
                         for i in range(4)])
        current = incident_rows()
        # One genuine reworded continuation keeps its exact prior ID.
        current["requirements"][3] = {
            **criterion("Acceptance criterion 3 clarified",
                        evidence=f"{FILE}:1 satisfies it. Criterion updated: clarified."),
            "prior_id": prior["criteria"][3]["id"]}
        obj = review.result(json.dumps(current), [FILE], previous=prior)
        self.assertEqual(len(obj["requirements"]), 14)
        self.assertEqual(len(obj["findings"]), 4)
        self.assertEqual(obj["verdict"], "changes_required")
        counts = assessments.transition(prior, obj, CTX, POLICY)
        self.assertEqual(counts["invalidated"], 0)
        repaired = review.validate_repair(json.dumps(current), json.dumps(obj), [FILE],
                                          history=prior)
        self.assertEqual(len(repaired["requirements"]), 14)
        self.assertEqual(len(repaired["findings"]), 4)
        self.assertEqual(repaired["verdict"], "changes_required")


class ContinuityContract(unittest.TestCase):
    def test_absent_claim_retains_exact_derived_identity(self):
        row = criterion("Advance")
        prior = history([row])
        current = {**incident_rows(), "requirements": [{**row, "prior_id": None}]}
        obj = review.result(json.dumps(current), [FILE], previous=prior)
        assessments.transition(prior, obj, CTX, POLICY)

    def test_redundant_invalid_claim_is_normalised_but_a_real_conflict_is_not(self):
        row, other = criterion("Advance"), criterion("Other")
        prior = history([row, other])
        redundant = {**incident_rows(), "requirements": [{**row, "prior_id": "AC-not-an-id"}]}
        obj = review.result(json.dumps(redundant), [FILE], previous=prior)
        self.assertNotIn("prior_id", obj["requirements"][0])
        conflicting = {**incident_rows(),
                       "requirements": [{**row, "prior_id": prior["criteria"][1]["id"]}]}
        with self.assertRaisesRegex(ValueError, "cannot account for two prior"):
            assessments.transition(prior, review.result(json.dumps(conflicting), [FILE],
                                                        previous=prior), CTX, POLICY)
        unknown = {**incident_rows(),
                   "requirements": [{**other, "requirement": "Unknown", "prior_id": "AC-" + "0" * 12}]}
        with self.assertRaisesRegex(ValueError, "does not match a prior"):
            assessments.transition(prior, review.result(json.dumps(unknown), [FILE],
                                                        previous=prior), CTX, POLICY)

    def test_duplicate_identity_and_omitted_history_fail_closed(self):
        row = criterion("Advance")
        prior = history([row, criterion("Other")])
        duplicate = {**incident_rows(), "requirements": [row, row]}
        with self.assertRaisesRegex(ValueError, "Duplicate acceptance criterion ID"):
            review.result(json.dumps(duplicate), [FILE], previous=prior)
        omitted = {**incident_rows(), "requirements": [row]}
        with self.assertRaisesRegex(ValueError, "omitted or reclassified"):
            assessments.transition(prior, review.result(json.dumps(omitted), [FILE],
                                                        previous=prior), CTX, POLICY)

    def test_justified_update_split_and_resolution_keep_continuity(self):
        row = criterion("Advance covers boundaries")
        old_finding = finding("A boundary can regress", "high")
        prior = history([row], [old_finding])
        stable, finding_ident = prior["criteria"][0]["id"], prior["finding_ids"][0]
        split = [
            {**criterion("Advance covers boundaries in the early event order",
                         evidence=f"{FILE}:1 covers it. Criterion updated: split by concern."),
             "prior_id": stable},
            criterion("Early events are ordered"),
        ]
        resolved = {**incident_rows(), "requirements": split,
                    "findings": []}
        resolved["requirements"][0]["evidence"] += f" Finding resolved: {finding_ident}. Covered now."
        obj = review.result(json.dumps(resolved), [FILE], previous=prior)
        counts = assessments.transition(prior, obj, CTX, POLICY)
        self.assertEqual(counts["reassessed"], 2)

    def test_context_change_invalidates_history_without_inventing_identity(self):
        prior = history([criterion("Advance")])
        current = {**incident_rows(), "requirements": [criterion("Renamed scope")]}
        obj = review.result(json.dumps(current), [FILE], previous=prior)
        counts = assessments.transition(prior, obj, "f" * 64, POLICY)
        self.assertEqual(counts["invalidated"], 1)
        self.assertNotIn("prior_id", obj["requirements"][0])


class RepairContract(unittest.TestCase):
    def test_partial_repair_restores_original_rows_and_evidence(self):
        first, second = criterion("First"), criterion("Second")
        old = {**incident_rows(), "requirements": [first, second]}
        partial = {**incident_rows(), "requirements": [first]}
        obj = review.validate_repair(json.dumps(old), json.dumps(partial), [FILE])
        self.assertEqual(obj["requirements"], [first, second])

    def test_repair_cannot_drop_a_valid_identity_or_promote_verdict(self):
        claimed = criterion("Advance")
        old = {**incident_rows(), "requirements": [{**claimed, "prior_id": "AC-" + "1" * 12}],
               "verdict": "changes_required"}
        dropped = {**old, "requirements": [claimed]}
        with self.assertRaisesRegex(ValueError, "cannot drop existing .*prior_id"):
            review.validate_repair(json.dumps(old), json.dumps(dropped), [FILE])
        uncertain = {**incident_rows(), "requirements": [claimed], "findings": [],
                     "verdict": "incomplete"}
        promoted = {**uncertain, "verdict": "pass"}
        with self.assertRaisesRegex(ValueError, "cannot promote"):
            review.validate_repair(json.dumps(uncertain), json.dumps(promoted), [FILE])

    def test_repair_cannot_mutate_immutable_evidence(self):
        row = criterion("Advance")
        old = {**incident_rows(), "requirements": [row]}
        mutated = {**incident_rows(), "requirements": [{**row, "evidence": "invented"}]}
        obj = review.validate_repair(json.dumps(old), json.dumps(mutated), [FILE])
        self.assertEqual(obj["requirements"][0]["evidence"], row["evidence"])

    def test_history_redundant_claim_removed_by_validator_is_not_a_drop(self):
        # The validator itself normalises a redundant invalid prior_id when
        # accepted history already retains the row's derived identity. The
        # immutable comparison must see the same normalised baseline, whether
        # the repair kept the redundant field or omitted it.
        row, other = criterion("Advance"), criterion("Other")
        prior = history([row, other])
        rejected = {**incident_rows(),
                    "requirements": [{**row, "prior_id": "AC-not-an-id"}]}
        unchanged = copy.deepcopy(rejected)
        omitted = {**rejected, "requirements": [copy.deepcopy(row)]}
        for label, repaired in (("unchanged", unchanged), ("omitted", omitted)):
            with self.subTest(repaired=label):
                obj = review.validate_repair(json.dumps(rejected), json.dumps(repaired),
                                             [FILE], history=prior)
                self.assertEqual(len(obj["requirements"]),
                                 len(rejected["requirements"]))
                self.assertNotIn("prior_id", obj["requirements"][0])

    def test_malformed_absence_is_not_resurrected_from_the_rejected_report(self):
        first, second = criterion("First"), criterion("Second")
        old = {**incident_rows(), "requirements": [{**first, "prior_id": None}, second]}
        repaired = {**incident_rows(), "requirements": [second]}
        obj = review.validate_repair(json.dumps(old), json.dumps(repaired), [FILE])
        self.assertEqual(obj["requirements"][0], first)
        self.assertEqual(obj["requirements"][1], second)

    def test_reordered_rows_and_malformed_verdict_fail_closed(self):
        first, second = criterion("First"), criterion("Second")
        old = {**incident_rows(), "requirements": [first, second]}
        reordered = {**incident_rows(), "requirements": [second, first]}
        with self.assertRaises(ValueError):
            review.validate_repair(json.dumps(old), json.dumps(reordered), [FILE])
        for verdict in ("approved", None, 1):
            with self.subTest(verdict=verdict), self.assertRaises(ValueError):
                review.result(json.dumps({**incident_rows(), "verdict": verdict}), [FILE])


if __name__ == "__main__":
    unittest.main()
