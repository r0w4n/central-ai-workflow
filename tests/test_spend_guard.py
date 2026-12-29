"""Per-run spend ceiling and no-progress stop from trusted telemetry (#685)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "scripts/opencode-ai-task/spend-guard.py"


def record(cost, tokens=10, tool_calls=None, finishes=1):
    return {"reported_cost_usd": cost,
            "observed_tokens": {"total": tokens},
            "tool_calls": tool_calls or {"bash": 1},
            "step_finishes": finishes}


class SpendGuardTests(unittest.TestCase):
    def run_guard(self, rows, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "metrics.jsonl"
        path.write_text("".join(
            "CENTRAL_AGENT_METRICS " + json.dumps(row) + "\n" for row in rows))
        proc = subprocess.run([sys.executable, str(GUARD), "--metrics-file", str(path),
                               *args], capture_output=True, text=True)
        values = dict(line.split("=", 1) for line in proc.stdout.splitlines()
                      if "=" in line)
        return proc.returncode, values

    def test_reported_cost_over_ceiling_is_enforced(self):
        code, values = self.run_guard([record(3.0), record(3.5)], "--ceiling-usd", "5")
        self.assertEqual(code, 3)
        self.assertEqual(values["status"], "exceeded")
        self.assertIn("ceiling exceeded", values["note"])

    def test_identical_usage_is_a_no_progress_stop(self):
        code, values = self.run_guard([record(0.1), record(0.1)])
        self.assertEqual(code, 4)
        self.assertEqual(values["status"], "no-progress")

    def test_progress_continues(self):
        code, values = self.run_guard([record(0.1), record(0.2, tokens=20)])
        self.assertEqual(code, 0)
        self.assertEqual(values["status"], "ok")

    def test_missing_cost_is_unknown_never_zero(self):
        code, values = self.run_guard([record(None)])
        self.assertEqual(code, 0)
        self.assertEqual(values["status"], "unknown")
        self.assertNotIn("0.0", values["spent_usd"])

    def test_invalid_ceiling_fails_closed(self):
        for value in ("-1", "nan", "inf", "-inf", "not-a-number"):
            code, _ = self.run_guard([record(1.0)], "--ceiling-usd", value)
            self.assertEqual(code, 2, value)

    def test_workflows_enforce_guard_on_both_retry_loops(self):
        workflow = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertIn("spend-guard.py", workflow)
        self.assertIn("Spend guard:", (ROOT / "scripts/opencode-ai-task/revision-status.sh").read_text())
        impl = (ROOT / "scripts/opencode-ai-task/run-implementation-with-retries.sh").read_text()
        self.assertIn("spend-guard.py", impl)
        self.assertIn('if [ "${spend_rc}" -ne 0 ]; then', impl)
        self.assertIn('exit "${spend_rc}"', impl)
        self.assertIn('spend_stopped=false', workflow)
        self.assertIn('[ "${spend_stopped}" != true ]', workflow)
        self.assertIn('spend_guard_note=${spend_note}', workflow)
        self.assertIn('blocked_reason="spend guard stopped continuation: ${SPEND_GUARD}"', workflow)
        self.assertIn('SPEND_GUARD: ${{ needs.implement.outputs.spend_guard }}', workflow)
        self.assertIn('Spend guard: ${SPEND_GUARD}',
                      (ROOT / "scripts/opencode-ai-task/notify-failure.sh").read_text())
        self.assertIn(
            "CENTRAL_RUN_COST_CEILING_USD: ${{ vars.CENTRAL_RUN_COST_CEILING_USD }}",
            workflow)

    def test_agent_cannot_write_trusted_metrics_sink(self):
        snapshot = (ROOT / "scripts/opencode-ai-task/run-snapshot-agent.sh").read_text()
        self.assertIn('metrics_mount=(--ro-bind "$RUNNER_TEMP/central-trusted-metrics"', snapshot)
        self.assertIn('"${metrics_mount[@]}"', snapshot)
        session = (ROOT / "scripts/opencode-ai-task/diagnostic-session.sh").read_text()
        self.assertIn("central-trusted-metrics/central-agent-metrics.jsonl", session)
        workflow = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertNotIn("--metrics-file \"${RUNNER_TEMP}/central-agent-metrics.jsonl\"", workflow)


if __name__ == "__main__":
    unittest.main()
