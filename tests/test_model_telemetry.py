"""Model-ID telemetry preserves provider-preset identifiers (#687)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import review  # noqa: E402

OBSERVER = ROOT / "scripts/opencode-ai-task/observe-events.py"


class ModelTelemetryTests(unittest.TestCase):
    def metrics(self, model):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_text(
                json.dumps({"type": "step_start", "sessionID": "s",
                            "part": {"id": "1"}}) + "\n" +
                json.dumps({"type": "step_finish", "sessionID": "s",
                            "part": {"id": "1", "reason": "stop",
                                     "tokens": {"input": 10, "output": 2, "total": 12},
                                     "cost": 0.001}}) + "\n")
            proc = subprocess.run(
                [sys.executable, str(OBSERVER), "--mode", "review",
                 "--attempt", "1", "--model", model, "--file", str(events)],
                capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        line = proc.stdout.splitlines()[0]
        self.assertTrue(line.startswith("CENTRAL_AGENT_METRICS "))
        return json.loads(line.split(" ", 1)[1])

    def test_preset_model_with_at_and_colon_is_preserved(self):
        model = "openrouter/@preset/central:free#high"
        result = self.metrics(model)
        self.assertEqual(result["model"], model)
        self.assertEqual(result["observed_tokens"]["total"], 12)
        self.assertEqual(result["reported_cost_usd"], 0.001)

    def test_comma_in_identifier_is_preserved(self):
        model = "openrouter/@preset/central,:free"
        self.assertEqual(self.metrics(model)["model"], model)

    def test_unsafe_model_is_still_dropped(self):
        result = self.metrics("bad model;inject")
        self.assertIsNone(result["model"])

    def test_review_model_id_accepts_preset_identifiers(self):
        for model in ("openrouter/@preset/central:free#high",
                      "openrouter/@preset/central,:free"):
            self.assertTrue(review.MODEL_ID.fullmatch(model), model)
        self.assertIsNone(review.MODEL_ID.fullmatch("bad model"))

    def test_diagnostic_session_forwards_full_model(self):
        session = (ROOT / "scripts/opencode-ai-task/diagnostic-session.sh").read_text()
        self.assertIn('--model "${MODEL:-unknown}#${MODEL_VARIANT:-unknown}"', session)


if __name__ == "__main__":
    unittest.main()
