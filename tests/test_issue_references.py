"""Shared local-reference extraction (#619): foreign citations grant nothing."""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/central-maintenance"))
import requirements
import scheduler

REPO = "r0w4n/central-ai-workflow"
NUMBER = 42


def refs(*texts):
    return requirements.local_references(list(texts), NUMBER, REPO)


class LocalReferenceExtraction(unittest.TestCase):
    def test_bare_reference_is_local(self):
        self.assertEqual(refs("Blocked by #12 and #7"), [12, 7])

    def test_foreign_url_never_becomes_local_even_if_the_number_exists(self):
        # The original incident: a Rudiment PR citation was read as local #608.
        text = "See https://github.com/r0w4n/Rudiment/pull/608 for the failure."
        self.assertEqual(refs(text), [])
        # The local number existing does not change the citation's meaning:
        # only a bare local form links it, never the foreign URL.
        self.assertEqual(refs(text), [])
        self.assertEqual(refs("and also #608 locally"), [608])

    def test_qualified_reference_uses_the_named_repository(self):
        self.assertEqual(refs("r0w4n/Rudiment#608 and r0w4n/central-ai-workflow#13"),
                         [13])

    def test_attributed_external_example_is_not_local(self):
        for text in ("Rudiment PR #608 is the evidence",
                     "as seen in drum-converter issue #140",
                     "from Rudiment #608"):
            with self.subTest(text=text):
                self.assertEqual(refs(text), [])

    def test_code_literals_are_not_authority(self):
        self.assertEqual(refs("use `#608` in the script ```sh\necho #609\n```"), [])

    def test_local_url_and_qualified_local_count(self):
        self.assertEqual(refs("https://github.com/r0w4n/central-ai-workflow/pull/15 "
                              "and r0w4n/central-ai-workflow#16"), [15, 16])

    def test_order_is_source_order_and_deduplicated(self):
        self.assertEqual(refs("first #9 then r0w4n/central-ai-workflow#3 then #9"),
                         [9, 3])

    def test_the_current_issue_is_never_a_linked_decision(self):
        self.assertEqual(refs(f"this issue #{NUMBER} and #5"), [5])

    def test_ambiguous_prose_grants_nothing(self):
        # An unattributed bare number stays local (documented syntax), but a
        # qualified reference to an unknown repository is foreign.
        self.assertEqual(refs("other/unknown#608"), [])


class SchedulerTargets(unittest.TestCase):
    def test_selection_reads_only_local_references(self):
        calls = []

        def runner(args, _input=None):
            calls.append(args)
            if "--paginate" in args:
                return json.dumps([[]])
            return json.dumps({"number": 12, "title": "linked"})

        evidence = scheduler.linked_evidence(
            REPO, NUMBER,
            ["Rudiment PR #608 failed; local blocker #12",
             "https://github.com/r0w4n/drum-converter/issues/140"],
            runner)
        targets = [args[-1] for args in calls if "/issues/" in args[-1]]
        self.assertTrue(targets)
        self.assertTrue(all("#608" not in target and "#140" not in target
                            for target in targets), targets)
        self.assertEqual([row["issue"].get("number") for row in evidence], [12])

    def test_lookup_cap_is_still_bounded(self):
        calls = []

        def runner(args, _input=None):
            calls.append(args)
            if "--paginate" in args:
                return json.dumps([[]])
            return json.dumps({"number": 1})

        scheduler.linked_evidence(
            REPO, NUMBER, ["#1 #2 #3 #4 #5 #6"], runner)
        targets = [args[-1] for args in calls if "/issues/" in args[-1]
                   and "/comments" not in args[-1]]
        self.assertEqual(len(targets), requirements.MAX_LINKED_ISSUES)


if __name__ == "__main__":
    unittest.main()
