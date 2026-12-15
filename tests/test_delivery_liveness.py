"""Deterministic delivery-liveness invariants and watchdog regressions."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import assessments  # noqa: E402
import liveness  # noqa: E402
import watchdog  # noqa: E402

NOW = datetime(2026, 12, 14, 18, 24, tzinfo=timezone.utc)
REPO = "r0w4n/Rudiment"
HEAD, BASE_TIP = "1" * 40, "2" * 40
FILE = "research/datasets/build_benchmark_manifests.py"
COMMAND_ID = 7700094596


def at(minutes_ago=0):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def comment(cid, body, minutes_ago, login="github-actions[bot]", user_type="Bot", number=260):
    stamp = at(minutes_ago)
    return {"id": cid, "user": {"login": login, "type": user_type},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
            "body": body, "created_at": stamp, "updated_at": stamp,
            "html_url": f"https://github.com/{REPO}/pull/{number}#issuecomment-{cid}"}


def run(rid, minutes_ago, conclusion="failure", status="completed", name="AI review PR #260",
        jobs=(), failure_detail=None, failure_class=None):
    stamp = at(minutes_ago)
    return {"id": rid, "name": name, "status": status, "conclusion": conclusion,
            "created_at": stamp, "updated_at": stamp, "head_sha": HEAD,
            "html_url": f"https://github.com/{REPO}/actions/runs/{rid}",
            "jobs": [{"name": name, "conclusion": conclusion} for name, conclusion in jobs],
            "failure_detail": failure_detail, "failure_class": failure_class}


def pr(number=260, login="dependabot[bot]", user_type="Bot", head_ref="dependabot/npm/x",
       comments=(), runs=(), checks=(), created=600, updated=300, **change):
    return {"number": number, "state": "open", "merged": False, "draft": False,
            "user": {"login": login, "type": user_type},
            "head": {"ref": head_ref, "sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": BASE_TIP, "repo": {"full_name": REPO}},
            "labels": [], "comments": list(comments), "runs": list(runs),
            "checks": list(checks), "created_at": at(created), "updated_at": at(updated),
            **change}


def observation(prs=(), issues=(), heartbeat=None, unknowns=()):
    return {"repository": REPO, "owner": "r0w4n",
            "automation_author": "central-ai-publisher[bot]",
            "approved_base": "main", "base_tip": BASE_TIP, "required_checks": ["browser"],
            "now": at(0), "pull_requests": list(prs), "issues": list(issues),
            "heartbeat": ({"watchdog_last_success": at(5), "reconciler_last_success": at(5)}
                          if heartbeat is None else heartbeat),
            "unknowns": list(unknowns)}


def command(cid=COMMAND_ID, minutes_ago=310, body="/ai review"):
    return comment(cid, body, minutes_ago, login="r0w4n", user_type="User")


def assessment_comments(status, number=260, head=HEAD, base=BASE_TIP):
    row = {"requirement": "Listen to the preview and approve the tom sound",
           "source": "issue #43", "status": status, "evidence": "Owner must listen",
           "correction": "Is the tom acceptable?" if status == "owner_clarification_required" else ""}
    body = assessments.record(
        {"verdict": "pass", "coverage": [FILE], "requirements": [row],
         "findings": [], "limitations": []},
        "7", head, base, "e" * 64, "c" * 40, "d" * 40, {})
    return [comment(7, "<!-- central-ai-advisory-review comment=5 -->\n"
                       "### Independent AI review: pass", 20, number=number),
            comment(8, body, 20, number=number)]


def pr260():
    """Documented snapshot of the hosted #260 evidence (14 Dec 2026)."""
    return pr(
        behind_base=True,
        comments=[command(minutes_ago=310)],
        runs=[run(49294601173, 309,
                  jobs=(("Round 1 - independent review", "skipped"),
                        ("Final report", "failure")),
                  failure_detail="Unexpected PR author", failure_class="policy")],
        checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                 "conclusion": "failure", "started_at": at(240), "updated_at": at(240),
                 "html_url": "https://github.com/r0w4n/Rudiment/actions/runs/49244463524/job/151498878469"}])


def rows(report):
    return {row["id"]: row for row in report["obligations"]}


class ObligationDiscovery(unittest.TestCase):
    def test_260_orphaned_command_is_detected_independently(self):
        report = liveness.audit(observation(prs=[pr260()]))
        found = rows(report)
        command_row = found[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(command_row["state"], "orphaned")
        self.assertIn(command_row["state"], liveness.ACTIONABLE)
        self.assertIn("Unexpected PR author", command_row["blocker"]["detail"])
        self.assertIn("https://github.com/r0w4n/Rudiment/actions/runs/49294601173",
                      command_row["evidence"])
        self.assertFalse(command_row["eligible"])
        self.assertEqual(command_row["owner"], "owner")
        self.assertGreater(command_row["age_seconds"], 5 * 3600)
        self.assertIn("No durable delivery report", command_row["detail"])
        # Distinct blockers stay distinct from the lost review obligation.
        self.assertEqual(found[f"ci:{REPO}:260:browser"]["state"], "orphaned")
        self.assertEqual(found[f"sync:{REPO}:260"]["state"], "stalled")
        self.assertEqual(
            [row["action"] for row in watchdog.recovery_plan(report)
             if row["obligation"] == f"command:{REPO}:260:{COMMAND_ID}"],
            ["acknowledge-terminal-outcome"])

    def test_ai_task_issue_with_a_referenced_open_pr_is_in_flight(self):
        issue = {"number": 221, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(5)}
        linked = pr(number=226, login="r0w4n", user_type="User",
                    body="Part of #221.", created=50, updated=10)
        report = liveness.audit(observation(prs=[linked], issues=[issue]))
        row = rows(report)["issue:r0w4n/Rudiment:221"]
        self.assertEqual(row["state"], "in_flight")
        unlinked = liveness.audit(observation(issues=[issue]))
        self.assertEqual(rows(unlinked)["issue:r0w4n/Rudiment:221"]["state"], "waiting")
        stale = {**issue, "updated_at": at(30)}
        self.assertEqual(rows(liveness.audit(observation(issues=[stale])))[
            "issue:r0w4n/Rudiment:221"]["state"], "stalled")

    def test_owner_assigned_issue_is_a_hold_not_an_obligation(self):
        issue = {"number": 221, "state": "open", "labels": [{"name": "ai-task"}],
                 "assignees": [{"login": "r0w4n"}],
                 "created_at": at(120), "updated_at": at(5)}
        report = liveness.audit(observation(issues=[issue]))
        self.assertNotIn("issue:r0w4n/Rudiment:221", rows(report))
        # A bot assignee is not an owner hold.
        bot = {**issue, "assignees": [{"login": "github-actions[bot]"}]}
        self.assertIn("issue:r0w4n/Rudiment:221",
                      rows(liveness.audit(observation(issues=[bot]))))

    def test_ordinary_unmanaged_work_is_not_an_ai_task(self):
        report = liveness.audit(observation(prs=[pr(login="someone", user_type="User")]))
        self.assertEqual(report["obligations"], [])
        self.assertTrue(report["summary"]["healthy"])
        self.assertEqual(report["summary"]["actionable"], 0)

    def test_closed_or_merged_work_is_completed(self):
        for change in ({"state": "closed"}, {"merged": True}):
            with self.subTest(change=change):
                report = liveness.audit(observation(prs=[pr260() | change]))
                self.assertEqual(rows(report)[f"command:{REPO}:260:{COMMAND_ID}"]["state"],
                                 "completed")

    def test_later_command_supersedes_the_earlier_one(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(1, 60), command(2, 30)], created=90, updated=30)
        report = liveness.audit(observation(prs=[p]))
        self.assertEqual(rows(report)[f"command:{REPO}:260:1"]["state"], "completed")
        self.assertNotIn(f"command:{REPO}:260:1", [r["id"] for r in report["obligations"]
                                                  if r["state"] in liveness.ACTIONABLE])

    def test_duplicate_evidence_projects_one_obligation(self):
        p = pr260()
        p["runs"].append(dict(p["runs"][0]))
        p["comments"].append(dict(command()))
        report = liveness.audit(observation(prs=[p]))
        ids = [row["id"] for row in report["obligations"]]
        self.assertEqual(len(ids), len(set(ids)))
        repeated = liveness.audit(observation(prs=[pr260()]))
        self.assertEqual(json.dumps(report, sort_keys=True),
                         json.dumps(repeated, sort_keys=True))


class LifecycleStates(unittest.TestCase):
    def project(self, p):
        return liveness.audit(observation(prs=[p]))

    def test_unacknowledged_command_has_no_run(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=10)], created=10, updated=10)
        row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "unacknowledged")
        self.assertEqual(row["blocker"]["class"], "unknown")

    def test_acknowledgement_is_independent_of_execution_eligibility(self):
        p = pr(comments=[command(minutes_ago=10)], created=10, updated=10)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "unacknowledged")
        self.assertFalse(row["eligible"])
        self.assertIn("acknowledge", row["next_action"])

    def test_failed_startup_cancelled_and_all_skipped_are_orphaned(self):
        for failed in (run(1, 20, conclusion="startup_failure"),
                       run(1, 20, conclusion="cancelled"),
                       run(1, 20, conclusion="success",
                           jobs=(("review", "skipped"), ("report", "skipped")))):
            with self.subTest(failed=failed["conclusion"]):
                p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
                       comments=[command(minutes_ago=30)],
                       runs=[failed], created=40, updated=20)
                row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
                self.assertEqual(row["state"], "orphaned")

    def test_active_and_queued_runs_are_in_flight(self):
        for status in ("in_progress", "queued"):
            with self.subTest(status=status):
                p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
                       comments=[command(minutes_ago=2)],
                       runs=[run(1, 1, status=status, conclusion=None)],
                       created=3, updated=1)
                row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
                self.assertEqual(row["state"], "in_flight")
                self.assertNotIn(row["state"], liveness.ACTIONABLE)

    def test_repeated_identical_failure_does_not_reset_the_progress_clock(self):
        failed = [run(1, 120, failure_detail="same"), run(2, 90, failure_detail="same"),
                  run(3, 60, failure_detail="same")]
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=130)], runs=failed, created=130, updated=60)
        row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "escalated")
        self.assertGreaterEqual(row["idle_seconds"], 120 * 60)
        self.assertEqual(row["owner"], "owner")

    def test_green_ci_without_review_is_stalled(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               runs=[run(1, 60, conclusion="success")], created=90, updated=60,
               checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                        "conclusion": "success", "updated_at": at(50)}])
        report = self.project(p)
        self.assertEqual(rows(report)[f"pr:{REPO}:260"]["state"], "stalled")
        self.assertEqual(report["summary"]["actionable"], 1)

    def test_expired_claim_without_active_work_is_orphaned(self):
        claim = comment(50, f"<!-- central-ai-chain-recovery run=99 attempt=1 head={HEAD} base={BASE_TIP} -->",
                        60)
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=90), claim],
               runs=[run(99, 70)], created=90, updated=60)
        row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "orphaned")

    def test_stale_delivery_report_without_progress_is_stalled(self):
        delivery = comment(60, "<!-- central-ai-delivery-status pr=260 -->\n"
                               "### Central AI delivery status", 30)
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=40), delivery],
               runs=[run(1, 30, conclusion="success")], created=40, updated=30)
        row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "stalled")
        self.assertGreater(row["idle_seconds"], 15 * 60)

    def test_unresolved_stall_surfaces_to_the_owner(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=90)],
               runs=[run(1, 80, conclusion="success")], created=90, updated=80)
        row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "escalated")
        self.assertEqual(row["owner"], "owner")

    def test_review_invalidation_without_a_current_assessment_is_stalled(self):
        claim = comment(70, "<!-- central-ai-advisory-review comment=5 -->\n"
                            "### Independent AI review: pass", 25)
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=40), claim], created=40, updated=25)
        row = rows(self.project(p))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "stalled")


class IdentityAndEvidence(unittest.TestCase):
    def test_unknown_outcome_state_is_not_completed(self):
        obligation_id = f"command:{REPO}:260:1"
        outcome = comment(90, f"<!-- central-ai-obligation-outcome obligation={obligation_id} "
                              "state=weird -->", 20)
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(1, 30), outcome], created=40, updated=20)
        report = liveness.audit(observation(prs=[p]))
        row = rows(report)[obligation_id]
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["owner"], "owner")
        self.assertTrue(report["summary"]["degraded"])
        self.assertFalse(report["summary"]["healthy"])
        self.assertIn(obligation_id, liveness.render_markdown(report))

    def test_escalation_is_obligation_scoped(self):
        other = comment(90, f"<!-- central-ai-obligation-escalated "
                            f"obligation=command:{REPO}:260:999 -->", 20)
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(1, 40), other], runs=[run(5, 20, conclusion="success")],
               created=40, updated=20)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:1"]
        self.assertEqual(row["state"], "stalled")

    def test_edited_command_is_visible_but_not_executed(self):
        edited = {**command(minutes_ago=10), "updated_at": at(2)}
        p = pr(comments=[edited], created=10, updated=2)
        report = liveness.audit(observation(prs=[p]))
        row = rows(report)[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["owner"], "owner")
        self.assertIn("edited", row["blocker"]["detail"])
        self.assertTrue(report["summary"]["degraded"])
        self.assertFalse(report["summary"]["healthy"])

    def test_stale_assessment_cannot_hold_the_current_snapshot(self):
        stale = assessment_comments("manual_required", head="9" * 40)
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=40)] + stale, created=40, updated=30)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertNotEqual(row["state"], "held")

    def test_human_review_veto_is_collected_not_fixture_only(self):
        review_row = {"id": 9, "state": "CHANGES_REQUESTED",
                      "user": {"login": "r0w4n", "type": "User"}}
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=30)], reviews=[review_row], created=40, updated=30)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "held")

    def test_generic_failure_detail_comes_from_jobs(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=20)],
               runs=[run(1, 10, jobs=(("review", "failure"),))], created=20, updated=10)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["blocker"]["detail"], "Failed jobs: review")

    def test_missing_and_skipped_required_checks_are_obligations(self):
        base = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
                  comments=[command(minutes_ago=40)], created=40, updated=30)
        missing = rows(liveness.audit(observation(prs=[base])))[f"ci:{REPO}:260:browser"]
        self.assertEqual(missing["state"], "stalled")
        skipped = rows(liveness.audit(observation(prs=[base | {"checks": [
            {"name": "browser", "head_sha": HEAD, "status": "completed",
             "conclusion": "skipped", "updated_at": at(20)}]}])))[f"ci:{REPO}:260:browser"]
        self.assertEqual(skipped["state"], "orphaned")

    def test_failed_or_stale_remediation_does_not_suppress_ci_failure(self):
        failed = comment(70, f"<!-- central-ai-remediation pr=260 episode={'1' * 40} "
                             f"attempt=1 max=3 status=failed run=5 head={HEAD} -->", 70)
        check = [{"name": "browser", "head_sha": HEAD, "status": "completed",
                  "conclusion": "failure", "updated_at": at(60)}]
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=40), failed], checks=check, created=90, updated=60)
        self.assertEqual(rows(liveness.audit(observation(prs=[p])))[
            f"ci:{REPO}:260:browser"]["state"], "orphaned")
        active = {**failed, "body": failed["body"].replace("status=failed", "status=in_progress"),
                  "updated_at": at(5)}
        p["comments"] = [command(minutes_ago=40), active]
        self.assertEqual(rows(liveness.audit(observation(prs=[p])))[
            f"ci:{REPO}:260:browser"]["state"], "in_flight")

    def test_fork_pr_cannot_mask_an_ai_task_issue(self):
        issue = {"number": 221, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(5)}
        fork = pr(number=300, head_ref="ai/issue-221", login="central-ai-publisher[bot]",
                  created=30, updated=10)
        fork["head"]["repo"] = {"full_name": "someone/fork"}
        report = liveness.audit(observation(prs=[fork], issues=[issue]))
        self.assertEqual(rows(report)["issue:r0w4n/Rudiment:221"]["state"], "waiting")


class IntentionalHolds(unittest.TestCase):
    def assert_held(self, p):
        report = liveness.audit(observation(prs=[p]))
        command_row = rows(report)[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(command_row["state"], "held")
        self.assertNotIn(command_row["state"], liveness.ACTIONABLE)
        self.assertEqual(command_row["owner"], "owner")

    def base(self, **change):
        row = {"head_ref": "ai/issue-362", "login": "central-ai-publisher[bot]",
               "comments": [command(minutes_ago=30)], "created": 40, "updated": 30}
        row.update(change)
        return pr(**row)

    def test_draft_merge_hold_and_human_veto(self):
        self.assert_held(self.base(draft=True))
        self.assert_held(self.base(labels=[{"name": "ai-no-merge"}]))
        self.assert_held(self.base(human_veto=True))

    def test_manual_acceptance_and_owner_clarification(self):
        for status in ("manual_required", "owner_clarification_required"):
            with self.subTest(status=status):
                self.assert_held(self.base(comments=[command(minutes_ago=30)]
                                           + assessment_comments(status)))


class DegradedObservations(unittest.TestCase):
    def test_partial_observation_is_never_a_healthy_backlog(self):
        report = liveness.audit(observation(unknowns=["comments unavailable for PR #260"]))
        self.assertTrue(report["summary"]["degraded"])
        self.assertFalse(report["summary"]["healthy"])
        self.assertIn("comments unavailable for PR #260", report["unknowns"])

    def test_missing_pr_fields_are_tolerated_as_unknown(self):
        p = {"number": 260, "state": "open", "merged": False}
        report = liveness.audit(observation(prs=[p]))
        self.assertIsInstance(report["obligations"], list)
        self.assertTrue(report["summary"]["degraded"])
        self.assertFalse(report["summary"]["healthy"])
        self.assertTrue(any("PR observation 0 is missing" in row for row in report["unknowns"]))

    def test_replayed_observation_requires_now(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "obs.json")
            path.write_text(json.dumps({"repository": REPO}))
            with self.assertRaisesRegex(ValueError, "must include now"):
                watchdog.main(["audit", "--input", str(path)])

    def test_flatten_pages_handles_pagination_and_empty_pages(self):
        self.assertEqual(watchdog.flatten_pages([[{"a": 1}], None, [{"b": 2}], []]),
                         [{"a": 1}, {"b": 2}])
        self.assertEqual(watchdog.workflow_jobs(
            [{"total_count": 2, "jobs": [{"name": "a"}]}, {"total_count": 2, "jobs": [{"name": "b"}]}]),
            [{"name": "a"}, {"name": "b"}])


class Heartbeats(unittest.TestCase):
    def test_missed_and_healthy_heartbeats(self):
        report = liveness.audit(observation(heartbeat={
            "watchdog_last_success": at(120), "reconciler_last_success": at(5)}))
        self.assertEqual(report["heartbeat"]["watchdog"]["state"], "missed")
        self.assertEqual(report["heartbeat"]["reconciler"]["state"], "healthy")
        self.assertTrue(report["summary"]["degraded"])
        # The watchdog cadence is slower than the reconciler, so it has its
        # own threshold rather than sharing the 20-minute reconciler one.
        healthy = liveness.audit(observation(heartbeat={
            "watchdog_last_success": at(80), "reconciler_last_success": at(5)}))
        self.assertEqual(healthy["heartbeat"]["watchdog"]["state"], "healthy")
        self.assertEqual(healthy["heartbeat"]["watchdog"]["threshold_seconds"], 90 * 60)

    def test_unknown_heartbeat_is_not_health(self):
        report = liveness.audit(observation(heartbeat={}))
        self.assertEqual(report["heartbeat"]["watchdog"]["state"], "unknown")
        self.assertIn("watchdog heartbeat unavailable", report["unknowns"])

    def test_self_check_exit_codes(self):
        def check(heartbeat, extra=()):
            with tempfile.TemporaryDirectory() as root:
                path = Path(root, "obs.json")
                path.write_text(json.dumps(observation(heartbeat=heartbeat)))
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    return watchdog.main(["self-check", "--input", str(path), *extra])

        self.assertEqual(check({"watchdog_last_success": at(120),
                                 "reconciler_last_success": at(5)}), 1)
        self.assertEqual(check({}), 2)
        self.assertEqual(check({}, ("--allow-unknown",)), 0)
        self.assertEqual(check({"watchdog_last_success": at(5),
                                 "reconciler_last_success": at(5)}), 0)


class Collector(unittest.TestCase):
    def test_collect_assembles_authoritative_reads_and_degrades(self):
        env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "OWNER": "r0w4n",
               "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
               "REQUIRED_CHECKS": '["browser"]'}
        pulls = [pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
                    comments=[command(minutes_ago=10)], created=20, updated=10)]

        def api(endpoint):
            if endpoint.endswith("/git/ref/heads/main"):
                return {"object": {"sha": BASE_TIP}}
            if endpoint.endswith("/issues/43"):
                return {"number": 43, "labels": [], "state": "open"}
            if endpoint.endswith("/issues/362"):
                return {"number": 362, "labels": [], "state": "open"}
            if "/actions/runs?" in endpoint:
                row = {k: v for k, v in run(5, 8, conclusion="success").items() if k != "jobs"}
                return {"total_count": 1, "workflow_runs": [row]}
            if "/commits/" in endpoint:
                return {"commit": {"committer": {"date": at(20)}}}
            if "/actions/workflows/" in endpoint:
                return {"workflow_runs": []}
            raise AssertionError(endpoint)

        def pages(endpoint):
            if "/pulls?state=open" in endpoint:
                return [pulls]
            if "/issues/260/comments" in endpoint:
                return [[command(minutes_ago=10)]]
            if "/check-runs" in endpoint:
                raise ValueError("checks unavailable")
            if "/actions/runs/5/jobs" in endpoint:
                return [{"total_count": 1,
                         "jobs": [{"name": "review", "conclusion": "skipped"}]}]
            if "/pulls/260/reviews" in endpoint:
                return [[{"id": 9, "state": "APPROVED", "user": {"login": "r0w4n", "type": "User"}}]]
            if "/actions/workflows/" in endpoint:
                return [[]]
            if "/issues?labels=ai-task" in endpoint:
                return [[{"number": 43, "state": "open", "labels": [{"name": "ai-task"}]}]]
            raise AssertionError(endpoint)

        with patch.dict(os.environ, env):
            observed = watchdog.collect(api=api, pages=pages, limit=10)
        self.assertEqual(observed["repository"], REPO)
        self.assertEqual(observed["base_tip"], BASE_TIP)
        self.assertEqual(observed["issues"][0]["number"], 43)
        self.assertEqual(observed["pull_requests"][0]["runs"][0]["id"], 5)
        self.assertEqual(observed["pull_requests"][0]["runs"][0]["jobs"][0]["conclusion"],
                         "skipped")
        self.assertEqual(observed["pull_requests"][0]["reviews"][0]["state"], "APPROVED")
        self.assertTrue(liveness.run_skipped(observed["pull_requests"][0]["runs"][0]))
        self.assertTrue(liveness.run_failed(observed["pull_requests"][0]["runs"][0]))
        self.assertIn("check runs unavailable for PR #260", observed["unknowns"])
        report = liveness.audit(observed)
        self.assertTrue(report["summary"]["degraded"])
        self.assertFalse(report["summary"]["healthy"])


class Recovery(unittest.TestCase):
    def test_recovery_writes_once_and_is_idempotent(self):
        report = liveness.audit(observation(prs=[pr260()]))
        comments = []

        def write(row, body):
            comments.append(comment(1000 + len(comments), body, 0))

        plan = watchdog.recovery_plan(report)
        self.assertEqual(len(plan), 3)
        self.assertEqual(len(watchdog.execute_recovery(plan, lambda row: comments, write)), 3)
        self.assertEqual(watchdog.execute_recovery(plan, lambda row: comments, write), [])
        self.assertEqual(len(comments), 3)

    def test_recovery_is_capped(self):
        report = liveness.audit(observation(prs=[pr260()]))
        done = watchdog.execute_recovery(watchdog.recovery_plan(report), lambda row: [],
                                         lambda row, body: None, max_actions=1)
        self.assertEqual(len(done), 1)

    def test_recovery_dispatch_is_deduplicated(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=30)],
               runs=[run(1, 20, jobs=(("review", "failure"),))], created=40, updated=20)
        report = liveness.audit(observation(prs=[p]))
        plan = [row for row in watchdog.recovery_plan(report)
                if row["action"] == "reconcile-existing-recovery"]
        self.assertTrue(plan)
        runs, dispatched = [], []

        def dispatch(row):
            if any(r["status"] in liveness.ACTIVE_RUN for r in runs):
                return "deduplicated-active"
            dispatched.append(row["obligation"])
            runs.append({"status": "queued"})
            return "dispatched"

        def execute():
            return watchdog.execute_recovery(plan, lambda row: [], lambda row, body: None,
                                             dispatch)[0]["result"]

        self.assertEqual(execute(), "dispatched")
        self.assertEqual(execute(), "deduplicated-active")
        self.assertEqual(execute(), "deduplicated-active")
        self.assertEqual(len(dispatched), 1)

    def test_recover_requires_live_observations_and_confirmation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "obs.json")
            path.write_text(json.dumps(observation()))
            with self.assertRaisesRegex(ValueError, "live observations"):
                watchdog.main(["recover", "--input", str(path), "--confirm"])
        with patch.object(watchdog, "collect", return_value=observation()), \
             patch.object(watchdog, "recover_live", return_value=[]) as recover:
            with contextlib.redirect_stdout(io.StringIO()):
                watchdog.main(["recover"])
                recover.assert_not_called()
                watchdog.main(["recover", "--confirm"])
                recover.assert_called_once()

    def test_audit_has_no_write_path(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "obs.json")
            path.write_text(json.dumps(observation(prs=[pr260()])))
            with patch.object(watchdog.review, "gh") as write, \
                 contextlib.redirect_stdout(io.StringIO()):
                watchdog.main(["audit", "--input", str(path)])
            write.assert_not_called()


class Aggregation(unittest.TestCase):
    @staticmethod
    def report(repository, obligations=(), unknowns=(), heartbeat=None):
        actionable = sum(1 for state in obligations if state in liveness.ACTIONABLE)
        return {"schema": 1, "repository": repository, "generated_at": at(0),
                "summary": {"obligations": len(obligations), "actionable": actionable,
                            "degraded": bool(unknowns), "healthy": not obligations and not unknowns},
                "heartbeat": heartbeat or {"watchdog": {"state": "healthy"},
                                           "reconciler": {"state": "healthy"}},
                "obligations": [{"id": f"{repository}:{index}", "repository": repository,
                                 "state": state} for index, state in enumerate(obligations)],
                "unknowns": list(unknowns)}

    def test_registry_aggregates_and_keeps_missing_reports_visible(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "a.json").write_text(json.dumps(self.report("r0w4n/a", ["orphaned"])))
            Path(root, "b.json").write_text(json.dumps(self.report("r0w4n/b", unknowns=["rate limited"])))
            registry = {"consumers": [{"repository": "r0w4n/a", "report": "a.json"},
                                      {"repository": "r0w4n/b", "report": "b.json"},
                                      {"repository": "r0w4n/c", "report": "missing.json"}]}
            merged = watchdog.aggregate_reports(watchdog.load_registry(registry, root))
        self.assertEqual(merged["summary"]["repositories"], 3)
        self.assertEqual(merged["summary"]["healthy"], 0)
        self.assertEqual(sorted(merged["summary"]["degraded"]), ["r0w4n/b", "r0w4n/c"])
        self.assertEqual(merged["summary"]["actionable"], 1)
        self.assertTrue(any(row["repository"] == "r0w4n/c" and row["unknown"] == "report unavailable"
                            for row in merged["unknowns"]))
        self.assertIn("Cross-consumer delivery liveness",
                      watchdog.render_aggregate_markdown(merged))

    def test_registry_rejects_duplicates_and_invalid_entries(self):
        for registry in (
                {"consumers": [{"repository": "r0w4n/a", "report": "a.json"},
                               {"repository": "r0w4n/a", "report": "b.json"}]},
                {"consumers": [{"repository": "bad", "report": "a.json"}]},
                {"consumers": [{"repository": "r0w4n/a", "report": ""}]},
                {"consumers": ["not-an-object"]},
                {}):
            with self.subTest(registry=registry), self.assertRaises(ValueError):
                watchdog.load_registry(registry)

    def test_mismatched_report_repository_is_unknown(self):
        merged = watchdog.aggregate_reports(
            [{"repository": "r0w4n/a", "report": self.report("r0w4n/z")}])
        self.assertTrue(any("report belongs to r0w4n/z" in row["unknown"]
                            for row in merged["unknowns"]))

    def test_heartbeat_only_collection_is_bounded(self):
        calls = []

        def api(endpoint):
            calls.append(endpoint)
            if "delivery-watchdog" in endpoint:
                return {"workflow_runs": [{"updated_at": at(5)}]}
            if "reconcile-review" in endpoint:
                return {"workflow_runs": []}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertEqual(len(calls), 2)
        self.assertEqual(beat["watchdog_last_success"], at(5))
        self.assertIsNone(beat["reconciler_last_success"])


class RecoveryHardening(unittest.TestCase):
    def test_obligation_ids_with_spaces_round_trip(self):
        marker = ("<!-- central-ai-obligation-outcome "
                  "obligation=ci:r0w4n/Rudiment:260:Build / test (ubuntu-latest) state=escalated -->")
        match = liveness.OUTCOME.match(marker)
        self.assertIsNotNone(match)
        self.assertEqual(match[1], "ci:r0w4n/Rudiment:260:Build / test (ubuntu-latest)")
        self.assertTrue(watchdog.existing_outcome(
            [comment(1, marker, 0)], "ci:r0w4n/Rudiment:260:Build / test (ubuntu-latest)"))

    def test_untrusted_outcome_cannot_suppress_recovery(self):
        report = liveness.audit(observation(prs=[pr260()]))
        forged = comment(500, f"<!-- central-ai-obligation-outcome "
                              f"obligation=command:{REPO}:260:{COMMAND_ID} state=escalated -->",
                         0, login="attacker", user_type="User")
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", return_value=[[forged]]), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(report)
        self.assertIn(f"command:{REPO}:260:{COMMAND_ID}",
                      [row["obligation"] for row in result if row["result"].startswith("wrote")])
        write.assert_called()

    def test_failed_write_is_reported_without_aborting_the_rest(self):
        report = liveness.audit(observation(prs=[pr260()]))
        calls = []

        def write(row, body):
            calls.append(row["obligation"])
            if len(calls) == 1:
                raise OSError("rate limited")

        done = watchdog.execute_recovery(watchdog.recovery_plan(report), lambda row: [], write)
        self.assertEqual(len(done), 3)
        self.assertTrue(done[0]["result"].startswith("failed:"))
        self.assertEqual(len(calls), 3)

    def test_dispatch_uses_a_validated_workflow_name(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=30)],
               runs=[run(1, 20, jobs=(("review", "failure"),))], created=40, updated=20)
        report = liveness.audit(observation(prs=[p]))

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[]]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh",
                          return_value=json.dumps({"id": 1}).encode()) as write:
            watchdog.recover_live(report, "reconcile-review.yml")
        dispatched = [call for call in write.call_args_list if "dispatches" in call.args[0]]
        self.assertEqual(len(dispatched), 1)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(report, "../../evil.yml")
        self.assertEqual([call for call in write.call_args_list if "dispatches" in call.args[0]], [])
        self.assertTrue(any(row["result"].startswith("failed:") for row in result))

    def test_nonterminal_acknowledgement_does_not_block_terminal_outcome(self):
        acknowledged = "<!-- central-ai-obligation-outcome obligation=x state=acknowledged -->"
        escalated = "<!-- central-ai-obligation-outcome obligation=x state=escalated -->"
        self.assertFalse(watchdog.existing_outcome([comment(1, acknowledged, 0)], "x", "escalated"))
        self.assertFalse(watchdog.existing_outcome([comment(1, acknowledged, 0)], "x"))
        self.assertTrue(watchdog.existing_outcome([comment(1, escalated, 0)], "x", "rejected"))
        self.assertTrue(watchdog.existing_outcome([comment(1, escalated, 0)], "x"))

    def test_comment_read_failure_is_per_obligation(self):
        report = liveness.audit(observation(prs=[pr260()]))
        seen, written = [], []

        def read(row):
            seen.append(row["obligation"])
            if len(seen) == 1:
                raise OSError("rate limited")
            return []

        done = watchdog.execute_recovery(
            watchdog.recovery_plan(report), read,
            lambda row, body: written.append(row["obligation"]))
        self.assertEqual(len(done), 3)
        self.assertTrue(done[0]["result"].startswith("failed:"))
        self.assertEqual(len(written), 2)

    def test_durable_escalation_keeps_ineligibility(self):
        marker = comment(90, f"<!-- central-ai-obligation-escalated "
                             f"obligation=command:{REPO}:260:{COMMAND_ID} -->", 20)
        p = pr(comments=[command(minutes_ago=40), marker], created=40, updated=20)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "escalated")
        self.assertFalse(row["eligible"])

    def test_every_obligation_kind_has_an_explicit_route(self):
        automation = pr(number=362, head_ref="ai/issue-362",
                        login="central-ai-publisher[bot]", comments=[],
                        runs=[run(1, 80, conclusion="success")], created=90, updated=80)
        issue = {"number": 43, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(60), "updated_at": at(60)}
        report = liveness.audit(observation(prs=[pr260(), automation], issues=[issue]))
        planned = {row["kind"]: row["action"] for row in watchdog.recovery_plan(report)}
        self.assertEqual(planned, {
            "command": "acknowledge-terminal-outcome",
            "pr": "reconcile-existing-recovery",
            "ci": "ci-remediation",
            "sync": "sync-existing-recovery",
            "issue": "escalate-issue-admission"})
        self.assertEqual(watchdog.route_action({"kind": "other", "eligible": True}),
                         "escalate")

    def test_per_kind_dispatch_uses_its_authorised_workflow(self):
        automation = pr(number=362, head_ref="ai/issue-362",
                        login="central-ai-publisher[bot]", comments=[],
                        runs=[run(1, 80, conclusion="success")], created=90, updated=80)
        report = liveness.audit(observation(prs=[pr260(), automation]))
        requested, written = [], []

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[]]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if endpoint.endswith("/comments"):
                written.append(next(arg[5:] for arg in args if arg.startswith("body=")))
                return json.dumps({"id": 500 + len(written)}).encode()
            if endpoint.endswith("/dispatches"):
                requested.append(endpoint)
                return
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh):
            watchdog.recover_live(report, max_actions=10, dispatch_workflows={
                "pr": "reconcile-review.yml", "ci": "ci-remediation.yml",
                "sync": "sync-ready-prs.yml"})
        self.assertEqual(sorted(endpoint.split("/actions/workflows/")[1].split("/")[0]
                                for endpoint in requested),
                         ["ci-remediation.yml", "reconcile-review.yml", "sync-ready-prs.yml"])

    def test_surface_escalation_is_planned_with_its_blocker(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=90)],
               runs=[run(1, 80, conclusion="success")], created=90, updated=80)
        report = liveness.audit(observation(prs=[p]))
        rows_plan = [row for row in watchdog.recovery_plan(report)
                     if row["obligation"] == f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(rows_plan[0]["action"], "reconcile-existing-recovery")
        self.assertIn("surface threshold", rows_plan[0]["blocker"]["detail"])
        body = watchdog.outcome_body(rows_plan[0], "escalated")
        self.assertIn("surface threshold", body)


class DurableDispatch(unittest.TestCase):
    """Dispatch intent survives restarts and stays bounded; a run is not recovery."""

    OBLIGATION = f"command:{REPO}:260:{COMMAND_ID}"

    @staticmethod
    def recent(minutes_ago=0):
        return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
                ).isoformat().replace("+00:00", "Z")

    def intent(self, attempt, minutes_ago):
        stamp = self.recent(minutes_ago)
        return {"id": 500 + attempt, "user": {"login": "github-actions[bot]", "type": "Bot"},
                "issue_url": f"https://api.github.com/repos/{REPO}/issues/260",
                "body": f"<!-- central-ai-obligation-dispatch obligation={self.OBLIGATION} "
                        f"workflow=reconcile-review.yml attempt={attempt} -->",
                "created_at": stamp, "updated_at": stamp,
                "html_url": f"https://github.com/{REPO}/pull/260#issuecomment-{500 + attempt}"}

    def report(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=30)],
               runs=[run(1, 20, jobs=(("review", "failure"),))], created=40, updated=20)
        return liveness.audit(observation(prs=[p]))

    def live(self, comments, runs, dispatch_fails=False, dispatch_error="ambiguous response",
             write_error=None):
        posted = []

        def pages(endpoint):
            if "/comments" in endpoint:
                return [list(comments)]
            if "/runs?" in endpoint:
                return [{"workflow_runs": list(runs)}]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if endpoint.endswith("/comments"):
                if write_error:
                    raise OSError(write_error)
                body = next(arg[5:] for arg in args if arg.startswith("body="))
                posted.append(body)
                stamp = self.recent()
                created = 1000 + len(comments)
                comments.append({"id": created,
                                 "user": {"login": "github-actions[bot]", "type": "Bot"},
                                 "issue_url": f"https://api.github.com/repos/{REPO}/issues/260",
                                 "body": body, "created_at": stamp, "updated_at": stamp,
                                 "html_url": "https://github.com/comment"})
                return json.dumps({"id": created}).encode()
            if endpoint.endswith("/dispatches"):
                posted.append("dispatch")
                if dispatch_fails:
                    raise OSError(dispatch_error)
                return
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh):
            return watchdog.recover_live(self.report(), "reconcile-review.yml"), posted

    def outcomes(self, result):
        return [row["result"] for row in result if row["obligation"] == self.OBLIGATION]

    def target_intents(self, posted):
        return [body for body in posted if isinstance(body, str)
                and "central-ai-obligation-dispatch" in body
                and f"obligation={self.OBLIGATION} " in body]

    def test_restart_reuses_durable_intent_instead_of_dispatching_again(self):
        comments, runs = [], []
        first, _ = self.live(comments, runs)
        self.assertEqual(self.outcomes(first), ["dispatched-attempt-1"])
        second, posted = self.live(comments, runs)
        self.assertEqual(self.outcomes(second), ["deduplicated-pending"])
        self.assertEqual(self.target_intents(posted), [])

    def test_lost_dispatch_is_retried_after_grace_and_then_bounded(self):
        result, posted = self.live([self.intent(1, 30)], [])
        self.assertEqual(self.outcomes(result), ["dispatched-attempt-2"])
        self.assertIn("dispatch", posted)
        result, posted = self.live([self.intent(3, 30)], [])
        self.assertEqual(self.outcomes(result), ["dispatch-exhausted"])
        self.assertEqual(self.target_intents(posted), [])

    def test_a_delivered_run_is_observed_not_claimed_as_recovery(self):
        delivered = {"id": 77, "status": "completed", "created_at": self.recent(1)}
        result, posted = self.live([self.intent(1, 2)], [delivered])
        self.assertEqual(self.outcomes(result), ["dispatch-observed"])
        self.assertEqual(self.target_intents(posted), [])

    def test_uncertain_write_is_not_repeated_within_grace(self):
        comments, runs = [], []
        result, _ = self.live(comments, runs, dispatch_fails=True)
        self.assertTrue(self.outcomes(result)[0].startswith("failed:"))
        restart, posted = self.live(comments, runs)
        self.assertEqual(self.outcomes(restart), ["deduplicated-pending"])
        self.assertEqual(self.target_intents(posted), [])

    def test_exhausted_dispatch_leaves_a_durable_escalation(self):
        result, posted = self.live([self.intent(3, 30)], [])
        self.assertEqual(self.outcomes(result), ["dispatch-exhausted"])
        self.assertTrue(any("central-ai-obligation-outcome" in body
                            and "state=escalated" in body for body in posted))

    def test_cancelled_delivered_run_is_observed_and_then_retried(self):
        cancelled = {"id": 77, "status": "completed", "conclusion": "cancelled",
                     "created_at": self.recent(1)}
        result, posted = self.live([self.intent(1, 2)], [cancelled])
        self.assertEqual(self.outcomes(result), ["dispatch-observed"])
        self.assertEqual(self.target_intents(posted), [])
        # After the grace period a cancelled delivery has spent its attempt.
        result, posted = self.live([self.intent(1, 30)], [cancelled])
        self.assertEqual(self.outcomes(result), ["dispatched-attempt-2"])
        self.assertIn("dispatch", posted)

    def test_intent_write_permission_failure_does_not_dispatch(self):
        for message in ("HTTP 403: Resource not accessible", "HTTP 429: rate limited"):
            with self.subTest(message=message):
                result, posted = self.live([], [], write_error=message)
                self.assertTrue(self.outcomes(result)[0].startswith("failed:"))
                self.assertNotIn("dispatch", posted)

    def test_dispatch_post_rate_limit_failure_is_bounded(self):
        comments, runs = [], []
        result, posted = self.live(comments, runs, dispatch_fails=True,
                                   dispatch_error="HTTP 429: rate limited")
        self.assertTrue(self.outcomes(result)[0].startswith("failed:"))
        self.assertIn("dispatch", posted)
        restart, posted = self.live(comments, runs)
        self.assertEqual(self.outcomes(restart), ["deduplicated-pending"])
        self.assertEqual(self.target_intents(posted), [])

    def test_concurrent_passes_do_not_double_dispatch(self):
        import threading
        comments, runs = [], []
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        dispatches = []
        outcomes = []
        automation = pr(number=362, head_ref="ai/issue-362",
                        login="central-ai-publisher[bot]", comments=[],
                        runs=[run(1, 80, conclusion="success")], created=90, updated=80)
        observed = observation(prs=[automation])
        observed["required_checks"] = []
        report = liveness.audit(observed)

        def pages(endpoint):
            if "/comments" in endpoint:
                with lock:
                    snapshot = list(comments)
                if not snapshot:
                    # Both passes read the same empty state before either writes.
                    barrier.wait(timeout=10)
                return [snapshot]
            if "/runs?" in endpoint:
                return [{"workflow_runs": []}]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if endpoint.endswith("/comments"):
                body = next(arg[5:] for arg in args if arg.startswith("body="))
                with lock:
                    created = 2000 + len(comments)
                    stamp = self.recent()
                    comments.append({"id": created,
                                     "user": {"login": "github-actions[bot]", "type": "Bot"},
                                     "issue_url": f"https://api.github.com/repos/{REPO}/issues/362",
                                     "body": body, "created_at": stamp, "updated_at": stamp,
                                     "html_url": "https://github.com/comment"})
                if "central-ai-obligation-dispatch" in body:
                    barrier.wait(timeout=10)
                return json.dumps({"id": created}).encode()
            if endpoint.endswith("/dispatches"):
                with lock:
                    dispatches.append(endpoint)
                return
            raise AssertionError(endpoint)

        def worker():
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
                 patch.object(watchdog.review, "pages", side_effect=pages), \
                 patch.object(watchdog.review, "gh", side_effect=gh):
                outcomes.append(watchdog.recover_live(report, "reconcile-review.yml"))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(len(dispatches), 1)
        pr_obligation = f"pr:{REPO}:362"
        results = [row["result"] for outcome in outcomes for row in outcome
                   if row["obligation"] == pr_obligation]
        self.assertEqual(sorted(results), ["deduplicated-concurrent", "dispatched-attempt-1"])


class ReportShape(unittest.TestCase):
    def test_failure_domains_and_latency_segments_are_separate(self):
        dispatch = comment(900, "<!-- central-ai-obligation-dispatch "
                               f"obligation=command:{REPO}:260:{COMMAND_ID} "
                               "workflow=reconcile-review.yml attempt=1 -->", 20)
        resolved = comment(901, "<!-- central-ai-obligation-outcome "
                                f"obligation=command:{REPO}:260:{COMMAND_ID} "
                                "state=completed -->", 10)
        busy = pr260()
        busy["comments"] += [dispatch, resolved]
        waiting = pr(number=261, comments=[comment(
            7001, "/ai review", 1, login="r0w4n", user_type="User", number=261)],
            created=2, updated=1)
        report = liveness.audit(observation(
            prs=[busy, waiting],
            heartbeat={"watchdog_last_success": at(120), "reconciler_last_success": at(5)},
            unknowns=["workflow run index unavailable",
                      "pull request discovery truncated at 50",
                      "required checks are not configured"]))
        domains = report["failure_domains"]
        self.assertIn("workflow run index unavailable", domains["api"])
        self.assertTrue(any("truncated" in row for row in domains["evidence"]))
        self.assertTrue(any("required checks" in row for row in domains["configuration"]))
        self.assertTrue(any("watchdog heartbeat missed" in row for row in domains["scheduler"]))
        self.assertGreaterEqual(domains["queue"]["waiting"], 1)
        self.assertTrue(domains["queue"]["obligations"])
        latency = report["latency"]
        self.assertEqual(latency["dispatch_to_resolution"]["samples"], 1)
        self.assertEqual(latency["dispatch_to_resolution"]["p50_seconds"], 600)
        self.assertGreater(latency["threshold_to_detection"]["samples"], 0)
        self.assertIn("upper bound", latency["note"])
        self.assertIn("Failure domains", liveness.render_markdown(report))
        self.assertIn("Recovery latency", liveness.render_markdown(report))

    def test_summary_markdown_and_plan_are_reproducible(self):
        report = liveness.audit(observation(prs=[pr260()]))
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["repository"], REPO)
        text = liveness.render_markdown(report)
        self.assertIn("Delivery liveness", text)
        self.assertIn("orphaned", text)
        self.assertIn(f"command:{REPO}:260:{COMMAND_ID}", text)
        plan = watchdog.recovery_plan(report)
        self.assertTrue(plan)
        self.assertEqual(json.dumps(plan, sort_keys=True),
                         json.dumps(watchdog.recovery_plan(report), sort_keys=True))


if __name__ == "__main__":
    unittest.main()
