"""Deterministic authority routing for requirement criteria (#618)."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "criterion_authority", ROOT / "scripts/adversarial-review/criterion_authority.py")
authority = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(authority)


class AuthorityRouting(unittest.TestCase):
    def classify(self, text, **kwargs):
        return authority.classify(text, repository=kwargs.pop("repository",
                                                              "r0w4n/central-ai-workflow"),
                                  **kwargs)

    def test_rejected_script_requires_a_protected_proposal(self):
        row = self.classify("Update scripts/opencode-ai-task/validate-changes.sh to reject X.")
        self.assertIn(authority.PROTECTED, row["authorities"])
        self.assertNotIn(authority.CHECKOUT, row["authorities"])

    def test_central_workflow_requires_a_protected_proposal(self):
        row = self.classify("Modify .github/workflows/reconcile-review.yml to split the lock.")
        self.assertIn(authority.PROTECTED, row["authorities"])

    def test_consumer_github_path_is_protected_in_a_consumer(self):
        row = self.classify("Edit .github/workflows/quality.yml to add a job.",
                            repository="r0w4n/Rudiment")
        self.assertIn(authority.PROTECTED, row["authorities"])

    def test_mention_in_background_prose_confers_nothing(self):
        row = self.classify("The run referenced .github/workflows/ai-policy.yml, but the change is in docs/.")
        self.assertNotIn(authority.PROTECTED, row["authorities"])
        self.assertEqual(row["authorities"], [authority.CHECKOUT])

    def test_mockable_caller_test_is_checkout_but_real_hosted_result_is_hosted(self):
        mock = self.classify("Add a caller test with a mocked GitHub API.")
        self.assertEqual(mock["authorities"], [authority.CHECKOUT])
        hosted = self.classify("Run the scenario on hosted GitHub and attach the receipt.")
        self.assertIn(authority.HOSTED, hosted["authorities"])

    def test_ordinary_change_is_checkout(self):
        row = self.classify("Fix the typo in README.md.")
        self.assertEqual(row["authorities"], [authority.CHECKOUT])

    def test_conflicting_ownership_is_ambiguous(self):
        row = self.classify(
            "Update .github/workflows/x.yml, but do not change .github/workflows/x.yml.")
        self.assertIn(authority.AMBIGUOUS, row["authorities"])

    def test_metadata_authority_is_authoritative_and_spanned(self):
        row = self.classify("Do the work.", metadata={"authority": [authority.HOSTED]})
        self.assertEqual(row["authorities"], [authority.HOSTED])
        self.assertTrue(any("metadata" in reason for reason in row["reasons"]))

    def test_metadata_cannot_downgrade_an_explicit_protected_change(self):
        row = self.classify("Change .github/workflows/x.yml.",
                            metadata={"authority": [authority.CHECKOUT]})
        self.assertIn(authority.PROTECTED, row["authorities"])
        self.assertIn(authority.AMBIGUOUS, row["authorities"])

    def test_negated_hosted_mention_is_not_authority(self):
        row = self.classify("There is no hosted run at this head; add a unit test.")
        self.assertNotIn(authority.HOSTED, row["authorities"])

    def test_spans_expose_source_text_for_619(self):
        row = self.classify("Modify .github/workflows/x.yml and run the hosted drill.")
        kinds = {span["kind"] for span in row["spans"]}
        self.assertIn(authority.PROTECTED, kinds)
        self.assertIn(authority.HOSTED, kinds)
        for span in row["spans"]:
            self.assertEqual(span["text"],
                             row["criterion"][span["start"]:span["end"]])

    def test_partition_keeps_every_criterion(self):
        rows = [self.classify("Fix README.md."),
                self.classify("Modify .github/workflows/x.yml.")]
        partition = authority.summarise(rows)
        self.assertIn("Fix README.md.", partition[authority.CHECKOUT])
        self.assertIn("Modify .github/workflows/x.yml.", partition[authority.PROTECTED])

    def test_empty_text_is_rejected(self):
        with self.assertRaises(ValueError):
            authority.classify("   ")


if __name__ == "__main__":
    unittest.main()
