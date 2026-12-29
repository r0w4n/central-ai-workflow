"""Escalation model redrive (#682)."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SELECT = ROOT / "scripts/opencode-ai-task/select-model.sh"


class EscalationModelTests(unittest.TestCase):
    def select(self, **env_overrides):
        import os
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        labels = Path(tmp.name) / "labels.json"
        labels.write_text('{"labels": []}')
        spec = Path(tmp.name) / "spec.md"
        spec.write_text("# Task\n\nDo it.\n")
        env = {**os.environ, "SPEC_FILE": str(spec), "ISSUE_LABELS_FILE": str(labels),
               "MODEL_CONFIG": str(ROOT / "config/models.conf")}
        for key in ("CENTRAL_AI_MODEL", "CENTRAL_AI_ESCALATION_MODEL",
                    "ESCALATE_WORKHORSE"):
            env.pop(key, None)
        env.update(env_overrides)
        return subprocess.run(["bash", str(SELECT)], env=env,
                              capture_output=True, text=True)

    def test_escalate_selects_escalation_model(self):
        proc = self.select(CENTRAL_AI_ESCALATION_MODEL="opencode-go/glm-5.3",
                           ESCALATE_WORKHORSE="true")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        self.assertEqual(lines["model"], "opencode-go/glm-5.3")
        self.assertEqual(lines["escalation"], "applied")

    def test_unset_escalation_is_reported_not_silent(self):
        proc = self.select(ESCALATE_WORKHORSE="true")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        self.assertEqual(lines["escalation"], "unset")

    def test_invalid_escalation_still_fails_closed(self):
        proc = self.select(CENTRAL_AI_ESCALATION_MODEL="evil/model",
                           ESCALATE_WORKHORSE="true")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("invalid CENTRAL_AI_ESCALATION_MODEL", proc.stderr)

    def test_workflow_wires_escalation_after_bound_and_visible_unset_note(self):
        workflow = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertIn("ESCALATE_WORKHORSE=true", workflow)
        self.assertIn("Escalation attempt after ${MODEL} failed ${workhorse_attempts} of 3", workflow)
        self.assertIn("redriving on escalation model ${ESCALATION_MODEL}", workflow)
        self.assertIn("CENTRAL_AI_ESCALATION_MODEL is unset; no escalation revision attempt", workflow)
        status = (ROOT / "scripts/opencode-ai-task/revision-status.sh").read_text()
        self.assertIn("Escalation note: CENTRAL_AI_ESCALATION_MODEL is unset", status)
        self.assertIn("escalation_status: ${{ steps.task_context.outputs.escalation_status }}",
                      workflow)
        self.assertIn('run_observed_agent "${attempts}" "${current_model}"', workflow)

    def test_observed_agent_uses_selected_escalation_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "trusted"
            scripts.mkdir()
            observed = root / "observed.txt"
            observer = scripts / "observe-events.py"
            observer.write_text(
                "import pathlib, sys\n"
                "args = sys.argv[1:]\n"
                "model = args[args.index('--model') + 1]\n"
                f"pathlib.Path({str(observed)!r}).write_text(model)\n"
                "sys.stdin.read()\n")
            harness = root / "harness.sh"
            harness.write_text(
                "set -euo pipefail\n"
                f"TRUSTED_SCRIPTS='{scripts}'\n"
                f"source '{ROOT / 'scripts/opencode-ai-task/diagnostic-session.sh'}'\n"
                "RUNNER_TEMP=/tmp\n"
                "TASK_MODE=revision\n"
                "MODEL=opencode/model-workhorse\n"
                "MODEL_VARIANT=high\n"
                "run_observed_agent 4 opencode-go/glm-5.3 true\n")
            proc = subprocess.run(["bash", str(harness)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(observed.read_text(), "opencode-go/glm-5.3#high")


if __name__ == "__main__":
    unittest.main()
