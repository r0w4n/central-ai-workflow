"""Regression coverage for trusted automatic remediation scope."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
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
        self.assertEqual(workflow.count('if [ "$rc" -eq 3 ]; then'), 2)
        self.assertIn("needs.validate.outputs.scope_blocked != 'true'", workflow)
        self.assertIn("needs.publish.outputs.scope_blocked != 'true'", workflow)
        self.assertIn(
            "needs.validate.outputs.scope_blocked == 'true' || "
            "needs.publish.outputs.scope_blocked == 'true'", workflow)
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

    def registration_case(self, root, before, after, before_files=None,
                          after_files=None, after_symlinks=(), after_manifest=True):
        """Commit an original manifest/tree and a remediated candidate.

        ``before_files``/``after_files`` default to the manifest entries. A
        file present before but absent after is deleted in the candidate,
        modelling a rename or a removal.
        """
        def git(*args):
            return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

        def write(path, value):
            file = Path(root) / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(value)

        def commit(message):
            git("add", "-A")
            git("commit", "-m", message)
            return git("rev-parse", "HEAD")

        git("init", "-b", "main")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "test")
        write("app.py", "base")
        commit("base")
        git("checkout", "-b", "ai/issue-7")
        before_files = list(before) if before_files is None else before_files
        after_files = list(after) if after_files is None else after_files
        for test in before_files:
            write(test, "test")
        write("qa/tests.json", json.dumps({"version": 1, "tests": list(before)}))
        original = commit("original implementation")
        for test in set(before_files) - set(after_files):
            (Path(root) / test).unlink()
        for test in after_files:
            write(test, "test")
        for test in after_symlinks:
            link = Path(root) / test
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to("app.py")
        if after_manifest:
            write("qa/tests.json", json.dumps({"version": 1, "tests": list(after)}))
        else:
            (Path(root) / "qa/tests.json").unlink()
        candidate = commit("remediation")
        return git, original, candidate

    def test_declared_qa_registration_extends_scope_additively(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.qa_fixture(root)
            scope.enforce_scope(
                {"body": "Repair application behaviour"},
                {"app.py", "tests/e2e/new.spec.ts"}, {"app.py", "qa/tests.json"},
                self.qa(root, original, candidate))

    def test_pr_446_stale_registration_correction_is_accepted(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/e2e/rudiment.spec.ts"],
                ["tests/e2e/rudiment-flow.spec.ts"])
            before = scope.registration(root, original, "qa/tests.json")
            after = scope.registration(root, candidate, "qa/tests.json")
            # The additive-only rule required every existing entry to survive
            # in order. This legitimate correction violates that rule, so this
            # is a real reproduction of the PR #446 scope rejection.
            self.assertNotEqual(after[:len(before)], before)
            scope.enforce_scope(
                {"body": "Repair application behaviour"},
                {"app.py", "tests/e2e/rudiment.spec.ts",
                 "tests/e2e/rudiment-flow.spec.ts"},
                {"app.py", "qa/tests.json"},
                self.qa(root, original, candidate,
                        associated={"tests/e2e/rudiment-flow.spec.ts"}))

    def test_registered_test_deleted_without_manifest_correction_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts"], ["tests/a.spec.ts"], after_files=[])
            # The manifest is unchanged, so the correction check never runs;
            # the runnable-registration check must still reject the stale entry.
            with self.assertRaisesRegex(scope.ScopeViolation, "no longer"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py", "tests/a.spec.ts"},
                    {"app.py", "tests/a.spec.ts"},
                    self.qa(root, original, candidate, associated=set()))

    def test_registered_test_correction_with_runnable_replacement_is_allowed(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts"], ["tests/b.spec.ts"],
                after_files=["tests/b.spec.ts"])
            scope.enforce_scope(
                {"body": "Repair"}, {"app.py", "tests/a.spec.ts", "tests/b.spec.ts"},
                {"app.py", "qa/tests.json"},
                self.qa(root, original, candidate, associated={"tests/b.spec.ts"}))

    def test_stale_registration_correction_may_reorder_around_retained_entries(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts", "tests/stale.spec.ts"],
                ["tests/b.spec.ts", "tests/a.spec.ts"],
                before_files=["tests/a.spec.ts", "tests/stale.spec.ts"],
                after_files=["tests/a.spec.ts", "tests/b.spec.ts"])
            scope.enforce_scope(
                {"body": "Repair"}, {"app.py", "tests/b.spec.ts"},
                {"app.py", "qa/tests.json"},
                self.qa(root, original, candidate,
                        associated={"tests/b.spec.ts"}))

    def test_qa_registration_rejects_removing_live_coverage(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts"], ["tests/b.spec.ts"],
                after_files=["tests/a.spec.ts", "tests/b.spec.ts"])
            with self.assertRaisesRegex(scope.ScopeViolation, "still exists"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py", "tests/b.spec.ts"},
                    {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate,
                            associated={"tests/b.spec.ts"}))

    def test_qa_registration_rejects_dropping_stale_entry_without_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/stale.spec.ts"], [])
            with self.assertRaisesRegex(scope.ScopeViolation, "removes more registrations"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate, associated=set()))

    def test_qa_registration_rejects_reordering_retained_entries(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts", "tests/b.spec.ts"],
                ["tests/b.spec.ts", "tests/a.spec.ts"])
            with self.assertRaisesRegex(scope.ScopeViolation, "reorders"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate, associated=set()))

    def test_qa_registration_rejects_unassociated_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/stale.spec.ts"], ["tests/new.spec.ts"])
            with self.assertRaisesRegex(scope.ScopeViolation, "unassociated"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate, associated=set()))

    def test_qa_registration_rejects_replacement_that_is_not_a_candidate_file(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/stale.spec.ts"], ["tests/ghost.spec.ts"],
                after_files=[])
            with self.assertRaisesRegex(scope.ScopeViolation, "not a file"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate,
                            associated={"tests/ghost.spec.ts"}))

    def test_qa_registration_rejects_pathspec_magic_as_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            magic = ":(top)tests/a.spec.ts"
            _, original, candidate = self.registration_case(
                root, ["tests/stale.spec.ts"], [magic],
                after_files=["tests/a.spec.ts"])
            with self.assertRaisesRegex(scope.ScopeViolation, "not a file"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate, associated={magic}))

    def test_qa_registration_rejects_symlink_as_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/stale.spec.ts"], ["tests/link.spec.ts"],
                after_files=[], after_symlinks=["tests/link.spec.ts"])
            with self.assertRaisesRegex(scope.ScopeViolation, "not a file"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate,
                            associated={"tests/link.spec.ts"}))

    def test_qa_registration_ignores_a_safer_working_tree_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts"], [],
                after_files=["tests/a.spec.ts", "tests/b.spec.ts"])
            # The committed candidate drops live coverage. A validator that
            # trusted the dirty working tree would instead see an additive
            # manifest and accept it.
            Path(root, "qa/tests.json").write_text(json.dumps(
                {"version": 1, "tests": ["tests/a.spec.ts", "tests/b.spec.ts"]}))
            with self.assertRaisesRegex(scope.ScopeViolation, "still exists"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py", "tests/b.spec.ts"},
                    {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate,
                            associated={"tests/b.spec.ts"}))

    def test_qa_registration_rejects_missing_or_deleted_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts"], ["tests/a.spec.ts"], after_manifest=False)
            with self.assertRaisesRegex(scope.ScopeViolation, "missing from"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py"}, {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate))
            with self.assertRaisesRegex(scope.ScopeViolation, "missing from"):
                scope.registration(root, original, "qa/other.json")

    def test_in_scope_manifest_is_still_validated(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/a.spec.ts"], [],
                after_files=["tests/a.spec.ts"])
            with self.assertRaisesRegex(scope.ScopeViolation, "still exists"):
                scope.enforce_scope(
                    {"body": "Repair"}, {"app.py", "qa/tests.json"},
                    {"app.py", "qa/tests.json"},
                    self.qa(root, original, candidate, associated=set()))

    def test_successful_correction_returns_zero_and_does_not_block_delivery(self):
        with tempfile.TemporaryDirectory() as root:
            _, original, candidate = self.registration_case(
                root, ["tests/e2e/rudiment.spec.ts"],
                ["tests/e2e/rudiment-flow.spec.ts"])
            env = {"GITHUB_REPOSITORY": "r0w4n/example", "PR_NUMBER": "1",
                   "ISSUE_NUMBER": "2", "BASE_SHA": "a" * 40, "TARGET_SHA": ""}
            with patch.dict(os.environ, env), \
                 patch.object(sys, "argv", ["remediation-scope.py", root]), \
                 patch.object(scope, "check") as check:
                self.assertEqual(scope.main(), 0)
                check.assert_called_once_with(root, "r0w4n/example", 1, 2, "a" * 40, "")
                check.side_effect = scope.ScopeViolation("rejected")
                self.assertEqual(scope.main(), 3)

    def test_real_scope_check_advances_after_verified_correction(self):
        repo, issue, pr_number = "r0w4n/example", 7, 8
        with tempfile.TemporaryDirectory() as root:
            def git(*args):
                return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

            def write(path, value):
                file = Path(root) / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(value)

            def commit(message):
                git("add", "-A")
                git("commit", "-m", message)
                return git("rev-parse", "HEAD")

            git("init", "-b", "main")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "test")
            write("app.py", "base")
            write("qa/tests.json", json.dumps(
                {"version": 1, "tests": ["tests/e2e/old.spec.ts"]}))
            write("tests/e2e/old.spec.ts", "old")
            base = commit("base")
            git("checkout", "-b", f"ai/issue-{issue}")
            git("commit", "--allow-empty", "-m",
                f"chore: start AI implementation for issue #{issue}")
            git("mv", "tests/e2e/old.spec.ts", "tests/e2e/new.spec.ts")
            write("app.py", "original")
            original = commit("original implementation")
            write("qa/tests.json", json.dumps(
                {"version": 1, "tests": ["tests/e2e/new.spec.ts"]}))
            commit("correct the stale registration")

            pull = {"state": "open", "merged": False,
                    "head": {"sha": original, "ref": f"ai/issue-{issue}",
                             "repo": {"full_name": repo}},
                    "base": {"sha": base, "repo": {"full_name": repo}}}
            status = {"id": 100, "user": {"login": "github-actions[bot]", "type": "Bot"},
                      "issue_url": f"https://api.github.com/repos/{repo}/issues/{pr_number}",
                      "body": f"<!-- central-ai-implementation issue={issue} phase=completed "
                              f"attempt=1 max=3 head={original} checkpoint=none run=42 -->"}
            env = {"GITHUB_REPOSITORY": repo, "PR_NUMBER": str(pr_number),
                   "ISSUE_NUMBER": str(issue), "BASE_SHA": original, "TARGET_SHA": "",
                   "QA_REGISTRATION_PATHS": '["qa/tests.json"]'}
            with patch.dict(os.environ, env), \
                 patch.object(sys, "argv", ["remediation-scope.py", root]), \
                 patch.object(scope, "comments", return_value=[status]), \
                 patch.object(scope, "load_contract",
                              return_value={"body": "Repair application behaviour"}), \
                 patch.object(scope.issue_contract, "api", return_value=pull):
                self.assertEqual(scope.main(), 0)
                # The same trusted path rejects a weakening correction.
                write("qa/tests.json", json.dumps({"version": 1, "tests": []}))
                commit("weaken the registration")
                self.assertEqual(scope.main(), 3)

    def conflict_case(self, root, target_tests, target_files,
                      pr_tests=("tests/a.spec.ts", "tests/b.spec.ts"),
                      pr_files=("tests/b.spec.ts",)):
        """PR head registers pr_tests and carries pr_files; the target holds
        target_tests/target_files; the candidate is reconstructed on the target
        with the PR's files and the target manifest."""
        repo, issue, pr_number = "r0w4n/example", 7, 8

        def git(*args):
            return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

        def write(path, value):
            file = Path(root) / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(value)

        def commit(message):
            git("add", "-A")
            git("commit", "-m", message)
            return git("rev-parse", "HEAD")

        git("init", "-b", "main")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "test")
        write("app.py", "base")
        write("qa/tests.json", json.dumps(
            {"version": 1, "tests": ["tests/a.spec.ts"]}))
        write("tests/a.spec.ts", "a")
        commit("base")
        git("checkout", "-b", f"ai/issue-{issue}")
        git("commit", "--allow-empty", "-m",
            f"chore: start AI implementation for issue #{issue}")
        for test in pr_files:
            write(test, "test")
        write("app.py", "original")
        write("qa/tests.json", json.dumps({"version": 1, "tests": list(pr_tests)}))
        original = commit("original implementation")
        git("checkout", "main")
        if "tests/a.spec.ts" not in target_files:
            (Path(root) / "tests/a.spec.ts").unlink()
        for test in target_files:
            write(test, "test")
        write("qa/tests.json", json.dumps({"version": 1, "tests": target_tests}))
        write("main.py", "upstream")
        target = commit("target advances")
        git("checkout", "-b", "reconstructed", target)
        for test in pr_files:
            write(test, "test")
        write("app.py", "original")
        commit("reconstructed candidate")
        pull = {"state": "open", "merged": False,
                "head": {"sha": original, "ref": f"ai/issue-{issue}",
                         "repo": {"full_name": repo}},
                "base": {"sha": target, "repo": {"full_name": repo}}}
        status = {"id": 100, "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": f"https://api.github.com/repos/{repo}/issues/{pr_number}",
                  "body": f"<!-- central-ai-implementation issue={issue} phase=completed "
                          f"attempt=1 max=3 head={original} checkpoint=none run=42 -->"}
        return git, write, commit, original, target, pull, status, repo, issue, pr_number

    def test_conflict_reconstruction_preserves_pull_request_registrations(self):
        with tempfile.TemporaryDirectory() as root:
            git, write, commit, original, target, pull, status, repo, issue, pr = \
                self.conflict_case(root, ["tests/a.spec.ts"], ["tests/a.spec.ts"])
            with patch.dict(os.environ, {"QA_REGISTRATION_PATHS": '["qa/tests.json"]'}), \
                 patch.object(scope, "comments", return_value=[status]), \
                 patch.object(scope, "load_contract",
                              return_value={"body": "Repair application behaviour"}), \
                 patch.object(scope.issue_contract, "api", return_value=pull):
                with self.assertRaisesRegex(scope.ScopeViolation, "pull-request snapshot"):
                    scope.check(root, repo, pr, issue, original, target)
                write("qa/tests.json", json.dumps(
                    {"version": 1, "tests": ["tests/a.spec.ts", "tests/b.spec.ts"]}))
                commit("restore the pull-request registration")
                scope.check(root, repo, pr, issue, original, target)
                (Path(root) / "tests/b.spec.ts").unlink()
                write("qa/tests.json", json.dumps({"version": 1, "tests": ["tests/a.spec.ts"]}))
                commit("drop the PR test and its registration")
                with self.assertRaisesRegex(scope.ScopeViolation, "without replacement"):
                    scope.check(root, repo, pr, issue, original, target)

    def test_conflict_reconstruction_allows_target_side_stale_removal(self):
        with tempfile.TemporaryDirectory() as root:
            git, write, commit, original, target, pull, status, repo, issue, pr = \
                self.conflict_case(root, [], [])
            with patch.dict(os.environ, {"QA_REGISTRATION_PATHS": '["qa/tests.json"]'}), \
                 patch.object(scope, "comments", return_value=[status]), \
                 patch.object(scope, "load_contract",
                              return_value={"body": "Repair application behaviour"}), \
                 patch.object(scope.issue_contract, "api", return_value=pull):
                write("qa/tests.json", json.dumps(
                    {"version": 1, "tests": ["tests/b.spec.ts"]}))
                commit("keep the pull-request registration")
                scope.check(root, repo, pr, issue, original, target)

    def test_pr_changed_manifest_is_validated_against_the_pr_head(self):
        repo, issue, pr_number = "r0w4n/example", 7, 8
        with tempfile.TemporaryDirectory() as root:
            def git(*args):
                return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

            def write(path, value):
                file = Path(root) / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(value)

            def commit(message):
                git("add", "-A")
                git("commit", "-m", message)
                return git("rev-parse", "HEAD")

            git("init", "-b", "main")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "test")
            write("app.py", "base")
            write("qa/tests.json", json.dumps(
                {"version": 1, "tests": ["tests/a.spec.ts"]}))
            write("tests/a.spec.ts", "a")
            base = commit("base")
            git("checkout", "-b", f"ai/issue-{issue}")
            git("commit", "--allow-empty", "-m",
                f"chore: start AI implementation for issue #{issue}")
            write("tests/e2e/new.spec.ts", "new")
            write("app.py", "original")
            write("qa/tests.json", json.dumps(
                {"version": 1, "tests": ["tests/a.spec.ts", "tests/e2e/new.spec.ts"]}))
            original = commit("original implementation")
            write("app.py", "remediated")
            commit("remediation without touching the manifest")

            pull = {"state": "open", "merged": False,
                    "head": {"sha": original, "ref": f"ai/issue-{issue}",
                             "repo": {"full_name": repo}},
                    "base": {"sha": base, "repo": {"full_name": repo}}}
            status = {"id": 100, "user": {"login": "github-actions[bot]", "type": "Bot"},
                      "issue_url": f"https://api.github.com/repos/{repo}/issues/{pr_number}",
                      "body": f"<!-- central-ai-implementation issue={issue} phase=completed "
                              f"attempt=1 max=3 head={original} checkpoint=none run=42 -->"}
            with patch.dict(os.environ, {"QA_REGISTRATION_PATHS": '["qa/tests.json"]'}), \
                 patch.object(scope, "comments", return_value=[status]), \
                 patch.object(scope, "load_contract",
                              return_value={"body": "Repair application behaviour"}), \
                 patch.object(scope.issue_contract, "api", return_value=pull):
                # An unchanged manifest is not required to change again.
                scope.check(root, repo, pr_number, issue, original, "")
                # Reverting the original manifest change is still validated
                # against the pull-request head, even though the cumulative
                # diff from the branch point is now empty for that path.
                write("qa/tests.json", json.dumps(
                    {"version": 1, "tests": ["tests/a.spec.ts"]}))
                commit("revert the manifest to the branch point")
                with self.assertRaisesRegex(scope.ScopeViolation, "still exists"):
                    scope.check(root, repo, pr_number, issue, original, "")

    def test_conflict_reconstruction_preserves_target_registrations(self):
        with tempfile.TemporaryDirectory() as root:
            git, write, commit, original, target, pull, status, repo, issue, pr = \
                self.conflict_case(
                    root, ["tests/a.spec.ts", "tests/b.spec.ts"],
                    ["tests/a.spec.ts", "tests/b.spec.ts"],
                    pr_tests=["tests/a.spec.ts"], pr_files=["tests/b.spec.ts"])
            with patch.dict(os.environ, {"QA_REGISTRATION_PATHS": '["qa/tests.json"]'}), \
                 patch.object(scope, "comments", return_value=[status]), \
                 patch.object(scope, "load_contract",
                              return_value={"body": "Repair application behaviour"}), \
                 patch.object(scope.issue_contract, "api", return_value=pull):
                (Path(root) / "tests/b.spec.ts").unlink()
                commit("delete a target-registered test without touching the manifest")
                with self.assertRaisesRegex(scope.ScopeViolation, "no longer"):
                    scope.check(root, repo, pr, issue, original, target)

    def test_conflict_reconstruction_requires_a_genuine_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            git, write, commit, original, target, pull, status, repo, issue, pr = \
                self.conflict_case(
                    root, ["tests/a.spec.ts"], ["tests/a.spec.ts"],
                    pr_tests=["tests/a.spec.ts", "tests/b.spec.ts", "tests/c.spec.ts"],
                    pr_files=["tests/b.spec.ts", "tests/c.spec.ts",
                              "tests/d.spec.ts"])
            with patch.dict(os.environ, {"QA_REGISTRATION_PATHS": '["qa/tests.json"]'}), \
                 patch.object(scope, "comments", return_value=[status]), \
                 patch.object(scope, "load_contract",
                              return_value={"body": "Repair application behaviour"}), \
                 patch.object(scope.issue_contract, "api", return_value=pull):
                (Path(root) / "tests/b.spec.ts").unlink()
                write("qa/tests.json", json.dumps(
                    {"version": 1, "tests": ["tests/a.spec.ts", "tests/c.spec.ts"]}))
                commit("keep one PR registration but drop the other")
                # c survives but cannot stand in as b's replacement.
                with self.assertRaisesRegex(scope.ScopeViolation, "without replacement"):
                    scope.check(root, repo, pr, issue, original, target)
                write("qa/tests.json", json.dumps(
                    {"version": 1, "tests": ["tests/a.spec.ts", "tests/c.spec.ts",
                                             "tests/d.spec.ts"]}))
                commit("register a genuine replacement")
                scope.check(root, repo, pr, issue, original, target)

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
                ({"version": 1, "tests": []},
                 {"tests/e2e/new.spec.ts"}, "still exists"),
                ({"version": 1, "tests": ["tests/e2e/new.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "still exists"),
                ({"version": 1, "tests": ["tests/a.spec.ts", "tests/e2e/new.spec.ts"],
                  "skip": ["tests/a.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "declarative"),
                ("not json", {"tests/e2e/new.spec.ts"}, "JSON"),
                ({"version": 2, "tests": ["tests/a.spec.ts", "tests/e2e/new.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "declarative"),
                ({"version": 1, "tests": ["tests/a.spec.ts", "tests/a.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "declarative"),
                ({"version": 1, "tests": ["tests/a.spec.ts", "../escape.spec.ts"]},
                 {"tests/e2e/new.spec.ts"}, "declarative"),
                ({"version": 1, "tests": ["tests/a.spec.ts", 4]},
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
