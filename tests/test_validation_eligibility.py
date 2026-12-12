import importlib.util
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "eligibility", ROOT / "scripts/validation-eligibility/decide.py")
eligibility = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eligibility)

MARKER = "<!-- central-ai-implementation-pending -->"
HEAD = "a" * 40


def base(**overrides):
    env = {
        "EVENT_NAME": "pull_request",
        "EVENT_ACTION": "opened",
        "PR_STATE": "open",
        "PR_DRAFT": "true",
        "PR_AUTHOR": "central-ai-publisher[bot]",
        "PR_HEAD_REPOSITORY": "r0w4n/example",
        "PR_HEAD_REF": "ai/issue-42",
        "PR_CHANGED_FILES": "0",
        "PR_BODY": f"<!-- central-ai-generated-pr -->\n{MARKER}\n",
        "REPOSITORY": "r0w4n/example",
        "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
    }
    env.update(overrides)
    return env


class EligibilityDecisionTests(unittest.TestCase):
    def run_validation(self, **overrides):
        run, _ = eligibility.decide(base(**overrides))
        return run

    def test_verified_empty_early_draft_is_deferred(self):
        for action in ("opened", "reopened"):
            self.assertFalse(self.run_validation(EVENT_ACTION=action), action)

    def test_completed_push_is_never_deferred(self):
        # Central pushes completed work before clearing the pending marker.
        self.assertTrue(self.run_validation(EVENT_ACTION="synchronize"))
        self.assertTrue(self.run_validation(EVENT_ACTION="synchronize", PR_CHANGED_FILES="3"))

    def test_non_empty_or_missing_metadata_runs_validation(self):
        for overrides in (
                {"PR_CHANGED_FILES": "1"},
                {"PR_CHANGED_FILES": "00"},
                {"PR_CHANGED_FILES": ""},
                {"PR_CHANGED_FILES": "unknown"},
                {"PR_DRAFT": "false"},
                {"PR_DRAFT": ""},
                {"PR_STATE": "closed"},
                {"PR_AUTHOR": "r0w4n"},
                {"PR_AUTHOR": ""},
                {"AUTOMATION_PR_AUTHOR": ""},
                {"PR_HEAD_REPOSITORY": "someone/fork"},
                {"PR_HEAD_REF": "feature/plain"},
                {"PR_HEAD_REF": "ai/checkpoint/issue-42"},
                {"PR_BODY": "<!-- central-ai-generated-pr -->\n"},
                {"PR_BODY": ""},
                {"PR_HEAD_REF": ""},
                {"PR_HEAD_REPOSITORY": ""}):
            self.assertTrue(self.run_validation(**overrides), overrides)

    def test_other_events_and_actions_run_validation(self):
        for overrides in (
                {"EVENT_NAME": "workflow_dispatch", "EVENT_ACTION": ""},
                {"EVENT_NAME": "schedule", "EVENT_ACTION": ""},
                {"EVENT_NAME": "push", "EVENT_ACTION": ""},
                {"EVENT_NAME": "workflow_run", "EVENT_ACTION": "completed"},
                {"EVENT_ACTION": "ready_for_review"},
                {"EVENT_ACTION": "closed"},
                {"EVENT_ACTION": "edited"},
                {"EVENT_ACTION": ""}):
            self.assertTrue(self.run_validation(**overrides), overrides)

    def test_reason_is_specific_and_never_empty(self):
        cases = (
            (base(), "verified empty early implementation draft"),
            (base(EVENT_ACTION="synchronize"), "synchronize events are always validated"),
            (base(PR_CHANGED_FILES="2"), "changed-file count is missing, unknown, or non-zero"),
            (base(PR_AUTHOR="r0w4n"), "pull request is not authored by the automation identity"),
            (base(PR_DRAFT="false"), "pull request is not a draft"),
            (base(EVENT_ACTION="ready_for_review"), "ready_for_review events are always validated"),
            (base(EVENT_NAME="schedule", EVENT_ACTION=""), "not a pull request event"),
        )
        for env, expected in cases:
            run, reason = eligibility.decide(env)
            self.assertTrue(reason)
            self.assertEqual(reason, expected, env)
            self.assertIsInstance(run, bool)

    def test_main_writes_outputs_and_survives_missing_output_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            output.touch()
            with patch.dict(os.environ, base(), clear=True), \
                    patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(eligibility.main(), 0)
            self.assertEqual(output.read_text().splitlines(),
                             ["run_validation=false",
                              "reason=verified empty early implementation draft"])
        buffer = io.StringIO()
        with patch.dict(os.environ, base(PR_CHANGED_FILES="4"), clear=True), \
                patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), redirect_stdout(buffer):
            self.assertEqual(eligibility.main(), 0)
        self.assertIn("run_validation=true", buffer.getvalue())
        self.assertIn("Running validation", buffer.getvalue())

    def test_workflow_is_wiring_only_and_cannot_suppress_on_api_failure(self):
        text = (ROOT / ".github/workflows/validation-eligibility.yml").read_text()
        # Policy lives in the tested script, not in an inline expression.
        self.assertIn("scripts/validation-eligibility/decide.py", text)
        self.assertNotIn("DEFER", text)
        self.assertNotIn("run_validation=false' >>", text)
        # The gate is metadata-only: no write scopes and no API mutation.
        self.assertIn("permissions: {}\njobs:", text)
        self.assertIn("    permissions:\n      contents: read\n", text)
        for forbidden in ("actions: write", "pull-requests: write", "issues: write",
                          "gh api", "workflow_dispatch"):
            self.assertNotIn(forbidden, text)
        # Every metadata value the policy reads is passed from the event.
        for name in ("EVENT_NAME", "EVENT_ACTION", "PR_STATE", "PR_DRAFT", "PR_AUTHOR",
                     "PR_HEAD_REPOSITORY", "PR_HEAD_REF", "PR_CHANGED_FILES", "PR_BODY",
                     "REPOSITORY", "AUTOMATION_PR_AUTHOR"):
            self.assertIn(f"          {name}:", text, name)
        # The checked-out policy must match the immutable workflow revision.
        self.assertIn('test "$(git -C automation rev-parse HEAD)" = "${{ job.workflow_sha }}"', text)


if __name__ == "__main__":
    unittest.main()
