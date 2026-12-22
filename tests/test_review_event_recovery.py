"""Fault injection through the real controller and policy; no network/model.

These tests establish orchestration behavior, not hosted event delivery or an
actual independent model verdict. Live acceptance is tracked separately.
"""
import copy
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import reconcile
import review
from test_adversarial_review_recovery import PR, HEAD, BASE, REPO


class GitHub:
    def __init__(self, delivery="success"):
        self.p = copy.deepcopy(PR)
        self.comments, self.runs, self.dispatches = [], [], []
        self.now = datetime(2026, 12, 5, tzinfo=timezone.utc)
        self.clock, self.sleeps, self.workers = 0, 0, 0
        self.delivery, self.green = delivery, True
        self.check_head = None

    def comment(self, body):
        stamp = self.now.isoformat()
        row = {"id": len(self.comments) + 1, "body": body,
               "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
               "created_at": stamp, "updated_at": stamp}
        self.comments.append(row)
        return row

    def api(self, endpoint):
        if endpoint.endswith("/pulls/42"):
            return copy.deepcopy(self.p)
        if "/compare/" in endpoint:
            pair = endpoint.rsplit("/", 1)[1]
            if "..." in pair:
                reviewed, current = pair.split("...", 1)
                if reviewed == current:
                    return {"status": "identical"}
                return {"status": getattr(self, "compare_status", "ahead")}
        if endpoint.endswith("/issues/3"):
            return {"state": "open", "body": "Implement the requested change", "user": {"login": "r0w4n"}}
        if "/git/commits/" in endpoint:
            return {"tree": {"sha": "d" * 40}}
        if "/issues/comments/" in endpoint:
            return copy.deepcopy(next(c for c in self.comments if str(c["id"]) == endpoint.rsplit("/", 1)[1]))
        raise AssertionError(endpoint)

    def pages(self, endpoint):
        if "/pulls?" in endpoint:
            return [[copy.deepcopy(self.p)]]
        if "/files?" in endpoint:
            return [[{"filename": "a.py", "sha": "a" * 40}]]
        if "/issues/3/comments?" in endpoint:
            return [[]]
        if "/comments?" in endpoint:
            return [copy.deepcopy(self.comments)]
        if "/runs?status=" in endpoint:
            if getattr(self, "throttle_runs", 0) > 0:
                self.throttle_runs -= 1
                raise review.RateLimitError(
                    "throttled", reset=int(self.now.timestamp()) + 60)
            state = endpoint.split("status=")[1].split("&")[0]
            return [{"workflow_runs": [r for r in self.runs if r["status"] == state]}]
        if "/check-runs?" in endpoint:
            sha = endpoint.split("/commits/")[1].split("/")[0]
            return [{"check_runs": [{"name": "CI", "head_sha": self.check_head or sha, "status": "completed",
                                     "conclusion": "success" if self.green else "failure"}]}]
        raise AssertionError(endpoint)

    def gh(self, endpoint, *args):
        if endpoint.endswith("/comments"):
            return json.dumps(self.comment(next(x[5:] for x in args if x.startswith("body=")))).encode()
        if endpoint.endswith("/dispatches"):
            self.dispatches.append(args)
            if self.delivery == "lost":
                # A successful HTTP response does not guarantee a run exists.
                return b""
            if self.delivery == "error":
                raise subprocess.TimeoutExpired("gh", 40)
            self.runs.append({"status": "queued", "event": "workflow_dispatch",
                              "display_title": "AI review PR #42"})
            if self.delivery == "accepted-response-lost":
                raise subprocess.TimeoutExpired("gh", 40)
            return b""
        raise AssertionError(endpoint)

    def sleep(self, seconds):
        self.sleeps += 1
        self.clock += seconds
        self.now += timedelta(seconds=seconds)
        if self.runs:
            self.runs = []
            self.workers += 1
            if self.delivery != "worker-failed":
                sha, base = self.p["head"]["sha"], self.p["base"]["sha"]
                request = self.comment(f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={sha} base={base} -->")
                self.comment(f"<!-- central-ai-advisory-review comment={request['id']} -->\n"
                             "### Independent AI review: pass\n\n```text\nCoverage: a.py\n```")


class EventRecovery(unittest.TestCase):
    def test_duplicate_delivered_reservation_prepares_only_one_real_round(self):
        hub = GitHub()
        reservation = hub.comment(f"<!-- central-ai-chain-recovery run=10 attempt=1 head={HEAD} base={BASE} -->")
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            output = Path(tmp) / "output"
            event.write_text(json.dumps({"sender": {"login": "github-actions[bot]", "type": "Bot"},
                "inputs": {"pr_number": "42", "expected_head": HEAD, "expected_base": BASE,
                           "reservation_id": str(reservation["id"])}}))
            env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "PR_NUMBER": "42",
                "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "GITHUB_RUN_ID": "11",
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": "refs/heads/main",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_EVENT_PATH": str(event),
                "GITHUB_OUTPUT": str(output), "REQUIRED_CHECKS": '["CI"]',
                "AUTO_ROUND": "1", "EXPECTED_HEAD": HEAD}
            with patch.dict(os.environ, env), patch.object(review, "api", side_effect=hub.api), \
                    patch.object(review, "pages", side_effect=hub.pages), \
                    patch.object(review, "gh", side_effect=hub.gh), \
                    patch.object(review, "report_delivery") as reported, \
                    contextlib.redirect_stdout(io.StringIO()):
                review.prepare_round()
                review.prepare_round()
            self.assertEqual([call.args[:2] for call in reported.call_args_list],
                             [("waiting", "review recovery reservation consumed"),
                              ("started", "independent review running")])
            self.assertEqual(output.read_text().count("comment_id="), 1)
            self.assertEqual(sum("chain-recovery-start" in c["body"] for c in hub.comments), 1)
            self.assertEqual(sum("chain-review run=" in c["body"] for c in hub.comments), 1)

    def run_controller(self, hub):
        env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
               "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "GITHUB_RUN_ID": "10",
               "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_run",
               "REQUIRED_CHECKS": '["CI"]', "REVIEW_ROUTER": "adversarial-review.yml",
               "CENTRAL_SHA": "c" * 40}
        output = io.StringIO()
        with patch.dict(os.environ, env), patch.object(review, "api", side_effect=hub.api), \
                patch.object(review, "pages", side_effect=hub.pages), \
                patch.object(review, "gh", side_effect=hub.gh), \
                patch.object(reconcile.subprocess, "run", return_value=None), \
                patch.object(reconcile.time, "monotonic", side_effect=lambda: hub.clock), \
                patch.object(reconcile.time, "sleep", side_effect=hub.sleep), \
                patch.object(reconcile, "datetime") as dates, contextlib.redirect_stdout(output):
            dates.now.side_effect = lambda _: hub.now
            reconcile.watch()
        return output.getvalue()

    def test_additive_base_advance_does_not_wait_for_synchronization(self):
        hub = GitHub()
        api = hub.api

        def compare(endpoint):
            if "/git/ref/heads/" in endpoint:
                return {"object": {"sha": "c" * 40}}
            if "/compare/" in endpoint:
                return {"status": "ahead"}
            return api(endpoint)

        hub.api = compare
        with patch.dict(os.environ, {"SYNC_BEFORE_REVIEW": "true"}):
            self.run_controller(hub)
        self.assertEqual(len(hub.dispatches), 1)

    def test_native_up_to_date_requirement_defers_review(self):
        hub = GitHub()
        hub.p["mergeable_state"] = "behind"
        with patch.dict(os.environ, {"SYNC_BEFORE_REVIEW": "true"}):
            self.run_controller(hub)
        self.assertEqual(hub.dispatches, [])

    def test_ci_wakes_missing_registration_then_duplicate_is_noop(self):
        hub = GitHub()
        self.run_controller(hub)
        self.assertEqual((len(hub.dispatches), hub.workers), (1, 1))
        self.run_controller(hub)
        self.assertEqual((len(hub.dispatches), hub.workers), (1, 1))
        self.assertTrue(any("head=" + HEAD + " base=" + BASE in c["body"] for c in hub.comments))

    def test_base_advance_supersedes_handover_and_reserves_one_fresh_review(self):
        hub = GitHub()
        sha, base = hub.p["head"]["sha"], hub.p["base"]["sha"]
        hub.comment(f"<!-- central-ai-chain-status run=11 -->\n"
                    f"<!-- central-ai-handover-pending head={sha} base={base} request=7 "
                    f"claim=8 round=1 digest={'d' * 64} merge=1 -->")
        # The merge gate deferred on a moved base; synchronisation produced a new
        # head/base. The old handover is snapshot-bound and cannot authorise it.
        hub.p["head"]["sha"] = "9" * 40
        hub.p["base"]["sha"] = "8" * 40
        self.run_controller(hub)
        self.assertEqual(len(hub.dispatches), 1)
        # The resulting review is for the new snapshot: exactly one, no duplicate.
        self.run_controller(hub)
        self.assertEqual(len(hub.dispatches), 1)

    def test_reservation_reports_waiting_and_duplicate_wakeup_reports_nothing_new(self):
        hub = GitHub()
        with patch.object(reconcile, "report_delivery") as reported:
            self.run_controller(hub)
            self.run_controller(hub)
        self.assertEqual([call.args[1] for call in reported.call_args_list], ["waiting"])
        self.assertNotIn("started", [call.args[1] for call in reported.call_args_list])

    def test_escalation_reports_blocked_once(self):
        hub = GitHub("lost")
        with patch.object(reconcile, "report_delivery") as reported:
            for _ in range(12):
                self.run_controller(hub)
                if any("recovery-escalated head=" in c["body"] for c in hub.comments):
                    break
        statuses = [call.args[1] for call in reported.call_args_list]
        self.assertEqual(statuses.count("blocked"), 1)
        self.assertNotIn("started", statuses)

    def test_terminal_remediation_is_not_reported_as_a_dispatch(self):
        hub = GitHub()
        hub.comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=3 max=3 "
                    f"status=escalated run=21 head={HEAD} -->")
        hub.green = False
        output = self.run_controller(hub)
        self.assertEqual(hub.dispatches, [])
        self.assertNotIn("PR #42: dispatch", output)
        self.assertIn("remediation escalated", output)
        # A terminal episode is not something to keep polling in this window.
        self.assertEqual(hub.sleeps, 0)

    def test_green_checks_after_remediation_escalation_allow_review(self):
        hub = GitHub()
        hub.comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=3 max=3 "
                    f"status=escalated run=21 head={HEAD} -->")
        self.run_controller(hub)
        self.assertEqual(len(hub.dispatches), 1)

    def test_policy_revision_turns_a_passing_verdict_into_one_fresh_review(self):
        import assessments
        hub = GitHub()
        sha, base = hub.p["head"]["sha"], hub.p["base"]["sha"]
        old_policy, new_policy = "a" * 40, "b" * 40
        context = "c" * 64
        request = hub.comment(
            f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={sha} base={base} -->\n"
            "Independent review requested by the trusted workflow.")
        claim = hub.comment(
            f"<!-- central-ai-advisory-review comment={request['id']} -->\n"
            f"### Independent AI review: pass\nReviewed commit: `{sha}` (base `{base}`).\n\n"
            "```text\nCoverage: 1 file(s) reviewed.\n```\n"
            f"<!-- central-ai-review-ready head={sha} base={base} round=1 "
            f"digest={context} merge=1 -->")
        obj = {"verdict": "pass", "coverage": ["a.py"],
               "requirements": [{"requirement": "Do it", "source": "issue #3",
                                 "status": "met", "evidence": "a.py does it",
                                 "correction": ""}],
               "findings": [], "limitations": []}
        hub.comment(assessments.record(obj, claim["id"], sha, base, context, old_policy,
                                       "d" * 40, {"a.py": "e" * 40}, chain_ready=True))
        hub.comment(f"<!-- central-ai-chain-status run=11 -->\n"
                    f"<!-- central-ai-handover-pending head={sha} base={base} "
                    f"request={request['id']} claim={claim['id']} round=1 "
                    f"digest={context} merge=1 -->")
        # Same immutable head/base: current policy evidence stays terminal.
        self.assertEqual(reconcile.decide(hub.p, hub.comments, [], hub.now,
                                         current_policy=old_policy)[0], "verdict")
        # A Central revision change invalidates it and makes room for exactly
        # one bounded fresh review instead of a permanent terminal verdict.
        self.assertEqual(reconcile.decide(hub.p, hub.comments, [], hub.now,
                                         current_policy=new_policy)[0], "dispatch")
        # A verified unchanged policy closure rebinds the same evidence: no
        # redundant review is spent on an unrelated deployment.
        self.assertEqual(reconcile.decide(
            hub.p, hub.comments, [], hub.now, current_policy=new_policy,
            current_identity=assessments.review_policy_identity())[0], "verdict")
        # A material policy change still re-opens exactly one bounded review.
        self.assertEqual(reconcile.decide(
            hub.p, hub.comments, [], hub.now, current_policy=new_policy,
            current_identity="f" * 64)[0], "dispatch")

    def test_lost_dispatch_and_worker_failure_are_bounded_across_wakeups(self):
        for mode in ("lost", "error", "worker-failed"):
            with self.subTest(mode=mode):
                hub = GitHub(mode)
                for _ in range(12):
                    self.run_controller(hub)
                    if any("recovery-escalated head=" in c["body"] for c in hub.comments):
                        break
                self.assertEqual(len(hub.dispatches), 3)
                self.assertEqual(sum("recovery-escalated head=" in c["body"] for c in hub.comments), 1)
                self.run_controller(hub)
                self.assertEqual(len(hub.dispatches), 3)

    def test_ambiguous_accepted_response_does_not_duplicate_review(self):
        hub = GitHub("accepted-response-lost")
        self.run_controller(hub)
        self.assertEqual((len(hub.dispatches), hub.workers), (1, 1))

    def test_restart_honors_persisted_reservation_grace(self):
        hub = GitHub()
        hub.comment(f"<!-- central-ai-chain-recovery run=9 attempt=1 head={HEAD} base={BASE} -->")
        for _ in range(4):
            self.run_controller(hub)
            if hub.dispatches:
                break
        self.assertEqual(len(hub.dispatches), 1)
        self.assertGreaterEqual(hub.sleeps, 30)
        self.assertTrue(any("attempt=2 head=" in c["body"] for c in hub.comments))

    def test_accepted_verdict_survives_additive_base_advance(self):
        hub = GitHub("worker-failed")
        sleep = hub.sleep
        def fail_once_then_pass(seconds):
            failing = hub.delivery == "worker-failed"
            sleep(seconds)
            if failing:
                # The trusted reviewer publishes its validation failure.
                hub.comment("<!-- central-ai-advisory-review comment=99 -->\n"
                            "### Independent AI review: incomplete\n\n"
                            "Review validation failed at acceptance history: Invalid requirement assessment.")
                hub.delivery = "success"
        hub.sleep = fail_once_then_pass
        for _ in range(6):
            self.run_controller(hub)
            if len(hub.dispatches) >= 2:
                break
        self.assertEqual(len(hub.dispatches), 2)
        # An additive base advance does not invalidate the accepted verdict:
        # the reviewed base is still an ancestor of the live base.
        hub.p["base"]["sha"] = "c" * 40
        self.run_controller(hub)
        self.assertEqual(len(hub.dispatches), 2)
        # Divergence is not an additive advance. The pass closed the failed
        # episode, so the fresh snapshot starts at attempt 1.
        hub.compare_status = "diverged"
        self.run_controller(hub)
        self.assertEqual(len(hub.dispatches), 3)
        self.assertFalse(any("recovery-escalated" in c["body"] for c in hub.comments))
        reservations = [c for c in hub.comments if "central-ai-chain-recovery run=" in c["body"]]
        self.assertIn("attempt=1 head=", reservations[-1]["body"])
        self.assertIn("base=" + hub.p["base"]["sha"], reservations[-1]["body"])

    def test_new_head_or_diverged_base_cannot_inherit_verdict(self):
        for part, expected in (("head", (2, 2)), ("base", (1, 1))):
            with self.subTest(part=part):
                hub = GitHub()
                self.run_controller(hub)
                hub.p[part]["sha"] = "c" * 40
                # A base advance or empty revision does not reset the durable
                # budget, so the existing reservation grace still applies.
                hub.now += timedelta(seconds=1000)
                self.run_controller(hub)
                self.assertEqual((len(hub.dispatches), hub.workers), expected)
        hub = GitHub()
        self.run_controller(hub)
        hub.p["base"]["sha"] = "c" * 40
        hub.compare_status = "diverged"
        hub.now += timedelta(seconds=1000)
        self.run_controller(hub)
        self.assertEqual((len(hub.dispatches), hub.workers), (2, 2))

    def test_exhausted_budget_survives_base_and_empty_revision(self):
        hub = GitHub("worker-failed")
        for _ in range(12):
            self.run_controller(hub)
            if any("recovery-escalated" in c["body"] for c in hub.comments):
                break
        self.assertEqual(len(hub.dispatches), 3)
        self.assertEqual(sum("recovery-escalated" in c["body"] for c in hub.comments), 1)
        for change in ("base", "head"):
            hub.p[change]["sha"] = "f" * 40
            for _ in range(3):
                self.run_controller(hub)
            self.assertEqual(len(hub.dispatches), 3)
            self.assertEqual(sum("recovery-escalated" in c["body"] for c in hub.comments), 1)

    def test_red_ci_and_ineligible_prs_do_not_spend_attempts(self):
        for change in ("red", "checkpoint", "fork", "author", "provenance"):
            with self.subTest(change=change):
                hub = GitHub()
                if change == "red": hub.green = False
                if change == "checkpoint":
                    hub.p["draft"] = True
                    hub.p["body"] += "\n<!-- central-ai-checkpoint-pending -->"
                if change == "fork": hub.p["head"]["repo"]["full_name"] = "other/fork"
                if change == "author": hub.p["user"]["login"] = "other"
                if change == "provenance": hub.p["body"] = ""
                self.run_controller(hub)
                self.assertEqual(hub.dispatches, [])

    def test_ci_and_remediation_completion_wake_review_in_either_order(self):
        for ci_first in (True, False):
            with self.subTest(ci_first=ci_first):
                hub = GitHub()
                hub.p["draft"] = True
                hub.p["body"] += "\n<!-- central-ai-checkpoint-pending -->"
                hub.green = ci_first
                status = "failed" if ci_first else "ready-for-review"
                marker = hub.comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 status={status} run=21 head={HEAD} -->")
                self.run_controller(hub)
                self.assertEqual(hub.dispatches, [])
                marker["body"] = marker["body"].replace("status=failed", "status=ready-for-review")
                hub.green = True
                self.run_controller(hub)
                self.run_controller(hub)
                self.assertEqual((len(hub.dispatches), hub.workers), (1, 1))

    def test_remediation_wake_cannot_reuse_ci_for_superseded_head(self):
        hub = GitHub()
        hub.p["body"] += "\n<!-- central-ai-checkpoint-pending -->"
        hub.comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 status=ready-for-review run=21 head={HEAD} -->")
        hub.p["head"]["sha"] = "c" * 40
        hub.check_head = HEAD
        self.run_controller(hub)
        self.assertEqual(hub.dispatches, [])

    def test_check_api_eventual_visibility_needs_no_second_event(self):
        hub = GitHub()
        hub.green = False
        sleep = hub.sleep
        def settle(seconds):
            sleep(seconds)
            hub.green = True
        hub.sleep = settle
        self.run_controller(hub)
        self.assertEqual((len(hub.dispatches), hub.workers), (1, 1))

    def test_closed_source_issue_does_not_turn_into_an_api_outage(self):
        hub = GitHub()
        api = hub.api
        def closed(endpoint):
            value = api(endpoint)
            if endpoint.endswith("/issues/3"):
                value["state"] = "closed"
            return value
        hub.api = closed
        self.run_controller(hub)
        self.assertEqual((hub.dispatches, hub.sleeps), ([], 0))

    def test_repeated_api_failure_stops_and_wrong_ref_is_rejected(self):
        hub = GitHub()
        hub.pages = lambda _: (_ for _ in ()).throw(subprocess.TimeoutExpired("gh", 40))
        with self.assertRaisesRegex(SystemExit, "Three consecutive"):
            self.run_controller(hub)
        self.assertEqual(hub.sleeps, 2)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
                "AUTOMATION_PR_AUTHOR": "bot", "REQUIRED_CHECKS": '["CI"]',
                "REVIEW_ROUTER": "router.yml", "GITHUB_REF": "refs/pull/42/merge"}):
            with self.assertRaisesRegex(ValueError, "default branch"):
                reconcile.scan()


class MultiHub:
    """Several live pull requests behind the same mocked GitHub boundary.

    Models the durable inventory the real API exposes: each pull request has
    its own comments and ``updated_at``, which advances whenever Central writes
    a reservation or status (as GitHub does).
    """

    def __init__(self, pulls):
        self.pulls = {p["number"]: copy.deepcopy(p) for p in pulls}
        self.comments = {n: [] for n in self.pulls}
        self.runs, self.dispatches = [], []
        self.dispatch_args = []
        self.now = datetime(2026, 12, 5, tzinfo=timezone.utc)
        self.clock = self.sleeps = self.ids = 0
        self.unreadable = set()
        self.red = set()
        self.workers = 0

    def pull(self, number):
        return self.pulls[number]

    def bump(self, number):
        self.ids += 1
        stamp = (self.now + timedelta(seconds=self.ids)).isoformat().replace("+00:00", "Z")
        self.pulls[number]["updated_at"] = stamp

    def comment(self, number, body):
        self.ids += 1
        stamp = (self.now + timedelta(seconds=self.ids)).isoformat().replace("+00:00", "Z")
        row = {"id": self.ids, "body": body,
               "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
               "created_at": stamp, "updated_at": stamp}
        self.comments[number].append(row)
        self.pulls[number]["updated_at"] = stamp
        return row

    def api(self, endpoint):
        match = re.search(r"/pulls/([0-9]+)$", endpoint)
        if match:
            return copy.deepcopy(self.pulls[int(match[1])])
        if "/compare/" in endpoint:
            pair = endpoint.rsplit("/", 1)[1]
            reviewed, current = pair.split("...", 1)
            return {"status": "identical" if reviewed == current else "ahead"}
        if "/git/commits/" in endpoint:
            return {"tree": {"sha": "d" * 40}}
        if re.search(r"/issues/[0-9]+$", endpoint):
            return {"state": "open", "body": "Implement the requested change",
                    "user": {"login": "r0w4n"}}
        if "/issues/comments/" in endpoint:
            cid = int(endpoint.rsplit("/", 1)[1])
            return copy.deepcopy(next(c for rows in self.comments.values()
                                      for c in rows if c["id"] == cid))
        raise AssertionError(endpoint)

    def pages(self, endpoint):
        if "/pulls?" in endpoint:
            return [list(copy.deepcopy(self.pulls).values())]
        match = re.search(r"/pulls/([0-9]+)/files\?", endpoint)
        if match:
            return [[{"filename": "a.py", "sha": "a" * 40}]]
        if "/issues/" in endpoint and "/comments?" in endpoint:
            number = int(re.search(r"/issues/([0-9]+)/comments\?", endpoint)[1])
            if number in self.pulls:
                if number in self.unreadable:
                    raise subprocess.TimeoutExpired("gh", 40)
                return [copy.deepcopy(self.comments[number])]
            return [[]]  # source issue conversation
        if "/runs?status=" in endpoint:
            if getattr(self, "throttle_runs", 0) > 0:
                self.throttle_runs -= 1
                raise review.RateLimitError(
                    "throttled", reset=int(self.now.timestamp()) + 60)
            state = endpoint.split("status=")[1].split("&")[0]
            return [{"workflow_runs": [r for r in self.runs if r["status"] == state]}]
        if "/check-runs?" in endpoint:
            sha = endpoint.split("/commits/")[1].split("/")[0]
            owner = next(p for p in self.pulls.values() if p["head"]["sha"] == sha)
            green = owner["number"] not in self.red
            return [{"check_runs": [{"name": "CI", "head_sha": sha, "status": "completed",
                                     "conclusion": "success" if green else "failure"}]}]
        raise AssertionError(endpoint)

    def gh(self, endpoint, *args):
        match = re.search(r"/issues/([0-9]+)/comments$", endpoint)
        if match:
            body = next(x[5:] for x in args if x.startswith("body="))
            return json.dumps(self.comment(int(match[1]), body)).encode()
        if endpoint.endswith("/dispatches"):
            number = int(next(x.split("=", 1)[1] for x in args if x.startswith("inputs[pr_number]=")))
            self.dispatches.append(number)
            self.dispatch_args.append(args)
            self.runs.append({"id": 900 + len(self.dispatches), "status": "queued",
                              "event": "workflow_dispatch",
                              "display_title": f"AI review PR #{number}"})
            return b""
        raise AssertionError(endpoint)

    def sleep(self, seconds):
        self.sleeps += 1
        self.clock += seconds
        self.now += timedelta(seconds=seconds)
        queued, self.runs = self.runs, []
        for run in queued:
            number = int(run["display_title"].rsplit("#", 1)[1])
            pull = self.pulls[number]
            sha, base = pull["head"]["sha"], pull["base"]["sha"]
            request = self.comment(number, f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={sha} base={base} -->")
            self.comment(number, f"<!-- central-ai-advisory-review comment={request['id']} -->\n"
                                 "### Independent AI review: pass\n\n```text\nCoverage: a.py\n```")
            self.workers += 1


def multi_pull(number, issue, sha, updated, **extra):
    pull = copy.deepcopy(PR)
    pull.update({"number": number, "updated_at": updated,
                 "head": {"ref": f"ai/issue-{issue}", "sha": sha,
                          "repo": {"full_name": REPO}}})
    pull.update(extra)
    return pull


class BoundedCatchUp(unittest.TestCase):
    """A cancelled or failed final wake must not strand a green pull request."""

    def hub(self):
        return MultiHub([
            multi_pull(10, 100, "1" * 40, "2026-12-05T00:00:00Z",
                       draft=True, body="<!-- central-ai-generated-pr -->\n<!-- central-ai-checkpoint-pending -->"),
            multi_pull(11, 101, "2" * 40, "2026-12-05T00:01:00Z"),
            multi_pull(12, 102, "3" * 40, "2026-12-05T00:02:00Z"),
        ])

    def run_controller(self, hub, target=10, event_name="workflow_run",
                       conclusion="cancelled"):
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            event.write_text(json.dumps({"workflow_run": {
                "head_sha": hub.pull(target)["head"]["sha"],
                "display_title": "consumer CI", "conclusion": conclusion,
                "pull_requests": [{"number": target}]}}))
            env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
                   "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "GITHUB_RUN_ID": "10",
                   "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": event_name,
                   "GITHUB_EVENT_PATH": str(event), "REQUIRED_CHECKS": '["CI"]',
                   "REVIEW_ROUTER": "adversarial-review.yml", "CENTRAL_SHA": "c" * 40}
            with patch.dict(os.environ, env), patch.object(review, "api", side_effect=hub.api), \
                    patch.object(review, "pages", side_effect=hub.pages), \
                    patch.object(review, "gh", side_effect=hub.gh), \
                    patch.object(reconcile.subprocess, "run", return_value=None), \
                    patch.object(reconcile.time, "monotonic", side_effect=lambda: hub.clock), \
                    patch.object(reconcile.time, "sleep", side_effect=hub.sleep), \
                    patch.object(reconcile, "datetime") as dates, contextlib.redirect_stdout(io.StringIO()):
                dates.now.side_effect = lambda _: hub.now
                reconcile.watch()

    def test_cancelled_final_wake_catches_up_one_oldest_green_pr(self):
        hub = self.hub()
        self.run_controller(hub)
        # The target is checkpoint-pending; exactly one older stranded PR is
        # reserved, not the whole inventory.
        self.assertEqual(hub.dispatches, [11])

    def test_unrelated_successful_completion_still_catches_up(self):
        hub = self.hub()
        self.run_controller(hub, conclusion="success")
        self.assertEqual(hub.dispatches, [11])

    def test_repeated_hot_arrivals_are_fair_and_restart_needs_no_memory(self):
        hub = self.hub()
        for _ in range(2):
            # Every wake targets PR 10, which never becomes due.
            self.run_controller(hub)
        # Durable updated_at advanced for #11 when it was reserved, so the next
        # wake rediscovers #12 from GitHub state alone (no process memory).
        self.assertEqual(hub.dispatches, [11, 12])

    def test_unreadable_inventory_read_waits_instead_of_widening(self):
        hub = self.hub()
        hub.unreadable.add(11)
        with self.assertRaisesRegex(SystemExit, "Three consecutive"):
            self.run_controller(hub)
        self.assertEqual(hub.dispatches, [])

    def test_red_ci_and_valid_pass_do_not_dispatch(self):
        hub = self.hub()
        hub.red.add(11)
        passing = hub.comment(12, f"<!-- central-ai-chain-review run=11 attempt=1 round=1 "
                                  f"head={'3' * 40} base={hub.pull(12)['base']['sha']} -->")
        hub.comment(12, f"<!-- central-ai-advisory-review comment={passing['id']} -->\n"
                        "### Independent AI review: pass\n\n```text\nCoverage: a.py\n```")
        self.run_controller(hub)
        self.assertEqual(hub.dispatches, [])

    def test_unexpired_reservation_does_not_starve_the_next_candidate(self):
        hub = self.hub()
        hub.comment(11, f"<!-- central-ai-chain-recovery run=9 attempt=1 "
                        f"head={'2' * 40} base={hub.pull(11)['base']['sha']} -->")
        # Recording the reservation does not make #11 younger than #12 in this
        # scenario's durable ordering.
        hub.pull(11)["updated_at"] = "2026-12-05T00:01:00Z"
        self.run_controller(hub)
        # #11 is inside its visibility grace, so the bounded scan proceeds to
        # #12 instead of reserving a duplicate or stopping forever on #11.
        self.assertEqual(hub.dispatches, [12])

    def test_watch_catch_up_skips_an_active_prefix(self):
        # Replay of #608 selection: the targeted PR is not due, the three
        # oldest catch-up rows are already active, the fourth is due. On the
        # old code the first three consume CATCH_UP_LIMIT and the active filter
        # then empties the slice, so #14 is never dispatched.
        hub = MultiHub([
            multi_pull(10, 100, "1" * 40, "2026-12-05T00:00:00Z",
                       draft=True, body="<!-- central-ai-generated-pr -->\n<!-- central-ai-checkpoint-pending -->"),
            multi_pull(11, 101, "2" * 40, "2026-12-05T00:01:00Z"),
            multi_pull(12, 102, "3" * 40, "2026-12-05T00:02:00Z"),
            multi_pull(13, 103, "4" * 40, "2026-12-05T00:03:00Z"),
            multi_pull(14, 104, "5" * 40, "2026-12-05T00:04:00Z"),
        ])
        hub.runs = [{"id": 1, "status": "queued", "event": "workflow_dispatch",
                     "display_title": f"AI review PR #{n}"} for n in (11, 12, 13)]
        self.run_controller(hub, target=10)
        self.assertEqual(hub.dispatches, [14])

    def test_catch_up_filters_active_rows_before_the_bound(self):
        rows = [multi_pull(n, n, str(n % 10) * 40, f"2026-12-05T00:0{n}:00Z")
                for n in (11, 12, 13, 14)]
        runs = [{"id": n, "status": "queued", "event": "workflow_dispatch",
                 "display_title": f"AI review PR #{n}"} for n in (11, 12, 13)]
        selected = reconcile.catch_up_candidates(rows, [], REPO, "main",
                                                 "central-ai-publisher[bot]", runs)
        self.assertEqual([p["number"] for p in selected], [14])


class PerPullReservation(unittest.TestCase):
    """#611: short per-PR reservation without a repository-wide critical section."""

    def hub(self):
        return MultiHub([
            multi_pull(11, 101, "2" * 40, "2026-12-05T00:01:00Z"),
            multi_pull(12, 102, "3" * 40, "2026-12-05T00:02:00Z"),
            multi_pull(13, 103, "4" * 40, "2026-12-05T00:03:00Z"),
            multi_pull(14, 104, "5" * 40, "2026-12-05T00:04:00Z"),
        ])

    def environment(self, hub, number=None, event_name="workflow_dispatch"):
        env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
               "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
               "GITHUB_RUN_ID": "10", "GITHUB_REF": "refs/heads/main",
               "GITHUB_EVENT_NAME": event_name, "REQUIRED_CHECKS": '["CI"]',
               "REVIEW_ROUTER": "adversarial-review.yml", "CENTRAL_SHA": "c" * 40}
        if number is not None:
            env["PR_NUMBER"] = str(number)
        return env

    def run_reserve(self, hub, number):
        with patch.dict(os.environ, self.environment(hub, number)), \
                patch.object(review, "api", side_effect=hub.api), \
                patch.object(review, "pages", side_effect=hub.pages), \
                patch.object(review, "gh", side_effect=hub.gh), \
                patch.object(reconcile.subprocess, "run", return_value=None), \
                patch.object(reconcile, "datetime") as dates, \
                contextlib.redirect_stdout(io.StringIO()):
            dates.now.side_effect = lambda _: hub.now
            reconcile.reserve()

    def test_throttled_reservation_defers_durably_and_resumes_once(self):
        hub = self.hub()
        hub.throttle_runs = 1
        self.run_reserve(hub, 11)
        records = [c for c in hub.comments[11] if "central-ai-throttle" in c["body"]]
        self.assertEqual((hub.dispatches, len(records)), ([], 1))
        # A duplicate wake during the cooldown reads the same record: no new
        # write, no expensive scan and no dispatch.
        hub.throttle_runs = 1
        self.run_reserve(hub, 11)
        self.assertEqual(len([c for c in hub.comments[11]
                              if "central-ai-throttle" in c["body"]]), 1)
        self.assertEqual(hub.dispatches, [])
        # After the recorded retry time the original operation runs exactly once.
        retry = int(re.search(r"retry=(\d+)", records[0]["body"])[1])
        hub.now = datetime.fromtimestamp(retry + 1, tz=timezone.utc)
        hub.throttle_runs = 0
        self.run_reserve(hub, 11)
        self.assertEqual(hub.dispatches, [11])

    def test_throttle_before_identity_is_recoverable_without_a_record(self):
        hub = self.hub()
        with patch.dict(os.environ, self.environment(hub, 11)), \
                patch.object(review, "pr", side_effect=review.RateLimitError("throttled")):
            with patch.object(reconcile, "datetime") as dates:
                dates.now.side_effect = lambda _: hub.now
                reconcile.reserve()  # must not raise
        self.assertEqual(hub.dispatches, [])
        self.assertEqual([c for c in hub.comments[11] if "central-ai-throttle" in c["body"]], [])

    def test_record_throttle_is_idempotent_for_identical_inputs(self):
        hub = self.hub()
        p = hub.pull(11)
        # No reset evidence: the jittered backoff branch must still be idempotent.
        exc = review.RateLimitError("throttled")
        with patch.object(review, "api", side_effect=hub.api), \
                patch.object(review, "pages", side_effect=hub.pages), \
                patch.object(review, "gh", side_effect=hub.gh):
            first = reconcile.record_throttle("repos/" + REPO, p, "c" * 64,
                                              int(hub.now.timestamp()), exc, 0)
            second = reconcile.record_throttle("repos/" + REPO, p, "c" * 64,
                                               int(hub.now.timestamp()), exc, 0)
        records = [c for c in hub.comments[11] if "central-ai-throttle" in c["body"]]
        self.assertEqual((first, second), (first, first))
        self.assertEqual(len(records), 1)

    def test_two_independent_prs_both_reserve_before_either_review_finishes(self):
        hub = self.hub()
        self.run_reserve(hub, 11)
        self.run_reserve(hub, 12)
        # Both queued reviews still exist; neither was waited for.
        self.assertEqual(hub.dispatches, [11, 12])
        self.assertEqual(len([r for r in hub.runs if r["status"] == "queued"]), 2)
        self.assertEqual(hub.sleeps, 0)

    def test_duplicate_wake_consumes_no_second_reservation(self):
        hub = self.hub()
        self.run_reserve(hub, 11)
        self.run_reserve(hub, 11)
        self.assertEqual(hub.dispatches, [11])

    def test_head_move_cannot_publish_an_old_reservation(self):
        hub = self.hub()
        self.run_reserve(hub, 11)
        old = hub.pull(11)["head"]["sha"]
        hub.pull(11)["head"]["sha"] = "9" * 40
        # The earlier review round has ended and its reservation grace has
        # expired; only then may a new head reserve. The fixture clock makes
        # this deterministic rather than dependent on the real date.
        hub.runs[0]["status"] = "completed"
        hub.now += timedelta(seconds=reconcile.GRACE_SECONDS + 1)
        self.run_reserve(hub, 11)
        self.assertEqual(hub.dispatches, [11, 11])
        # Each dispatch is bound to the head it revalidated: the old reservation
        # carries the old head, the new one the live head. review.py refuses a
        # reservation whose expected head is not the current head.
        heads = [next(x.split("=", 1)[1] for x in args if x.startswith("inputs[expected_head]="))
                 for args in hub.dispatch_args]
        self.assertEqual(heads, [old, "9" * 40])

    def test_discovery_is_read_only_and_fair_past_an_active_prefix(self):
        # GitHub's listing is newest-first; the discovery regression must use
        # that order or it passes even when the updated_at ordering is removed.
        hub = MultiHub([
            multi_pull(14, 104, "5" * 40, "2026-12-05T00:04:00Z"),
            multi_pull(13, 103, "4" * 40, "2026-12-05T00:03:00Z"),
            multi_pull(12, 102, "3" * 40, "2026-12-05T00:02:00Z"),
            multi_pull(11, 101, "2" * 40, "2026-12-05T00:01:00Z"),
        ])
        hub.runs = [{"id": 1, "status": "queued", "event": "workflow_dispatch",
                     "display_title": f"AI review PR #{n}"} for n in (11, 12, 13)]
        before = copy.deepcopy(hub.comments)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            output.write_text("")
            env = {**self.environment(hub), "GITHUB_OUTPUT": str(output)}
            with patch.dict(os.environ, env), \
                    patch.object(review, "api", side_effect=hub.api), \
                    patch.object(review, "pages", side_effect=hub.pages), \
                    patch.object(review, "gh", side_effect=hub.gh), \
                    contextlib.redirect_stdout(io.StringIO()):
                reconcile.discover()
            numbers = json.loads(output.read_text().split("prs=", 1)[1])
        # The active prefix is excluded before the bound, so the fourth is seen.
        self.assertEqual(numbers, [14])
        hub.runs = [r for r in hub.runs if r["display_title"] != "AI review PR #11"]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            output.write_text("")
            env = {**self.environment(hub), "GITHUB_OUTPUT": str(output)}
            with patch.dict(os.environ, env), \
                    patch.object(review, "api", side_effect=hub.api), \
                    patch.object(review, "pages", side_effect=hub.pages), \
                    patch.object(review, "gh", side_effect=hub.gh), \
                    contextlib.redirect_stdout(io.StringIO()):
                reconcile.discover()
            numbers = json.loads(output.read_text().split("prs=", 1)[1])
        # A full sweep has no named target, so it must be oldest-first rather
        # than GitHub's newest-first listing order.
        self.assertEqual(numbers, [11, 14])
        self.assertEqual(hub.dispatches, [])
        self.assertEqual(hub.comments, before)


if __name__ == "__main__":
    unittest.main()
