"""Event scoping, conditional reads and bounded API-budget behaviour."""
import json
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import event_scope
import review


def pull(number, issue=3, sha=None):
    return {"number": number,
            "head": {"ref": f"ai/issue-{issue}", "sha": sha or f"{number:040d}"},
            "base": {"ref": "main"}}


class EventScope(unittest.TestCase):
    def test_schedule_and_push_are_the_full_sweep(self):
        for name in ("schedule", "push"):
            self.assertTrue(event_scope.scope_for(name, {}).full)

    def test_workflow_completion_targets_only_its_head_or_named_pr(self):
        rows = [pull(42), pull(43, issue=4), pull(44, issue=5)]
        scope = event_scope.scope_for(
            "workflow_run", {"workflow_run": {"head_sha": rows[1]["head"]["sha"]}})
        self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, scope)], [43])
        # The associated pull request list is another authoritative mapping.
        scope = event_scope.scope_for(
            "workflow_run", {"workflow_run": {"head_sha": "f" * 40,
                                             "pull_requests": [{"number": 44}]}})
        self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, scope)], [44])
        # Central-owned dispatch titles identify a PR or an AI issue branch
        # even when the run head is the default branch.
        scope = event_scope.scope_for(
            "workflow_run", {"workflow_run": {"display_title": "AI task issue #4"}})
        self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, scope)], [43])
        # The real central-ai-review run-name is "Central AI review PR #n";
        # "AI review PR #n" remains the consumer example title.
        for title in ("Central AI review PR #42", "AI review PR #42"):
            scope = event_scope.scope_for(
                "workflow_run", {"workflow_run": {"display_title": title}})
            self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, scope)],
                             [42])

    def test_unattributable_completion_is_a_noop_not_a_rescan(self):
        rows = [pull(42), pull(43, issue=4)]
        # A readable completion payload that names no PR is a no-op.
        for payload in ({"workflow_run": {}}, {"workflow_run": {"head_sha": "f" * 40}}):
            scope = event_scope.scope_for("workflow_run", payload)
            self.assertEqual(event_scope.filter_pulls(rows, scope), [])
        # An unreadable payload cannot be attributed; the sweep is the recovery.
        self.assertTrue(event_scope.scope_for("workflow_run", {}).full)

    def test_pull_request_and_comment_events_name_one_pr(self):
        rows = [pull(42), pull(43, issue=4)]
        for name, event in (
            ("pull_request_target", {"pull_request": {"number": 42}}),
            ("pull_request_review", {"pull_request": {"number": 43}}),
            ("pull_request_review_comment", {"pull_request": {"number": 42}}),
            ("issue_comment", {"issue": {"number": 43, "pull_request": {}}}),
        ):
            scope = event_scope.scope_for(name, event)
            self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, scope)],
                             [event.get("pull_request", event.get("issue"))["number"]])

    def test_issue_event_maps_to_the_ai_branch_not_the_pr_number(self):
        rows = [pull(42), pull(43, issue=4), {**pull(44, issue=3), "number": 44}]
        scope = event_scope.scope_for("issues", {"issue": {"number": 3}})
        self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, scope)], [42, 44])

    def test_manual_dispatch_targets_or_explicitly_sweeps(self):
        rows = [pull(42), pull(43, issue=4)]
        targeted = event_scope.scope_for("workflow_dispatch", {"inputs": {"pr_number": "43"}})
        self.assertEqual([p["number"] for p in event_scope.filter_pulls(rows, targeted)], [43])
        self.assertTrue(event_scope.scope_for("workflow_dispatch", {"inputs": {}}).full)
        self.assertEqual(event_scope.filter_pulls(
            rows, event_scope.scope_for("workflow_dispatch", {"inputs": {"pr_number": "x"}})), [])


class ConditionalReadsAndBudget(unittest.TestCase):
    def setUp(self):
        review.reset_request_stats()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {"CENTRAL_HTTP_CACHE": self.tmp.name,
                                          "GITHUB_STEP_SUMMARY": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_multi_consumer_burst_is_proportional_to_events_not_open_prs(self):
        """Ten completions in three consumers cost ten requests each, not 200.

        The real ``review.gh`` client is driven with fake HTTP responses while
        ``event_scope`` decides the target: each event re-reads one PR, a
        repeated target is a conditional 304, and an unscoped run would read
        every open PR per event. The scheduled sweep stays the sole full scan.
        """
        per_consumer = 20
        events = 10
        reads = {}

        def fake_http(args, timeout=None, stderr=None):
            number = int(args[2].rsplit("/", 1)[1])
            if number in reads:
                return (b"HTTP/2.0 304 Not Modified\r\nETag: \"v1\"\r\n"
                        b"X-RateLimit-Remaining: 4999\r\nX-RateLimit-Limit: 5000\r\n\r\n")
            reads[number] = True
            return (b"HTTP/2.0 200 OK\r\nETag: \"v1\"\r\n"
                    b"X-RateLimit-Remaining: 4999\r\nX-RateLimit-Limit: 5000\r\n\r\n"
                    b'{"number":%d}' % number)

        with patch.object(review.subprocess, "check_output", side_effect=fake_http):
            for consumer in range(3):
                rows = [pull(100 * consumer + n, issue=n)
                        for n in range(1, per_consumer + 1)]
                for n in range(events):
                    # Two events per distinct PR, so half the reads are 304s.
                    target = rows[n % (events // 2)]
                    scope = event_scope.scope_for(
                        "workflow_run",
                        {"workflow_run": {"head_sha": target["head"]["sha"]}})
                    targets = event_scope.filter_pulls(rows, scope)
                    self.assertEqual(len(targets), 1)
                    review.gh(f"repos/example/pulls/{targets[0]['number']}")
                # The scheduled sweep is the only full scan and stays bounded
                # to one pass over the open pull requests of that consumer.
                sweep = event_scope.scope_for("schedule", {})
                self.assertEqual(len(event_scope.filter_pulls(rows, sweep)),
                                 per_consumer)

        stats = review.request_stats()
        self.assertEqual(stats["requests"], 3 * events)
        self.assertEqual(stats["not_modified"], 3 * (events // 2))
        self.assertEqual((stats["remaining"], stats["limit"]), (4999, 5000))
        # An unscoped run would read every open PR once per event.
        self.assertEqual(3 * events * per_consumer, 600)
        self.assertLess(stats["requests"], 3 * events * per_consumer)

        limited = subprocess.CalledProcessError(
            1, ["gh"], stderr=b"HTTP 403: API rate limit exceeded for installation")
        with patch.object(review.subprocess, "check_output", side_effect=limited), \
                patch.object(review.time, "sleep"), \
                patch.object(review.random, "uniform", return_value=0):
            with self.assertRaises(review.RateLimitError):
                review.gh("repos/example/rate-limited")
        self.assertEqual(review.request_stats()["rate_limited"], 1)

    def test_unchanged_read_is_a_304_without_counting_against_the_budget(self):
        first = (b"HTTP/2.0 200 OK\r\nETag: \"v1\"\r\n"
                 b"X-RateLimit-Remaining: 4999\r\nX-RateLimit-Limit: 5000\r\n\r\n"
                 b'{"ok":true}')
        unchanged = b"HTTP/2.0 304 Not Modified\r\nETag: \"v1\"\r\n\r\n"
        with patch.object(review.subprocess, "check_output",
                          side_effect=[first, unchanged]) as call:
            self.assertEqual(review.gh("repos/example/pulls/1"), b'{"ok":true}')
            self.assertEqual(review.gh("repos/example/pulls/1"), b'{"ok":true}')
            second_args = call.call_args_list[1].args[0]
            self.assertIn("If-None-Match: \"v1\"", second_args)
        stats = review.request_stats()
        self.assertEqual((stats["requests"], stats["not_modified"]), (2, 1))
        self.assertEqual((stats["remaining"], stats["limit"]), (4999, 5000))
        line = review.budget_report(stream=io.StringIO())
        self.assertIn("requests=2", line)
        self.assertIn("core-remaining=4999/5000", line)

    def test_budget_report_can_read_the_free_rate_limit_endpoint(self):
        review.reset_request_stats()
        payload = b'{"resources":{"core":{"remaining":123,"limit":5000,"reset":456}}}'
        with patch.object(review.subprocess, "check_output", return_value=payload):
            line = review.budget_report(stream=io.StringIO(), query=True)
        self.assertIn("core-remaining=123/5000 reset=456", line)
        self.assertEqual(review.request_stats()["requests"], 0)

    def test_non_read_requests_are_never_conditional(self):
        with patch.object(review.subprocess, "check_output", return_value=b"{}") as call:
            review.gh("repos/example/statuses/" + "a" * 40,
                      "-X", "POST", "-f", "state=success")
        self.assertNotIn("--include", call.call_args.args[0])
        self.assertNotIn("-H", call.call_args.args[0])

    def test_rate_limit_backoff_is_visible_and_bounded(self):
        """The production client backs off on rate limits and then succeeds."""
        limited = subprocess.CalledProcessError(
            1, ["gh"], stderr=b"HTTP 403: API rate limit exceeded for installation")
        with patch.object(review.subprocess, "check_output",
                          side_effect=[limited, limited, b"{}"]), \
                patch.object(review.time, "sleep") as sleep, \
                patch.object(review.random, "uniform", return_value=0):
            self.assertEqual(review.gh("repos/example"), b"{}")
        # Two visible, increasing backoffs before the third, successful read.
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [20, 40])
        self.assertEqual(review.request_stats()["requests"], 3)

    def test_exhausted_rate_limit_is_infrastructure_and_visible(self):
        limited = subprocess.CalledProcessError(
            1, ["gh"], stderr=b"HTTP 403: API rate limit exceeded for installation")
        with patch.object(review.subprocess, "check_output", side_effect=limited) as call, \
                patch.object(review.time, "sleep") as sleep, \
                patch.object(review.random, "uniform", return_value=0):
            with self.assertRaises(review.RateLimitError):
                review.gh("repos/example")
        # Bounded: no fourth attempt and no silent success.
        self.assertEqual(call.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        stats = review.request_stats()
        self.assertEqual(stats["rate_limited"], 1)
        self.assertEqual(review.diagnostic(review.RateLimitError("x")),
                         "GitHub API rate limit exhausted")


if __name__ == "__main__":
    unittest.main()
