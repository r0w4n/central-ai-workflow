"""Regression tests for the trusted review-handoff snapshot and diagnostics.

The revision job runs ``verify-review-handoff.py`` from a snapshot directory
that contains only the trusted scripts plus explicitly copied modules. A module
the gate imports but the workflow forgets to copy used to kill the revision
with an opaque ``ModuleNotFoundError`` and escalate a fixable review result to
the owner (#575). These tests pin both the snapshot composition and the named
rejection diagnostics.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/opencode-ai-task.yml"
GATE = ROOT / "scripts/opencode-ai-task/verify-review-handoff.py"
SEARCH_DIRS = ("opencode-ai-task", "adversarial-review", "central-maintenance")
HEAD, BASE = "a" * 40, "b" * 40


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load("snapshot_handoff_gate", GATE)


def resolve(name):
    for sub in SEARCH_DIRS:
        candidate = ROOT / "scripts" / sub / f"{name}.py"
        if candidate.is_file():
            return candidate
    return None


def local_imports(path):
    """Module-level local imports only.

    Function-level imports are lazy by design (for example ``issue_contract``
    loads ``admission`` only for admission paths), so they are not part of the
    snapshot composition invariant.
    """
    text = path.read_text()
    names = set(re.findall(r"^from ([a-z_][a-z0-9_]*) import", text, re.M))
    names |= set(re.findall(r"^import ([a-z_][a-z0-9_]*)", text, re.M))
    return {name for name in names if resolve(name) is not None}


def closure(start=GATE):
    seen, todo = set(), [start]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        todo.extend(resolve(name) for name in local_imports(path))
    return seen


def copied_modules():
    """Modules the workflow explicitly copies into the trusted snapshot."""
    text = WORKFLOW.read_text()
    return set(re.findall(
        r'cp automation/scripts/(?:adversarial-review|central-maintenance)/([a-z0-9_]+)\.py '
        r'"\$\{TRUSTED_SCRIPTS\}/"', text))


def handoff():
    env = {"PR_NUMBER": "42", "COMMENT_ID": "5", "AUTO_REVIEW_ROUND": "1",
           "REPOSITORY": "r0w4n/example", "APPROVED_BASE_BRANCH": "main",
           "EXPECTED_PR_AUTHOR": "central-ai-publisher[bot]", "REQUIRED_AUTHOR": "r0w4n",
           "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1",
           "GITHUB_EVENT_NAME": "pull_request_target"}
    p = {"number": 42, "state": "open", "merged": False,
         "base": {"ref": "main", "sha": BASE},
         "head": {"ref": "ai/issue-3", "repo": {"full_name": env["REPOSITORY"]}, "sha": HEAD},
         "user": {"login": env["EXPECTED_PR_AUTHOR"]}}
    event = {"action": "opened", "number": 42, "pull_request": {"user": p["user"]}}
    marker = f"<!-- central-ai-chain-handoff run=10 attempt=1 round=1 head={HEAD} base={BASE} -->"
    work = {"findings": [{"severity": "high", "priority": "P1", "path": "a.py", "line": 1,
                          "evidence": "bad", "impact": "failure", "correction": "fix"}],
            "requirements": []}
    c = {"id": 5, "user": {"login": "github-actions[bot]", "type": "Bot"},
         "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
         "created_at": "a", "updated_at": "a", "body": marker + "\n" + json.dumps(work)}
    return p, c, event, env


def snapshot(directory, omit=()):
    """Reproduce the workflow's trusted snapshot exactly."""
    dest = Path(directory) / "trusted-opencode-ai-task"
    shutil.copytree(ROOT / "scripts/opencode-ai-task", dest)
    for name in copied_modules():
        if name in omit:
            continue
        path = resolve(name)
        if path is not None:
            shutil.copy2(path, dest / path.name)
    return dest


def run_snapshot(dest, p, c, event, env):
    event_path = Path(dest) / "event.json"
    event_path.write_text(json.dumps(event))
    return subprocess.run(
        [sys.executable, str(Path(dest) / GATE.name)],
        env={**os.environ, **env, "GITHUB_EVENT_PATH": str(event_path),
             "PR_DATA": json.dumps(p), "COMMENT_DATA": json.dumps(c)},
        capture_output=True, text=True, cwd=dest)


class SnapshotCompositionTests(unittest.TestCase):
    def test_every_imported_module_outside_the_snapshot_directory_is_copied(self):
        required = {path.stem for path in closure() if path.parent.name != "opencode-ai-task"}
        missing = required - copied_modules()
        self.assertFalse(missing, f"trusted snapshot is missing copied modules: {sorted(missing)}")

    def test_well_formed_handoff_passes_from_the_snapshot_layout(self):
        p, c, event, env = handoff()
        with tempfile.TemporaryDirectory() as tmp:
            dest = snapshot(tmp)
            first = run_snapshot(dest, p, c, event, env)
            self.assertEqual(first.returncode, 0, first.stderr)
            # Replay of the same handoff is idempotent.
            second = run_snapshot(dest, p, c, event, env)
            self.assertEqual(second.returncode, 0, second.stderr)

    def test_missing_trusted_module_is_named_not_opaque(self):
        p, c, event, env = handoff()
        with tempfile.TemporaryDirectory() as tmp:
            dest = snapshot(tmp, omit={"review"})
            proc = run_snapshot(dest, p, c, event, env)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("REVIEW_HANDOFF_REJECTED check=trusted_dependency_import", proc.stderr)
            self.assertIn('"missing_module": "review"', proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_unexpected_exception_is_named_not_opaque(self):
        p, c, event, env = handoff()
        with tempfile.TemporaryDirectory() as tmp:
            dest = snapshot(tmp)
            event_path = Path(dest) / "event.json"
            event_path.write_text(json.dumps(event))
            proc = subprocess.run(
                [sys.executable, str(Path(dest) / GATE.name)],
                env={**os.environ, **env, "GITHUB_EVENT_PATH": str(event_path),
                     "PR_DATA": "{}", "COMMENT_DATA": json.dumps(c)},
                capture_output=True, text=True, cwd=dest)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("REVIEW_HANDOFF_REJECTED check=unexpected_exception", proc.stderr)
            self.assertIn("KeyError", proc.stderr)


class NamedDiagnosticsTests(unittest.TestCase):
    def assert_rejected(self, check, p, c, event, env, live_origin=None):
        with self.assertRaises(gate.HandoffError) as raised:
            gate.verify(p, c, event, env, live_origin)
        self.assertEqual(raised.exception.check, check)
        message = str(raised.exception)
        self.assertIn("expected", message)
        self.assertIn("actual", message)
        return raised.exception

    def test_marker_binding_names_the_check_and_both_values(self):
        p, c, event, env = handoff()
        bad = {**c, "body": c["body"].replace("round=1", "round=2")}
        error = self.assert_rejected("handoff_marker_binding", p, bad, event, env)
        self.assertEqual(error.expected["round"], "1")
        self.assertEqual(error.actual["round"], "2")

    def test_stale_head_names_the_check(self):
        p, c, event, env = handoff()
        stale = {**p, "head": {**p["head"], "sha": "c" * 40}}
        self.assert_rejected("handoff_marker_binding", stale, c, event, env)

    def test_untrusted_event_names_the_check(self):
        p, c, event, env = handoff()
        self.assert_rejected("trusted_event", p, c, event, {**env, "GITHUB_EVENT_NAME": "push"})

    def test_provenance_mismatch_names_the_check(self):
        p, c, event, env = handoff()
        error = self.assert_rejected("pull_request_provenance", p, c, event,
                                     {**env, "EXPECTED_PR_AUTHOR": "someone-else"})
        self.assertEqual(error.expected["author"], "someone-else")
        self.assertEqual(error.actual["author"], p["user"]["login"])

    def test_stale_reservation_names_the_check(self):
        p, c, event, env = handoff()
        owner = {"login": "r0w4n", "type": "User"}
        origin = {"id": 99, "user": owner, "body": "/ai review",
                  "issue_url": c["issue_url"], "created_at": "a", "updated_at": "a"}
        command_event = {"action": "created",
                         "issue": {"number": 42, "pull_request": {"url": "pr"}},
                         "sender": owner, "comment": origin}
        command_env = {**env, "GITHUB_EVENT_NAME": "issue_comment"}
        gate.verify(p, c, command_event, command_env, origin)
        error = self.assert_rejected("live_review_command_origin", p, c, command_event,
                                     command_env, {**origin, "id": 100})
        self.assertEqual(error.expected["id"], 99)
        self.assertEqual(error.actual["id"], 100)

    def test_base_containment_names_the_check(self):
        p, c, event, env = handoff()
        advanced = {**p, "base": {**p["base"], "sha": "c" * 40}}
        with patch.object(gate.review, "base_contains", return_value=True):
            gate.verify(advanced, c, event, env)
        with patch.object(gate.review, "base_contains", return_value=False):
            error = self.assert_rejected("handoff_base_containment", advanced, c, event, env)
        self.assertEqual(error.expected["live_base"], advanced["base"]["sha"])
        self.assertFalse(error.actual["contained"])

    def test_finding_record_names_the_offending_index(self):
        p, c, event, env = handoff()
        work = {"findings": [{"severity": "high", "priority": "P1"}], "requirements": []}
        bad = {**c, "body": c["body"].split("\n")[0] + "\n" + json.dumps(work)}
        error = self.assert_rejected("finding_record", p, bad, event, env)
        self.assertEqual(error.actual["index"], 0)

    def test_criterion_id_binding_names_the_stable_value(self):
        p, c, event, env = handoff()
        row = {"requirement": "feature", "source": "issue #3", "status": "unmet",
               "evidence": "missing", "correction": "add it", "priority": "P1",
               "criterion_id": "AC-000000000000"}
        bad = {**c, "body": c["body"].split("\n")[0] + "\n" + json.dumps(
            {"findings": [], "requirements": [row]})}
        error = self.assert_rejected("criterion_id_binding", p, bad, event, env)
        self.assertEqual(error.expected["criterion_id"],
                         "AC-" + gate.hashlib.sha256(
                             ("issue #3" + "\0" + "feature").encode()).hexdigest()[:12])


if __name__ == "__main__":
    unittest.main()
