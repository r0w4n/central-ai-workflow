"""The #406 hosted-validation record cannot claim unsupported results."""
import copy
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "check_ai_policy_validation", ROOT / "scripts/check-ai-policy-validation.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

HEAD, BASE = "a" * 40, "b" * 40
EVIDENCE = {
    "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/123",
    "run_id": 123,
    "head": HEAD,
    "base": BASE,
    "conclusion": "success",
    "publisher_app": "github-actions[bot]",
    "workflow": ".github/workflows/reconcile-review.yml",
}


def scenario(record, identifier):
    return next(row for row in record["scenarios"] if row["id"] == identifier)


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.record = copy.deepcopy(check.record())
        self.record["candidate"] = {
            "central_sha": "c" * 40, "consumer_sha": "d" * 40,
            "ruleset": "29408682", "window": "2026-12-17T00:00Z/2026-12-17T02:00Z",
        }

    def passed(self, identifier, evidence=None):
        row = scenario(self.record, identifier)
        row["status"] = "passed"
        row["evidence"] = [dict(EVIDENCE if evidence is None else evidence)]
        return row

    def test_the_real_record_is_honest_and_incomplete(self):
        record = check.record()
        self.assertEqual(check.validate(record), [])
        self.assertFalse(record["capability_complete"])

    def test_the_record_tracks_every_catalogue_scenario(self):
        document = check.DOC.read_text()
        table_ids = set(re.findall(r"^\| (S5-[A-Z]+-\d+) \|", document, re.M))
        self.assertEqual(set(check.CATALOGUE_SCENARIOS) - {"S5-RB-01"}, table_ids)
        tracked = {row["id"] for row in check.record()["scenarios"]}
        self.assertLessEqual(set(check.CATALOGUE_SCENARIOS), tracked)

    def test_capability_cannot_be_declared_complete_without_hosted_scenarios(self):
        self.record["capability_complete"] = True
        errors = check.validate(self.record)
        self.assertTrue(any("capability_complete requires every scenario" in e
                            for e in errors), errors)
        self.assertTrue(any("source pinning proof" in e for e in errors), errors)

    def test_a_passed_scenario_needs_hosted_evidence(self):
        row = scenario(self.record, "POLICY-ORDINARY")
        row["status"] = "passed"
        self.assertIn("scenario 'POLICY-ORDINARY': passed requires hosted evidence",
                      check.validate(self.record))

    def test_a_passed_scenario_needs_an_exact_head_and_base(self):
        self.passed("POLICY-ORDINARY", {**EVIDENCE, "head": "a" * 39})
        errors = check.validate(self.record)
        self.assertTrue(any("exact 40-hex head" in e for e in errors), errors)
        self.passed("POLICY-ORDINARY", {**EVIDENCE, "base": "main"})
        errors = check.validate(self.record)
        self.assertTrue(any("exact 40-hex base" in e for e in errors), errors)

    def test_a_policy_pass_needs_the_publisher_identity_and_workflow(self):
        self.passed("POLICY-OWNER-MANUAL", {**EVIDENCE, "publisher_app": ""})
        errors = check.validate(self.record)
        self.assertTrue(any("publisher app is required" in e for e in errors), errors)

    def test_an_arm_pass_needs_exactly_once_merge_evidence(self):
        self.passed("ARM-WHEN-GREEN")
        errors = check.validate(self.record)
        self.assertTrue(any("exactly-once issue closure" in e for e in errors), errors)
        self.passed("ARM-WHEN-GREEN", {**EVIDENCE, "merge_sha": "e" * 40,
                                      "merge_count": 1, "branch_deleted": True,
                                      "issue_closed_once": True})
        self.assertEqual(check.validate(self.record), [])
        self.passed("ARM-WHEN-GREEN", {**EVIDENCE, "merge_sha": "e" * 40,
                                      "merge_count": 2, "branch_deleted": True,
                                      "issue_closed_once": True})
        self.assertTrue(any("exactly-once issue closure" in e
                            for e in check.validate(self.record)))

    def test_an_arm_pass_rejects_a_second_merge_row_or_merge_sha(self):
        self.passed("ARM-WHEN-GREEN", {**EVIDENCE, "merge_sha": "e" * 40,
                                      "merge_count": 1, "branch_deleted": True,
                                      "issue_closed_once": True})
        row = scenario(self.record, "ARM-WHEN-GREEN")
        row["evidence"].append(dict(row["evidence"][0], merge_sha="f" * 40))
        errors = check.validate(self.record)
        self.assertTrue(any("exactly one merge evidence row" in e for e in errors), errors)
        row["evidence"] = [row["evidence"][0]]
        row["evidence"].append({**EVIDENCE, "merge_count": 1,
                                "branch_deleted": True, "issue_closed_once": True})
        errors = check.validate(self.record)
        self.assertTrue(any("one distinct merge sha" in e for e in errors), errors)

    def test_a_catalogue_arm_pass_needs_exactly_once_merge_evidence(self):
        for identifier in ("S5-ARM-01", "S5-ARM-02"):
            with self.subTest(identifier=identifier):
                row = scenario(self.record, identifier)
                row["status"] = "passed"
                row["evidence"] = [dict(EVIDENCE)]
                errors = check.validate(self.record)
                self.assertTrue(any("exactly-once issue closure" in e for e in errors),
                                errors)
                row["evidence"] = [{**EVIDENCE, "merge_sha": "e" * 40,
                                    "merge_count": 1, "branch_deleted": True,
                                    "issue_closed_once": True}]
                self.assertEqual(check.validate(self.record), [])
                row["status"] = "not-run"
                row["evidence"] = []

    def test_a_passed_no_merge_arm_scenario_rejects_merge_evidence(self):
        for identifier in ("S5-ARM-03", "S5-ARM-04"):
            with self.subTest(identifier=identifier):
                row = scenario(self.record, identifier)
                row["status"] = "passed"
                row["evidence"] = [dict(EVIDENCE)]
                self.assertEqual(check.validate(self.record), [])
                for field, value in (("merge_sha", "e" * 40), ("merge_count", 1),
                                     ("branch_deleted", True),
                                     ("issue_closed_once", True)):
                    row["evidence"] = [{**EVIDENCE, field: value}]
                    errors = check.validate(self.record)
                    self.assertTrue(any("must not record merge evidence" in e
                                        for e in errors), (field, errors))
                row["status"] = "not-run"
                row["evidence"] = []

    def test_a_passed_scenario_needs_the_canary_ruleset_and_window(self):
        self.passed("POLICY-ORDINARY")
        self.record["candidate"]["ruleset"] = None
        self.record["candidate"]["window"] = None
        errors = check.validate(self.record)
        self.assertTrue(any("candidate.ruleset is required" in e for e in errors), errors)
        self.assertTrue(any("candidate.window is required" in e for e in errors), errors)

    def test_source_pinning_needs_proof_the_candidate_cannot_pass_itself(self):
        pinning = self.record["source_pinning"]
        pinning.update({"status": "passed", "publisher_app": "github-actions[bot]",
                        "workflow": ".github/workflows/reconcile-review.yml",
                        "evidence": [dict(EVIDENCE)]})
        errors = check.validate(self.record)
        self.assertTrue(any("proof the candidate cannot satisfy" in e for e in errors), errors)
        pinning["candidate_can_satisfy_own_check"] = False
        self.assertEqual(check.validate(self.record), [])

    def test_an_accepted_limitation_needs_a_reason(self):
        row = scenario(self.record, "POLICY-FORK")
        row["status"] = "accepted-limitation"
        row["limitations"] = ""
        self.assertTrue(any("accepted limitation needs a reason" in e
                            for e in check.validate(self.record)))

    def test_unknown_status_and_duplicate_ids_are_rejected(self):
        scenario(self.record, "POLICY-BOT")["status"] = "probably-fine"
        self.record["scenarios"].append(copy.deepcopy(scenario(self.record, "POLICY-BOT")))
        errors = check.validate(self.record)
        self.assertTrue(any("unknown status" in e for e in errors), errors)
        self.assertTrue(any("duplicate id" in e for e in errors), errors)

    def test_an_explained_disagreement_needs_its_explanation(self):
        self.record["shadow_parity"]["disagreements"] = [{
            "pr": 42, "head": HEAD, "base": BASE, "explained": True}]
        self.assertTrue(any("needs an explanation" in e
                            for e in check.validate(self.record)))

    def test_the_record_markers_must_be_unique(self):
        document = (check.START + "\n```json\n{}\n```\n" + check.END + "\n"
                    + check.START + "\n```json\n{}\n```\n" + check.END)
        with self.assertRaisesRegex(ValueError, "exactly once"):
            check.record(document)


if __name__ == "__main__":
    unittest.main()
