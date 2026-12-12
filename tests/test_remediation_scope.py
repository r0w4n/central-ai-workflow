"""Regression coverage for trusted automatic remediation scope."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "remediation_scope", ROOT / "scripts/opencode-ai-task/remediation-scope.py")
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)

DOC = "docs/ai-pr-previews.md"
TEST = "tests/e2e/adaptive-handoff-dense.spec.ts"
CONTRACT = {"body": "- Change documentation only; do not alter workflows, application code, or repository settings.",
            "comments": []}


class RemediationScopeTests(unittest.TestCase):
    def test_documentation_only_regression_from_pr_299(self):
        scope.enforce_scope(CONTRACT, {DOC}, {DOC})
        with self.assertRaisesRegex(scope.ScopeViolation, "adaptive-handoff-dense"):
            scope.enforce_scope(CONTRACT, {DOC}, {DOC, TEST})

    def test_previously_polluted_docs_pr_cannot_keep_out_of_scope_path(self):
        with self.assertRaises(scope.ScopeViolation):
            scope.enforce_scope(CONTRACT, {DOC, TEST}, {DOC, TEST})
        scope.enforce_scope(CONTRACT, {DOC, TEST}, {DOC})

    def test_normal_remediation_may_fix_existing_pr_paths(self):
        contract = {"body": "Repair application behaviour"}
        scope.enforce_scope(contract, {"src/app.py", "tests/test_app.py"},
                            {"src/app.py", "tests/test_app.py"})
        with self.assertRaises(scope.ScopeViolation):
            scope.enforce_scope(contract, {"src/app.py"}, {"src/app.py", "src/unrelated.py"})

    def test_owner_can_explicitly_authorise_additional_exact_paths(self):
        contract = {"body": 'Repair application behaviour\nRemediation allowed paths: ["tests/test_app.py"]'}
        scope.enforce_scope(contract, {"src/app.py"}, {"src/app.py", "tests/test_app.py"})
        with self.assertRaises(scope.ScopeViolation):
            scope.enforce_scope(contract, {"src/app.py"}, {"src/app.py", "tests/other.py"})

    def test_docs_constraint_overrides_explicit_path_extension(self):
        contract = {"body": CONTRACT["body"] + '\nRemediation allowed paths: ["' + TEST + '"]'}
        with self.assertRaises(scope.ScopeViolation):
            scope.enforce_scope(contract, {DOC}, {DOC, TEST})

    def test_malformed_declarations_fail_closed(self):
        for value in ('["../escape"]', '["tests/*"]', '["/absolute"]', '["a\\\\b"]',
                      'not json', '["a", 4]', '["a"]\nRemediation allowed paths: ["b"]'):
            with self.subTest(value=value), self.assertRaises(scope.ScopeViolation):
                scope.declared_scope({"body": "Remediation allowed paths: " + value})

    def test_frozen_owner_comment_can_restrict_scope(self):
        contract = {"body": "Update project", "comments": [{"body": "Documentation only."}]}
        with self.assertRaises(scope.ScopeViolation):
            scope.enforce_scope(contract, {DOC, TEST}, {DOC, TEST})

    def test_claim_used_instead_of_mutable_issue_body(self):
        pr = {"body": "<!-- central-ai-issue-claim id=123 sha256=" + "a" * 64 + " -->"}
        with patch.object(scope.issue_contract, "load", return_value=(CONTRACT, "a" * 64)) as load, \
             patch.object(scope.issue_contract, "api") as api:
            self.assertEqual(scope.load_contract("r0w4n/example", 298, pr), CONTRACT)
            load.assert_called_once_with("r0w4n/example", 298, 123, "a" * 64)
            api.assert_not_called()

    def test_candidate_tree_checked_against_original_pr_diff(self):
        original, base, candidate = "a" * 40, "b" * 40, "c" * 40
        pr = {"state": "open", "merged": False,
              "head": {"sha": original, "ref": "ai/issue-298", "repo": {"full_name": "r0w4n/example"}},
              "base": {"sha": base, "repo": {"full_name": "r0w4n/example"}}}
        with patch.object(scope.issue_contract, "api", return_value=pr), \
             patch.object(scope, "load_contract", return_value=CONTRACT), \
             patch.object(scope, "merge_base", side_effect=[base, original]), \
             patch.object(scope, "git", return_value=candidate.encode()), \
             patch.object(scope, "changed", side_effect=[{DOC}, {DOC, TEST}]) as paths:
            with self.assertRaises(scope.ScopeViolation):
                scope.check("/checkout", "r0w4n/example", 299, 298, original, "")
            self.assertEqual(paths.call_args_list[0].args, ("/checkout", base, original))
            self.assertEqual(paths.call_args_list[1].args, ("/checkout", base, candidate))

    def test_stale_pr_snapshot_fails_closed(self):
        with patch.object(scope.issue_contract, "api", return_value={"state": "closed"}), \
             patch.object(scope, "git") as git:
            with self.assertRaisesRegex(ValueError, "snapshot changed"):
                scope.check("/checkout", "r0w4n/example", 299, 298, "a" * 40, "")
            git.assert_not_called()

    def test_workflow_checks_both_trusted_trees_and_does_not_retry_scope_rejection(self):
        workflow = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertEqual(workflow.count("python3 automation/scripts/opencode-ai-task/remediation-scope.py"), 2)
        self.assertIn("needs.validate.outputs.scope_blocked != 'true'", workflow)
        self.assertIn("needs.publish.outputs.scope_blocked != 'true'", workflow)
        self.assertIn("Remediation disposition: unrelated or unproven", workflow)


if __name__ == "__main__":
    unittest.main()
