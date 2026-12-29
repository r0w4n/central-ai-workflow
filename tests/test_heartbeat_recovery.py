"""Heartbeat recovery: re-dispatch a dead consumer scheduler, bounded.

Every GitHub boundary (issue lookup, comment reads/writes and workflow
dispatch) is injected, so these tests exercise the real decision and dedupe
logic without a network.
"""
import base64
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import heartbeat_recovery  # noqa: E402
import watchdog  # noqa: E402

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
REPO = "r0w4n/drum-converter"
WF = "central-ai-reconciliation.yml"
ALERT = 42


def at(minutes_ago=0):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def beat(state, minutes_ago=None):
    return {"state": state,
            "age_seconds": None if minutes_ago is None else minutes_ago * 60,
            "threshold_seconds": 5400}


def report(watchdog_state="healthy", reconciler_state="healthy"):
    return {"heartbeat": {"watchdog": beat(watchdog_state),
                          "reconciler": beat(reconciler_state)}}


def bot_comment(cid, body):
    return {"id": cid, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{ALERT}",
            "body": body, "created_at": at(0), "updated_at": at(0),
            "html_url": f"https://github.com/{REPO}/issues/{ALERT}#issuecomment-{cid}"}


class Boundary:
    """Minimal GitHub API double with an ordered call log."""

    def __init__(self, comments=(), runs=(), dispatch_error=None,
                 create=False, write_failures=0, dispatch_visible=True,
                 workflow_sources=None, api_error=None, api_failures=None,
                 reject_inputs=False):
        self.comments = list(comments)
        self.runs = list(runs)
        self.dispatch_error = dispatch_error
        self.write_failures = write_failures
        self.dispatch_visible = dispatch_visible
        self.api_error = api_error
        # ``api_failures`` bounds how often the read fails (None: always).
        self.api_failures = api_failures
        self.reject_inputs = reject_inputs
        self.workflow_sources = {
            WF: "on:\n  workflow_dispatch:\n    inputs:\n      dry_run:\n"
                "        type: boolean\n"}
        if workflow_sources is not None:
            self.workflow_sources = dict(workflow_sources)
        self.issues = ([{"number": ALERT, "title": heartbeat_recovery.ALERT_TITLE,
                         "user": {"login": "github-actions[bot]"}}]
                       if create or comments else [])
        self.calls = []
        self.dispatches = []
        self.dispatch_args = []
        self.closed = False
        self.next_id = 1000

    def pages(self, endpoint):
        self.calls.append(("read", endpoint))
        if "issues?state=open" in endpoint:
            return [list(self.issues)]
        if endpoint.endswith(f"/issues/{ALERT}/comments?per_page=100"):
            return [list(self.comments)]
        if ("/actions/workflows/" in endpoint
                and (endpoint.endswith("/runs?per_page=20")
                     or endpoint.endswith("/runs?status=completed&per_page=20"))):
            return [{"total_count": len(self.runs), "workflow_runs": list(self.runs)}]
        raise AssertionError(endpoint)

    def api(self, endpoint):
        self.calls.append(("read", endpoint))
        if self.api_error and (self.api_failures is None
                               or self.api_failures > 0):
            if self.api_failures is not None:
                self.api_failures -= 1
            raise self.api_error
        prefix = f"repos/{REPO}/actions/workflows/"
        if endpoint.startswith(prefix):
            return {"path": ".github/workflows/" + endpoint[len(prefix):]}
        prefix = f"repos/{REPO}/contents/"
        if endpoint.startswith(prefix):
            workflow = endpoint[len(prefix):].rsplit("/", 1)[-1]
            source = self.workflow_sources.get(
                workflow, "on:\n  workflow_dispatch:\n")
            return {"content": base64.b64encode(source.encode()).decode()}
        raise AssertionError(endpoint)

    def gh(self, endpoint, *args):
        self.calls.append(("write", endpoint, args))
        if endpoint == f"repos/{REPO}/issues":
            self.issues.append({"number": ALERT,
                                "title": heartbeat_recovery.ALERT_TITLE,
                                "user": {"login": "github-actions[bot]"}})
            return json.dumps({"number": ALERT}).encode()
        if endpoint == f"repos/{REPO}/issues/{ALERT}/comments":
            if self.write_failures:
                self.write_failures -= 1
                raise OSError("secondary rate limit")
            body = next(str(arg)[len("body="):] for arg in args
                        if str(arg).startswith("body="))
            self.comments.append(bot_comment(self.next_id, body))
            self.next_id += 1
            return json.dumps({"id": self.next_id - 1}).encode()
        if endpoint == f"repos/{REPO}/issues/{ALERT}":
            self.closed = True
            return b"{}"
        if endpoint.endswith("/dispatches"):
            if self.dispatch_error:
                raise self.dispatch_error
            if self.reject_inputs and any(str(arg).startswith("inputs[")
                                          for arg in args):
                raise OSError('gh: Unexpected inputs provided: ["dry_run"] '
                              '(HTTP 422)')
            self.dispatches.append(endpoint)
            self.dispatch_args.append(args)
            if self.dispatch_visible:
                self.runs.append({"id": 900 + len(self.dispatches),
                                  "status": "queued"})
            return b""
        raise AssertionError((endpoint, args))

    def written(self):
        return [row for row in self.calls if row[0] == "write"]


def recover(boundary, state="missed", now=NOW, **kwargs):
    return heartbeat_recovery.recover(
        report(watchdog_state=state), REPO, boundary.api, boundary.pages,
        boundary.gh, workflows={"watchdog": WF, "reconciler": WF}, now=now,
        verify_attempts=1, verify_delay=0, **kwargs)


class StaleHeartbeat(unittest.TestCase):
    def test_heartbeat_queries_only_completed_runs(self):
        boundary = Boundary()
        watchdog.read_heartbeat(boundary.api, f"repos/{REPO}")
        queries = [endpoint for kind, endpoint in boundary.calls
                   if kind == "read" and "/actions/workflows/" in endpoint]
        self.assertEqual(len(queries), 2)
        for query in queries:
            self.assertIn("status=completed", query)

    def test_missed_heartbeat_dispatches_once_and_records_before_the_post(self):
        boundary = Boundary()
        result = recover(boundary)
        self.assertEqual(result[0]["result"],
                         "dispatched-verified:901")
        self.assertEqual(len(boundary.dispatches), 1)
        writes = boundary.written()
        kinds = [row[1] for row in writes]
        self.assertLess(kinds.index(f"repos/{REPO}/issues/{ALERT}/comments"),
                        kinds.index(f"repos/{REPO}/actions/workflows/{WF}/dispatches"))
        self.assertTrue(any("state=requested" in str(row[2]) for row in writes))
        self.assertIn("ref=main", boundary.dispatch_args[0])
        # The registered sweep defaults workflow_dispatch to a report-only run;
        # recovery must request the applying run or nothing is admitted.
        self.assertIn("inputs[dry_run]=false", boundary.dispatch_args[0])

    def test_repeat_sweep_while_the_dispatch_is_in_flight_is_a_no_op(self):
        boundary = Boundary()
        recover(boundary)
        posts = len(boundary.dispatches)
        again = recover(boundary)
        self.assertEqual(len(boundary.dispatches), posts)
        self.assertEqual(again[0]["result"], "deduplicated-backoff")

    def test_two_components_on_one_workflow_dispatch_once(self):
        boundary = Boundary()
        result = heartbeat_recovery.recover(
            report("missed", "missed"), REPO, boundary.api, boundary.pages, boundary.gh,
            workflows={"watchdog": WF, "reconciler": WF}, now=NOW,
            verify_attempts=1, verify_delay=0)
        self.assertEqual(len(boundary.dispatches), 1)
        self.assertEqual([row["result"] for row in result],
                         ["dispatched-verified:901", "deduplicated-this-run"])

    def test_the_recovery_pass_own_run_is_not_an_in_flight_worker(self):
        # In production the recovery pass runs inside the workflow registered
        # as the heartbeat target, so its own in-progress run is always listed.
        boundary = Boundary(runs=[{"id": 555, "status": "in_progress"}])
        result = recover(boundary, current_run="555")
        self.assertEqual(result[0]["result"], "dispatched-verified:901")
        self.assertEqual(len(boundary.dispatches), 1)

    def test_another_active_run_still_deduplicates(self):
        boundary = Boundary(runs=[{"id": 555, "status": "in_progress"},
                                  {"id": 556, "status": "queued"}])
        result = recover(boundary, current_run="555")
        self.assertEqual(result[0]["result"], "deduplicated-active")
        self.assertEqual(boundary.dispatches, [])

    def test_current_run_defaults_to_the_environment(self):
        boundary = Boundary(runs=[{"id": 555, "status": "in_progress"}])
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "555"}):
            result = recover(boundary)
        self.assertEqual(result[0]["result"], "dispatched-verified:901")

    def test_no_registered_workflow_escalates_with_the_blocker(self):
        boundary = Boundary(create=True)
        result = heartbeat_recovery.recover(
            report("missed"), REPO, boundary.api, boundary.pages, boundary.gh,
            workflows={}, now=NOW)
        self.assertEqual(result[0]["result"], "escalated-no-workflow")
        self.assertIn("no heartbeat workflow", str(boundary.written()[-1][2]))


class DispatchInputs(unittest.TestCase):
    def test_a_target_without_the_input_gets_a_plain_ref_dispatch(self):
        boundary = Boundary(workflow_sources={
            "other.yml": "on:\n  workflow_dispatch:\n"})
        result = heartbeat_recovery.recover(
            report("missed"), REPO, boundary.api, boundary.pages, boundary.gh,
            workflows={"watchdog": "other.yml", "reconciler": "other.yml"},
            now=NOW, verify_attempts=1, verify_delay=0)
        self.assertEqual(result[0]["result"], "dispatched-verified:901")
        self.assertEqual(boundary.dispatch_args[0],
                         ("-X", "POST", "-f", "ref=main"))

    def test_an_unreadable_declaration_still_requests_the_applying_run(self):
        # A plain dispatch would start the registered sweep's report-only
        # default, conclude successfully, and make a silent non-recovery look
        # healthy. Unknown declaration means request the applying run.
        boundary = Boundary(api_error=OSError("gh: rate limit exceeded"))
        with patch.object(heartbeat_recovery.time, "sleep"):
            result = recover(boundary)
        self.assertEqual(result[0]["result"], "dispatched-verified:901")
        self.assertIn("inputs[dry_run]=false", boundary.dispatch_args[0])
        # The declaration read is retried before it is treated as unknown.
        meta_reads = [row[1] for row in boundary.calls
                      if row[0] == "read"
                      and row[1] == f"repos/{REPO}/actions/workflows/{WF}"]
        self.assertGreaterEqual(len(meta_reads), 2)

    def test_a_transient_read_error_is_retried_and_the_input_is_kept(self):
        boundary = Boundary(api_error=OSError("gh: transient"),
                            api_failures=1)
        result = recover(boundary)
        self.assertEqual(result[0]["result"], "dispatched-verified:901")
        self.assertIn("inputs[dry_run]=false", boundary.dispatch_args[0])

    def test_a_target_that_rejects_the_input_is_retried_without_it(self):
        boundary = Boundary(api_error=OSError("gh: rate limit exceeded"),
                            reject_inputs=True)
        with patch.object(heartbeat_recovery.time, "sleep"):
            result = recover(boundary)
        self.assertEqual(result[0]["result"], "dispatched-verified:901")
        self.assertEqual(boundary.dispatch_args[-1],
                         ("-X", "POST", "-f", "ref=main"))
        self.assertEqual(len(boundary.dispatches), 1)

    def test_a_422_that_is_not_about_inputs_still_escalates(self):
        boundary = Boundary(
            api_error=OSError("gh: rate limit exceeded"),
            dispatch_error=OSError("gh: No ref found (HTTP 422)"))
        with patch.object(heartbeat_recovery.time, "sleep"):
            result = recover(boundary)
        self.assertEqual(result[0]["result"], "escalated-permission")


class FreshHeartbeat(unittest.TestCase):
    def test_healthy_heartbeat_never_dispatches(self):
        boundary = Boundary()
        result = recover(boundary, state="healthy")
        self.assertEqual({row["result"] for row in result}, {"healthy"})
        self.assertEqual(boundary.dispatches, [])
        self.assertEqual(boundary.written(), [])

    def test_unknown_heartbeat_is_not_evidence_of_a_dead_scheduler(self):
        boundary = Boundary()
        result = recover(boundary, state="unknown")
        self.assertEqual(result[0]["result"], "unknown")
        self.assertEqual(boundary.dispatches, [])


class BackoffAndBudget(unittest.TestCase):
    def test_failed_dispatch_backs_off_then_retries_within_the_budget(self):
        boundary = Boundary(dispatch_error=OSError("connection reset"))
        first = recover(boundary)
        self.assertEqual(first[0]["result"], "dispatch-failed")
        retry_soon = recover(boundary)
        self.assertEqual(retry_soon[0]["result"], "deduplicated-backoff")
        self.assertEqual(boundary.dispatches, [])
        boundary.dispatch_error = None
        later = recover(boundary, now=NOW + timedelta(minutes=31))
        self.assertEqual(later[0]["result"], "dispatched-verified:901")
        self.assertEqual(len(boundary.dispatches), 1)

    def test_budget_exhaustion_escalates_once_and_stays_deduplicated(self):
        boundary = Boundary(dispatch_error=OSError("connection reset"))
        now = NOW
        for _ in range(3):
            recover(boundary, now=now)
            now += timedelta(minutes=61)
        exhausted = recover(boundary, now=now)
        self.assertEqual(exhausted[0]["result"], "escalated-budget")
        self.assertTrue(any("state=escalated" in str(row[2])
                            for row in boundary.written()))
        repeated = recover(boundary, now=now + timedelta(hours=5))
        self.assertEqual(repeated[0]["result"], "deduplicated-escalated")

    def test_failed_dispatch_leaves_a_durable_outcome_on_the_alert(self):
        boundary = Boundary(dispatch_error=OSError("connection reset"))
        result = recover(boundary)
        self.assertEqual(result[0]["result"], "dispatch-failed")
        record = heartbeat_recovery.parse_records(boundary.comments)["watchdog"]
        self.assertEqual(record["state"], "requested")
        self.assertIn("dispatch failed", record["detail"])

    def test_unverified_dispatch_leaves_a_durable_outcome_on_the_alert(self):
        boundary = Boundary(dispatch_visible=False)
        result = recover(boundary)
        self.assertEqual(result[0]["result"], "dispatched-unverified")
        record = heartbeat_recovery.parse_records(boundary.comments)["watchdog"]
        self.assertIn("dispatch unverified", record["detail"])

    def test_heartbeat_writes_share_the_pass_budget(self):
        boundary = Boundary(comments=[bot_comment(1, "unrelated")])
        result = recover(boundary, max_writes=2)
        self.assertEqual(len(boundary.dispatches), 1)
        self.assertEqual(sum(row.get("writes") or 0 for row in result), 2)
        self.assertEqual(watchdog.driver_budget(result, 3), (1, set()))

    def test_a_failed_record_write_does_not_abort_the_pass(self):
        boundary = Boundary(comments=[bot_comment(1, "unrelated")],
                            write_failures=1)
        result = heartbeat_recovery.recover(
            report("missed", "missed"), REPO, boundary.api, boundary.pages, boundary.gh,
            workflows={"watchdog": WF, "reconciler": "other.yml"}, now=NOW,
            verify_attempts=1, verify_delay=0)
        self.assertEqual(result[0]["result"], "write-failed")
        self.assertEqual(len(boundary.dispatches), 1)
        self.assertIn("other.yml", boundary.dispatches[0])


class PermissionFailure(unittest.TestCase):
    def test_authority_rejection_escalates_naming_the_blocker(self):
        boundary = Boundary(dispatch_error=OSError(
            "gh: Resource not accessible by integration (HTTP 403)"))
        result = recover(boundary)
        self.assertEqual(result[0]["result"], "escalated-permission")
        self.assertIn("403", result[0]["detail"])
        escalated = [row for row in boundary.written()
                     if "state=escalated" in str(row[2])]
        self.assertEqual(len(escalated), 1)
        self.assertIn("403", str(escalated[0][2]))
        again = recover(boundary)
        self.assertEqual(again[0]["result"], "deduplicated-escalated")
        self.assertEqual(len(boundary.dispatches), 0)


class RecoveryClears(unittest.TestCase):
    def test_heartbeat_recovery_records_recovery_and_leaves_closure_to_the_observer(self):
        # The delivery observer is the single owner of closing the rolling
        # heartbeat alert; recovery ends the episode with a durable record.
        requested = bot_comment(7, heartbeat_recovery.record_body(
            "watchdog", WF, "requested", at(40), 1))
        boundary = Boundary(comments=[requested], create=True)
        result = recover(boundary, state="healthy")
        self.assertEqual(result[0]["result"], "recovered")
        self.assertFalse(boundary.closed)
        self.assertTrue(any("state=recovered" in str(row[2])
                            for row in boundary.written()))
        self.assertEqual(boundary.dispatches, [])


class AlertUnavailable(unittest.TestCase):
    """An unreadable alert is reported, never raised out of the pass."""

    def test_unreadable_alert_listing_reports_without_dispatching(self):
        boundary = Boundary()

        def pages(endpoint):
            boundary.calls.append(("read", endpoint))
            raise OSError("gh: rate limit exceeded")

        result = heartbeat_recovery.recover(
            report("missed"), REPO, boundary.api, pages, boundary.gh,
            workflows={"watchdog": WF, "reconciler": WF}, now=NOW)
        self.assertEqual({row["result"] for row in result},
                         {"alert-unavailable"})
        self.assertEqual(boundary.dispatches, [])
        self.assertEqual(boundary.written(), [])

    def test_unreadable_alert_comments_report_without_dispatching(self):
        boundary = Boundary(comments=[bot_comment(1, "unrelated")])

        def pages(endpoint):
            if endpoint.endswith(f"/issues/{ALERT}/comments?per_page=100"):
                boundary.calls.append(("read", endpoint))
                raise ValueError("Expecting value: line 1 column 1")
            return boundary.pages(endpoint)

        result = heartbeat_recovery.recover(
            report("missed"), REPO, boundary.api, pages, boundary.gh,
            workflows={"watchdog": WF, "reconciler": WF}, now=NOW)
        self.assertEqual({row["result"] for row in result},
                         {"alert-unavailable"})
        self.assertEqual(boundary.dispatches, [])
        self.assertEqual(boundary.written(), [])

    def test_confirmed_recovery_survives_an_unreadable_alert(self):
        boundary = Boundary()
        live = {**report("missed"), "repository": REPO, "now": at(0),
                "pull_requests": [], "issues": [], "obligations": [],
                "advisories": [], "unknowns": []}

        def pages(endpoint):
            raise OSError("gh: rate limit exceeded")

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "APPROVED_BASE": "main",
                                     "WATCHDOG_WORKFLOW": WF,
                                     "RECONCILER_WORKFLOW": WF}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=boundary.gh):
            result = watchdog.recover_live(live, "", max_actions=3)
        self.assertTrue(any(row.get("result") == "alert-unavailable"
                            for row in result))
        self.assertEqual(boundary.dispatches, [])


class RecoveryPassWiring(unittest.TestCase):
    def test_confirmed_recovery_runs_the_heartbeat_handler_on_a_miss(self):
        boundary = Boundary()
        live = {**report("missed"), "repository": REPO, "now": at(0),
                "pull_requests": [], "issues": [], "obligations": [],
                "advisories": [], "unknowns": []}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "APPROVED_BASE": "main",
                                     "WATCHDOG_WORKFLOW": WF,
                                     "RECONCILER_WORKFLOW": WF}), \
             patch.object(watchdog.review, "api", side_effect=boundary.api), \
             patch.object(watchdog.review, "pages", side_effect=boundary.pages), \
             patch.object(watchdog.review, "gh", side_effect=boundary.gh):
            result = watchdog.recover_live(live, "", max_actions=3)
        self.assertTrue(any(row.get("component") for row in result))
        self.assertEqual(len(boundary.dispatches), 1)


if __name__ == "__main__":
    unittest.main()
