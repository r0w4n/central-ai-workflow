"""One lifecycle disposition vocabulary shared by recovery and reporting (#558)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import disposition

CLASSES = ("review", "revision", "handover", "clean-completion", "completed",
           "escalated", "in-flight", "unknown", None)


class LifecycleDisposition(unittest.TestCase):
    def test_every_class_maps_to_a_known_disposition(self):
        for kind in CLASSES:
            for reason in ("", "review-failed-x", "superseded", "other"):
                value = disposition.disposition({"class": kind, "reason": reason})
                self.assertIn(value, disposition.DISPOSITIONS, (kind, reason))

    def test_named_transitions(self):
        cases = {
            ("escalated", ""): "terminal-owner-escalation",
            ("review", "superseded"): "superseded",
            ("in-flight", ""): "deferred",
            ("revision", ""): "revision-pending",
            ("review", "review-failed-1"): "retry-pending",
            ("review", ""): "active-review",
            ("handover", ""): "accepted-assessment",
            ("unknown", ""): "waiting",
        }
        for (kind, reason), expected in cases.items():
            self.assertEqual(disposition.disposition({"class": kind, "reason": reason}),
                             expected)

    def test_the_recovery_driver_uses_the_shared_implementation(self):
        sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
        import recovery_driver
        self.assertIs(recovery_driver.disposition, disposition.disposition)


if __name__ == "__main__":
    unittest.main()
