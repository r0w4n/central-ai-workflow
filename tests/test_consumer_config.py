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

    def run_check(self, files, ruleset=None, default_branch="main"):
        return consumer_config.check([str(f) for f in files], default_branch, ruleset)

    def test_consistent_callers_and_matching_ruleset(self):
        first = self.write("a.yml", caller())
        second = self.write("b.yml", caller(
            base="main", checks='["fast", "Browser QA", "Code quality"]'))
        observed, problems = self.run_check([first, second], RULESET)
        self.assertEqual(problems, [])
        self.assertEqual(observed["required_checks"][0][2],
                         '["Browser QA", "Code quality", "fast"]')
        self.assertEqual(observed["approved_base"][0][2], "<default-branch>")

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

    def test_variable_fallback_and_variable_only(self):
        fallback = self.write("a.yml", caller(
            checks="${{ vars.AI_REQUIRED_CHECKS || '" + CHECKS + "' }}"))
        observed, problems = self.run_check([fallback], RULESET)
        self.assertEqual(problems, [])
        self.assertEqual(observed["required_checks"][0][3], "AI_REQUIRED_CHECKS")
        only = self.write("b.yml", caller(checks="${{ vars.AI_REQUIRED_CHECKS }}"))
        _, problems = self.run_check([fallback, only])
        self.assertTrue(any("conflicting required_checks" in p for p in problems), problems)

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
