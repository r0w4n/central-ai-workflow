"""Bounded review loop cost cap (#683): rounds stop and escalate instead of looping."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import recovery_policy  # noqa: E402
import review  # noqa: E402


class ReviewLoopCostCapTests(unittest.TestCase):
    def test_round_three_changes_required_escalates_not_revises(self):
        obj = {
            "verdict": "changes_required",
            "requirements": [{"source": "issue #1", "requirement": "R",
                              "status": "met", "evidence": "a.py", "correction": ""}],
            "findings": [{"severity": "high", "path": "a.py", "line": 1,
                          "evidence": "bad", "impact": "breaks", "correction": "fix"}],
            "coverage": ["a.py"], "limitations": [],
        }
        for round_number in (1, 2):
            decision, payload = review.chain_decision(obj, ["a.py"], round_number)
            self.assertEqual(decision, "revise")
            self.assertTrue(payload["findings"])
        decision, payload = review.chain_decision(obj, ["a.py"], 3)
        self.assertEqual(decision, "escalate")
        self.assertEqual(payload, {})

    def test_round_cap_constant_and_single_bounded_chain(self):
        self.assertEqual(review.MAX_REVIEW_ROUNDS, 3)
        bounded = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        self.assertGreaterEqual(bounded.count("auto_review_round: 1"), 1)
        self.assertGreaterEqual(bounded.count("auto_review_round: 2"), 1)
        final = (ROOT / "scripts/adversarial-review/review.py").read_text()
        self.assertIn("round_number < MAX_REVIEW_ROUNDS", final)
        self.assertIn("No meaningful progress was detected between rounds.", final)

    def test_round_above_cap_is_rejected_by_the_decision_function(self):
        obj = {
            "verdict": "changes_required",
            "requirements": [{"source": "issue #1", "requirement": "R",
                              "status": "met", "evidence": "a.py", "correction": ""}],
            "findings": [{"severity": "high", "path": "a.py", "line": 1,
                          "evidence": "bad", "impact": "breaks", "correction": "fix"}],
            "coverage": ["a.py"], "limitations": [],
        }
        decision, payload = review.chain_decision(obj, ["a.py"], 3)
        self.assertEqual((decision, payload), ("escalate", {}))
        for round_number in (4, 5):
            with self.assertRaises(review.ReviewPolicyError):
                review.chain_decision(obj, ["a.py"], round_number)

    def test_recovery_policy_attempt_bounds_are_small(self):
        self.assertEqual(recovery_policy.MAX_ATTEMPTS, 3)
        self.assertLessEqual(max(recovery_policy.ATTEMPT_LIMITS.values()), 3)
        self.assertEqual(recovery_policy.MAX_VERIFICATION_ATTEMPTS, 3)


if __name__ == "__main__":
    unittest.main()
