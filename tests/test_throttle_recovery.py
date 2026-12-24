"""Durable rate-limit deferral (#612): fake clock, no network or model."""
import copy
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys_path = ROOT / "scripts/adversarial-review"
import sys
sys.path.insert(0, str(sys_path))
import recovery_policy as policy
import review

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

    def test_attempt_cap_defers_but_a_healthy_wake_still_resumes(self):
        at_cap = [recorded(1, NOW + 300, attempts=policy.MAX_THROTTLE_ATTEMPTS)]
        self.assertEqual(self.decide(at_cap)["state"], "deferred")
        self.assertTrue(self.decide(at_cap)["at_cap"])
        # After the recorded retry the original operation resumes; exhaustion
        # is not a terminal owner-command state.
        self.assertEqual(
            self.decide([recorded(1, NOW, attempts=policy.MAX_THROTTLE_ATTEMPTS)])["state"],
            "resume")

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

    def test_marker_is_scoped_by_budget_class_without_persisting_secrets(self):
        body = policy.throttle_body(
            "publish", PR, NOW + 60, 1, "c" * 64,
            credential="escalation", resource="search")
        self.assertIn("credential=escalation resource=search", body)
        self.assertNotIn("secret-token", body)
        rows = [comment(1, body)]
        self.assertEqual(policy.throttle_decision(
            rows, PR, NOW, "publish", "c" * 64,
            credential="escalation", resource="search")["state"], "deferred")
        self.assertEqual(policy.throttle_decision(
            rows, PR, NOW, "publish", "c" * 64,
            credential="workflow", resource=None)["state"], "new")
        self.assertEqual(policy.throttle_decision(
            rows, PR, NOW, "publish", "c" * 64,
            credential="escalation", resource="core")["state"], "new")

    def test_throttle_body_rejects_malformed_identity_and_classes(self):
        with self.assertRaises(ValueError):
            policy.throttle_body("reserve", PR, NOW + 60, 1, "not-a-digest")
        with self.assertRaises(ValueError):
            policy.throttle_body("reserve", PR, NOW + 60, 1, "c" * 64,
                                 credential="Bearer secret token")


class RetryEvidence(unittest.TestCase):
    def test_gh_exposes_retry_after_from_the_failed_response(self):
        error = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: API rate limit exceeded (HTTP 403)")
        error.output = (b"HTTP/2.0 403 Forbidden\r\nRetry-After: 42\r\n"
                        b"X-RateLimit-Reset: 1800000900\r\n\r\n{}")
        with patch.object(review.subprocess, "check_output", side_effect=error), \
                patch.object(review.time, "sleep"), \
                patch.object(review.random, "uniform", return_value=0):
            with self.assertRaises(review.RateLimitError) as caught:
                review.gh("repos/example")
        self.assertEqual((caught.exception.retry_after, caught.exception.reset),
                         (42, 1800000900))

    def test_gh_reads_headers_from_stderr_and_http_date_retry_after(self):
        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime
        when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60), usegmt=True)
        error = subprocess.CalledProcessError(
            1, ["gh"],
            stderr=(f"HTTP/2.0 403 Forbidden\r\nRetry-After: {when}\r\n\r\n"
                    "API rate limit exceeded").encode())
        with patch.object(review.subprocess, "check_output", side_effect=error), \
                patch.object(review.time, "sleep"), \
                patch.object(review.random, "uniform", return_value=0):
            with self.assertRaises(review.RateLimitError) as caught:
                review.gh("repos/example")
        self.assertIsNotNone(caught.exception.retry_after)
        self.assertLessEqual(caught.exception.retry_after, 65)

    def test_gh_does_not_inherit_a_stale_global_reset(self):
        review.reset_request_stats()
        self.addCleanup(review.reset_request_stats)
        review._REQUEST_STATS["reset"] = NOW + 900
        error = subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 403 rate limit")
        with patch.object(review.subprocess, "check_output", side_effect=error), \
                patch.object(review.time, "sleep"), \
                patch.object(review.random, "uniform", return_value=0):
            with self.assertRaises(review.RateLimitError) as caught:
                review.gh("repos/example")
        self.assertIsNone(caught.exception.reset)

    def test_retry_after_wins(self):
        self.assertEqual(policy.retry_at(NOW, 1, retry_after=120, reset=NOW + 900), NOW + 120)

    def test_future_reset_is_used_when_retry_after_is_absent(self):
        self.assertEqual(policy.retry_at(NOW, 1, reset=NOW + 900), NOW + 905)

    def test_past_reset_is_not_availability_evidence(self):
        self.assertEqual(policy.retry_at(NOW, 1, reset=NOW - 10), NOW + 60)

    def test_honoured_evidence_is_capped(self):
        self.assertEqual(policy.retry_at(NOW, 1, retry_after=10 ** 9),
                         NOW + policy.THROTTLE_CAP_SECONDS)
        self.assertEqual(policy.retry_at(NOW, 1, reset=10 ** 12),
                         NOW + policy.THROTTLE_CAP_SECONDS)

    def test_backoff_is_bounded(self):
        self.assertEqual(policy.retry_at(NOW, 2), NOW + 120)
        self.assertEqual(policy.retry_at(NOW, 99), NOW + policy.THROTTLE_CAP_SECONDS)
        self.assertEqual(policy.retry_at(NOW, 99, jitter=60),
                         NOW + policy.THROTTLE_CAP_SECONDS)

    def test_zero_retry_is_rejected(self):
        with self.assertRaises(ValueError):
            policy.throttle_body("reserve", PR, 0, 1, "c" * 64)

    def test_jitter_is_bounded_and_deterministic(self):
        self.assertEqual(policy.retry_at(NOW, 1, jitter=7), NOW + 67)

    def test_malformed_retry_evidence_falls_back_to_bounded_backoff(self):
        self.assertEqual(policy.retry_at(NOW, 1, retry_after="later", reset="soon"),
                         NOW + 60)

    def test_rate_limit_403_and_permission_403_are_distinguished(self):
        limited = subprocess.CalledProcessError(
            1, ["gh"],
            stderr=(b"HTTP/2.0 403 Forbidden\r\nRetry-After: 15\r\n"
                    b"X-RateLimit-Remaining: 0\r\nX-RateLimit-Resource: search\r\n\r\n"
                    b"API rate limit exceeded"))
        with patch.object(review.subprocess, "check_output", side_effect=limited) as call, \
                patch.object(review.time, "sleep"), \
                patch.object(review.random, "uniform", return_value=0), \
                patch.dict(os.environ, {"GH_TOKEN": "secret-token"}):
            with self.assertRaises(review.RateLimitError) as caught:
                review.gh("search/issues")
        self.assertEqual((caught.exception.retry_after,
                          caught.exception.credential,
                          caught.exception.resource), (15, "workflow", "search"))
        self.assertEqual(call.call_count, 3)
        permission = subprocess.CalledProcessError(
            1, ["gh"],
            stderr=(b"HTTP/2.0 403 Forbidden\r\nX-RateLimit-Remaining: 4999\r\n\r\n"
                    b"Resource not accessible by integration"))
        with patch.object(review.subprocess, "check_output", side_effect=permission) as call, \
                patch.object(review.time, "sleep") as sleep:
            with self.assertRaises(subprocess.CalledProcessError):
                review.gh("repos/example")
        self.assertEqual(call.call_count, 1)
        sleep.assert_not_called()

    def test_deferral_mode_raises_without_sleeping(self):
        error = subprocess.CalledProcessError(
            1, ["gh"], stderr=b"gh: API rate limit exceeded (HTTP 403)")
        with patch.object(review.subprocess, "check_output", side_effect=error) as call, \
                patch.object(review.time, "sleep") as sleep:
            with review.defer_rate_limits():
                with self.assertRaises(review.RateLimitError):
                    review.gh("repos/example")
        # One attempt, no backoff under the lock.
        self.assertEqual(call.call_count, 1)
        sleep.assert_not_called()

    def test_deferral_mode_is_restored_after_the_block(self):
        error = subprocess.CalledProcessError(
            1, ["gh"], stderr=b"gh: API rate limit exceeded (HTTP 403)")
        with patch.object(review.subprocess, "check_output", side_effect=error) as call, \
                patch.object(review.time, "sleep"):
            with review.defer_rate_limits():
                with self.assertRaises(review.RateLimitError):
                    review.gh("repos/example")
            with self.assertRaises(review.RateLimitError):
                review.gh("repos/example")
        # Outside the block the bounded retry is back (three attempts).
        self.assertEqual(call.call_count, 4)


if __name__ == "__main__":
    unittest.main()
