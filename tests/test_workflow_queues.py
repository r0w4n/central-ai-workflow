import importlib.util
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"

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
        for name in ("opencode-ai-task", "adversarial-review", "bounded-review"):
            text = (ROOT / ".github/workflows" / (name + ".yml")).read_text()
            queues.validate(text)
            self.assertIn("  queue: max\n", text)

    def test_recovery_passes_coalesce(self):
        text = (ROOT / ".github/workflows/delivery-watchdog-recovery.yml").read_text()
        queues.validate(text)
        self.assertIn("  queue: single\n", text)

    def test_reconciliation_coalesces_redundant_wakeups(self):
        text = (ROOT / ".github/workflows/reconcile-review.yml").read_text()
        queues.validate(text)
        self.assertIn("group: review-reconcile-${{ github.repository }}-"
                      "${{ github.event_name }}-${{ github.event.pull_request.number || "
                      "github.event.issue.number || github.event.workflow_run.head_sha || 'sweep' }}"
                      "\n  cancel-in-progress: false\n", text)
        self.assertIn("  queue: single\n", text)

    def test_review_reservation_is_per_pr_without_a_repository_writer(self):
        text = (ROOT / ".github/workflows/reconcile-review.yml").read_text()
        queues.validate(text)
        # The repository-wide reservation FIFO must be gone: one slow review
        # may not block another PR's short reservation.
        self.assertNotIn("central-ai-review-reservation-${{ github.repository }}\n",
                         text)
        self.assertIn("group: central-ai-review-reservation-${{ github.repository }}-"
                      "${{ matrix.pr }}", text)
        reserve = text.split("  reserve_review:", 1)[1]
        self.assertIn("  queue: max\n", reserve)
        self.assertIn("timeout-minutes: 5", reserve)
        self.assertIn("reconcile.py reserve", reserve)
        # Discovery is read-only and precedes mutation.
        discover = text.split("  discover_reviews:", 1)[1].split("  reserve_review:", 1)[0]
        self.assertIn("reconcile.py discover", discover)
        self.assertNotIn("pull-requests: write", discover)
        # No bare watch/poll invocation may remain in ANY workflow file: the
        # watch loop was the bare `reconcile.py` call, and it must not come
        # back elsewhere either. Only the four named subcommands may invoke
        # the script.
        import re as _re
        for workflow in WORKFLOWS.glob("*.yml"):
            for call in _re.findall(r"reconcile\.py(?: \S+)?", workflow.read_text()):
                self.assertIn(call, ("reconcile.py discover", "reconcile.py reserve",
                                     "reconcile.py discover-status",
                                     "reconcile.py reconcile-status"),
                               f"{workflow.name}: {call}")
        for call in _re.findall(r"reconcile\.py(?: \S+)?", text):
            self.assertIn(call, ("reconcile.py discover", "reconcile.py reserve",
                                 "reconcile.py discover-status",
                                 "reconcile.py reconcile-status"), call)
