"""Behavioural tests for the deterministic delivery reporter."""
import importlib.util
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("delivery_report", ROOT / "scripts/delivery-report/report.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)

REPO = "r0w4n/central-ai-workflow"


def args(**values):
    base = dict(repo=REPO, pr=120, stage="implementation", run_id="100",
                attempt="1", workflow="OpenCode AI task", job="implement",
                run_url="https://github.com/r0w4n/central-ai-workflow/actions/runs/100",
                job_url="", workflow_url="", model="opencode-go/subq-savant-1.4-free",
                effort="high", round="1", reason="", next="", now="2026-12-12T10:00:00Z")
    base.update(values)
    return type("Args", (), base)()


def record(stage="implementation", run_id=100, attempt=1, status="started",
           job="", source="explicit", sequence=1, updated="2026-12-12T10:00:00Z",
           reason="", next="", model="", duration=None):
    return {"stage": stage, "status": status, "run_id": run_id, "attempt": attempt,
            "workflow": "OpenCode AI task", "job": job, "source": source,
            "started_at": updated, "completed_at": updated if status in
            ("succeeded", "failed", "cancelled", "skipped") else None,
            "duration": duration, "run_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "job_url": f"https://github.com/{REPO}/actions/runs/{run_id}/job/7" if job else "",
            "model": model, "effort": "high" if model else "", "round": "",
            "reason": reason, "next": next, "updated_at": updated, "sequence": sequence}


def state(*records):
    return {"v": 1, "pr": 120, "records": list(records)}


class MergePolicy(unittest.TestCase):
    def test_same_identity_keeps_higher_status_rank(self):
        rows = report.merge_record([record(status="started", sequence=1)],
                                   record(status="succeeded", sequence=1))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "succeeded")

    def test_newer_sequence_wins_for_terminal_states(self):
        rows = report.merge_record([record(status="succeeded", sequence=1)],
                                   record(status="blocked", sequence=2, reason="budget"))
        self.assertEqual(rows[0]["status"], "blocked")
        self.assertEqual(rows[0]["reason"], "budget")

    def test_explicit_blocker_survives_a_later_successful_run_reconcile(self):
        rows = report.merge_record(
            [record(status="blocked", source="explicit", sequence=1, reason="budget")],
            record(status="succeeded", source="reconcile", sequence=2))
        self.assertEqual(rows[0]["status"], "blocked")
        self.assertEqual(rows[0]["reason"], "budget")

    def test_older_execution_is_stale(self):
        existing = [record(run_id=200, status="succeeded")]
        self.assertTrue(report.is_stale(existing, record(run_id=100, status="failed")))
        self.assertFalse(report.is_stale(existing, record(run_id=200, status="blocked", sequence=2)))
        self.assertFalse(report.is_stale(existing, record(run_id=201, status="started")))

    def test_job_records_do_not_replace_stage_summary(self):
        rows = [record(status="succeeded"),
                record(job="round 1 review", status="failed", run_id=100)]
        latest = report.latest_per_stage(rows)
        self.assertEqual(latest["implementation"]["status"], "succeeded")

    def test_terminal_job_settles_a_started_summary_of_the_same_run(self):
        rows = [record(stage="ci-remediation", run_id=100, status="started"),
                record(stage="ci-remediation", run_id=100, job="Validate and re-export",
                       status="failed", reason="github job conclusion: failure", sequence=2)]
        latest = report.latest_per_stage(rows)
        self.assertEqual(latest["ci-remediation"]["status"], "failed")
        self.assertEqual(latest["ci-remediation"]["job"], "Validate and re-export")
        # A newer retry is not hidden by the older terminal job.
        rows.append(record(stage="ci-remediation", run_id=101, status="started", sequence=3))
        self.assertEqual(report.latest_per_stage(rows)["ci-remediation"]["status"], "started")

    def test_terminal_job_cannot_replace_an_explicit_success(self):
        rows = [record(stage="ci-remediation", run_id=100, status="succeeded"),
                record(stage="ci-remediation", run_id=100, job="late detail", status="failed")]
        self.assertEqual(report.latest_per_stage(rows)["ci-remediation"]["status"], "succeeded")

    def test_prune_is_bounded_and_retains_stage_summaries(self):
        rows = [record(run_id=i, sequence=i) for i in range(1, 500)]
        rows.append(record(run_id=1, status="blocked", stage="merge", sequence=999))
        pruned = report.prune(rows)
        self.assertLessEqual(len(pruned), report.MAX_RECORDS)
        self.assertIn("merge", report.latest_per_stage(pruned))


    def test_same_run_waiting_or_reconciled_success_cannot_clear_blocker(self):
        blocker = record(status="blocked", reason="recovery denied")
        for source, status in (("explicit", "waiting"), ("explicit", "skipped"),
                               ("reconcile", "succeeded"), ("explicit", "failed")):
            with self.subTest(source=source, status=status):
                rows = report.merge_record([blocker], record(
                    source=source, status=status, sequence=2))
                self.assertEqual(report.unresolved_blockers(rows), [blocker])
        rows = report.merge_record([blocker], record(status="succeeded", sequence=3))
        self.assertEqual(report.unresolved_blockers(rows), [])

    def test_resolution_anchor_survives_pruning_during_subsequent_activity(self):
        rows = [record(run_id=1, status="blocked"),
                record(run_id=2, status="succeeded")]
        rows.extend(record(run_id=i, status="waiting") for i in range(3, 400))
        pruned = report.prune(rows)
        self.assertEqual(report.explicit_outcomes(pruned)["implementation"]["run_id"], 2)
        self.assertEqual(report.unresolved_blockers(pruned), [])

    def test_old_unresolved_blocker_survives_pruning_and_state_round_trip(self):
        blocker = record(run_id=1, status="blocked", reason="recovery denied")
        rows = [blocker] + [record(run_id=i, status="waiting") for i in range(2, 400)]
        bounded = report.bounded_state(state(*rows))
        decoded = report.parse_state(report.render(bounded), 120)
        self.assertEqual(report.unresolved_blockers(decoded["records"]), [blocker])

    def test_current_job_records_are_scoped_to_stage_and_run(self):
        rows = [record(stage="implementation", run_id=100, status="succeeded"),
                record(stage="implementation", run_id=90, job="old test", status="failed"),
                record(stage="branch-sync", run_id=90, status="waiting")]
        self.assertFalse(any(row["job"] == "old test" for row in report.current_records(rows)))


class StateFormat(unittest.TestCase):
    def test_round_trip_and_wrong_pr_rejected(self):
        body = report.render(state(record(status="succeeded")))
        parsed = report.parse_state(body, 120)
        self.assertEqual(parsed["pr"], 120)
        self.assertEqual(parsed["records"][0]["status"], "succeeded")
        self.assertIsNone(report.parse_state(body, 121))

    def test_malformed_state_is_rejected_not_trusted(self):
        body = "<!-- central-ai-delivery-status pr=120 -->\n<!-- central-ai-delivery-state v=1 !!! -->"
        self.assertIsNone(report.parse_state(body, 120))
        bad = report.marker(120) + "\n<!-- central-ai-delivery-state v=1 " + \
            report.encode_state({"v": 1, "pr": 120, "records": [{"stage": "x", "status": "nonsense"}]}) + " -->"
        self.assertEqual(report.parse_state(bad, 120)["records"], [])

    def test_render_is_deterministic_for_identical_state(self):
        value = state(record(status="failed", reason="tests failed", next="inspect the job"),
                      record(stage="merge", run_id=101, status="waiting"))
        self.assertEqual(report.render(value), report.render(value))

    def test_encoded_state_fits_a_github_comment(self):
        records = [record(run_id=i, sequence=i, status="succeeded",
                          job=f"job {i}", duration=125,
                          reason="a bounded failure reason") for i in range(1, 161)]
        encoded = report.encode_state(state(*report.prune(records)))
        self.assertLess(len(encoded), 60_000)
        self.assertEqual(report.parse_state(report.marker(120) + "\n<!-- central-ai-delivery-state v=1 " + encoded + " -->", 120)["pr"], 120)

    def test_unresolved_blocker_takes_priority_over_later_branch_sync(self):
        value = state(
            record(status="blocked", reason="automatic continuation rejected",
                   next="inspect authorisation"),
            record(stage="branch-sync", run_id=101, status="waiting"))
        body = report.render(value)
        self.assertIn("**Current:** implementation · blocked", body)
        self.assertIn("**Latest activity:** branch-sync · waiting", body)
        self.assertIn("automatic continuation rejected", body)
        self.assertIn("inspect authorisation", body)
        self.assertIn("actions/runs/100", body)

    def test_retry_and_generic_success_do_not_resolve_explicit_blocker(self):
        blocker = record(status="blocked", reason="recovery denied")
        retry = record(run_id=101, status="started")
        observed_success = record(run_id=102, status="succeeded", source="reconcile")
        body = report.render(state(blocker, retry, observed_success))
        self.assertIn("**Current:** implementation · blocked", body)
        self.assertIn("**Latest activity:** implementation · succeeded", body)
        self.assertIn("recovery denied", body)

    def test_explicit_success_resolves_blocker_and_restores_latest_activity(self):
        body = report.render(state(
            record(status="blocked", reason="old recovery denial"),
            record(run_id=101, status="succeeded"),
            record(stage="branch-sync", run_id=102, status="waiting")))
        self.assertIn("**Current:** branch-sync · waiting", body)
        self.assertNotIn("**Failures, retries and blockers**", body)
        self.assertNotIn("remains unresolved", body)

    def test_failed_stage_is_not_hidden_by_unrelated_waiting(self):
        body = report.render(state(
            record(status="failed", source="reconcile"),
            record(stage="branch-sync", run_id=101, status="waiting")))
        self.assertIn("**Current:** implementation · failed", body)
        self.assertIn("**Latest activity:** branch-sync · waiting", body)

    def test_independent_blockers_are_resolved_independently(self):
        body = report.render(state(
            record(status="blocked", reason="implementation blocker"),
            record(stage="branch-sync", run_id=101, status="blocked", reason="conflict"),
            record(run_id=102, status="succeeded")))
        self.assertIn("**Current:** branch-sync · blocked", body)
        self.assertNotIn("`implementation` blocked (unresolved)", body)
        self.assertIn("`branch-sync` blocked (unresolved): conflict", body)

    def test_render_exposes_required_fields(self):
        value = state(
            record(status="failed", reason="focused validation failed",
                   next="inspect the job", model="opencode-go/subq-savant-1.4-free",
                   duration=125),
            record(stage="merge", run_id=101, status="waiting", reason="awaiting approval"))
        body = report.render(value)
        self.assertIn("https://github.com/r0w4n/central-ai-workflow/actions/runs/100", body)
        self.assertIn("opencode-go/subq-savant-1.4-free#high", body)
        self.assertIn("2m 5s", body)
        self.assertIn("focused validation failed", body)
        self.assertIn("inspect the job", body)
        self.assertIn("awaiting approval", body)
        self.assertIn("<!-- central-ai-delivery-state v=1 ", body)

    def test_partial_execution_failure_is_visible(self):
        value = state(record(status="started", job="", source="reconcile"),
                      record(status="failed", job="round 1 review", source="reconcile",
                             reason="review worker failed"))
        body = report.render(value)
        self.assertIn("round 1 review", body)
        self.assertIn("review worker failed", body)

    def test_explicit_record_is_a_stage_summary(self):
        out = io.StringIO()
        with patch.object(report, "verify_pr", return_value={}), redirect_stdout(out):
            rc = report.main(["start", "--repo", REPO, "--pr", "120",
                              "--stage", "implementation", "--run-id", "100",
                              "--job", "prepare", "--dry-run"])
        self.assertEqual(rc, 0)
        row = json.loads(out.getvalue())
        self.assertEqual(row["job"], "")
        self.assertEqual(row["stage"], "implementation")


class CommentPublication(unittest.TestCase):
    def test_duplicate_event_is_a_no_op(self):
        existing = {"id": 9, "body": report.render(state(record(sequence=1)))}
        with patch.object(report, "load_comment", return_value=existing), \
                patch.object(report, "write_comment") as write:
            rc = report.commit_records(args(), [record(sequence=1)])
        self.assertEqual(rc, 0)
        write.assert_not_called()

    def test_older_execution_cannot_overwrite_newer_comment(self):
        newer = {"id": 9, "body": report.render(state(record(run_id=200, status="succeeded")))}
        with patch.object(report, "load_comment", side_effect=[newer, newer]), \
                patch.object(report, "write_comment") as write:
            rc = report.commit_records(args(), [record(run_id=100, status="failed")])
        self.assertEqual(rc, 0)
        write.assert_not_called()

    def test_concurrent_update_is_merged_before_write(self):
        first = {"id": 9, "body": report.render(state(record(stage="implementation", run_id=100)))}
        concurrent = {"id": 9, "body": report.render(state(
            record(stage="implementation", run_id=100),
            record(stage="merge", run_id=101, status="started")))}
        converged = {"id": 9, "body": report.render(state(
            record(stage="implementation", run_id=100),
            record(stage="merge", run_id=101, status="started"),
            record(stage="independent-review", run_id=102, status="started")))}
        with patch.object(report, "load_comment",
                          side_effect=[first, concurrent, concurrent, converged]), \
                patch.object(report, "write_comment", return_value=9) as write:
            rc = report.commit_records(
                args(), [record(stage="independent-review", run_id=102, status="started")])
        self.assertEqual(rc, 0)
        self.assertEqual(write.call_count, 2)
        body = write.call_args.args[3]
        self.assertIn("merge", body)
        self.assertIn("independent-review", body)

    def test_duplicate_bot_comments_update_only_the_newest(self):
        rows = [{"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "body": report.marker(120)},
                {"id": 2, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "body": report.marker(120)}]
        with patch.object(report, "api_pages", return_value=rows), redirect_stderr(io.StringIO()):
            self.assertEqual(report.load_comment(REPO, 120)["id"], 2)

    def test_untrusted_comment_with_marker_is_ignored(self):
        rows = [{"id": 1, "user": {"login": "someone", "type": "User"},
                 "body": report.marker(120)},
                {"id": 2, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "body": report.marker(120)}]
        with patch.object(report, "api_pages", return_value=rows):
            self.assertEqual(report.load_comment(REPO, 120)["id"], 2)


class AuthoritativeReconciliation(unittest.TestCase):
    def test_job_conclusions_map_to_reportable_states(self):
        options = args()
        run = {"name": "OpenCode AI task"}
        cases = {
            ("completed", "success"): "succeeded",
            ("completed", "failure"): "failed",
            ("completed", "timed_out"): "failed",
            ("completed", "cancelled"): "cancelled",
            ("completed", "skipped"): "skipped",
            ("completed", "action_required"): "waiting",
            ("in_progress", ""): "started",
            ("queued", ""): "queued",
        }
        for (job_status, conclusion), expected in cases.items():
            row = report.job_record(options, {"name": "job", "status": job_status,
                                              "conclusion": conclusion,
                                              "started_at": "2026-12-12T10:00:00Z",
                                              "completed_at": "2026-12-12T10:02:05Z",
                                              "html_url": "https://github.com/x/y/actions/runs/1/job/2"},
                                    run)
            self.assertEqual(row["status"], expected, (job_status, conclusion))
            if expected in ("succeeded", "failed", "cancelled", "skipped"):
                self.assertEqual(row["duration"], 125)
            self.assertEqual(row["job_url"], "https://github.com/x/y/actions/runs/1/job/2")

    def test_reconcile_reads_the_pinned_run_and_jobs(self):
        run = {"id": 100, "name": "OpenCode AI task", "status": "completed",
               "conclusion": "failure", "run_started_at": "2026-12-12T10:00:00Z",
               "updated_at": "2026-12-12T10:05:00Z"}
        jobs = [{"run_id": 100, "name": "A. Authorise", "status": "completed",
                 "conclusion": "success", "started_at": "2026-12-12T10:00:00Z",
                 "completed_at": "2026-12-12T10:01:00Z", "html_url": "https://github.com/x/y/actions/runs/100/job/1"},
                {"run_id": 100, "name": "B. Implement", "status": "completed",
                 "conclusion": "failure", "started_at": "2026-12-12T10:01:00Z",
                 "completed_at": "2026-12-12T10:05:00Z", "html_url": "https://github.com/x/y/actions/runs/100/job/2"},
                {"run_id": 999, "name": "other run", "status": "completed",
                 "conclusion": "success"}]
        captured = {}

        def commit(options, records):
            captured["records"] = records
            return 0

        with patch.object(report, "verify_pr", return_value={}), \
                patch.object(report, "api_json", return_value=run), \
                patch.object(report, "api_pages", return_value=jobs), \
                patch.object(report, "commit_records", side_effect=commit):
            self.assertEqual(report.reconcile(args(run_id="100")), 0)
        rows = captured["records"]
        self.assertTrue(any(r["job"] == "A. Authorise" and r["status"] == "succeeded" for r in rows))
        self.assertTrue(any(r["job"] == "B. Implement" and r["status"] == "failed" for r in rows))
        self.assertFalse(any(r["job"] == "other run" for r in rows))
        self.assertTrue(any(r["job"] == "" and r["status"] == "failed" for r in rows))

    def test_reconcile_requires_a_numeric_run(self):
        with patch.object(report, "verify_pr", return_value={}):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(report.main(["reconcile", "--repo", REPO, "--pr", "120",
                                              "--stage", "implementation", "--run-id", "0"]), 0)


class CurrentSnapshotTests(unittest.TestCase):
    def pr(self, head="a" * 40):
        return {"number": 120, "state": "open", "merged": False,
                "head": {"sha": head, "ref": "ai/issue-120", "repo": {"full_name": REPO}},
                "base": {"sha": "b" * 40, "ref": "main"}}

    def snapshot(self, p=None, checks=None, hold="", recovery=""):
        p = p or self.pr()
        return report.build_snapshot(p, ["Unit", "Browser"], checks or [], REPO,
                                     ("pending", "Review pending"),
                                     ("pending", "Review not current"), hold, recovery)

    def test_exact_head_and_duplicate_check_names_fail_closed(self):
        p = self.pr()
        rows = [{"name": "Unit", "head_sha": p["head"]["sha"],
                 "status": "completed", "conclusion": "success"},
                {"name": "Unit", "head_sha": p["head"]["sha"],
                 "status": "completed", "conclusion": "failure"},
                {"name": "Browser", "head_sha": "c" * 40,
                 "status": "completed", "conclusion": "success"}]
        snapshot = self.snapshot(p, rows)
        self.assertEqual([r["status"] for r in snapshot["checks"]], ["failed", "missing"])
        self.assertEqual(snapshot["ci"], "not-passed")

    def test_running_ci_and_owner_hold_are_distinct_from_blocked(self):
        p = self.pr()
        rows = [{"name": "Unit", "head_sha": p["head"]["sha"], "status": "in_progress"}]
        snapshot = self.snapshot(p, rows)
        body = report.render({**state(record(stage="branch-sync", status="succeeded")),
                              "snapshot": snapshot})
        self.assertIn("**Lifecycle:** Running", body)
        self.assertIn("waiting for CI", body)
        self.assertIn("Last reported Central stage", body)
        self.assertIn("**Lifecycle:** Held", report.render({**state(), "snapshot":
                         self.snapshot(p, rows, hold="Owner hold")}))
        self.assertIn("Recovery recorded", report.render({**state(), "snapshot":
                         self.snapshot(p, rows, recovery="Remediation active")}))

    def test_branch_advance_invalidates_old_evidence(self):
        existing = {"id": 9, "body": report.render({**state(), "snapshot": self.snapshot()})}
        advanced = self.pr("c" * 40)
        captured = {}
        def write(repo, pr, previous, body):
            captured["body"] = body
            return 9
        def load(repo, pr):
            return {"id": 9, "body": captured["body"]} if captured else existing
        with patch.object(report, "verify_pr", return_value=advanced), \
                patch.object(report, "load_comment", side_effect=load), \
                patch.object(report, "write_comment", side_effect=write):
            report.commit_records(args(), [record(stage="branch-sync", status="succeeded")])
        value = report.parse_state(captured["body"], 120)["snapshot"]
        self.assertEqual(value["head"], advanced["head"]["sha"])
        self.assertEqual(value["checks"], [])
        self.assertEqual(value["review"], "unknown")

    def test_late_reconciliation_cannot_replace_current_snapshot(self):
        advanced = self.pr("c" * 40)
        existing = {"id": 9, "body": report.render({**state(), "snapshot": self.snapshot(advanced)})}
        with patch.object(report, "verify_pr", return_value=advanced), \
                patch.object(report, "load_comment", return_value=existing), \
                patch.object(report, "write_comment") as write:
            report.commit_records(args(), [], snapshot=self.snapshot())
            write.assert_not_called()

    def test_identical_snapshot_does_not_churn_comment(self):
        snapshot = self.snapshot()
        existing = {"id": 9, "body": report.render({**state(), "snapshot": snapshot})}
        with patch.object(report, "verify_pr", return_value=self.pr()), \
                patch.object(report, "load_comment", return_value=existing), \
                patch.object(report, "write_comment") as write:
            report.commit_records(args(), [], snapshot={**snapshot, "observed_at": "2026-12-13T01:00:00Z"})
            write.assert_not_called()

    def test_post_merge_stage_publishes_verified_terminal_snapshot(self):
        for merged, lifecycle in ((True, "Merged"), (False, "Closed")):
            p = {**self.pr(), "state": "closed", "merged": merged}
            p["head"]["repo"] = None  # Branch cleanup can precede the hook.
            for stage_name in ("merge", "reconciliation"):
                with self.subTest(stage=stage_name, merged=merged):
                    existing = {"id": 9, "body": report.render(
                        {**state(record(status="blocked")), "snapshot": self.snapshot()})}
                    captured = {}

                    def write(repo, pr, previous, body):
                        captured["body"] = body
                        return 9

                    def load(repo, pr):
                        return {"id": 9, "body": captured["body"]} if captured else existing

                    with patch.object(report, "api_json", return_value=p), \
                            patch.object(report, "load_comment", side_effect=load), \
                            patch.object(report, "write_comment", side_effect=write):
                        rc = report.main(["stage", "--repo", REPO, "--pr", "120",
                                          "--stage", stage_name, "--status", "succeeded",
                                          "--run-id", "101"])
                    self.assertEqual(rc, 0)
                    self.assertIn("**Lifecycle:** " + lifecycle, captured["body"])
                    self.assertEqual(report.parse_state(captured["body"], 120)
                                     ["snapshot"]["pr_state"], lifecycle.lower())

    def test_successful_merge_job_does_not_imply_merged_pr(self):
        p = self.pr()
        with patch.object(report, "api_json", return_value=p), \
                patch.object(report, "publish", return_value=0) as publish, \
                patch.object(report, "commit_records") as commit:
            self.assertEqual(report.main(["stage", "--repo", REPO, "--pr", "120",
                                         "--stage", "merge", "--status", "succeeded",
                                         "--run-id", "101"]), 0)
            publish.assert_called_once()
            commit.assert_not_called()

    def test_merged_snapshot_is_terminal_not_a_historical_blocker(self):
        p = {**self.pr(), "state": "closed", "merged": True}
        body = report.render({**state(record(status="blocked")), "snapshot": self.snapshot(p)})
        self.assertIn("**Lifecycle:** Merged", body)
        self.assertIn("Delivery complete", body)

    def test_failed_cancelled_and_skipped_are_not_passes(self):
        p = self.pr()
        for conclusion in ("failure", "cancelled", "skipped", "action_required", "neutral"):
            with self.subTest(conclusion=conclusion):
                rows = [{"name": name, "head_sha": p["head"]["sha"],
                         "status": "completed", "conclusion": conclusion} for name in ("Unit", "Browser")]
                self.assertNotEqual(self.snapshot(p, rows)["ci"], "passed")


class FailureIsolation(unittest.TestCase):
    def test_api_failure_is_logged_and_does_not_fail(self):
        stderr = io.StringIO()
        with patch.object(report, "verify_pr", return_value={}), \
                patch.object(report, "load_comment", side_effect=RuntimeError("HTTP 503")), \
                redirect_stderr(stderr):
            rc = report.main(["stage", "--repo", REPO, "--pr", "120",
                              "--stage", "implementation", "--status", "failed",
                              "--run-id", "100", "--now", "2026-12-12T10:00:00Z"])
        self.assertEqual(rc, 0)
        self.assertIn("Delivery reporting skipped", stderr.getvalue())

    def test_invalid_status_is_rejected_without_writing(self):
        stderr = io.StringIO()
        with patch.object(report, "verify_pr", return_value={}), \
                patch.object(report, "load_comment") as load, redirect_stderr(stderr):
            rc = report.main(["stage", "--repo", REPO, "--pr", "120",
                              "--stage", "implementation", "--status", "invented",
                              "--run-id", "100"])
        self.assertEqual(rc, 0)
        load.assert_not_called()

    def test_unrelated_pull_request_is_refused(self):
        unrelated = {"number": 999, "state": "open", "merged": False,
                     "head": {"ref": "ai/issue-120", "repo": {"full_name": REPO}}}
        with patch.object(report, "api_json", return_value=unrelated):
            with self.assertRaises(ValueError):
                report.verify_pr(REPO, 120, for_start=True)

    def test_foreign_branch_is_refused(self):
        wrong = {"number": 120, "state": "open", "merged": False,
                 "head": {"ref": "feature/other", "repo": {"full_name": REPO}}}
        with patch.object(report, "api_json", return_value=wrong):
            with self.assertRaises(ValueError):
                report.verify_pr(REPO, 120, for_start=True)


if __name__ == "__main__":
    unittest.main()
