"""Examples, the onboarding guide and the ruleset template stay consistent."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
GUIDE = ROOT / "docs/onboarding.md"
README = ROOT / "README.md"


def read(path):
    return path.read_text(encoding="utf-8")


def workflow_run_names(path):
    match = re.search(r"^  workflow_run:\n(?:.*\n)*?    workflows: \[([^\]]+)\]",
                      read(path), re.M)
    return [row.strip() for row in match[1].split(",")] if match else []


class OnboardingTemplates(unittest.TestCase):
    def test_sync_wakes_on_the_installed_review_and_task_names(self):
        bounded = re.search(r"^name: (.+)$", read(EXAMPLES / "bounded-review.yml"), re.M)[1].strip()
        sync = workflow_run_names(EXAMPLES / "sync-ready-prs.yml")
        self.assertIn(bounded, sync)
        self.assertIn("OpenCode AI task", sync)

    def test_task_caller_configures_the_app_author(self):
        self.assertRegex(read(EXAMPLES / "generic-opencode-ai-task.yml"),
                         r"(?m)^      automation_pr_author: \S+\[bot\]$")

    def test_ci_remediation_hands_green_episodes_to_review(self):
        text = read(EXAMPLES / "ci-remediation.yml")
        for fragment in ("close_green_episode:", "reconcile_after_remediation:",
                         "remediation_event: checks-passed", "checks-passed"):
            self.assertIn(fragment, text)

    def test_ruleset_template_is_strict_and_has_no_bypass(self):
        doc = json.loads(read(EXAMPLES / "main-ruleset.template.json"))
        self.assertEqual(doc["bypass_actors"], [])
        types = {rule["type"] for rule in doc["rules"]}
        self.assertTrue({"deletion", "non_fast_forward", "pull_request",
                         "required_status_checks"} <= types)
        checks = next(rule for rule in doc["rules"]
                      if rule["type"] == "required_status_checks")["parameters"]
        self.assertTrue(checks["strict_required_status_checks_policy"])
        self.assertTrue(checks["required_status_checks"])
        pull = next(rule for rule in doc["rules"] if rule["type"] == "pull_request")["parameters"]
        self.assertEqual(pull["allowed_merge_methods"], ["squash"])

    def test_guide_covers_the_required_contract(self):
        text = read(GUIDE)
        for name in ("opencode-ai-task.yml", "adversarial-review.yml",
                     "ai-review-reconciliation.yml", "ai-branch-sync.yml",
                     "ai-ci-remediation.yml"):
            self.assertIn(name, text)
        for phrase in ("automation_pr_author", "approved_base", "required_checks",
                       "AI_REQUIRED_CHECKS", "consumer-config/check.py",
                       "gh secret list", "ruleset", "GH013", "workflow was not found",
                       "workflow display name", "check context"):
            self.assertIn(phrase, text)

    def test_every_example_is_reachable_from_documentation(self):
        documented = read(GUIDE) + read(README)
        for example in sorted(EXAMPLES.glob("*.yml")):
            self.assertIn(example.name, documented, example.name)
        self.assertIn("main-ruleset.template.json", read(GUIDE))

    def test_readme_links_the_canonical_guide(self):
        self.assertIn("docs/onboarding.md", read(README))


if __name__ == "__main__":
    unittest.main()
