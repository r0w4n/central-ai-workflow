"""Failed-run checkpoint validation is bounded, isolated and honest.

Regression coverage for the three escalation outcomes: a passing checkpoint,
a failing checkpoint and an unrunnable checkpoint. Git is real (a disposable
temporary repository); only the test commands are stand-ins for the consumer's
own project checks.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "checkpoint_validation", ROOT / "scripts/checkpoint-validation.py")
validation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validation)

PY = sys.executable


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class CheckpointValidationTest(unittest.TestCase):
    def setUp(self):
        self.holder = tempfile.TemporaryDirectory()
        self.root = Path(self.holder.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test@example.com")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", "base.txt")
        git(self.repo, "commit", "-qm", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "checkpoint.txt").write_text("checkpoint\n")
        git(self.repo, "add", "checkpoint.txt")
        git(self.repo, "commit", "-qm", "checkpoint")
        self.head = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self.holder.cleanup()

    def validate(self, tests):
        return validation.validate_checkpoint(
            self.repo, self.head, "123456789", tests,
            base=self.base, work_root=str(self.root))

    def test_passing_checkpoint_is_validated(self):
        result = self.validate([{"name": "affected suite",
                                 "command": [PY, "-c", "print('ok')"]}])
        self.assertEqual(result["outcome"], "validated")
        self.assertEqual(result["checkpoint_run_id"], "123456789")
        self.assertEqual(result["checkpoint_head"], self.head)
        self.assertEqual(result["summary"],
                         {"total": 1, "passed": 1, "failed": 0, "unrunnable": 0})
        text = validation.render_escalation(result)
        self.assertIn("Checkpoint validated, resume it.", text)
        self.assertIn(self.head, text)
        self.assertIn("123456789", text)

    def test_failing_checkpoint_is_rejected_with_test_and_reason(self):
        result = self.validate([{
            "name": "coach explanations",
            "command": [PY, "-c", "import sys; print('missing spec'); sys.exit(3)"]}])
        self.assertEqual(result["outcome"], "rejected")
        self.assertEqual(result["summary"]["failed"], 1)
        self.assertIn("coach explanations", result["reason"])
        self.assertIn("exit 3", result["reason"])
        text = validation.render_escalation(result)
        self.assertIn("Checkpoint rejected, here is the failing test and reason", text)
        self.assertIn("coach explanations", text)
        self.assertIn("missing spec", text)

    def test_unrunnable_checkpoint_is_not_reported_as_validated(self):
        result = self.validate([{"name": "missing tool",
                                 "command": ["definitely-not-a-real-command-xyz"]}])
        self.assertEqual(result["outcome"], "unrunnable")
        self.assertEqual(result["summary"]["unrunnable"], 1)
        text = validation.render_escalation(result)
        self.assertIn("Checkpoint not validated", text)
        self.assertIn("missing tool", text)
        self.assertNotIn("Checkpoint validated, resume it.", text)

    def test_timeout_is_unrunnable_and_bounded(self):
        result = self.validate([{
            "name": "hung test",
            "command": [PY, "-c", "import time; time.sleep(10)"],
            "timeout": 1}])
        self.assertEqual(result["outcome"], "unrunnable")
        self.assertIn("timed out after 1s", result["tests"][0]["reason"])

    def test_no_tests_is_unrunnable(self):
        result = self.validate([])
        self.assertEqual(result["outcome"], "unrunnable")
        self.assertEqual(result["reason"], "no tests were supplied")

    def test_checkpoint_must_descend_from_the_pinned_base(self):
        with self.assertRaisesRegex(ValueError, "does not descend"):
            validation.validate_checkpoint(
                self.repo, self.base, "1", [{"name": "t", "command": ["true"]}],
                base=self.head, work_root=str(self.root))

    def test_disposable_worktree_is_removed(self):
        self.validate([{"name": "ok", "command": ["true"]}])
        worktrees = git(self.repo, "worktree", "list", "--porcelain")
        self.assertEqual(worktrees.count("worktree "), 1)
        self.assertEqual(list(self.root.glob("checkpoint-validation-*")), [])

    def test_child_processes_do_not_receive_credentials(self):
        env = validation.sanitized_env({
            "GH_TOKEN": "gh", "GITHUB_TOKEN": "github", "OPENCODE_API_KEY": "model",
            "PUBLISH_TOKEN": "publish", "APP_PRIVATE_KEY": "key",
            "GITHUB_ENV": "/tmp/env", "PATH": "/bin"})
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("OPENCODE_API_KEY", env)
        self.assertNotIn("PUBLISH_TOKEN", env)
        self.assertNotIn("APP_PRIVATE_KEY", env)
        self.assertNotIn("GITHUB_ENV", env)
        self.assertEqual(
            validation.trusted_credentials_present({"GH_TOKEN": "gh", "PATH": "/bin"}),
            ["GH_TOKEN"])
        self.assertEqual(
            validation.trusted_credentials_present({"APP_PRIVATE_KEY": "key"}),
            ["APP_PRIVATE_KEY"])
        self.assertEqual(validation.trusted_credentials_present({"PATH": "/bin"}), [])
        with patch.dict(os.environ, {"GH_TOKEN": "leak", "OPENAI_API_KEY": "leak"}):
            result = self.validate([{
                "name": "credential probe",
                "command": [PY, "-c",
                            "import os,sys; sys.exit(1 if "
                            "os.environ.get('GH_TOKEN') or os.environ.get('OPENAI_API_KEY') else 0)"]}])
        self.assertEqual(result["outcome"], "validated")

    def test_git_environment_is_hardened(self):
        with patch.dict(os.environ, {"GH_TOKEN": "leak"}):
            env = validation.git_env()
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(env["GIT_ATTR_NOSYSTEM"], "1")

    def test_repository_filters_do_not_run_during_checkout(self):
        marker = self.root / "filter-ran"
        filter_command = f"touch '{marker}'; cat"
        (self.repo / ".gitattributes").write_text("*.txt filter=evil\n")
        git(self.repo, "add", ".gitattributes")
        git(self.repo, "commit", "-qm", "attributes")
        self.head = git(self.repo, "rev-parse", "HEAD")
        # Configure the hostile filter only after the fixture commits, so the
        # assertion observes the validator's checkout rather than test setup.
        git(self.repo, "config", "filter.evil.smudge", filter_command)
        git(self.repo, "config", "filter.evil.clean", "cat")
        git(self.repo, "config", "filter.evil.process", filter_command)
        result = self.validate([{"name": "ok", "command": ["true"]}])
        self.assertEqual(result["outcome"], "validated")
        self.assertFalse(marker.exists(),
                         "checkpoint-controlled Git filter executed")

    def test_detached_descendant_cannot_hang_a_timeout(self):
        started = time.monotonic()
        result = self.validate([{
            "name": "detached child",
            "command": [
                PY, "-c",
                "import subprocess,sys,time; "
                "subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'], "
                "start_new_session=True); time.sleep(30)"],
            "timeout": 1}])
        self.assertEqual(result["outcome"], "unrunnable")
        self.assertIn("timed out after 1s", result["tests"][0]["reason"])
        self.assertLess(time.monotonic() - started, 15,
                        "detached descendant kept the validator blocked")

    def test_manifest_and_output_are_bounded(self):
        many = [{"name": f"t{i}", "command": ["true"]}
                for i in range(validation.MAX_TESTS + 5)]
        self.assertEqual(len(validation.normalize_tests(many)), validation.MAX_TESTS)
        with self.assertRaisesRegex(ValueError, "empty command"):
            validation.normalize_tests([{"name": "bad", "command": ""}])
        result = self.validate([{
            "name": "noisy",
            "command": [PY, "-c", "print('x' * 10000)"]}])
        self.assertLessEqual(len(result["tests"][0]["output"]), validation.MAX_OUTPUT)

    def test_cli_reports_exit_status_and_writes_result(self):
        manifest = self.root / "tests.json"
        output = self.root / "result.json"
        manifest.write_text(json.dumps({"tests": [
            {"name": "ok", "command": [PY, "-c", "print('ok')"]}]}))
        command = [PY, str(ROOT / "scripts/checkpoint-validation.py"),
                   "--repo", str(self.repo), "--head", self.head,
                   "--base", self.base, "--run-id", "42",
                   "--tests", str(manifest), "--output", str(output),
                   "--work-root", str(self.root)]
        completed = subprocess.run(command, capture_output=True, text=True,
                                   env=validation.sanitized_env())
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Checkpoint validated, resume it.", completed.stdout)
        self.assertEqual(json.loads(output.read_text())["outcome"], "validated")

        manifest.write_text(json.dumps({"tests": [
            {"name": "bad", "command": [PY, "-c", "raise SystemExit(1)"]}]}))
        completed = subprocess.run(command, capture_output=True, text=True,
                                   env=validation.sanitized_env())
        self.assertEqual(completed.returncode, 1)
        self.assertIn("Checkpoint rejected", completed.stdout)

        manifest.write_text(json.dumps({"tests": [
            {"name": "missing", "command": ["nope-not-here"]}]}))
        completed = subprocess.run(command, capture_output=True, text=True,
                                   env=validation.sanitized_env())
        self.assertEqual(completed.returncode, 2)
        self.assertIn("Checkpoint not validated", completed.stdout)

    def test_cli_refuses_to_run_with_trusted_credentials(self):
        manifest = self.root / "tests.json"
        manifest.write_text(json.dumps({"tests": [
            {"name": "ok", "command": ["true"]}]}))
        env = validation.sanitized_env()
        env["GH_TOKEN"] = "leak"
        completed = subprocess.run(
            [PY, str(ROOT / "scripts/checkpoint-validation.py"),
             "--repo", str(self.repo), "--head", self.head,
             "--run-id", "42", "--tests", str(manifest),
             "--work-root", str(self.root)],
            capture_output=True, text=True, env=env)
        self.assertEqual(completed.returncode, 2)
        self.assertIn("refusing to run", completed.stderr)
        self.assertNotIn("Checkpoint validated", completed.stdout)


if __name__ == "__main__":
    unittest.main()
