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
       comments=(), runs=(), checks=(), created=600, updated=300,
       body="<!-- central-ai-generated-pr -->", **change):
    return {"number": number, "state": "open", "merged": False, "draft": False,
            "owner_draft_hold": False,
            "user": {"login": login, "type": user_type},
            "head": {"ref": head_ref, "sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": BASE_TIP, "repo": {"full_name": REPO}},
            "labels": [], "comments": list(comments), "runs": list(runs),
            "checks": list(checks), "created_at": at(created), "updated_at": at(updated),
            "body": body,
            **change}


def observation(prs=(), issues=(), heartbeat=None, unknowns=(), recent_runs=(),
                settings=None, merged_pull_requests=()):
    return {"repository": REPO, "owner": "r0w4n",
            "automation_author": "central-ai-publisher[bot]",
            "approved_base": "main", "base_tip": BASE_TIP, "required_checks": ["browser"],
            "now": at(0), "pull_requests": list(prs), "issues": list(issues),
            "recent_runs": list(recent_runs),
            "settings": {} if settings is None else settings,
            "merged_pull_requests": list(merged_pull_requests),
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
        self.assertNotIn(f"sync:{REPO}:260", found)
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
        # Only an owner conversion to draft is an owner hold. An automation
        # draft is expected delivery state, and unverified provenance fails
        # closed rather than being assumed either way.
        self.assert_held(self.base(draft=True, owner_draft_hold=True))
        self.assert_held(self.base(draft=True, owner_draft_hold=None))
        self.assert_held(self.base(labels=[{"name": "ai-no-merge"}]))
        self.assert_held(self.base(human_veto=True))
        automation = rows(liveness.audit(observation(prs=[
            self.base(draft=True, owner_draft_hold=False)])))[
                f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertNotEqual(automation["state"], "held")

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
            if "/pulls?state=closed" in endpoint:
                return [{"number": 99, "merged_at": at(30), "html_url": "u",
                         "head": {"ref": "ai/issue-362"}}]
            if endpoint == "repos/r0w4n/Rudiment":
                return {"allow_auto_merge": True}
            if endpoint.endswith("/rulesets?per_page=100"):
                return []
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
            if "/issues/43/comments" in endpoint:
                return [[comment(1, "issue note", 3, number=43)]]
            if "/check-runs" in endpoint:
                raise ValueError("checks unavailable")
            if "/statuses" in endpoint:
                return [[{"context": "central-ai/ai-policy", "state": "success",
                          "updated_at": at(5)}]]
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
        self.assertEqual(observed["merged_pull_requests"][0]["issue_state"], "open")
        self.assertEqual(observed["settings"],
                         {"allow_auto_merge": True, "bypass_actors": []})
        self.assertEqual(observed["issues"][0]["number"], 43)
        self.assertEqual(observed["issues"][0]["comments"][0]["body"], "issue note")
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


def plan_row(number=260, obligation=None, action="reconcile-existing-recovery",
             kind="command", mechanism="reconcile"):
    """A synthetic recovery-plan row for dispatch-closure mechanics.

    Liveness recovery no longer dispatches pull request transitions itself:
    the recovery driver and the sweep's reconcile handlers own them. These rows
    keep the generic dispatch closure (durable intent, verification, ambiguity)
    and the write path under test without recreating the retired plan.
    """
    return {"obligation": obligation or f"command:{REPO}:{number}:{COMMAND_ID}",
            "action": action, "kind": kind, "mechanism": mechanism,
            "repository": REPO, "number": number, "issue_number": None,
            "owner": "owner", "state": "unacknowledged", "progress_at": at(60),
            "requires_admission": False, "attempt": None,
            "next_action": "Automation: reconcile.", "evidence": [],
            "blocker": {"class": "unknown", "detail": "test"},
            "idempotency_key": obligation or f"command:{REPO}:{number}"}


def outcome_row(number):
    return plan_row(number, action="acknowledge-terminal-outcome")


class Recovery(unittest.TestCase):
    def test_recovery_writes_once_and_is_idempotent(self):
        comments = []

        def write(row, body):
            comments.append(comment(1000 + len(comments), body, 0))

        plan = [outcome_row(260), outcome_row(261)]
        self.assertEqual(len(watchdog.execute_recovery(plan, lambda row: comments, write)), 2)
        self.assertEqual(watchdog.execute_recovery(plan, lambda row: comments, write), [])
        self.assertEqual(len(comments), 2)

    def test_recovery_is_capped(self):
        done = watchdog.execute_recovery([outcome_row(260), outcome_row(261)],
                                         lambda row: [], lambda row, body: None,
                                         max_actions=1)
        self.assertEqual(len(done), 1)

    def test_recovery_dispatch_is_deduplicated(self):
        plan = [plan_row(260)]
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

    def test_recovery_dispatch_reports_its_writes_for_the_shared_budget(self):
        # A dispatch posts the durable intent comment and the dispatch itself;
        # an implement dispatch also mints one admission claim. The shared pass
        # budget must count those writes, not one per row.
        row = plan_row(260, action="implement-existing-recovery",
                       mechanism="implement")
        row["requires_admission"] = True
        done = watchdog.execute_recovery(
            [row], lambda item: [], lambda item, body: None,
            lambda item: "dispatched-verified:1")
        self.assertEqual(done[0]["writes"], 3)
        self.assertEqual(watchdog.driver_budget(done, 3), (0, {(REPO, 260)}))

        row["requires_admission"] = False
        done = watchdog.execute_recovery(
            [row], lambda item: [], lambda item, body: None,
            lambda item: "dispatched-verified:1")
        self.assertEqual(done[0]["writes"], 2)
        self.assertEqual(watchdog.driver_budget(done, 3), (1, {(REPO, 260)}))

        # A plain outcome is the one comment it writes.
        done = watchdog.execute_recovery(
            [outcome_row(261)], lambda item: [], lambda item, body: None)
        self.assertEqual(done[0]["writes"], 1)
        self.assertEqual(watchdog.driver_budget(done, 3), (2, {(REPO, 261)}))

    def test_recover_requires_live_observations_and_confirmation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "obs.json")
            path.write_text(json.dumps(observation()))
            with self.assertRaisesRegex(ValueError, "live observations"):
                watchdog.main(["recover", "--input", str(path), "--confirm"])
        with patch.object(watchdog, "collect", return_value=observation()), \
             patch.object(watchdog, "recover_live", return_value=[]) as recover, \
             patch.object(watchdog, "drive_live", return_value=[]) as drive:
            with contextlib.redirect_stdout(io.StringIO()):
                watchdog.main(["recover"])
                recover.assert_not_called()
                drive.assert_not_called()
                watchdog.main(["recover", "--confirm"])
                recover.assert_called_once()
                # Recovery is not opt-in (#496): the same confirmed pass drives.
                drive.assert_called_once()

    def test_consumer_recovery_defers_issue_intake_to_backlog_admission(self):
        decision = {"ok": True, "selected": [2], "active_admissions": 0,
                    "max_concurrent_admissions": 1,
                    "max_concurrent_source": "default", "admission_errors": []}
        with patch.object(watchdog, "collect", return_value=observation()), \
             patch.object(watchdog, "recover_live", return_value=[]) as recover, \
             patch.object(watchdog, "drive_live", return_value=[]) as drive, \
             patch.object(watchdog, "backlog_admission", return_value=decision) as backlog, \
             contextlib.redirect_stdout(io.StringIO()):
            watchdog.main(["recover", "--confirm",
                           "--dispatch-workflow", "implement=opencode-ai-task.yml"])
        self.assertTrue(recover.call_args.kwargs["defer_issues"])
        drive.assert_called_once()
        backlog.assert_called_once()
        # The whole pass shares one write budget; the driver spent none here,
        # so admission gets all of the default cap.
        self.assertEqual(backlog.call_args.kwargs["max_writes"], watchdog.WRITE_CAP)

    def test_backlog_admission_gets_only_the_budget_the_driver_left(self):
        decision = {"ok": True, "selected": [], "active_admissions": 0,
                    "max_concurrent_admissions": 1,
                    "max_concurrent_source": "default", "admission_errors": []}
        driver_rows = [{"number": 7, "reason": "dispatch", "dispatched": True,
                        "writes": 2}]
        with patch.object(watchdog, "collect", return_value=observation()), \
             patch.object(watchdog, "recover_live", return_value=[]), \
             patch.object(watchdog, "drive_live", return_value=driver_rows), \
             patch.object(watchdog, "backlog_admission", return_value=decision) as backlog, \
             contextlib.redirect_stdout(io.StringIO()):
            watchdog.main(["recover", "--confirm", "--max-writes", "5",
                           "--dispatch-workflow", "implement=opencode-ai-task.yml"])
        self.assertEqual(backlog.call_args.kwargs["max_writes"], 3)

    def test_central_sweep_does_not_run_backlog_admission(self):
        with patch.object(watchdog, "collect", return_value=observation()), \
             patch.dict(os.environ, {"WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml"}), \
             patch.object(watchdog, "recover_live", return_value=[]) as recover, \
             patch.object(watchdog, "drive_live", return_value=[]) as drive, \
             patch.object(watchdog, "backlog_admission") as backlog, \
             contextlib.redirect_stdout(io.StringIO()):
            watchdog.main(["recover", "--confirm",
                           "--dispatch-workflow", "implement=central-ai-task.yml"])
        self.assertFalse(recover.call_args.kwargs["defer_issues"])
        backlog.assert_not_called()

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
                return {"workflow_runs": [{
                    "id": 11, "status": "completed", "conclusion": "failure",
                    "updated_at": at(5),
                    "jobs": [
                        {"name": "observe", "conclusion": "failure"},
                        {"name": "audit", "status": "completed",
                         "conclusion": "success", "completed_at": at(7)}]}]}
            if "reconcile-review" in endpoint:
                return {"workflow_runs": []}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertEqual(len(calls), 2)
        # The owning job's completion time, never the aggregate run's update.
        self.assertEqual(beat["watchdog_last_success"], at(7))
        self.assertIsNone(beat["reconciler_last_success"])

    def test_heartbeat_scans_older_completed_pages_for_operational_runs(self):
        calls = []

        def api(endpoint):
            calls.append(endpoint)
            if "delivery-watchdog.yml/runs?" in endpoint:
                if "page=2" in endpoint:
                    return {"workflow_runs": [{
                        "id": 100, "status": "completed", "conclusion": "success",
                        "updated_at": at(30)}]}
                return {"workflow_runs": [
                    {"id": 200 + i, "status": "completed", "conclusion": "failure",
                     "updated_at": at(1 + i)}
                    for i in range(watchdog.HEARTBEAT_RUN_PAGE_SIZE)]}
            if "/actions/runs/" in endpoint and endpoint.endswith("/jobs?per_page=100"):
                run_id = int(endpoint.split("/actions/runs/")[1].split("/")[0])
                if run_id >= 200:
                    return {"jobs": [{"name": "observe", "status": "completed",
                                      "conclusion": "failure"}]}
                return {"jobs": [{"name": "audit", "status": "completed",
                                  "conclusion": "success",
                                  "completed_at": at(30)}]}
            if "reconcile-review.yml/runs?" in endpoint:
                return {"workflow_runs": []}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "delivery-watchdog.yml",
                                     "RECONCILER_WORKFLOW": "reconcile-review.yml"}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertEqual(beat["watchdog_last_success"], at(30))
        self.assertTrue(any("delivery-watchdog.yml/runs?" in call and "page=2" in call
                            for call in calls))

    def test_heartbeat_uses_job_success_and_ignores_the_observer_failure(self):
        calls = []

        def api(endpoint):
            calls.append(endpoint)
            if "central-ai-reconciliation.yml/runs?" in endpoint:
                return {"workflow_runs": [{
                    "id": 77, "status": "completed", "conclusion": "failure",
                    "created_at": at(20), "updated_at": at(5)}]}
            if "/actions/runs/77/jobs" in endpoint:
                # Hosted sweep shape: reusable jobs are prefixed by their
                # caller, so the reconciler work is `reconcile / ...`.
                return {"jobs": [
                    {"name": "obligations / audit", "status": "completed",
                     "conclusion": "success", "completed_at": at(12)},
                    {"name": "scheduler", "status": "completed",
                     "conclusion": "success", "completed_at": at(6)},
                    {"name": "reconcile / discover_reviews", "status": "completed",
                     "conclusion": "success", "completed_at": at(10)},
                    {"name": "reconcile / discover_auto_merge", "status": "completed",
                     "conclusion": "success", "completed_at": at(8)},
                    {"name": "synchronize / sync (661)", "status": "completed",
                     "conclusion": "success", "completed_at": at(3)},
                    {"name": "recover / recover", "status": "completed",
                     "conclusion": "success", "completed_at": at(4)},
                    {"name": "observe / observe", "status": "completed",
                     "conclusion": "failure", "completed_at": at(5)}]}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                     "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
            beat = watchdog.collect_heartbeat(api=api)
        # Owning-job completion times, not the failed run's updated_at.
        self.assertEqual(beat["watchdog_last_success"], at(6))
        self.assertEqual(beat["reconciler_last_success"], at(8))
        # Both heartbeat roles resolve to the same sweep workflow, so each
        # reads the one run once; observer failure is excluded in both.
        self.assertEqual(sum("/jobs" in call for call in calls), 2)

    def test_heartbeat_rejects_failed_skipped_missing_and_observer_only_runs(self):
        cases = {
            "failed reconciler child job": (
                [
                    {"name": "scheduler", "status": "completed", "conclusion": "success",
                     "completed_at": at(2)},
                    {"name": "reconcile / discover_reviews", "status": "completed",
                     "conclusion": "success", "completed_at": at(2)},
                    {"name": "reconcile / discover_auto_merge", "status": "completed",
                     "conclusion": "failure", "completed_at": at(2)},
                    {"name": "observe / observe", "status": "completed",
                     "conclusion": "failure"}],
                at(2), None),
            "failed reconcile caller without children": (
                [
                    {"name": "scheduler", "status": "completed", "conclusion": "success",
                     "completed_at": at(2)},
                    {"name": "reconcile", "status": "completed", "conclusion": "failure",
                     "completed_at": at(2)}],
                at(2), None),
            "failed watchdog job": (
                [
                    {"name": "scheduler", "status": "completed", "conclusion": "failure"},
                    {"name": "reconcile / discover_reviews", "status": "completed",
                     "conclusion": "success", "completed_at": at(2)}],
                None, at(2)),
            "skipped only": (
                [
                    {"name": "scheduler", "status": "completed", "conclusion": "skipped"},
                    {"name": "obligations / audit", "status": "completed",
                     "conclusion": "skipped"},
                    {"name": "reconcile", "status": "completed", "conclusion": "skipped"},
                    {"name": "observe / observe", "status": "completed",
                     "conclusion": "skipped"}],
                None, None),
            "observer only": (
                [{"name": "observe / observe", "status": "completed",
                  "conclusion": "success", "completed_at": at(2)}],
                None, None),
            "missing jobs": ([], None, None),
        }
        for label, (jobs, watchdog_value, reconciler_value) in cases.items():
            with self.subTest(label=label):
                def api(endpoint, jobs=jobs):
                    if "central-ai-reconciliation.yml/runs?" in endpoint:
                        return {"workflow_runs": [{
                            "id": 88, "status": "completed", "conclusion": "success",
                            "updated_at": at(2)}]}
                    if "/actions/runs/88/jobs" in endpoint:
                        return {"jobs": jobs}
                    raise AssertionError(endpoint)
                with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                             "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                             "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
                    beat = watchdog.collect_heartbeat(api=api)
                self.assertEqual(beat["watchdog_last_success"], watchdog_value, label)
                self.assertEqual(beat["reconciler_last_success"], reconciler_value, label)

    def test_heartbeat_issues_wake_cannot_refresh_the_reconciler_beat(self):
        # Hosted issues wake: scheduler and audit succeed, reconcile is skipped.
        # Each beat binds to its own owning jobs and uses their completion time.
        def api(endpoint):
            if "central-ai-reconciliation.yml/runs?" in endpoint:
                return {"workflow_runs": [{
                    "id": 77, "status": "completed", "conclusion": "success",
                    "created_at": at(20), "updated_at": at(2)}]}
            if "/actions/runs/77/jobs" in endpoint:
                return {"jobs": [
                    {"name": "scheduler", "status": "completed", "conclusion": "success",
                     "completed_at": at(6)},
                    {"name": "obligations / audit", "status": "completed",
                     "conclusion": "success", "completed_at": at(9)},
                    {"name": "reconcile", "status": "completed", "conclusion": "skipped",
                     "completed_at": at(2)},
                    {"name": "observe / observe", "status": "completed",
                     "conclusion": "skipped"}]}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                     "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertEqual(beat["watchdog_last_success"], at(6))
        self.assertIsNone(beat["reconciler_last_success"])

    def test_heartbeat_truncated_job_page_is_unknown_not_healthy(self):
        def api(endpoint):
            if "central-ai-reconciliation.yml/runs?" in endpoint:
                return {"workflow_runs": [{
                    "id": 78, "status": "completed", "conclusion": "success",
                    "updated_at": at(2)}]}
            if "/actions/runs/78/jobs" in endpoint:
                # A first page of successes that omits a failed job.
                return {"total_count": 3, "jobs": [
                    {"name": "scheduler", "status": "completed",
                     "conclusion": "success", "completed_at": at(2)},
                    {"name": "reconcile / discover_reviews", "status": "completed",
                     "conclusion": "success", "completed_at": at(2)}]}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                     "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertIsNone(beat["watchdog_last_success"])
        self.assertIsNone(beat["reconciler_last_success"])

    def test_heartbeat_unavailable_jobs_is_unknown_not_healthy(self):
        def api(endpoint):
            if "central-ai-reconciliation.yml/runs?" in endpoint:
                return {"workflow_runs": [{
                    "id": 99, "status": "completed", "conclusion": "success",
                    "updated_at": at(2)}]}
            if "/actions/runs/99/jobs" in endpoint:
                raise OSError("gh: rate limit exceeded")
            raise AssertionError(endpoint)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                     "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertIsNone(beat["watchdog_last_success"])

    def test_heartbeat_recovers_after_delayed_schedule_without_alert_reset(self):
        reports = []
        for include_recovered in (False, True):
            runs = []
            if include_recovered:
                runs.append({
                    "id": 101, "status": "completed", "conclusion": "success",
                    "updated_at": at(1),
                    "jobs": [
                        {"name": "obligations / audit", "status": "completed",
                         "conclusion": "success", "completed_at": at(1)},
                        {"name": "reconcile / discover_reviews", "status": "completed",
                         "conclusion": "success", "completed_at": at(1)},
                        {"name": "observe / observe", "status": "completed",
                         "conclusion": "success", "completed_at": at(1)}]})
            runs.append({
                "id": 100, "status": "completed", "conclusion": "failure",
                "updated_at": at(120),
                "jobs": [
                    {"name": "obligations / audit", "status": "completed",
                     "conclusion": "success", "completed_at": at(120)},
                    {"name": "reconcile / discover_reviews", "status": "completed",
                     "conclusion": "success", "completed_at": at(120)},
                    {"name": "observe / observe", "status": "completed",
                     "conclusion": "failure", "completed_at": at(120)}]})

            def api(endpoint, runs=runs):
                if "central-ai-reconciliation.yml/runs?" in endpoint:
                    return {"workflow_runs": runs}
                if "/actions/runs/100/jobs" in endpoint:
                    return {"jobs": runs[-1]["jobs"]}
                if "/actions/runs/101/jobs" in endpoint:
                    return {"jobs": runs[0]["jobs"]}
                raise AssertionError(endpoint)
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                         "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                         "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
                beat = watchdog.collect_heartbeat(api=api)
            reports.append(liveness.audit(observation(heartbeat=beat))["heartbeat"]["watchdog"])
        self.assertEqual(reports[0]["state"], "missed")
        self.assertEqual(reports[1]["state"], "healthy")
        self.assertEqual(reports[1]["last_success"], at(1))

    def test_heartbeat_missing_job_completion_time_stays_unknown(self):
        # A successful owner job without completed_at proves work only; the
        # aggregate run's updated_at can belong to the observer or unrelated
        # work, so the beat stays unknown instead of borrowing that time.
        cases = {
            "no timestamps": ([
                {"name": "scheduler", "status": "completed", "conclusion": "success"},
                {"name": "obligations / audit", "status": "completed",
                 "conclusion": "success"},
                {"name": "reconcile / discover_reviews", "status": "completed",
                 "conclusion": "success"}], None, None),
            "some owner timestamps missing": ([
                {"name": "scheduler", "status": "completed", "conclusion": "success",
                 "completed_at": at(3)},
                {"name": "obligations / audit", "status": "completed",
                 "conclusion": "success"},
                {"name": "reconcile / discover_reviews", "status": "completed",
                 "conclusion": "success", "completed_at": at(3)}], None, at(3)),
        }
        for label, (jobs, watchdog_value, reconciler_value) in cases.items():
            with self.subTest(label=label):
                def api(endpoint, jobs=jobs):
                    if "central-ai-reconciliation.yml/runs?" in endpoint:
                        return {"workflow_runs": [{
                            "id": 91, "status": "completed", "conclusion": "success",
                            "created_at": at(20), "updated_at": at(2)}]}
                    if "/actions/runs/91/jobs" in endpoint:
                        return {"jobs": jobs}
                    raise AssertionError(endpoint)
                with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                             "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                             "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
                    beat = watchdog.collect_heartbeat(api=api)
                self.assertEqual(beat["watchdog_last_success"], watchdog_value, label)
                self.assertEqual(beat["reconciler_last_success"], reconciler_value, label)

    def test_heartbeat_reconciler_matches_hosted_sweep_child_jobs(self):
        # Replays the hosted sweep's Jobs API shape: the reusable reconciler
        # caller emits `reconcile / <child>` jobs and conditional children are
        # skipped. Old exact matching only accepted a bare `reconcile` job.
        jobs = [
            {"name": "scheduler", "status": "completed", "conclusion": "success",
             "completed_at": at(80)},
            {"name": "obligations / audit", "status": "completed",
             "conclusion": "success", "completed_at": at(70)},
            {"name": "reconcile / discover_reviews", "status": "completed",
             "conclusion": "success", "completed_at": at(75)},
            {"name": "reconcile / discover_auto_merge", "status": "completed",
             "conclusion": "success", "completed_at": at(65)},
            {"name": "reconcile / discover_status_checks", "status": "completed",
             "conclusion": "success", "completed_at": at(66)},
            {"name": "reconcile / recover_issue_closures", "status": "completed",
             "conclusion": "success", "completed_at": at(68)},
            {"name": "reconcile / reserve_review (661)", "status": "completed",
             "conclusion": "success", "completed_at": at(60)},
            {"name": "reconcile / ai_policy_shadow (661, sha, false)",
             "status": "completed", "conclusion": "success",
             "completed_at": at(62)},
            {"name": "reconcile / reconcile_status", "status": "completed",
             "conclusion": "skipped", "completed_at": at(63)},
            {"name": "observe / observe", "status": "completed",
             "conclusion": "failure", "completed_at": at(81)}]

        def api(endpoint):
            if "central-ai-reconciliation.yml/runs?" in endpoint:
                return {"workflow_runs": [{
                    "id": 51632336676, "status": "completed", "conclusion": "failure",
                    "created_at": at(90), "updated_at": at(59)}]}
            if "/actions/runs/51632336676/jobs" in endpoint:
                return {"total_count": len(jobs), "jobs": jobs}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml",
                                     "RECONCILER_WORKFLOW": "central-ai-reconciliation.yml"}):
            beat = watchdog.collect_heartbeat(api=api)
        self.assertEqual(beat["watchdog_last_success"], at(70))
        self.assertEqual(beat["reconciler_last_success"], at(60))

    def test_heartbeat_threshold_boundary_and_duplicate_completed_run(self):
        # Exactly at the threshold is still healthy; one second beyond is missed.
        at_boundary = (NOW - timedelta(seconds=90 * 60)).isoformat().replace("+00:00", "Z")
        beyond = (NOW - timedelta(seconds=90 * 60 + 1)).isoformat().replace("+00:00", "Z")
        self.assertEqual(liveness.heartbeat_state(NOW, at_boundary, 90 * 60)["state"],
                         "healthy")
        self.assertEqual(liveness.heartbeat_state(NOW, beyond, 90 * 60)["state"],
                         "missed")


class RecoveryHardening(unittest.TestCase):
    def test_ambiguous_dispatch_failure_is_recorded_as_uncertain(self):
        plan = [plan_row(260)]

        def uncertain(row):
            raise watchdog.DispatchUncertain("POST timed out")

        def rejected(row):
            raise watchdog.review.subprocess.SubprocessError("pre-POST read failed")

        done = watchdog.execute_recovery([plan[0]], lambda row: [],
                                         lambda row, body: None, uncertain)
        self.assertTrue(done[0]["result"].startswith("uncertain:"))
        # A failure outside the POST is definite: no worker was requested.
        done = watchdog.execute_recovery([plan[0]], lambda row: [],
                                         lambda row, body: None, rejected)
        self.assertTrue(done[0]["result"].startswith("failed:"))

    def test_only_actionable_failures_make_the_conclusion_non_green(self):
        report = {
            "recovery_result": [
                {"number": 1, "result": "failed: ValueError"},
                {"number": 2, "result": "uncertain: timeout"},
                {"number": 3, "result": "dispatched-unverified"},
                {"number": 4, "result": "scheduler-owned"},
                {"number": 5, "result": "deduplicated-durable"}],
            "driver_result": [
                {"number": 6, "reason": "dispatch-exhausted"},
                {"number": 7, "reason": "dispatch-ambiguous"},
                {"number": 8, "reason": "deduplicated-durable"},
                {"number": 9, "reason": "dispatch-rejected"},
                {"number": 10, "reason": "waiting", "skip": "waiting"}]}
        self.assertEqual([n for n, _ in watchdog.recovery_failures(report)],
                         [1, 2, 6, 7])

    def test_api_failure_reports_a_bounded_reason_without_the_request(self):
        failure = watchdog.review.subprocess.CalledProcessError
        exc = failure(1, ["gh", "api"], stderr=b"gh: Validation Failed (HTTP 422)\n")
        self.assertEqual(watchdog.failure_detail(exc),
                         "GitHub API request failed (gh: Validation Failed (HTTP 422))")
        long = failure(1, ["gh", "api"], stderr=b"x" * 500)
        self.assertEqual(len(watchdog.failure_detail(long)),
                         len("GitHub API request failed ()") + 200)
        self.assertEqual(watchdog.failure_detail(ValueError("bad input")),
                         "ValueError (bad input)")

    def test_a_failed_operation_names_what_it_was_doing(self):
        failure = watchdog.review.subprocess.CalledProcessError
        exc = failure(1, ["gh", "api"],
                      stderr=b"gh: Resource not accessible by integration (HTTP 403)\n")
        self.assertEqual(
            str(watchdog.operation_failure("Write comment on #587", exc)),
            "Write comment on #587 failed: GitHub API request failed "
            "(gh: Resource not accessible by integration (HTTP 403))")

    def test_failed_recovery_is_not_reported_as_success(self):
        failed = [{"obligation": f"pr:{REPO}:446", "action": "dispatch",
                   "repository": REPO, "number": 446,
                   "result": "failed: ValueError: boom"}]
        ok = [{**failed[0], "result": "dispatched-verified:1"}]

        def run(rows):
            with patch.object(watchdog, "collect",
                              return_value={"repository": REPO}), \
                 patch.object(watchdog.liveness, "audit",
                              return_value={"obligations": []}), \
                 patch.object(watchdog, "recover_live", return_value=rows), \
                 patch.object(watchdog, "drive_live", return_value=[]), \
                 contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()):
                return watchdog.main(["recover", "--confirm", "--max-writes", "3"])

        # A failed actionable transition must not end in a green conclusion.
        self.assertEqual(run(failed), 1)
        self.assertEqual(run(ok), 0)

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
        calls = []

        def write(row, body):
            calls.append(row["obligation"])
            if len(calls) == 1:
                raise OSError("rate limited")

        done = watchdog.execute_recovery([outcome_row(260), outcome_row(261)],
                                         lambda row: [], write)
        self.assertEqual(len(done), 2)
        self.assertTrue(done[0]["result"].startswith("failed:"))
        self.assertEqual(len(calls), 2)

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
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh") as write:
            watchdog.recover_live(report, "reconcile-review.yml", plan=[plan_row(260)])
        dispatched = [call for call in write.call_args_list if "dispatches" in call.args[0]]
        self.assertEqual(len(dispatched), 1)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(report, "../../evil.yml", plan=[plan_row(260)])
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
        seen, written = [], []

        def read(row):
            seen.append(row["obligation"])
            if len(seen) == 1:
                raise OSError("rate limited")
            return []

        done = watchdog.execute_recovery(
            [outcome_row(260), outcome_row(261)], read,
            lambda row, body: written.append(row["obligation"]))
        self.assertEqual(len(done), 2)
        self.assertTrue(done[0]["result"].startswith("failed:"))
        self.assertEqual(len(written), 1)

    def test_durable_escalation_keeps_ineligibility(self):
        marker = comment(90, f"<!-- central-ai-obligation-escalated "
                             f"obligation=command:{REPO}:260:{COMMAND_ID} -->", 20)
        p = pr(comments=[command(minutes_ago=40), marker], created=40, updated=20)
        row = rows(liveness.audit(observation(prs=[p])))[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertEqual(row["state"], "escalated")
        self.assertFalse(row["eligible"])

    def test_surface_escalation_is_reported_but_not_dispatched_by_liveness(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=90)],
               runs=[run(1, 80, conclusion="success")], created=90, updated=80)
        report = liveness.audit(observation(prs=[p]))
        row = rows(report)[f"command:{REPO}:260:{COMMAND_ID}"]
        self.assertIn("surface threshold", row["blocker"]["detail"])
        # The driver and the sweep own pull request transitions; liveness only
        # reports the obligation and its blocker.
        self.assertEqual([item for item in watchdog.recovery_plan(report)
                          if item["obligation"] == row["id"]], [])
        body = watchdog.outcome_body({**row, "obligation": row["id"]}, "escalated")
        self.assertIn("surface threshold", body)


def implementation_comment(cid=1, phase="in-progress", attempt=1, limit=3, run_id=77,
                           issue=362, checkpoint="none", minutes_ago=20):
    return comment(
        cid, f"<!-- central-ai-implementation issue={issue} phase={phase} "
             f"attempt={attempt} max={limit} head={HEAD} checkpoint={checkpoint} "
             f"run={run_id} -->\n### Central AI implementation status", minutes_ago)


def implementation_pr(run_row=None, **change):
    row = {"head_ref": "ai/issue-362", "login": "central-ai-publisher[bot]",
           "comments": [implementation_comment()], "runs": [run_row] if run_row else [],
           "created": 40, "updated": 20}
    row.update(change)
    return pr(**row)


class ImplementationContinuation(unittest.TestCase):
    def project(self, p):
        return liveness.audit({**observation(prs=[p]), "required_checks": []})

    def plan(self, p):
        return {row["obligation"]: row
                for row in watchdog.recovery_plan(self.project(p))}

    def test_cancelled_implementation_with_checkpoint_is_actionable(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        p = implementation_pr(cancelled, comments=[
            implementation_comment(phase="checkpoint", checkpoint=HEAD)])
        report = self.project(p)
        row = rows(report)[f"implementation:{REPO}:260"]
        self.assertEqual(row["kind"], "implementation")
        self.assertEqual(row["state"], "orphaned")
        self.assertEqual(row["issue_number"], 362)
        self.assertIn("cancelled", row["blocker"]["detail"])
        planned = self.plan(p)[f"implementation:{REPO}:260"]
        self.assertEqual(planned["mechanism"], "implement")
        self.assertEqual(planned["action"], "implement-existing-recovery")

    def test_cancelled_implementation_without_checkpoint_dispatches_fresh_attempt(self):
        # No checkpoint to resume, but the attempt budget remains: the fresh
        # attempt is dispatched under a minted admission claim instead of
        # stranding the work for the owner.
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        p = implementation_pr(cancelled)
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "orphaned")
        self.assertEqual(row["owner"], "automation")
        self.assertTrue(row["eligible"])
        self.assertTrue(row["requires_admission"])
        self.assertEqual(row["attempt"], 1)
        planned = self.plan(p)[f"implementation:{REPO}:260"]
        self.assertEqual(planned["mechanism"], "implement")
        self.assertEqual(planned["action"], "implement-existing-recovery")
        self.assertTrue(planned["requires_admission"])

    def test_active_implementation_run_keeps_the_obligation_in_flight(self):
        active = run(77, 1, conclusion=None, status="in_progress",
                     name="AI task issue #362")
        p = implementation_pr(active, updated=1)
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "in_flight")
        self.assertNotIn(row["state"], liveness.ACTIONABLE)
        self.assertNotIn(f"implementation:{REPO}:260", self.plan(p))

    def test_exhausted_budget_escalates_once(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        p = implementation_pr(cancelled, comments=[
            implementation_comment(attempt=3, limit=3)])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "escalated")
        self.assertEqual(row["owner"], "owner")
        self.assertFalse(row["eligible"])
        self.assertIn("exhausted", row["blocker"]["detail"])
        planned = self.plan(p)[f"implementation:{REPO}:260"]
        self.assertEqual(planned["action"], "escalate")

    def test_completed_lifecycle_is_not_continued(self):
        p = implementation_pr(
            run(77, 20, conclusion="cancelled", name="AI task issue #362"),
            comments=[implementation_comment(phase="completed")])
        self.assertNotIn(f"implementation:{REPO}:260", rows(self.project(p)))

    def test_blocked_lifecycle_with_remaining_budget_escalates(self):
        # A blocked marker is owner-terminal: it never authorises a bot resume,
        # even when the attempt budget is not exhausted.
        p = implementation_pr(
            run(77, 20, conclusion="cancelled", name="AI task issue #362"),
            comments=[implementation_comment(phase="blocked")])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "escalated")
        self.assertEqual(row["owner"], "owner")
        self.assertIn("recorded a blocker", row["blocker"]["detail"])
        self.assertEqual(self.plan(p)[f"implementation:{REPO}:260"]["action"], "escalate")

    def test_blocked_lifecycle_with_a_successful_run_escalates_instead_of_dispatching(self):
        # A blocked marker must be handled before the generic "completed but not
        # failed" branch; otherwise it would be dispatched without authority.
        p = implementation_pr(
            run(77, 20, conclusion="success", name="AI task issue #362"),
            comments=[implementation_comment(phase="blocked")])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "escalated")
        self.assertEqual(row["owner"], "owner")
        self.assertEqual(self.plan(p)[f"implementation:{REPO}:260"]["action"], "escalate")

    def test_blocked_interruption_is_classified_as_transient(self):
        p = implementation_pr(
            run(77, 20, conclusion="cancelled", name="AI task issue #362"),
            comments=[implementation_comment(phase="blocked")])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "escalated")
        self.assertEqual(row["blocker"]["class"], "transient")

    def test_explicit_owner_hold_prevents_implementation_continuation(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        p = implementation_pr(cancelled, labels=[{"name": "ai-no-merge"}])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "held")
        self.assertEqual(row["owner"], "owner")
        self.assertIn("ai-no-merge", row["detail"])
        self.assertNotIn(f"implementation:{REPO}:260", self.plan(p))

    def test_draft_alone_is_not_an_implementation_hold(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        p = implementation_pr(cancelled, draft=True)
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "orphaned")
        self.assertTrue(row["requires_admission"])

    def test_unobserved_run_requires_admission_without_a_checkpoint(self):
        p = implementation_pr(None)
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "stalled")
        self.assertTrue(row["requires_admission"])

    def test_unobserved_checkpoint_resume_is_trusted(self):
        p = implementation_pr(None, comments=[
            implementation_comment(phase="checkpoint", checkpoint=HEAD)])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertFalse(row.get("requires_admission"))

    def test_successful_but_nonterminal_run_requires_admission(self):
        p = implementation_pr(run(77, 20, conclusion="success",
                                  name="AI task issue #362"))
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertEqual(row["state"], "stalled")
        self.assertTrue(row["requires_admission"])

    def test_checkpoint_resume_keeps_the_checkpoint_evidence(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        p = implementation_pr(cancelled, comments=[
            implementation_comment(phase="checkpoint", checkpoint=HEAD)])
        row = rows(self.project(p))[f"implementation:{REPO}:260"]
        self.assertIn(f"checkpoint {HEAD[:12]}", row["detail"])
        self.assertEqual(self.plan(p)[f"implementation:{REPO}:260"]["action"],
                         "implement-existing-recovery")

    def test_implementation_dispatch_carries_the_full_payload(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        report = self.project(implementation_pr(cancelled, comments=[
            implementation_comment(phase="checkpoint", checkpoint=HEAD)]))

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[]]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh") as write:
            watchdog.recover_live(report, "implement=opencode-ai-task.yml")
        dispatches = [call for call in write.call_args_list
                      if "opencode-ai-task.yml/dispatches" in call.args[0]]
        self.assertEqual(len(dispatches), 1)
        self.assertIn("inputs[issue_number]=362", dispatches[0].args)
        self.assertIn("inputs[task_mode]=implementation", dispatches[0].args)
        self.assertIn("inputs[dry_run]=false", dispatches[0].args)

    def test_fresh_implementation_dispatch_mints_an_admission_claim(self):
        cancelled = run(77, 20, conclusion="cancelled", name="AI task issue #362")
        report = self.project(implementation_pr(cancelled))
        issue = {"number": 362, "state": "open", "title": "t", "body": "b",
                 "labels": [{"name": "ai-task"}]}

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[]]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if endpoint == f"repos/{REPO}/issues/362":
                return json.dumps(issue).encode()
            if endpoint == f"repos/{REPO}/issues/362/comments" and "-X" in args:
                return json.dumps({"id": 4242}).encode()
            if endpoint == f"repos/{REPO}/issues/260/comments" and "-X" in args:
                return b"{}"
            if endpoint.endswith("opencode-ai-task.yml/dispatches"):
                return b""
            raise AssertionError((endpoint, args))

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
                                     "GITHUB_RUN_ID": "1234",
                                     "GITHUB_SERVER_URL": "https://github.com"}), \
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh) as calls:
            watchdog.recover_live(report, "implement=opencode-ai-task.yml")
        claims = [call for call in calls.call_args_list
                  if call.args[0] == f"repos/{REPO}/issues/362/comments"]
        self.assertEqual(len(claims), 1)
        dispatches = [call for call in calls.call_args_list
                      if call.args[0].endswith("opencode-ai-task.yml/dispatches")]
        self.assertEqual(len(dispatches), 1)
        self.assertIn("inputs[admission_comment_id]=4242", dispatches[0].args)
        self.assertIn("inputs[issue_number]=362", dispatches[0].args)
        self.assertIn("inputs[task_mode]=implementation", dispatches[0].args)
        self.assertIn("inputs[dry_run]=false", dispatches[0].args)

    def test_implementation_marker_links_its_run(self):
        self.assertIn("77", liveness.linked_run_ids([implementation_comment()]))


class ReportShape(unittest.TestCase):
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


class RecoveryRouting(unittest.TestCase):
    def test_liveness_dispatches_only_fully_specified_implementation(self):
        automation = {"head_ref": "ai/issue-362", "login": "central-ai-publisher[bot]"}
        ci_pr = pr(number=301, comments=[command(minutes_ago=40)],
                   checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                            "conclusion": "failure", "updated_at": at(30)}],
                   created=40, updated=30, **automation)
        sync_pr = pr(number=302, comments=[command(minutes_ago=40)],
                     behind_base=True, created=40, updated=300, **automation)
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60)}
        plan = {row["obligation"]: row for row in watchdog.recovery_plan(
            liveness.audit(observation(prs=[ci_pr, sync_pr], issues=[issue])))}
        # A pull request transition is owned by one executor: the driver (or
        # the sweep's reconcile handlers), never this liveness dispatch.
        self.assertNotIn(f"ci:{REPO}:301:browser", plan)
        self.assertNotIn(f"sync:{REPO}:302", plan)
        self.assertEqual(plan[f"issue:{REPO}:303"]["mechanism"], "implement")
        self.assertEqual(plan[f"issue:{REPO}:303"]["action"], "implement-existing-recovery")
        # A plain pull request obligation and an owner command are owned by the
        # driver and the sweep too: liveness never dispatches them.
        pr_plan = watchdog.recovery_plan(liveness.audit(observation(prs=[pr260()])))
        self.assertEqual([row for row in pr_plan
                          if row["action"] in watchdog.RECOVERY_DISPATCH_ACTIONS], [])

    def test_an_intentional_hold_is_never_planned(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]", draft=True,
               owner_draft_hold=True,
               comments=[command(minutes_ago=40)],
               checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                        "conclusion": "success", "updated_at": at(10)}],
               created=40, updated=30)
        report = liveness.audit(observation(prs=[p]))
        self.assertTrue(any(row["state"] == "held" for row in report["obligations"]))
        self.assertEqual(watchdog.recovery_plan(report), [])

    def test_dispatch_targets_are_validated_and_routable(self):
        self.assertEqual(watchdog.parse_dispatch_targets("reconcile-review.yml"),
                         {"reconcile": "reconcile-review.yml"})
        self.assertEqual(watchdog.parse_dispatch_targets("*=all.yml"), {"*": "all.yml"})
        self.assertEqual(
            watchdog.parse_dispatch_targets(
                "reconcile=reconcile-review.yml,remediate=ai-ci-remediation.yml"),
            {"reconcile": "reconcile-review.yml", "remediate": "ai-ci-remediation.yml"})
        self.assertEqual(watchdog.parse_dispatch_targets("ci=ci-remediation.yml"),
                         {"remediate": "ci-remediation.yml"})
        for value in ("../../evil.yml", "unknown=ok.yml", "reconcile=a.yml,reconcile=b.yml"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                watchdog.parse_dispatch_targets(value)


class IssueAdmissionDispatch(unittest.TestCase):
    """A fresh issue dispatch carries the admission the task gate verifies."""

    def test_issue_obligation_requires_admission(self):
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60)}
        row = rows(liveness.audit(observation(issues=[issue])))[f"issue:{REPO}:303"]
        self.assertEqual(row["state"], "stalled")
        self.assertTrue(row["requires_admission"])
        planned = {plan["obligation"]: plan for plan in watchdog.recovery_plan(
            liveness.audit(observation(issues=[issue])))}
        self.assertTrue(planned[f"issue:{REPO}:303"]["requires_admission"])

    def test_central_fresh_issue_recovery_is_scheduler_owned(self):
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60)}
        report = liveness.audit(observation(issues=[issue]))
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO,
                                     "WATCHDOG_WORKFLOW": "central-ai-reconciliation.yml"}), \
             patch.object(watchdog.review, "gh") as gh:
            result = watchdog.recover_live(report, "implement=central-ai-task.yml")
        gh.assert_not_called()
        self.assertEqual(result[0]["result"], "scheduler-owned")
        self.assertEqual(watchdog.driver_budget(result, 3), (3, set()))

    def test_consumer_issue_intake_can_be_deferred_to_the_scheduler(self):
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60)}
        report = liveness.audit(observation(issues=[issue]))
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), \
             patch.object(watchdog.review, "gh") as gh:
            result = watchdog.recover_live(
                report, "implement=opencode-ai-task.yml", defer_issues=True)
        gh.assert_not_called()
        self.assertEqual(result[0]["result"], "scheduler-owned")

    def test_issue_dispatch_mints_an_admission_claim(self):
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60)}
        report = liveness.audit(observation(issues=[issue]))
        live_issue = {"number": 303, "state": "open", "title": "t", "body": "b",
                      "labels": [{"name": "ai-task"}]}

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[]]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if endpoint == f"repos/{REPO}/issues/303":
                return json.dumps(live_issue).encode()
            if endpoint == f"repos/{REPO}/issues/303/comments" and "-X" in args:
                return json.dumps({"id": 4242}).encode()
            if endpoint.endswith("central-ai-task.yml/dispatches"):
                return b""
            raise AssertionError((endpoint, args))

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
                                     "GITHUB_RUN_ID": "1234",
                                     "GITHUB_SERVER_URL": "https://github.com"}), \
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh) as calls:
            watchdog.recover_live(report, "implement=central-ai-task.yml")
        claims = [call for call in calls.call_args_list
                  if call.args[0] == f"repos/{REPO}/issues/303/comments"
                  and any(str(arg).startswith("body=<!-- central-ai-admission")
                          for arg in call.args)]
        self.assertEqual(len(claims), 1)
        dispatches = [call for call in calls.call_args_list
                      if call.args[0].endswith("central-ai-task.yml/dispatches")]
        self.assertEqual(len(dispatches), 1)
        self.assertIn("inputs[admission_comment_id]=4242", dispatches[0].args)
        self.assertIn("inputs[issue_number]=303", dispatches[0].args)
        self.assertIn("inputs[task_mode]=implementation", dispatches[0].args)
        self.assertIn("inputs[dry_run]=false", dispatches[0].args)

    def test_issue_without_admission_escalates_once(self):
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60)}
        report = liveness.audit(observation(issues=[issue]))
        obligation = f"issue:{REPO}:303"
        store = [comment(1, watchdog.dispatch_body(
            obligation, "central-ai-task.yml", "requested",
            detected=at(44), attempt=3), 30, number=303)]
        writes = []

        def pages(endpoint):
            if "/comments" in endpoint:
                return [store]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if endpoint.endswith("/comments"):
                body = next(str(arg)[len("body="):] for arg in args
                            if str(arg).startswith("body="))
                writes.append(body)
                store.append(comment(99, body, 0, number=303))
                return b'{"id": 99}'
            raise AssertionError((endpoint, args))

        environment = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}
        with patch.dict(os.environ, environment), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh):
            first = watchdog.recover_live(report, "implement=central-ai-task.yml")
            second = watchdog.recover_live(report, "implement=central-ai-task.yml")
        self.assertEqual(first[0]["result"], "escalated-no-admission")
        self.assertEqual(second[0]["result"], "deduplicated-escalated")
        self.assertEqual(len(writes), 1, "the escalation was duplicated")
        self.assertIn("no admission claim", writes[0])
        self.assertIn("central-ai-task.yml", writes[0])


def eligible_pr():
    """One eligible orphaned command with no competing actionable row."""
    return pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
              comments=[command(minutes_ago=10)],
              runs=[run(1, 5, jobs=(("review", "failure"),))],
              checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                       "conclusion": "success", "updated_at": at(4)}],
              created=12, updated=5)


class DispatchVerification(unittest.TestCase):
    def runs_pages(self, after):
        calls = []

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[]]
            if "/runs?" in endpoint:
                calls.append(endpoint)
                return ([{"total_count": 0, "workflow_runs": []}] if len(calls) == 1
                        else after)
            raise AssertionError(endpoint)
        return pages

    def test_dispatch_is_verified_only_by_a_new_run(self):
        report = liveness.audit(observation(prs=[eligible_pr()]))
        after = [{"total_count": 1, "workflow_runs": [{"id": 99, "status": "queued"}]}]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=self.runs_pages(after)), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(report, "reconcile-review.yml",
                                           plan=[plan_row(260)])
        self.assertEqual(result[0]["result"], "dispatched-verified:99")
        endpoints = [call.args[0] for call in write.call_args_list]
        self.assertEqual(sum("dispatches" in row for row in endpoints), 1)
        # The durable intent is written before the POST.
        comments = [call for call in write.call_args_list if "/comments" in call.args[0]]
        self.assertEqual(len(comments), 1)
        self.assertIn("central-ai-obligation-dispatch", comments[0].args[-1])

    def test_a_request_without_a_visible_run_is_unverified_not_recovered(self):
        report = liveness.audit(observation(prs=[eligible_pr()]))
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages",
                          side_effect=self.runs_pages([{"total_count": 0, "workflow_runs": []}])), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(report, "reconcile-review.yml",
                                           plan=[plan_row(260)])
        self.assertEqual(result[0]["result"], "dispatched-unverified")
        endpoints = [call.args[0] for call in write.call_args_list]
        self.assertEqual(sum("dispatches" in row for row in endpoints), 1)

    def test_an_ambiguous_dispatch_post_is_not_retried_in_the_same_run(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=30)],
               runs=[run(1, 20, jobs=(("review", "failure"),))],
               checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                        "conclusion": "failure", "updated_at": at(20)}],
               behind_base=True, created=40, updated=300)
        report = liveness.audit(observation(prs=[p]))
        posts = []

        def gh(endpoint, *args):
            if "dispatches" in endpoint:
                posts.append(endpoint)
                raise OSError("connection reset after POST")
            if "/comments" in endpoint:
                return None
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=self.runs_pages(
                 [{"total_count": 0, "workflow_runs": []}])), \
             patch.object(watchdog.review, "gh", side_effect=gh):
            result = watchdog.recover_live(report, "reconcile-review.yml", max_actions=4,
                                           plan=[plan_row(260), plan_row(261)])
        self.assertEqual(len(posts), 1)
        # The POST may have been accepted: record it as uncertain, never replay.
        self.assertTrue(result[0]["result"].startswith("uncertain:"))
        self.assertTrue(any(row["result"] == "deduplicated-this-run" for row in result))

    def test_a_durable_intent_prevents_a_second_post_after_a_restart(self):
        report = liveness.audit(observation(prs=[eligible_pr()]))
        row = plan_row(260)
        obligation = row["obligation"]
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        intent = comment(77, f"<!-- central-ai-obligation-dispatch obligation={obligation} "
                             f"workflow=reconcile-review.yml state=requested "
                             f"detected={now} attempt=1 -->", 0)
        intent["created_at"] = intent["updated_at"] = now
        p = eligible_pr() | {"comments": [command(minutes_ago=10), intent]}
        report = liveness.audit(observation(prs=[p]))

        def pages(endpoint):
            if "/comments" in endpoint:
                return [[command(minutes_ago=10), intent]]
            if "/runs?" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(report, "*=reconcile-review.yml", plan=[row])
        self.assertFalse([call for call in write.call_args_list
                          if "dispatches" in call.args[0]])
        self.assertTrue(any(row["result"] == "deduplicated-durable" for row in result))

    def test_dispatch_targets_route_the_configured_mechanism(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=30)],
               runs=[run(1, 20, jobs=(("review", "failure"),))],
               checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                        "conclusion": "failure", "updated_at": at(20)}],
               behind_base=True, created=40, updated=300)
        report = liveness.audit(observation(prs=[p]))
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}), \
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages", side_effect=self.runs_pages(
                 [{"total_count": 0, "workflow_runs": []}])), \
             patch.object(watchdog.review, "gh") as write:
            result = watchdog.recover_live(
                report, "reconcile=reconcile-review.yml",
                max_actions=4, plan=[plan_row(260), plan_row(261, mechanism="remediate")])
        endpoints = [call.args[0] for call in write.call_args_list]
        self.assertEqual(sum("reconcile-review.yml/dispatches" in row for row in endpoints), 1)
        self.assertEqual(sum("sync-ready-prs.yml/dispatches" in row for row in endpoints), 0)
        self.assertTrue(any(row["result"].startswith("failed:") for row in result))


class ProducerPathStages(unittest.TestCase):
    """The dispatch boundary, not hand-crafted records, keeps stages separate."""

    class Clock:
        def __init__(self, when):
            self.when = when

        def now(self, tz=None):
            return self.when

    def test_a_deferred_dispatch_keeps_detection_earlier_than_dispatch(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
               comments=[command(minutes_ago=60)],
               runs=[run(1, 55, jobs=(("review", "failure"),))],
               checks=[{"name": "browser", "head_sha": HEAD, "status": "completed",
                        "conclusion": "success", "updated_at": at(50)}],
               created=70, updated=55)
        report = liveness.audit(observation(prs=[p]))
        row = plan_row(260)
        obligation = row["obligation"]
        comments = []
        clock = self.Clock(NOW)
        active = {"run": True}

        def stamped(cid, body):
            stamp = clock.when.isoformat().replace("+00:00", "Z")
            return {"id": cid, "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": f"https://api.github.com/repos/{REPO}/issues/260",
                    "body": body, "created_at": stamp, "updated_at": stamp,
                    "html_url": f"https://github.com/{REPO}/pull/260#issuecomment-{cid}"}

        def pages(endpoint):
            if "/comments" in endpoint:
                return [list(comments)]
            if "/runs?" in endpoint:
                runs = ([{"id": 50, "status": "in_progress"}] if active["run"] else [])
                return [{"total_count": len(runs), "workflow_runs": runs}]
            raise AssertionError(endpoint)

        def gh(endpoint, *args):
            if "/comments" in endpoint:
                comments.append(stamped(1000 + len(comments), args[-1].split("=", 1)[1]))
                return None
            if "dispatches" in endpoint:
                return None
            raise AssertionError(endpoint)

        env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main"}
        with patch.dict(os.environ, env), patch.object(watchdog, "datetime", clock), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh):
            first = watchdog.recover_live(report, "reconcile-review.yml", plan=[row])
        self.assertTrue(any(row["result"] == "deduplicated-active" for row in first))
        self.assertTrue(any("central-ai-obligation-detected" in row["body"]
                            for row in comments))

        active["run"] = False
        clock.when = NOW + timedelta(minutes=10)
        with patch.dict(os.environ, env), patch.object(watchdog, "datetime", clock), \
             patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0), \
             patch.object(watchdog.review, "pages", side_effect=pages), \
             patch.object(watchdog.review, "gh", side_effect=gh):
            second = watchdog.recover_live(report, "reconcile-review.yml", plan=[row])
        self.assertTrue(any(row["result"] == "dispatched-unverified" for row in second))

        clock.when = NOW + timedelta(minutes=20)
        comments.append(stamped(2000, f"<!-- central-ai-obligation-outcome "
                                      f"obligation={obligation} state=completed -->"))
        records = liveness.recovery_records(
            {260: comments}, REPO, numbers=[260])[obligation]
        self.assertEqual(records["detected_at"], liveness.iso(NOW))
        self.assertEqual(records["dispatched_at"], liveness.iso(NOW + timedelta(minutes=10)))
        self.assertEqual(records["resolved_at"], liveness.iso(NOW + timedelta(minutes=20)))

        metrics = liveness.latency_metrics(report["obligations"], {**liveness.THRESHOLDS},
                                           {obligation: records},
                                           now=NOW + timedelta(minutes=20))
        self.assertEqual(metrics["stall_to_detection_seconds"]["observed"], 1)
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["p50"], 10 * 60)
        self.assertEqual(metrics["dispatch_to_resolution_seconds"]["p50"], 10 * 60)
        self.assertEqual(metrics["unknown_stages"], [])


class RecoveryMetrics(unittest.TestCase):
    def test_percentiles_ignore_missing_values(self):
        self.assertIsNone(liveness.percentile([], 0.5))
        self.assertIsNone(liveness.percentile([None], 0.95))
        self.assertEqual(liveness.percentile([10], 0.95), 10.0)
        self.assertEqual(liveness.percentile([0, 10], 0.5), 5.0)
        self.assertEqual(liveness.percentile([0, 10, 20], 0.95), 19.0)

    def stalled_row(self):
        return liveness.obligation(
            "command:x:1", "command", "x/y", 1, "stalled", NOW,
            created_at=NOW - timedelta(minutes=60),
            progress_at=NOW - timedelta(minutes=40))

    def test_the_three_stages_are_measured_separately(self):
        # The threshold was crossed 25 minutes ago; detection is a recorded
        # event at 20, dispatch at 10 and resolution at 5.
        records = {"command:x:1": {"detected_at": at(20), "dispatched_at": at(10),
                                   "resolved_at": at(5)}}
        metrics = liveness.latency_metrics([self.stalled_row()],
                                           {**liveness.THRESHOLDS}, records)
        self.assertEqual(metrics["stall_to_detection_seconds"]["p50"], 5 * 60)
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["p50"], 10 * 60)
        self.assertEqual(metrics["dispatch_to_resolution_seconds"]["p50"], 5 * 60)
        self.assertEqual(metrics["unknown_stages"], [])

    def test_detection_is_not_the_threshold_crossing(self):
        # Without a detection record, detection->dispatch cannot borrow the
        # stall wait; the outstanding time stays in stall->detection.
        records = {"command:x:1": {"dispatched_at": at(10)}}
        metrics = liveness.latency_metrics([self.stalled_row()],
                                           {**liveness.THRESHOLDS}, records, now=NOW)
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["observed"], 0)
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["outstanding"], 0)
        self.assertEqual(metrics["stall_to_detection_seconds"]["outstanding"], 1)

    def test_resolved_rows_still_contribute_completed_samples(self):
        resolved = liveness.obligation(
            "command:x:2", "command", "x/y", 2, "completed", NOW,
            created_at=NOW - timedelta(minutes=90),
            progress_at=NOW - timedelta(minutes=60))
        records = {"command:x:2": {"detected_at": at(40), "dispatched_at": at(30),
                                   "resolved_at": at(10)},
                   # A merged PR is no longer projected, but its record is
                   # still completed evidence.
                   "pr:x:9": {"detected_at": at(50), "dispatched_at": at(45),
                              "resolved_at": at(5)}}
        metrics = liveness.latency_metrics([resolved], {**liveness.THRESHOLDS}, records)
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["observed"], 2)
        self.assertEqual(metrics["dispatch_to_resolution_seconds"]["observed"], 2)

    def test_oldest_outstanding_is_waiting_age_not_a_completed_sample(self):
        metrics = liveness.latency_metrics([self.stalled_row()],
                                           {**liveness.THRESHOLDS}, now=NOW)
        detection = metrics["stall_to_detection_seconds"]
        self.assertEqual(detection["observed"], 0)
        self.assertEqual(detection["outstanding"], 1)
        self.assertEqual(detection["oldest_outstanding_seconds"], 25 * 60)
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["outstanding"], 0)

    def test_missing_dispatch_evidence_stays_unknown(self):
        metrics = liveness.latency_metrics([self.stalled_row()],
                                           {**liveness.THRESHOLDS})
        self.assertEqual(metrics["stall_to_detection_seconds"]["observed"], 0)
        self.assertIsNone(metrics["detection_to_dispatch_seconds"]["p50"])
        self.assertIsNone(
            metrics["dispatch_to_resolution_seconds"]["oldest_outstanding_seconds"])
        self.assertIn("dispatch_to_resolution_seconds", metrics["unknown_stages"])

    def test_recovery_records_require_trusted_markers_and_stay_separate(self):
        obligation_id = f"command:{REPO}:260:{COMMAND_ID}"
        dispatch = comment(1, f"<!-- central-ai-obligation-dispatch obligation={obligation_id} "
                              f"workflow=reconcile-review.yml state=requested "
                              f"detected={at(30)} attempt=1 -->", 20)
        outcome = comment(2, f"<!-- central-ai-obligation-outcome "
                             f"obligation={obligation_id} state=escalated -->", 5)
        forged = comment(3, f"<!-- central-ai-obligation-dispatch obligation={obligation_id} "
                            "workflow=evil.yml state=requested -->", 1,
                         login="attacker", user_type="User")
        record = liveness.recovery_records(
            {260: [dispatch, outcome, forged]}, REPO, numbers=[260])[obligation_id]
        self.assertEqual(record["detected_at"], at(30))
        self.assertEqual(record["dispatched_at"], at(20))
        self.assertEqual(record["dispatch_attempt"], 1)
        self.assertEqual(record["resolved_at"], at(5))
        self.assertNotEqual(record["dispatched_at"], record["resolved_at"])

    def test_issue_obligation_records_come_from_issue_comments(self):
        obligation_id = f"issue:{REPO}:303"
        issue = {"number": 303, "state": "open", "labels": [{"name": "ai-task"}],
                 "created_at": at(120), "updated_at": at(60),
                 "comments": [
                     comment(1, f"<!-- central-ai-obligation-dispatch "
                                f"obligation={obligation_id} workflow=implement.yml "
                                f"state=requested detected={at(44)} attempt=1 -->",
                             30, number=303),
                     comment(2, f"<!-- central-ai-obligation-outcome "
                                f"obligation={obligation_id} state=completed -->",
                             10, number=303)]}
        metrics = liveness.audit(observation(issues=[issue]))["metrics"]
        self.assertEqual(metrics["detection_to_dispatch_seconds"]["observed"], 1)
        self.assertEqual(metrics["dispatch_to_resolution_seconds"]["observed"], 1)

    def test_queue_waits_and_outages_are_attributed_separately(self):
        p = pr(runs=[run(1, 1, status="queued", conclusion=None)])
        report = liveness.audit(observation(
            prs=[p],
            heartbeat={"watchdog_last_success": at(120),
                       "reconciler_last_success": at(5)},
            unknowns=["comments unavailable for PR #260", "capacity: run queued"]))
        attribution = report["metrics"]["attribution"]
        self.assertEqual(attribution["queue_wait_observations"], 1)
        self.assertEqual(attribution["scheduler_heartbeat_missed"], ["watchdog"])
        self.assertEqual(attribution["api_degraded"],
                         ["comments unavailable for PR #260"])


class ArmingObligations(unittest.TestCase):
    """Armed native auto-merge invariants and the required AI-policy context."""

    def armed(self, **change):
        return pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]",
                  created=80, updated=70, **change)

    def test_armed_on_draft_is_stalled_and_clears_when_ready(self):
        p = self.armed(draft=True, auto_merge={"merge_method": "squash"})
        row = rows(liveness.audit(observation(prs=[p])))[f"arm:{REPO}:260:draft"]
        self.assertEqual(row["state"], "stalled")
        self.assertEqual(row["detail"], "armed-on-draft")
        p["draft"] = False
        self.assertNotIn(f"arm:{REPO}:260:draft", rows(liveness.audit(observation(prs=[p]))))

    def test_armed_but_stuck_clears_when_progress_is_possible(self):
        p = self.armed(auto_merge={"merge_method": "squash"}, mergeable_state="blocked")
        self.assertEqual(rows(liveness.audit(observation(prs=[p])))[
            f"arm:{REPO}:260:stuck"]["state"], "stalled")
        p["mergeable_state"] = "clean"
        self.assertNotIn(f"arm:{REPO}:260:stuck", rows(liveness.audit(observation(prs=[p]))))

    def test_unarmed_pr_projects_no_arming_obligation(self):
        found = rows(liveness.audit(observation(
            prs=[self.armed(mergeable_state="blocked")])))
        self.assertEqual([key for key in found if key.startswith("arm:")], [])

    def test_missing_policy_is_stalled_then_clears_on_success(self):
        p = self.armed(statuses=[])
        self.assertEqual(rows(liveness.audit(observation(prs=[p])))[
            f"arm:{REPO}:260:policy"]["detail"], "policy-missing")
        p["statuses"] = [{"context": "central-ai/ai-policy", "state": "success",
                          "updated_at": at(1)}]
        self.assertNotIn(f"arm:{REPO}:260:policy", rows(liveness.audit(observation(prs=[p]))))

    def test_stale_pending_policy_clears_on_success(self):
        p = self.armed(statuses=[{"context": "central-ai/ai-policy", "state": "pending",
                                  "updated_at": at(90)}])
        self.assertEqual(rows(liveness.audit(observation(prs=[p])))[
            f"arm:{REPO}:260:policy"]["detail"], "policy-stale")
        p["statuses"][0]["state"] = "success"
        self.assertNotIn(f"arm:{REPO}:260:policy", rows(liveness.audit(observation(prs=[p]))))

    def test_bounded_policy_recovery_resets_the_stall_window(self):
        status = {"context": "central-ai/ai-policy", "state": "pending",
                  "updated_at": at(90)}
        p = self.armed(statuses=[status])
        self.assertIn(f"arm:{REPO}:260:policy", rows(liveness.audit(observation(prs=[p]))))
        marker = (f"<!-- central-ai-auto-merge-policy-recovery head={HEAD} "
                  f"base={BASE_TIP} claim=7 attempt=1 outcome=blocked -->")
        p = self.armed(statuses=[status], comments=[comment(9, marker, 5)])
        self.assertNotIn(f"arm:{REPO}:260:policy",
                         rows(liveness.audit(observation(prs=[p]))))


class MergedClosureAdvisories(unittest.TestCase):
    """A merged AI PR whose delivery issue is still open is visible, then clears."""

    def merged(self, state):
        return {"number": 99, "issue": 86, "issue_state": state,
                "merged_at": at(30), "html_url": "u"}

    def test_merged_pr_with_open_issue_is_an_advisory_and_clears(self):
        report = liveness.audit(observation(merged_pull_requests=[self.merged("open")]))
        self.assertEqual(report["advisories"][0]["detail"], "merged-but-issue-not-closed")
        self.assertEqual(liveness.audit(observation(
            merged_pull_requests=[self.merged("closed")]))["advisories"], [])

    def test_a_follow_up_open_pr_excludes_the_merged_issue_advisory(self):
        # The issue is still being delivered by a continuation PR: not abandoned.
        follow = pr(number=101, login="central-ai-publisher[bot]", user_type="Bot",
                    head_ref="ai/issue-86")
        report = liveness.audit(observation(
            merged_pull_requests=[self.merged("open")], prs=[follow]))
        self.assertEqual(report["advisories"], [])


class SettingsAdvisories(unittest.TestCase):
    """Repository settings negatives are owner-visible and clear on correction."""

    def test_auto_merge_disabled_is_an_advisory_and_clears(self):
        report = liveness.audit(observation(settings={"allow_auto_merge": False}))
        self.assertEqual(report["advisories"][0]["detail"], "allow-auto-merge-disabled")
        self.assertEqual(liveness.audit(
            observation(settings={"allow_auto_merge": True}))["advisories"], [])

    def test_ruleset_bypass_is_an_advisory_and_clears(self):
        report = liveness.audit(observation(
            settings={"allow_auto_merge": True, "bypass_actors": [{"actor_id": 5}]}))
        self.assertEqual(report["advisories"][0]["detail"], "ruleset-bypass-non-empty")
        self.assertEqual(liveness.audit(observation(
            settings={"allow_auto_merge": True, "bypass_actors": []}))["advisories"], [])


class RepositoryAdvisories(unittest.TestCase):
    """Repo-level breaks are alerted, never dispatched, and clear on success."""

    def main_run(self, conclusion, name="CI", event="push", branch="main", minutes=30):
        return {"id": 1, "name": name, "event": event, "head_branch": branch,
                "status": "completed", "conclusion": conclusion,
                "created_at": at(minutes), "updated_at": at(minutes)}

    def test_failed_post_merge_run_is_an_advisory_and_clears(self):
        row = liveness.audit(observation(
            recent_runs=[self.main_run("failure")]))["advisories"][0]
        self.assertEqual(row["id"], f"main:{REPO}:CI")
        self.assertEqual(row["detail"], "post-merge-main-failure")
        self.assertEqual(liveness.audit(observation(
            recent_runs=[self.main_run("success")]))["advisories"], [])

    def test_superseded_cancelled_run_does_not_alert(self):
        self.assertEqual(liveness.audit(observation(
            recent_runs=[self.main_run("cancelled")]))["advisories"], [])

    def test_non_base_or_non_push_runs_are_ignored(self):
        self.assertEqual(liveness.audit(observation(recent_runs=[
            self.main_run("failure", branch="feature"),
            self.main_run("failure", event="workflow_run")]))["advisories"], [])

    def test_alert_includes_repository_advisories(self):
        report = liveness.audit(observation(recent_runs=[self.main_run("failure")]))
        plan = watchdog.alert_plan(report)
        self.assertEqual(plan["action"], "create")
        self.assertIn(f"main:{REPO}:CI", plan["body"])


class HeldPullRequests(unittest.TestCase):
    """An owner-held draft needs no CI, but an armed draft is still reported."""

    def test_held_draft_projects_no_ci_but_an_armed_draft_is_still_reported(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]", draft=True,
               owner_draft_hold=True, auto_merge={"merge_method": "squash"},
               created=80, updated=70)
        found = rows(liveness.audit(observation(prs=[p])))
        self.assertEqual([key for key in found if key.startswith("ci:")], [])
        self.assertEqual(found[f"arm:{REPO}:260:draft"]["detail"], "armed-on-draft")

    def test_automation_draft_is_not_a_hold_for_ci_projection(self):
        p = pr(head_ref="ai/issue-362", login="central-ai-publisher[bot]", draft=True,
               owner_draft_hold=False, created=80, updated=70)
        found = rows(liveness.audit(observation(prs=[p])))
        self.assertIn(f"ci:{REPO}:260:browser", found)
        self.assertNotEqual(found[f"pr:{REPO}:260"]["state"], "held")


class RollingAlert(unittest.TestCase):
    """One auto-closing alert issue instead of one filing per stall."""

    def report(self, states):
        return {"obligations": [{"id": f"pr:{REPO}:{index}", "state": state,
                                 "detail": "detail", "next_action": "next"}
                                for index, state in enumerate(states)]}

    def test_plan_creates_updates_and_closes(self):
        self.assertEqual(watchdog.alert_plan(self.report(["waiting"]))["action"], "none")
        self.assertEqual(watchdog.alert_plan(self.report(["stalled"]))["action"], "create")
        self.assertEqual(watchdog.alert_plan(self.report(["stalled"]), 7)["action"], "update")
        self.assertEqual(watchdog.alert_plan(self.report(["waiting"]), 7)["action"], "close")


if __name__ == "__main__":
    unittest.main()
