"""Regression coverage for trusted automatic remediation scope."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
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
                      'not json', '["a", 4]', '["a"]\nRemediation allowed paths: ["b"]',
                      '["a"]\nRemediation allowed paths: not json',
                      'not json\nRemediation allowed paths: ["a"]'):
            with self.subTest(value=value), self.assertRaises(scope.ScopeViolation):
                scope.declared_scope({"body": "Remediation allowed paths: " + value})

    def test_frozen_owner_comment_can_restrict_scope(self):
        contract = {"body": "Update project", "comments": [{"body": "Documentation only."}]}
        with self.assertRaises(scope.ScopeViolation):
            scope.enforce_scope(contract, {DOC, TEST}, {DOC, TEST})

    def test_documentation_only_alternative_wordings(self):
        for wording in ("Only change documentation.", "Update only documentation.",
                        "Documentation-only change.", "Only documentation.",
                        "1. **Edit the documentation only.**"):
            with self.subTest(wording=wording), self.assertRaises(scope.ScopeViolation):
                scope.enforce_scope({"body": wording}, {DOC, TEST}, {DOC, TEST})

    def test_claim_used_instead_of_mutable_issue_body(self):
        repo, issue = "r0w4n/example", 298
        digest = "a" * 64
        pr = {"body": "<!-- central-ai-issue-claim id=123 sha256=" + digest + " -->"}
        comment = {"id": 123, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": f"https://api.github.com/repos/{repo}/issues/{issue}",
                   "body": "<!-- central-ai-issue-claim v=1 issue=298 sha256=" + digest + " -->"}
        historical = dict(comment, id=122)
        with patch.object(scope, "comments", return_value=[historical, comment]), \
             patch.object(scope.issue_contract, "decode", return_value=(CONTRACT, digest)) as decode, \
             patch.object(scope.issue_contract, "api") as api:
            self.assertEqual(scope.load_contract(repo, issue, pr), CONTRACT)
            decode.assert_called_once_with(comment, repo, issue, digest)
            with self.assertRaises(scope.ScopeViolation):
                scope.load_contract(repo, issue, {"body": "Marker removed"})
            with self.assertRaises(scope.ScopeViolation):
                scope.load_contract(repo, issue, {"body": pr["body"].replace("id=123", "id=456")})
            api.assert_not_called()

    def test_no_frozen_claim_does_not_use_live_issue(self):
        with patch.object(scope, "comments", return_value=[]), \
             patch.object(scope.issue_contract, "api") as api:
            with self.assertRaises(scope.ScopeViolation):
                scope.load_contract("r0w4n/example", 298, {"body": "Legacy PR"})
            api.assert_not_called()

    def test_actual_git_history_keeps_original_scope_after_pollution(self):
        repo, issue, pr = "r0w4n/example", 298, 299
        with tempfile.TemporaryDirectory() as root:
            def git(*args):
                return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

            def write(path, value):
                file = Path(root) / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(value)

            def commit(message):
                git("add", ".")
                git("commit", "-m", message)
                return git("rev-parse", "HEAD")

            git("init", "-b", "main")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "test")
            write("README.md", "base")
            base = commit("base")
            git("checkout", "-b", "ai/issue-298")
            git("commit", "--allow-empty", "-m", "chore: start AI implementation for issue #298")
            write("src/app.py", "original implementation")
            completed = commit("completed implementation")
            write(TEST, "unrelated remediation")
            polluted = commit("unrelated remediation")
            git("checkout", "main")
            write("src/base.py", "new upstream work")
            live_base = commit("advance main")
            git("checkout", "ai/issue-298")
            git("merge", "--no-edit", "main")
            current = git("rev-parse", "HEAD")
            comment = {"id": 100, "user": {"login": "github-actions[bot]", "type": "Bot"},
                       "issue_url": f"https://api.github.com/repos/{repo}/issues/{pr}",
                       "body": f"<!-- central-ai-implementation issue=298 phase=completed attempt=1 max=3 head={completed} checkpoint=none run=42 -->"}
            contract = {"body": "Repair application behaviour"}
            with patch.object(scope, "comments", return_value=[comment]):
                allowed = scope.original_paths(root, repo, pr, issue, current, live_base, contract)
                self.assertEqual(allowed, {"src/app.py"})
                with self.assertRaises(scope.ScopeViolation):
                    scope.enforce_scope(contract, allowed, scope.changed(root, live_base, current))
                self.assertNotEqual(polluted, completed)
                self.assertNotEqual(base, live_base)

    def test_missing_baseline_never_uses_current_pr_diff(self):
        with patch.object(scope, "comments", return_value=[]):
            with self.assertRaises(scope.ScopeViolation):
                scope.original_paths("/checkout", "r0w4n/example", 299, 298, "a" * 40,
                                     "b" * 40, {"body": "Repair application behaviour"})
            explicit = {"body": 'Remediation allowed paths: ["src/app.py"]'}
            self.assertEqual(scope.original_paths("/checkout", "r0w4n/example", 299, 298,
                                                 "a" * 40, "b" * 40, explicit), set())

    def test_candidate_tree_checked_against_original_pr_diff(self):
        original, base, candidate = "a" * 40, "b" * 40, "c" * 40
        pr = {"state": "open", "merged": False,
              "head": {"sha": original, "ref": "ai/issue-298", "repo": {"full_name": "r0w4n/example"}},
              "base": {"sha": base, "repo": {"full_name": "r0w4n/example"}}}
        with patch.object(scope.issue_contract, "api", return_value=pr), \
             patch.object(scope, "load_contract", return_value=CONTRACT), \
             patch.object(scope, "original_paths", return_value={DOC}) as baseline, \
             patch.object(scope, "merge_base", side_effect=[base, original]), \
             patch.object(scope, "git", return_value=candidate.encode()), \
             patch.object(scope, "changed", return_value={DOC, TEST}) as paths:
            with self.assertRaises(scope.ScopeViolation):
                scope.check("/checkout", "r0w4n/example", 299, 298, original, "")
            baseline.assert_called_once_with("/checkout", "r0w4n/example", 299, 298, original, base, CONTRACT)
            paths.assert_called_once_with("/checkout", base, candidate)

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


    def qa_fixture(self, root):
        def git(*args):
            return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

        def write(path, value):
            file = Path(root) / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(value)

        def commit(message):
            git("add", ".")
            git("commit", "-m", message)
            return git("rev-parse", "HEAD")

        git("init", "-b", "main")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "test")
        write("qa/tests.json", json.dumps({"version": 1, "tests": ["tests/a.spec.ts"]}))
        write("tests/a.spec.ts", "a")
        write("app.py", "base")
        commit("base")
        git("checkout", "-b", "ai/issue-7")
        write("app.py", "original")
        write("tests/e2e/new.spec.ts", "new")
        original = commit("original implementation")
        write("app.py", "remediated")
        write("qa/tests.json", json.dumps(
            {"version": 1, "tests": ["tests/a.spec.ts", "tests/e2e/new.spec.ts"]}))
        candidate = commit("remediation registration")
        return git, original, candidate

    def qa(self, root, original, candidate, associated=None):
        return {"paths": {"qa/tests.json"}, "root": root, "candidate": candidate,
                "registration_base": original,
                "associated": associated or {"tests/e2e/new.spec.ts"}}

    def test_declared_qa_registration_extends_scope_additively(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.qa_fixture(root)
            scope.enforce_scope(
                {"body": "Repair application behaviour"},
                {"app.py", "tests/e2e/new.spec.ts"}, {"app.py", "qa/tests.json"},
                self.qa(root, original, candidate))

    def test_qa_registration_rejects_weakening_mixed_and_unsafe_changes(self):
        with tempfile.TemporaryDirectory() as root:
            git, original, _ = self.qa_fixture(root)

            def publish(value):
                Path(root, "qa/tests.json").write_text(
                    value if isinstance(value, str) else json.dumps(value))
                git("add", ".")
                git("commit", "-m", "manifest change")
                return git("rev-parse", "HEAD")

            cases = [
                ({"version": 1, "tests": ["tests/a.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "without adding"),
                ({"version": 1, "tests": ["tests/e2e/new.spec.ts", "tests/a.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "preserve"),
                ({"version": 1, "tests": ["tests/a.spec.ts", "tests/e2e/new.spec.ts"],
                  "skip": ["tests/a.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "declarative"),
                ("not json", {"tests/e2e/new.spec.ts"}, "JSON"),
                ({"version": 2, "tests": ["tests/a.spec.ts", "tests/e2e/new.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "declarative"),
                ({"version": 1, "tests": ["tests/a.spec.ts", "tests/other.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "unassociated"),
                ({"version": 1, "tests": ["tests/a.spec.ts", "tests/missing.spec.ts"]},
                 {"tests/e2e/new.spec.ts", "tests/missing.spec.ts"}, "not a file"),
            ]
            for value, associated, message in cases:
                with self.subTest(value=value):
                    head = publish(value)
                    with self.assertRaisesRegex(scope.ScopeViolation, message):
                        scope.enforce_scope(
                            {"body": "Repair"}, {"app.py", "tests/e2e/new.spec.ts"},
                            {"app.py", "qa/tests.json"}, self.qa(root, original, head, associated))

    def test_undeclared_manifest_remains_blocked(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.qa_fixture(root)
            with self.assertRaises(scope.ScopeViolation):
                scope.enforce_scope({"body": "Repair"},
                                    {"app.py", "tests/e2e/new.spec.ts"},
                                    {"app.py", "qa/tests.json"})

    def test_qa_registration_configuration_is_strict(self):
        self.assertEqual(scope.qa_paths('["qa/tests.json"]'), {"qa/tests.json"})
        self.assertEqual(scope.qa_paths(""), set())
        for value in ('["../escape"]', '["qa/*"]', '["qa/tests.json","qa/tests.json"]',
                      '"qa/tests.json"', '[1]', 'not json'):
            with self.subTest(value=value), self.assertRaises(scope.ScopeViolation):
                scope.qa_paths(value)

    def test_workflow_declares_qa_registration_extension(self):
        workflow = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertIn("qa_registration_paths:", workflow)
        self.assertEqual(
            workflow.count("QA_REGISTRATION_PATHS: ${{ inputs.qa_registration_paths }}"), 2)


if __name__ == "__main__":
    unittest.main()
