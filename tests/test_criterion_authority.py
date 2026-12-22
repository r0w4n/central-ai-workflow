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

    def test_common_change_verbs_on_protected_paths_fail_closed(self):
        for text in ("Harden .github/workflows/x.yml against fork PRs.",
                     "Make .github/workflows/x.yml reject forks.",
                     "Ensure .github/workflows/x.yml has a concurrency group.",
                     "Simplify scripts/opencode-ai-task/validate-changes.sh.",
                     "Refactor scripts/delivery-report/delivery-status.sh."):
            with self.subTest(text=text):
                self.assertIn(authority.PROTECTED, self.classify(text)["authorities"])

    def test_release_approval_device_and_hosted_requirements_are_partitioned(self):
        cases = {
            "Owner approval is required before release.": authority.DECISION,
            "The release requires owner approval.": authority.DECISION,
            "Deploy to production after merge.": authority.RELEASE,
            "Merge and cut a release.": authority.RELEASE,
            "Test on a real device before shipping.": authority.DEVICE,
            "Hosted proof is required for this change.": authority.HOSTED,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIn(expected, self.classify(text)["authorities"])

    def test_ordinary_prose_naming_protected_is_checkout(self):
        for text in ("Fix the typo in docs/protected.md.",
                     "Update the protected-paths documentation in README.md."):
            with self.subTest(text=text):
                self.assertNotIn(authority.PROTECTED, self.classify(text)["authorities"])

    def test_trusted_policy_applies_in_every_checkout(self):
        row = self.classify("Edit .githooks/pre-commit to run the linter.",
                            repository="r0w4n/Rudiment")
        self.assertIn(authority.PROTECTED, row["authorities"])
        # A forgotten repository argument must not fail open.
        row = authority.classify("Update scripts/opencode-ai-task/validate-changes.sh.")
        self.assertIn(authority.PROTECTED, row["authorities"])

    def test_mixed_work_keeps_the_checkout_component(self):
        row = self.classify("Update .github/workflows/x.yml and fix the typo in README.md.")
        self.assertIn(authority.PROTECTED, row["authorities"])
        self.assertIn(authority.CHECKOUT, row["authorities"])

    def test_negation_after_the_verb_is_not_authority(self):
        row = self.classify("Run the unit test, not the hosted scenario.")
        self.assertNotIn(authority.HOSTED, row["authorities"])

    def test_metadata_wins_for_non_protected_authority(self):
        row = self.classify("Run the scenario on hosted GitHub and attach the receipt.",
                            metadata={"authority": [authority.CHECKOUT]})
        self.assertEqual(row["authorities"], [authority.CHECKOUT])

    def test_metadata_paths_are_classified(self):
        row = self.classify("Do the work.",
                            metadata={"paths": [".github/workflows/x.yml"]})
        self.assertIn(authority.PROTECTED, row["authorities"])

    def test_spans_are_ordered_deduplicated_and_do_not_overlap(self):
        row = self.classify(
            "Run the hosted drill, then update .github/workflows/x.yml.")
        spans = row["spans"]
        self.assertEqual([s["start"] for s in spans],
                         sorted(s["start"] for s in spans))
        for left, right in zip(spans, spans[1:]):
            self.assertLessEqual(left["end"], right["start"])
        for span in spans:
            self.assertEqual(span["text"],
                             row["criterion"][span["start"]:span["end"]])
        single = self.classify("Update scripts/opencode-ai-task/protected-thing.sh.")
        protected = [s for s in single["spans"] if s["kind"] == authority.PROTECTED]
        self.assertEqual(len(protected), 1)
        self.assertFalse(protected[0]["text"].endswith("."))

    def test_relative_and_absolute_spellings_keep_protection(self):
        for text in ("Update ./.github/workflows/x.yml.",
                     "Update ./scripts/opencode-ai-task/validate-changes.sh.",
                     "Update /Users/me/central/scripts/opencode-ai-task/validate-changes.sh."):
            with self.subTest(text=text):
                self.assertIn(authority.PROTECTED, self.classify(text)["authorities"])

    def test_prose_before_a_path_does_not_suppress_a_later_imperative(self):
        for text in ("The referenced .github/workflows/x.yml must be split into two jobs.",
                     "The cited scripts/opencode-ai-task/validate-changes.sh needs hardening."):
            with self.subTest(text=text):
                self.assertIn(authority.PROTECTED, self.classify(text)["authorities"])

    def test_ordinary_documentation_and_tests_are_not_authority(self):
        for text in ("Fix the typo in the production configuration docs.",
                     "This is unrelated to production.",
                     "Improve the deploy script error message.",
                     "Update the hosted-runners documentation.",
                     "Add a drill-down UI test.",
                     "Document the owner approval flow."):
            with self.subTest(text=text):
                self.assertEqual(self.classify(text)["authorities"], [authority.CHECKOUT])

    def test_negation_after_the_noun_is_not_authority(self):
        for text, kind in (("Hosted run is not required.", authority.HOSTED),
                           ("Release approval is unnecessary.", authority.RELEASE)):
            with self.subTest(text=text):
                self.assertNotIn(kind, self.classify(text)["authorities"])

    def test_metadata_override_leaves_no_contradicting_span(self):
        row = self.classify("Run the scenario on hosted GitHub and attach the receipt.",
                            metadata={"authority": [authority.CHECKOUT]})
        self.assertEqual(row["authorities"], [authority.CHECKOUT])
        self.assertEqual([s for s in row["spans"] if s["kind"] == authority.HOSTED], [])

    def test_ordinary_path_conflict_is_ambiguous(self):
        row = self.classify("Update README.md, but do not change README.md.")
        self.assertIn(authority.AMBIGUOUS, row["authorities"])

    def test_negation_of_another_item_does_not_suppress_authority(self):
        for text, kind in (
                ("Run the hosted scenario, not the unit test.", authority.HOSTED),
                ("Release approval is required, not optional.", authority.RELEASE),
                ("Deploy to production, not staging.", authority.RELEASE)):
            with self.subTest(text=text):
                self.assertIn(kind, self.classify(text)["authorities"])

    def test_ordinary_slash_prose_is_not_ambiguous(self):
        for text in ("The ratio is 3.5/4.2 in the config.",
                     "Support Python 3.11/3.12 and Node.js/TypeScript.",
                     "The docs are at example.com/docs.",
                     "Compare v1.2/v1.3 behavior.",
                     "The path src/lib/foo.py is unchanged."):
            with self.subTest(text=text):
                self.assertNotIn(authority.AMBIGUOUS, self.classify(text)["authorities"])

    def test_example_directories_are_not_the_protected_github_tree(self):
        row = self.classify("Add an example under examples/.github/workflows/demo.yml.")
        self.assertNotIn(authority.PROTECTED, row["authorities"])

    def test_residual_noun_phrases_stay_ordinary(self):
        for text in ("Add a rollout test for the canary.",
                     "Add a test for the owner approval endpoint."):
            with self.subTest(text=text):
                self.assertEqual(self.classify(text)["authorities"], [authority.CHECKOUT])

    def test_mixed_work_includes_a_dotless_ordinary_path(self):
        row = self.classify("Update .github/workflows/x.yml and fix docs/README")
        self.assertIn(authority.PROTECTED, row["authorities"])
        self.assertIn(authority.CHECKOUT, row["authorities"])

    def test_contractions_modals_and_double_negatives(self):
        for text in ("Hosted run isn't required.",
                     "Hosted run will not be required.",
                     "Release approval may not be needed."):
            with self.subTest(text=text):
                self.assertNotIn(authority.HOSTED, self.classify(text)["authorities"])
                self.assertNotIn(authority.RELEASE, self.classify(text)["authorities"])
        # "not optional" is emphasis, not a negation of the requirement.
        self.assertIn(authority.HOSTED,
                      self.classify("Hosted proof is not optional.")["authorities"])


if __name__ == "__main__":
    unittest.main()
