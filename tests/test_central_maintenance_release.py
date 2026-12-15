"""Known-good release authority for Central recovery (#237)."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "release", ROOT / "scripts/central-maintenance/release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)

GOOD = "a" * 40
OTHER = "b" * 40


class KnownGoodRelease(unittest.TestCase):
    def test_matching_ancestor_release_is_accepted(self):
        self.assertEqual(release.verify("known-good/2026-12-14", GOOD, GOOD,
                                        OTHER, True), GOOD)

    def test_ref_must_be_a_known_good_tag(self):
        for ref in ("main", "known-good/", "Known-Good/x", "refs/heads/main"):
            with self.assertRaisesRegex(ValueError, "known-good"):
                release.verify(ref, GOOD, GOOD, OTHER, True)

    def test_shas_must_be_full_lowercase(self):
        for value in (GOOD.upper(), GOOD[:39], "a" * 41, "zz"):
            with self.assertRaisesRegex(ValueError, "40-character"):
                release.verify("known-good/x", value, GOOD, OTHER, True)

    def test_moved_tag_does_not_match_the_pin(self):
        with self.assertRaisesRegex(ValueError, "pin"):
            release.verify("known-good/x", GOOD, OTHER, OTHER, True)

    def test_recovery_workflow_verifies_the_dispatched_run(self):
        workflow = (ROOT / ".github/workflows/central-ai-recovery.yml").read_text()
        self.assertIn("steps.verify.outputs.ref_sha", workflow)
        self.assertIn('gh run list --repo "${GITHUB_REPOSITORY}"', workflow)
        self.assertIn("Known-good scheduler did not execute", workflow)

    def test_release_must_be_an_ancestor_of_main(self):
        with self.assertRaisesRegex(ValueError, "ancestor"):
            release.verify("known-good/x", GOOD, GOOD, OTHER, False)


if __name__ == "__main__":
    unittest.main()
