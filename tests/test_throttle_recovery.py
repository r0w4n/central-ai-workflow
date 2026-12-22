"""Durable rate-limit deferral (#612): fake clock, no network or model."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys_path = ROOT / "scripts/adversarial-review"
import sys
sys.path.insert(0, str(sys_path))
import recovery_policy as policy

PR = {"number": 42, "state": "open", "draft": False, "merged": False,
      "head": {"sha": "a" * 40, "ref": "ai/issue-7"},
      "base": {"sha": "b" * 40, "ref": "main",
               "repo": {"full_name": "r0w4n/example"}},
      "user": {"login": "central-ai-publisher[bot]"}}
NOW = 1_800_000_000


def comment(cid, body, bot=True):
    return {"id": cid, "body": body,
            "user": {"login": "github-actions[bot]" if bot else "attacker",
                     "type": "Bot" if bot else "User"},
            "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
            "created_at": "2026-12-22T00:00:00Z", "updated_at": "2026-12-22T00:00:00Z"}


def recorded(cid, retry, attempts=1, signature="c" * 64, stage="reserve", head=None):
    body = policy.throttle_body(stage, {**PR, "head": {"sha": head or PR["head"]["sha"]}},
                               retry, attempts, signature)
    return comment(cid, body)


class ThrottleDecision(unittest.TestCase):
    def decide(self, comments, now=NOW, signature="c" * 64, stage="reserve"):
        return policy.throttle_decision(comments, PR, now, stage, signature)

    def test_no_record_starts_fresh(self):
        self.assertEqual(self.decide([])["state"], "new")

    def test_future_retry_defers_and_duplicate_wake_reads_the_same_record(self):
        rows = [recorded(1, NOW + 300)]
        first = self.decide(rows)
        second = self.decide(rows)
        self.assertEqual(first["state"], "deferred")
        self.assertEqual(second["state"], "deferred")
        self.assertEqual(first["comment"]["id"], second["comment"]["id"])

    def test_due_record_resumes_the_original_operation(self):
        self.assertEqual(self.decide([recorded(1, NOW)])["state"], "resume")

    def test_attempts_are_bounded(self):
        self.assertEqual(
            self.decide([recorded(1, NOW, attempts=policy.MAX_THROTTLE_ATTEMPTS)])["state"],
            "exhausted")

    def test_new_head_or_signature_is_a_new_identity(self):
        self.assertEqual(self.decide([recorded(1, NOW + 300)],
                                     signature="d" * 64)["state"], "new")
        self.assertEqual(self.decide([recorded(1, NOW + 300, head="e" * 40)])["state"],
                         "new")

    def test_untrusted_or_malformed_records_confer_no_cooldown(self):
        forged = recorded(1, NOW + 300)
        forged["user"] = {"login": "attacker", "type": "User"}
        self.assertEqual(self.decide([forged])["state"], "new")
        self.assertEqual(self.decide([comment(2, "<!-- central-ai-throttle broken -->")])["state"],
                         "new")

    def test_publication_stage_is_independent_of_reservation(self):
        rows = [recorded(1, NOW + 300, stage="publish")]
        self.assertEqual(self.decide(rows)["state"], "new")
        self.assertEqual(self.decide(rows, stage="publish")["state"], "deferred")

    def test_identical_inputs_produce_one_durable_marker(self):
        one = policy.throttle_body("reserve", PR, NOW + 60, 2, "c" * 64)
        two = policy.throttle_body("reserve", PR, NOW + 60, 2, "c" * 64)
        self.assertEqual(one, two)


class RetryEvidence(unittest.TestCase):
    def test_retry_after_wins(self):
        self.assertEqual(policy.retry_at(NOW, 1, retry_after=120, reset=NOW + 900), NOW + 120)

    def test_future_reset_is_used_when_retry_after_is_absent(self):
        self.assertEqual(policy.retry_at(NOW, 1, reset=NOW + 900), NOW + 905)

    def test_past_reset_is_not_availability_evidence(self):
        self.assertEqual(policy.retry_at(NOW, 1, reset=NOW - 10), NOW + 60)

    def test_backoff_is_bounded(self):
        self.assertEqual(policy.retry_at(NOW, 2), NOW + 120)
        self.assertEqual(policy.retry_at(NOW, 99), NOW + policy.THROTTLE_CAP_SECONDS)

    def test_jitter_is_bounded_and_deterministic(self):
        self.assertEqual(policy.retry_at(NOW, 1, jitter=7), NOW + 67)


if __name__ == "__main__":
    unittest.main()
