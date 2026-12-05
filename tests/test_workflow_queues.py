import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("queues", ROOT / "scripts/check-workflow-queues.py")
queues = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queues)


class QueueSchemaTests(unittest.TestCase):
    def test_documented_queue(self):
        queues.validate("concurrency:\n  group: writer\n  queue: max\n  cancel-in-progress: false\n")

    def test_invalid_values_and_cancellation_fail(self):
        for body in ("queue: invalid", "queue: max\n  cancel-in-progress: true", "queue: max\n  queue: single"):
            with self.assertRaises(ValueError):
                queues.validate("concurrency:\n  group: writer\n  " + body + "\n")

    def test_delivery_queues_do_not_drop_pending_runs(self):
        for name in ("opencode-ai-task", "adversarial-review", "bounded-review", "reconcile-review"):
            text = (ROOT / ".github/workflows" / (name + ".yml")).read_text()
            queues.validate(text)
            self.assertIn("  queue: max\n", text)
