"""Model-ID telemetry preserves provider-preset identifiers (#687)."""
import importlib.util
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
FAILURE_EVIDENCE = ROOT / "scripts/opencode-ai-task/failure-evidence.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compare = load_module("compare_model_telemetry", ROOT / "scripts/compare-ai-delivery.py")
failure_evidence = load_module("failure_evidence_model_telemetry", FAILURE_EVIDENCE)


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

    def test_failure_evidence_preserves_preset_identifiers(self):
        for model in ("openrouter/@preset/central:free#high",
                      "openrouter/@preset/central,:free"):
            self.assertEqual(failure_evidence.model_name(model), model)
        self.assertEqual(failure_evidence.model_name("bad model"), "unknown")

    def test_compare_report_parses_preset_review_attempts(self):
        log = "\n".join([
            "2026-01-01T00:00:00Z CENTRAL_REVIEW_ATTEMPT schema=1 attempt=1 "
            "model=openrouter/@preset/central:free#high repair=false outcome=valid",
            "2026-01-01T00:00:01Z CENTRAL_REVIEW_ATTEMPT schema=1 attempt=2 "
            "model=openrouter/@preset/central,:free repair=true outcome=invalid",
        ])
        rows = compare.parse_review_attempts(log)
        self.assertEqual([row["model"] for row in rows],
                         ["openrouter/@preset/central:free#high",
                          "openrouter/@preset/central,:free"])

    def test_isolated_review_staging_includes_shared_model_id(self):
        workflow = (ROOT / ".github/workflows/adversarial-review.yml").read_text()
        self.assertIn("model_id.py", workflow)
        staging = (ROOT / "tests/test_assessments.py").read_text()
        self.assertIn('root / "scripts/opencode-ai-task/model_id.py"', staging)

    def test_diagnostic_session_forwards_full_model(self):
        session = (ROOT / "scripts/opencode-ai-task/diagnostic-session.sh").read_text()
        self.assertIn('--model "${observed_model:-${MODEL:-unknown}}#${MODEL_VARIANT:-unknown}"', session)


if __name__ == "__main__":
    unittest.main()
