"""Typed failure evidence for failed review and revision attempts (#691)."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/opencode-ai-task/failure-evidence.py"


def load_failure_evidence():
    spec = importlib.util.spec_from_file_location("failure_evidence", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FailureEvidenceScriptTests(unittest.TestCase):
    def test_records_model_exit_reason_and_stream_state_from_telemetry(self):
        with tempfile.TemporaryDirectory() as directory:
            metrics = Path(directory) / "metrics.log"
            metrics.write_text(
                'noise\n'
                'CENTRAL_AGENT_METRICS ' + json.dumps({
                    "model": "openrouter/@preset/central",
                    "error_events": 2,
                    "invalid_events": 0,
                    "stream_complete": False,
                    "step_starts": 4,
                    "step_finishes": 3,
                    "observed_tokens": None,
                    "reported_cost_usd": None,
                }) + "\n",
                encoding="utf-8",
            )
            output = Path(directory) / "failure.json"
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--mode", "review", "--attempt", "2",
                 "--model", "openrouter/@preset/central#high", "--outcome", "failed",
                 "--exit-code", "124", "--metrics-file", str(metrics),
                 "--output", str(output)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(output.read_text())
            self.assertEqual(data["model"], "openrouter/@preset/central#high")
            self.assertEqual(data["outcome"], "failed")
            self.assertEqual(data["exit_reason"], "timeout")
            self.assertEqual(data["exit_code"], 124)
            self.assertEqual(data["error_events"], 2)
            self.assertIs(data["stream_complete"], False)
            self.assertEqual(data["step_starts"], 4)
            self.assertEqual(data["step_finishes"], 3)
            self.assertIn("model=openrouter/@preset/central#high", result.stdout)
            self.assertIn("error_events=2", result.stdout)
            self.assertIn("stream_complete=False", result.stdout)
            self.assertIn("exit_reason=timeout", result.stdout)

    def test_missing_or_malformed_metrics_and_model_stay_unknown(self):
        module = load_failure_evidence()
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "bad.log"
            bad.write_text("CENTRAL_AGENT_METRICS {not json}\n", encoding="utf-8")
            self.assertEqual(module.read_metrics(str(bad)), {})
            self.assertEqual(module.read_metrics(str(Path(directory) / "absent")), {})
        record = module.build("revision", 1, "bad model with spaces", "failed",
                              1, "", {})
        self.assertEqual(record["model"], "unknown")
        self.assertEqual(record["exit_reason"], "exit-1")
        self.assertIsNone(record["error_events"])
        self.assertIsNone(record["stream_complete"])

    def test_accepts_preset_and_free_model_identifiers(self):
        module = load_failure_evidence()
        self.assertEqual(module.model_name("openrouter/@preset/central#high"),
                         "openrouter/@preset/central#high")
        self.assertEqual(module.model_name("openrouter/model:free"), "openrouter/model:free")


class ReviewCommentLegibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        suite = unittest.defaultTestLoader.loadTestsFromName(
            "tests.test_central_model_variables")
        client = unittest.TestResult()
        suite.run(client)
        if client.failures or client.errors:
            raise AssertionError("model variable reader tests failed")

    def test_every_finished_review_comment_names_model_and_warning(self):
        module_path = ROOT / "scripts/adversarial-review/review.py"
        spec = importlib.util.spec_from_file_location("review_legibility", module_path)
        review = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(module_path.parent))
        spec.loader.exec_module(review)
        env = {
            "GITHUB_REPOSITORY": "r0w4n/example",
            "PR_NUMBER": "42",
            "REVIEW_MODEL": "opencode-go/subq-savant-1.5#high",
            "REVIEW_SELECTED_MODEL": "openrouter/@preset/central#high",
            "REVIEW_MODEL_WARNING": "Central model variables were not read because no GitHub App credentials were supplied.",
        }
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            body = review.add_model_evidence(
                "### Independent AI review: pass\nReviewed commit: `" + "a" * 40 +
                "` (base `" + "b" * 40 + "`).\n\nSummary")
            self.assertIn("Model: `opencode-go/subq-savant-1.5#high`.", body)
            self.assertIn("Model wiring warning: Central model variables were not read", body)
            # The trusted heading remains line 2 and the commit line line 3.
            lines = body.splitlines()
            self.assertEqual(lines[0], "### Independent AI review: pass")
            self.assertTrue(lines[1].startswith("Reviewed commit:"))
            self.assertTrue(lines[2].startswith("Model:"))

    def test_native_manual_review_body_names_model_and_warning(self):
        module_path = ROOT / "scripts/adversarial-review/review.py"
        spec = importlib.util.spec_from_file_location("review_native_model", module_path)
        review = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(module_path.parent))
        spec.loader.exec_module(review)
        env = {
            "GITHUB_REPOSITORY": "r0w4n/example",
            "REVIEW_MODEL": "openrouter/@preset/central#high",
            "REVIEW_MODEL_WARNING": "Central model variables were not read because no GitHub App credentials were supplied.",
        }
        obj = {
            "verdict": "pass",
            "requirements": [{"requirement": "Feature", "source": "PR description",
                              "status": "met", "evidence": "a.py adds it", "correction": ""}],
            "findings": [], "limitations": [],
        }
        with unittest.mock.patch.dict(os.environ, env, clear=False):
            body, comments = review.native_review_content("a" * 40, "123", obj, [])
            self.assertEqual(review.add_model_evidence(body), body)
        lines = body.splitlines()
        index = next(i for i, line in enumerate(lines)
                     if line.startswith("Reviewed commit:"))
        self.assertEqual(lines[index + 1],
                         "Model: `openrouter/@preset/central#high`.")
        self.assertTrue(lines[index + 2].startswith("Model wiring warning:"))
        self.assertEqual(comments, [])

    def test_failure_evidence_text_names_typed_fields(self):
        module_path = ROOT / "scripts/adversarial-review/review.py"
        spec = importlib.util.spec_from_file_location("review_failure", module_path)
        review = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(module_path.parent))
        spec.loader.exec_module(review)
        with tempfile.TemporaryDirectory() as directory:
            record = Path(directory) / "failure-evidence.json"
            record.write_text(json.dumps({
                "model": "openrouter/@preset/central#high",
                "outcome": "failed",
                "exit_reason": "timeout",
                "exit_code": 124,
                "error_events": 3,
                "stream_complete": False,
                "step_starts": 5,
                "step_finishes": 4,
            }))
            env = {"REVIEW_FAILURE_EVIDENCE": str(record),
                   "GITHUB_REPOSITORY": "r0w4n/example", "PR_NUMBER": "42"}
            with unittest.mock.patch.dict(os.environ, env, clear=False):
                text = review.failure_evidence_text()
            for expected in ("model=openrouter/@preset/central#high",
                             "outcome=failed", "exit_reason=timeout",
                             "error_events=3", "stream_complete=False"):
                self.assertIn(expected, text)
            self.assertFalse(text.endswith("\u200b"))

    def test_review_workflow_carries_model_warning_and_failure_evidence(self):
        workflow = (ROOT / ".github/workflows/adversarial-review.yml").read_text()
        self.assertIn("CENTRAL_MODELS_STATUS:", workflow)
        self.assertIn("CENTRAL_MODELS_WARNING:", workflow)
        reader = (ROOT / "scripts/opencode-ai-task/read-central-model-variables.py").read_text()
        self.assertIn('status = "unavailable"', reader)
        self.assertIn("central_models_warning", reader)
        # The review job reports the model that actually ran (including fallback).
        self.assertIn("echo \"review_model=$attempt_model\" >> \"$GITHUB_OUTPUT\"", workflow)
        self.assertIn("model: ${{ steps.ai-review.outputs.review_model }}", workflow)
        # Failed review attempts upload and publish typed evidence.
        self.assertIn("adversarial-failure-", workflow)
        self.assertIn("failure-evidence.py", workflow)
        self.assertIn("REVIEW_FAILURE_EVIDENCE:", workflow)
        self.assertIn("REVIEW_MODEL_WARNING:", workflow)
        self.assertIn("--model \"$attempt_model\"", workflow)
        # The task workflow refuses a silent default model when wiring is missing.
        task = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertIn("steps.central-vars.outputs.central_models_status != 'available'", task)
        self.assertIn("Refusing to select a model from a silent config default", task)
        self.assertIn("failure-evidence.py", task)
        authorise = task.split("  authorise:\n", 1)[1].split("\n  prepare:\n", 1)[0]
        self.assertLess(authorise.index("id: central-vars"),
                        authorise.index("id: decision"))
        self.assertLess(authorise.index("Require Central model-variable wiring"),
                        authorise.index("id: decision"))


if __name__ == "__main__":
    unittest.main()
