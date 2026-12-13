import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("consumer_config", ROOT / "scripts/consumer-config/check.py")
consumer_config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(consumer_config)

CALL = """
  chain:
    permissions:
      contents: write
    uses: r0w4n/central-ai-workflow/.github/workflows/bounded-review.yml@main
    with:
      pr_number: 7
      automation_pr_author: {author}
      approved_base: {base}
      required_checks: {checks}
      auto_merge: true
"""

CHECKS = '["Code quality", "Browser QA", "fast"]'
RULESET = {"rules": [{"type": "required_status_checks", "parameters": {
    "required_status_checks": [{"context": "Code quality"}, {"context": "Browser QA"},
                               {"context": "fast"}]}}]}


def caller(author="central-ai-publisher[bot]", base="${{ github.event.repository.default_branch }}",
           checks=CHECKS, extra=""):
    return ("name: callers\non:\n  issue_comment:\npermissions: {}\njobs:"
            + CALL.format(author=author, base=base, checks=checks) + extra)


class ConsumerConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return path

    def run_check(self, files, ruleset=None, default_branch="main", effective=None):
        return consumer_config.check([str(f) for f in files], default_branch, ruleset, effective)

    def test_consistent_callers_and_matching_ruleset(self):
        first = self.write("a.yml", caller())
        second = self.write("b.yml", caller(
            base="main", checks='["fast", "Browser QA", "Code quality"]'))
        observed, problems = self.run_check([first, second], RULESET)
        self.assertEqual(problems, [])
        self.assertEqual(observed["required_checks"][0][2],
                         '["Browser QA", "Code quality", "fast"]')
        self.assertEqual(observed["approved_base"][0][2], "<default-branch>")

    def test_promotion_callers_must_supply_required_checks(self):
        text = ("on:\n  pull_request:\n    types: [opened, ready_for_review]\njobs:\n"
                "  eligibility:\n    uses: r0w4n/central-ai-workflow/.github/workflows/"
                "validation-eligibility.yml@main\n    with:\n"
                "      automation_pr_author: central-ai-publisher[bot]\n")
        path = self.write("quality.yml", text)
        _, problems = self.run_check([path])
        self.assertTrue(any("promotion eligibility requires explicit required_checks" in p
                            for p in problems), problems)
        path.write_text(text + "      required_checks: " + CHECKS + "\n")
        _, problems = self.run_check([path])
        self.assertEqual(problems, [])
        path.write_text(text.replace(", ready_for_review", ""))
        _, problems = self.run_check([path])
        self.assertEqual(problems, [])

    def test_promotion_trigger_only_matches_pull_request_activities(self):
        positive = (
            "on:\n  pull_request:\n    types: [opened, 'ready_for_review']\n",
            '\"on\":\n  \"pull_request\":\n    \"types\":\n      - opened\n      - \"ready_for_review\" # comment\n',
            "on:\n  pull_request:\n    types:\n    - ready_for_review\n",
            "on:\n  pull_request:\n    types: [opened,\n      ready_for_review]\n",
            "on:\n  pull_request: {types: [ready_for_review]}\n",
            "on: {pull_request: {types: [ready_for_review]}}\n",
        )
        negative = (
            "on: pull_request\n",
            "on: [pull_request, push]\n",
            "on:\n  pull_request:\n    types: [opened] # ready_for_review\n",
            "on:\n  pull_request:\n    branches: [ready_for_review]\n",
            "on:\n  pull_request_target:\n    types: [ready_for_review]\n",
            "on:\n  pull_request:\n    types: [opened]\n  issues:\n    types: [ready_for_review]\n",
            "on:\n  pull_request:\n    # types: [ready_for_review]\n    types: [opened]\n",
            "on: {pull_request: {branches: [ready_for_review]}}\n",
        )
        job = ("jobs:\n  eligibility:\n    if: github.event.action == 'ready_for_review'\n"
               "    uses: r0w4n/central-ai-workflow/.github/workflows/"
               "validation-eligibility.yml@main\n    with:\n"
               "      automation_pr_author: central-ai-publisher[bot]\n")
        for expected, cases in ((True, positive), (False, negative)):
            for trigger in cases:
                with self.subTest(trigger=trigger):
                    path = self.write("trigger.yml", trigger + job)
                    self.assertEqual(consumer_config.promotion_trigger(path), expected)
                    _, problems = self.run_check([path])
                    self.assertEqual(any("promotion eligibility requires explicit required_checks"
                                         in p for p in problems), expected, problems)

    def test_conflicting_shared_values_fail(self):
        first = self.write("a.yml", caller())
        second = self.write("b.yml", caller(author="someone-else"))
        _, problems = self.run_check([first, second])
        self.assertTrue(any("conflicting automation_pr_author" in p for p in problems), problems)

    def test_conflicting_check_lists_fail(self):
        first = self.write("a.yml", caller())
        second = self.write("b.yml", caller(checks='["Code quality", "fast"]'))
        _, problems = self.run_check([first, second])
        self.assertTrue(any("conflicting required_checks" in p for p in problems), problems)

    def test_malformed_empty_and_duplicate_check_lists_fail(self):
        for checks in ("not-json", "[]", '["a", "a"]', '["a", ""]', '"a"'):
            path = self.write("bad.yml", caller(checks=checks))
            _, problems = self.run_check([path])
            self.assertTrue(any("malformed required_checks" in p for p in problems), (checks, problems))

    def test_empty_author_fails(self):
        path = self.write("a.yml", caller(author="''"))
        _, problems = self.run_check([path])
        self.assertTrue(any("empty automation_pr_author" in p for p in problems), problems)

    def test_variable_fallback_and_effective_value(self):
        fallback = self.write("a.yml", caller(
            checks="${{ vars.AI_REQUIRED_CHECKS || '" + CHECKS + "' }}"))
        observed, problems = self.run_check([fallback], RULESET)
        self.assertTrue(any("cannot establish the effective value" in p for p in problems), problems)
        # The live value is authoritative and is what gets compared.
        observed, problems = self.run_check([fallback], RULESET, effective=CHECKS)
        self.assertEqual(problems, [])
        self.assertEqual(observed["required_checks"][0][3], "AI_REQUIRED_CHECKS")
        _, problems = self.run_check([fallback], RULESET, effective='["Code quality"]')
        self.assertTrue(any("missing=" in p for p in problems), problems)
        _, problems = self.run_check([fallback], RULESET, effective="not-json")
        self.assertTrue(any("malformed effective" in p for p in problems), problems)
        # Provably unset: the documented fallback applies.
        _, problems = self.run_check([fallback], RULESET, effective="")
        self.assertEqual(problems, [])

    def test_base_keys_are_one_semantic_value(self):
        first = self.write("a.yml", caller())
        second = self.write("b.yml", caller(base="other"))
        second = self.write("c.yml", caller(
            extra="\n  other:\n    uses: r0w4n/central-ai-workflow/.github/workflows/reconcile-review.yml@main\n"
                  "    with:\n      approved_base_branch: other\n"))
        _, problems = self.run_check([first, second])
        self.assertTrue(any("conflicting approved_base" in p for p in problems), problems)

    def test_every_applicable_ruleset_and_protection_is_aggregated(self):
        main_only = {"enforcement": "active", "target": "branch",
                     "conditions": {"ref_name": {"include": ["refs/heads/main"]}},
                     "rules": [{"type": "required_status_checks", "parameters": {
                         "required_status_checks": [{"context": "Code quality"}]}}]}
        elsewhere = {"enforcement": "active", "target": "branch",
                     "conditions": {"ref_name": {"include": ["refs/heads/release"]}},
                     "rules": [{"type": "required_status_checks", "parameters": {
                         "required_status_checks": [{"context": "release-only"}]}}]}
        disabled = {"enforcement": "disabled", "target": "branch",
                    "conditions": {"ref_name": {"include": ["~ALL"]}},
                    "rules": [{"type": "required_status_checks", "parameters": {
                        "required_status_checks": [{"context": "disabled-check"}]}}]}
        second = {"enforcement": "active", "target": "branch",
                  "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"]}},
                  "rules": [{"type": "required_status_checks", "parameters": {
                      "required_status_checks": [{"context": "fast"}]}}]}
        self.assertTrue(consumer_config.applicable(main_only, "main", "main"))
        self.assertTrue(consumer_config.applicable(second, "main", "main"))
        self.assertFalse(consumer_config.applicable(elsewhere, "main", "main"))
        self.assertFalse(consumer_config.applicable(disabled, "main", "main"))
        applied = [r for r in (main_only, elsewhere, disabled, second)
                   if consumer_config.applicable(r, "main", "main")]
        self.assertEqual(consumer_config.ruleset_required_checks(applied), ("Code quality", "fast"))

    def test_ruleset_divergence_is_reported_both_ways(self):
        missing = self.write("a.yml", caller(checks='["Code quality", "fast"]'))
        _, problems = self.run_check([missing], RULESET)
        self.assertTrue(any("missing=['Browser QA']" in p for p in problems), problems)
        extra = self.write("b.yml", caller(checks='["Code quality", "fast", "Browser QA", "extra"]'))
        _, problems = self.run_check([extra], RULESET)
        self.assertTrue(any("extra=['extra']" in p for p in problems), problems)

    def test_ruleset_without_required_checks_fails(self):
        path = self.write("a.yml", caller())
        _, problems = self.run_check([path], {"rules": []})
        self.assertTrue(any("declares no required status checks" in p for p in problems), problems)

    def test_non_central_calls_are_ignored(self):
        text = ("jobs:\n  local:\n    uses: ./.github/workflows/local.yml\n"
                "    with:\n      automation_pr_author: anything\n")
        path = self.write("local.yml", text)
        observed, problems = self.run_check([path])
        self.assertEqual((observed, problems), ({}, []))

    def test_cli_success_and_unreadable_ruleset(self):
        good = self.write("a.yml", caller())
        ruleset = self.write("ruleset.json", json.dumps(RULESET))
        result = subprocess.run([sys.executable, str(ROOT / "scripts/consumer-config/check.py"),
                                 "--ruleset", str(ruleset), str(good)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Consumer configuration OK", result.stdout)
        result = subprocess.run([sys.executable, str(ROOT / "scripts/consumer-config/check.py"),
                                 "--ruleset", str(self.dir / "absent.json"), str(good)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("consumer-config:", result.stderr)


if __name__ == "__main__":
    unittest.main()
