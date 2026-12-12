import importlib.util
import io
import json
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
NAMES = ["Code quality", "Browser QA", "fast"]
REQUIRED = json.dumps(NAMES)


def base(**overrides):
    env = {
        "EVENT_NAME": "pull_request",
        "EVENT_ACTION": "opened",
        "PR_STATE": "open",
        "PR_DRAFT": "true",
        "PR_AUTHOR": "central-ai-publisher[bot]",
        "PR_HEAD_REPOSITORY": "r0w4n/example",
        "PR_HEAD_REF": "ai/issue-42",
        "PR_HEAD_SHA": HEAD,
        "PR_CHANGED_FILES": "0",
        "PR_BODY": f"<!-- central-ai-generated-pr -->\n{MARKER}\n",
        "REPOSITORY": "r0w4n/example",
        "RUN_ID": "99",
        "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
        "REQUIRED_CHECKS": "",
    }
    env.update(overrides)
    return env


def row(name, conclusion="success", status="completed", run="1"):
    return {"name": name, "status": status, "conclusion": conclusion,
            "details_url": f"https://github.com/r0w4n/example/actions/runs/{run}/job/1"}


class EligibilityDecisionTests(unittest.TestCase):
    def run_validation(self, **overrides):
        run, _ = eligibility.decide(base(**overrides), fetch=lambda sha: [])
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
                {"EVENT_ACTION": "closed"},
                {"EVENT_ACTION": "edited"},
                {"EVENT_ACTION": ""}):
            self.assertTrue(self.run_validation(**overrides), overrides)

    def test_promotion_of_an_empty_head_is_blocked(self):
        for changed in ("0",):
            run, reason = eligibility.decide(
                base(EVENT_ACTION="ready_for_review", PR_DRAFT="false",
                     PR_CHANGED_FILES=changed, REQUIRED_CHECKS=REQUIRED), fetch=lambda sha: [])
            self.assertEqual(run, "blocked")
            self.assertIn("empty implementation", reason)

    def test_promotion_reuses_only_proven_exact_head_evidence(self):
        env = base(EVENT_ACTION="ready_for_review", PR_DRAFT="false",
                   PR_CHANGED_FILES="4", REQUIRED_CHECKS=REQUIRED)
        run, reason = eligibility.decide(env, fetch=lambda sha: [row(n) for n in NAMES])
        self.assertFalse(run)
        self.assertIn("already validated", reason)
        for rows in (
                [row(n) for n in NAMES[:2]],                       # missing check
                [row(n) for n in NAMES] + [row("fast", "skipped")],  # skipped attempt
                [row(n) for n in NAMES] + [row("Browser QA", "failure")],
                [row(n) for n in NAMES] + [row("fast", status="in_progress", conclusion=None)]):
            self.assertEqual(eligibility.decide(env, fetch=lambda sha, rows=rows: rows)[0],
                             "blocked", rows)

    def test_promotion_ignores_the_current_run(self):
        env = base(EVENT_ACTION="ready_for_review", PR_DRAFT="false",
                   PR_CHANGED_FILES="4", REQUIRED_CHECKS=REQUIRED, RUN_ID="777")
        rows = [row(n) for n in NAMES] + [row("Code quality", status="in_progress",
                                              conclusion=None, run="777")]
        self.assertFalse(eligibility.decide(env, fetch=lambda sha: rows)[0])

    def test_promotion_defaults_to_running_when_evidence_is_unavailable(self):
        env = base(EVENT_ACTION="ready_for_review", PR_DRAFT="false", PR_CHANGED_FILES="4")
        self.assertTrue(eligibility.decide(env, fetch=lambda sha: [])[0])  # no config
        env["REQUIRED_CHECKS"] = "not-json"
        self.assertTrue(eligibility.decide(env, fetch=lambda sha: [])[0])
        env["REQUIRED_CHECKS"] = '["a", "a"]'
        self.assertTrue(eligibility.decide(env, fetch=lambda sha: [])[0])
        env["REQUIRED_CHECKS"] = REQUIRED

        def broken(sha):
            raise OSError("HTTP 403")

        run, reason = eligibility.decide(env, fetch=broken)
        self.assertTrue(run)
        self.assertIn("could not be read", reason)
        env["PR_HEAD_SHA"] = ""
        self.assertTrue(eligibility.decide(env, fetch=lambda sha: [])[0])

    def test_reason_is_specific_and_never_empty(self):
        cases = (
            (base(), "verified empty early implementation draft"),
            (base(EVENT_ACTION="synchronize"), "synchronize events are always validated"),
            (base(PR_CHANGED_FILES="2"), "changed-file count is missing, unknown, or non-zero"),
            (base(PR_AUTHOR="r0w4n"), "pull request is not authored by the automation identity"),
            (base(PR_DRAFT="false"), "pull request is not a draft"),
            (base(EVENT_NAME="schedule", EVENT_ACTION=""), "not a pull request event"),
        )
        for env, expected in cases:
            run, reason = eligibility.decide(env, fetch=lambda sha: [])
            self.assertTrue(reason)
            self.assertEqual(reason, expected, env)
            self.assertIn(run, (True, False, "blocked"))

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
        # The gate is metadata-only plus the exact-head check-run read.
        self.assertIn("permissions: {}\njobs:", text)
        self.assertIn("      contents: read\n      # Reading the exact-head check runs proves promotion evidence.\n      checks: read\n", text)
        for forbidden in ("actions: write", "pull-requests: write", "issues: write",
                          "workflow_dispatch"):
            self.assertNotIn(forbidden, text)
        # Every metadata value the policy reads is passed from the event.
        for name in ("EVENT_NAME", "EVENT_ACTION", "PR_STATE", "PR_DRAFT", "PR_AUTHOR",
                     "PR_HEAD_REPOSITORY", "PR_HEAD_REF", "PR_HEAD_SHA", "PR_CHANGED_FILES",
                     "PR_BODY", "REPOSITORY", "RUN_ID", "AUTOMATION_PR_AUTHOR", "REQUIRED_CHECKS"):
            self.assertIn(f"          {name}:", text, name)
        # The checked-out policy must match the immutable workflow revision.
        self.assertIn('test "$(git -C automation rev-parse HEAD)" = "${{ job.workflow_sha }}"', text)

    def test_integration_consumer_wiring_exercises_the_documented_contract(self):
        fixture = (ROOT / "examples/integration-consumer/.github/workflows/quality.yml").read_text()
        self.assertIn("types: [opened, synchronize, reopened, ready_for_review]", fixture)
        self.assertIn("      contents: read\n      checks: read\n", fixture)
        self.assertIn("required_checks: '", fixture)
        self.assertIn("if: always()", fixture)
        self.assertIn("needs.validation-eligibility.result != 'success'", fixture)
        self.assertIn("needs.validation-eligibility.outputs.run_validation == 'blocked'", fixture)
        self.assertIn("needs.validation-eligibility.outputs.run_validation == 'true'", fixture)
        # The required job must not be gated by a bare job-level condition that
        # would silently skip it.
        self.assertNotIn("    if: needs.validation-eligibility.outputs.run_validation == 'true'\n    runs-on", fixture)


if __name__ == "__main__":
    unittest.main()
