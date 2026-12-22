"""One draft-ownership and freshness decision across review, sync, liveness
and recovery (#540, Rudiment #482).

Only GitHub/API/CLI boundaries are mocked. The production reconciliation scan,
branch-sync discovery/update policy, liveness projection and recovery
classifier run for real.
"""
import copy
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
sys.path.insert(0, str(ROOT / "tests"))

import liveness  # noqa: E402
import reconcile  # noqa: E402
import recovery_driver as driver  # noqa: E402
import recovery_policy  # noqa: E402
import review  # noqa: E402
import watchdog  # noqa: E402
import test_delivery_liveness as live_fixtures  # noqa: E402
import test_recovery_driver as driver_fixtures  # noqa: E402

spec = importlib.util.spec_from_file_location("branch_sync", ROOT / "scripts/branch-sync/sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

REPO = "r0w4n/Rudiment"
APP = "central-ai-publisher[bot]"
HEAD, OLD, BASE, ADVANCED = "a" * 40, "b" * 40, "c" * 40, "d" * 40
POLICY = "e" * 40
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
STAMP = "2026-12-18T18:00:00Z"


def bot_comment(cid, body, number=42):
    return {"id": cid, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
            "created_at": STAMP, "updated_at": STAMP,
            "html_url": f"https://github.com/{REPO}/pull/{number}#issuecomment-{cid}"}


# ---------------------------------------------------------------------------
# The recorded Rudiment #482 shape.
# ---------------------------------------------------------------------------

def incident_comments(include_revision_status=True):
    """Automation draft, completed implementation, changes-required review,
    revision handoff and a successful revision producing a new head."""
    rows = [
        bot_comment(1, f"<!-- central-ai-implementation issue=3 phase=completed "
                       f"attempt=1 max=3 head={OLD} checkpoint=none run=7 -->"),
        bot_comment(2, f"<!-- central-ai-chain-review run=8 attempt=1 round=1 "
                       f"head={OLD} base={BASE} -->\n"
                       "Independent review requested by the trusted workflow."),
        bot_comment(3, f"<!-- central-ai-advisory-review comment=2 -->\n"
                       f"### Independent AI review: changes_required\n"
                       f"Reviewed commit: `{OLD}` (base `{BASE}`).\n\n"
                       f"```text\nCoverage: 1 file\n```"),
        bot_comment(4, f"<!-- central-ai-chain-handoff run=9 attempt=1 round=1 "
                       f"head={OLD} base={BASE} -->"),
    ]
    if include_revision_status:
        rows.append(bot_comment(5, "<!-- central-ai-revision comment=4 "
                                   "status=completed run=9 -->"))
    return rows


class DraftHub:
    """Recorded #482 state served through the real GitHub read boundaries."""

    def __init__(self, include_revision_status=True):
        self.p = {
            "number": 42, "state": "open", "merged": False, "draft": True,
            "user": {"login": APP}, "body": "<!-- central-ai-generated-pr -->",
            "changed_files": 1,
            "head": {"ref": "ai/issue-3", "sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
            "mergeable": True, "mergeable_state": "blocked",
        }
        self.comments = incident_comments(include_revision_status)
        self.runs = [{"id": 9, "status": "completed", "conclusion": "success",
                      "display_title": "AI review PR #42", "event": "workflow_dispatch",
                      "head_sha": OLD, "html_url": "https://github.com/r/actions/runs/9"}]
        self.dispatches = []
        self.compare = "ahead"

    def api(self, endpoint):
        if endpoint.endswith("/pulls/42"):
            return copy.deepcopy(self.p)
        if endpoint.endswith("/git/ref/heads/main"):
            return {"object": {"sha": ADVANCED}}
        if "/compare/" in endpoint:
            pair = endpoint.rsplit("/", 1)[1]
            reviewed, current = pair.split("...", 1)
            return {"status": "identical" if reviewed == current else self.compare}
        if endpoint.endswith("/issues/3"):
            return {"state": "open", "body": "Implement the requested change",
                    "user": {"login": "r0w4n"}}
        if "/git/commits/" in endpoint:
            return {"tree": {"sha": "d" * 40}}
        if "/issues/comments/" in endpoint:
            wanted = endpoint.rsplit("/", 1)[1]
            return copy.deepcopy(next(c for c in self.comments if str(c["id"]) == wanted))
        if "/actions/runs/" in endpoint:
            wanted = int(endpoint.rsplit("/", 1)[1])
            return copy.deepcopy(next(r for r in self.runs if r["id"] == wanted))
        raise AssertionError(endpoint)

    def pages(self, endpoint):
        if "/pulls?state=open" in endpoint:
            return [[copy.deepcopy(self.p)]]
        if "/files?" in endpoint:
            return [[{"filename": "a.py", "sha": "a" * 40}]]
        if "/issues/3/comments?" in endpoint:
            return [[]]
        if "/pulls/42/reviews?" in endpoint:
            return [[]]
        if "/comments?" in endpoint:
            return [copy.deepcopy(self.comments)]
        if "/runs?status=" in endpoint:
            state = endpoint.split("status=")[1].split("&")[0]
            return [{"workflow_runs": [copy.deepcopy(r) for r in self.runs
                                      if r["status"] == state]}]
        if "/check-runs?" in endpoint:
            sha = endpoint.split("/commits/")[1].split("/")[0]
            return [{"check_runs": [{"name": "CI", "head_sha": sha,
                                     "status": "completed", "conclusion": "success"}]}]
        raise AssertionError(endpoint)

    def gh(self, endpoint, *args):
        if endpoint.endswith("/comments"):
            body = next(x[5:] for x in args if x.startswith("body="))
            row = bot_comment(len(self.comments) + 1, body)
            self.comments.append(row)
            return json.dumps(row).encode()
        if endpoint.endswith("/dispatches"):
            self.dispatches.append(args)
            self.runs.append({"id": 10 + len(self.dispatches), "status": "queued",
                              "conclusion": None, "display_title": "AI review PR #42",
                              "event": "workflow_dispatch", "head_sha": HEAD})
            return b""
        raise AssertionError(endpoint)

    def scan(self):
        env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
               "AUTOMATION_PR_AUTHOR": APP, "GITHUB_RUN_ID": "10",
               "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_run",
               "REQUIRED_CHECKS": '["CI"]', "REVIEW_ROUTER": "adversarial-review.yml",
               "CENTRAL_SHA": POLICY, "SYNC_BEFORE_REVIEW": "true"}
        with patch.dict(os.environ, env), \
                patch.object(review, "api", side_effect=self.api), \
                patch.object(review, "pages", side_effect=self.pages), \
                patch.object(review, "gh", side_effect=self.gh), \
                patch.object(reconcile, "report_delivery"), \
                patch.object(reconcile.time, "sleep"), \
                patch.object(reconcile, "datetime") as dates:
            dates.now.side_effect = lambda _: NOW
            return reconcile.scan()


class ReconcileDraftDeadlockTests(unittest.TestCase):
    def test_additive_base_advance_does_not_make_review_wait_for_sync(self):
        hub = DraftHub()
        hub.scan()
        # Exactly one bounded attempt was reserved and dispatched for the new
        # head; the draft is not a reason to wait for branch synchronization.
        self.assertEqual(len(hub.dispatches), 1)
        reservations = [c for c in hub.comments if "central-ai-chain-recovery run=" in c["body"]]
        self.assertEqual(len(reservations), 1)
        self.assertIn(f"head={HEAD} base={BASE}", reservations[0]["body"])
        # The recovery driver names the same transition, and it is a class the
        # sweep itself can execute (not a dispatch it cannot name).
        classification = driver.classify(
            driver_fixtures.pr(number=42, head=HEAD, base=BASE, draft=True,
                               mergeable=True, mergeable_state="blocked",
                               owner_draft_hold=False),
            hub.comments, driver_fixtures.observation(), NOW,
            policy_revision=POLICY, base_contains=lambda reviewed, live: True)
        self.assertEqual(classification["class"], "review")
        self.assertIn(classification["class"], watchdog.SWEEP_OWNED)

    def test_duplicate_wakeup_after_dispatch_is_a_noop(self):
        hub = DraftHub()
        hub.scan()
        hub.scan()
        self.assertEqual(len(hub.dispatches), 1)

    def test_diverged_base_defers_instead_of_reviewing_unverifiable_evidence(self):
        hub = DraftHub()
        hub.compare = "diverged"
        hub.scan()
        self.assertEqual(hub.dispatches, [])

    def test_dirty_conflict_defers_review_to_conflict_remediation(self):
        hub = DraftHub()
        hub.p.update({"mergeable": False, "mergeable_state": "dirty"})
        hub.scan()
        self.assertEqual(hub.dispatches, [])

    def prepare(self, include_revision_status=True):
        hub = DraftHub(include_revision_status)
        reservation = bot_comment(len(hub.comments) + 1,
                                  "<!-- central-ai-chain-recovery run=10 attempt=1 "
                                  f"head={HEAD} base={BASE} -->")
        hub.comments.append(reservation)
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            output = Path(tmp) / "output"
            event.write_text(json.dumps({
                "sender": {"login": "github-actions[bot]", "type": "Bot"},
                "inputs": {"pr_number": "42", "expected_head": HEAD,
                           "expected_base": BASE,
                           "reservation_id": str(reservation["id"])}}))
            env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "PR_NUMBER": "42",
                   "AUTOMATION_PR_AUTHOR": APP, "GITHUB_RUN_ID": "11",
                   "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": "refs/heads/main",
                   "GITHUB_EVENT_NAME": "workflow_dispatch",
                   "GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(output),
                   "REQUIRED_CHECKS": '["CI"]', "AUTO_ROUND": "1",
                   "EXPECTED_HEAD": HEAD, "SYNC_BEFORE_REVIEW": "true",
                   "CENTRAL_SHA": POLICY}
            with patch.dict(os.environ, env), \
                    patch.object(review, "api", side_effect=hub.api), \
                    patch.object(review, "pages", side_effect=hub.pages), \
                    patch.object(review, "gh", side_effect=hub.gh), \
                    patch.object(review, "report_delivery"):
                review.prepare_round()
            return output.read_text() if output.exists() else ""

    def test_review_preparation_requests_the_next_round_after_a_completed_revision(self):
        output = self.prepare(include_revision_status=True)
        self.assertIn("comment_id=", output)

    def test_review_preparation_does_not_replay_an_unresolved_handoff(self):
        output = self.prepare(include_revision_status=False)
        self.assertEqual(output, "")


class RevisionHandoffTests(unittest.TestCase):
    def rows(self, include_status):
        p = {"number": 42, "state": "open", "merged": False, "draft": True,
             "user": {"login": APP},
             "body": "<!-- central-ai-generated-pr -->",
             "head": {"ref": "ai/issue-3", "sha": HEAD, "repo": {"full_name": REPO}},
             "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}}}
        return p, incident_comments(include_status)

    def test_a_completed_revision_closes_its_handoff_for_a_new_head(self):
        p, rows = self.rows(include_status=True)
        self.assertEqual(recovery_policy.terminal_evidence(rows, p, POLICY), "")

    def test_an_unresolved_handoff_still_suppresses_replay(self):
        p, rows = self.rows(include_status=False)
        self.assertEqual(recovery_policy.terminal_evidence(rows, p, POLICY),
                         "revision-handoff")


class RevisionStatusConsistencyTests(unittest.TestCase):
    def test_published_pending_does_not_supersede_a_fresh_review(self):
        p = DraftHub().p
        status = bot_comment(60, "<!-- central-ai-revision comment=4 "
                                 "status=published-pending-reconciliation run=9 -->")
        request = bot_comment(70, f"<!-- central-ai-chain-review run=11 attempt=1 "
                                  f"round=1 head={HEAD} base={BASE} -->\n"
                                  "Independent review requested by the trusted workflow.")
        self.assertFalse(review.review_superseded(p, [status, request], "70", "71", "11"))

    def test_accepted_revision_still_owns_the_branch(self):
        p = DraftHub().p
        status = bot_comment(60, "<!-- central-ai-revision comment=4 "
                                 "status=accepted run=9 -->")
        request = bot_comment(70, f"<!-- central-ai-chain-review run=11 attempt=1 "
                                  f"round=1 head={HEAD} base={BASE} -->\n"
                                  "Independent review requested by the trusted workflow.")
        self.assertTrue(review.review_superseded(p, [status, request], "70", "71", "11"))

    def test_published_pending_revision_is_not_an_active_worker(self):
        pull = driver_fixtures.pr(draft=True)
        rows = [driver_fixtures.comment("<!-- central-ai-revision comment=4 "
                                        "status=published-pending-reconciliation run=9 -->", 10)]
        row = driver.classify(pull, rows, driver_fixtures.observation(),
                              driver_fixtures.NOW, policy_revision=driver_fixtures.POLICY)
        self.assertNotEqual(row["class"], "in-flight")


# ---------------------------------------------------------------------------
# Liveness and recovery ownership.
# ---------------------------------------------------------------------------

class LivenessDraftOwnershipTests(unittest.TestCase):
    def ai_pr(self, **change):
        row = live_fixtures.pr(head_ref="ai/issue-362", login=APP, draft=True,
                               created=40, updated=30, **change)
        return row

    def projection(self, p):
        observation = live_fixtures.observation(prs=[p])
        observation["required_checks"] = []
        return live_fixtures.rows(liveness.audit(observation))

    def test_automation_draft_is_actionable_automation_work(self):
        row = self.projection(self.ai_pr(owner_draft_hold=False))[f"pr:{REPO}:260"]
        self.assertEqual(row["state"], "stalled")
        self.assertEqual(row["owner"], "automation")
        self.assertIn(row["state"], liveness.ACTIONABLE)

    def test_owner_draft_conversion_remains_an_owner_hold(self):
        row = self.projection(self.ai_pr(owner_draft_hold=True))[f"pr:{REPO}:260"]
        self.assertEqual(row["state"], "held")
        self.assertEqual(row["owner"], "owner")
        self.assertIn("Owner draft hold", row["detail"])

    def test_ambiguous_draft_ownership_fails_closed(self):
        row = self.projection(self.ai_pr(owner_draft_hold=None))[f"pr:{REPO}:260"]
        self.assertEqual(row["state"], "held")
        self.assertEqual(row["owner"], "owner")
        self.assertIn("unverified", row["detail"])

    def test_ai_no_merge_and_human_veto_still_hold_an_automation_draft(self):
        for change in ({"labels": [{"name": "ai-no-merge"}]},
                       {"reviews": [{"id": 9, "state": "CHANGES_REQUESTED",
                                     "user": {"login": "r0w4n", "type": "User"}}]}):
            with self.subTest(change=change):
                row = self.projection(self.ai_pr(owner_draft_hold=False, **change))[f"pr:{REPO}:260"]
                self.assertEqual(row["state"], "held")
                self.assertEqual(row["owner"], "owner")

    def test_human_created_draft_is_not_automation_owned(self):
        p = live_fixtures.pr(head_ref="feature", login="r0w4n", user_type="User",
                             draft=True, owner_draft_hold=False,
                             comments=[live_fixtures.command(minutes_ago=30)],
                             created=40, updated=30)
        row = live_fixtures.rows(liveness.audit(live_fixtures.observation(prs=[p])))[
            f"command:{REPO}:260:{live_fixtures.COMMAND_ID}"]
        self.assertEqual(row["state"], "held")
        self.assertEqual(row["owner"], "owner")


class RecoveryDriverDraftOwnershipTests(unittest.TestCase):
    def classify(self, **change):
        pull = driver_fixtures.pr(draft=True, **change)
        return driver.classify(pull, [], driver_fixtures.observation(), driver_fixtures.NOW,
                               policy_revision=driver_fixtures.POLICY)

    def test_automation_draft_is_routed_to_review(self):
        row = self.classify(owner_draft_hold=False)
        self.assertEqual(row["class"], "review")
        self.assertTrue(row["dispatchable"])

    def test_owner_draft_conversion_is_a_hold(self):
        row = self.classify(owner_draft_hold=True)
        self.assertEqual(row["class"], "held")
        self.assertFalse(row["dispatchable"])

    def test_ambiguous_draft_ownership_is_a_hold(self):
        row = self.classify(owner_draft_hold=None)
        self.assertEqual(row["class"], "held")
        self.assertFalse(row["dispatchable"])

    def test_human_draft_is_not_reported_as_sweep_owned_review(self):
        row = self.classify(owner_draft_hold=False,
                            user={"login": "r0w4n", "type": "User"})
        self.assertEqual(row["class"], "held")
        self.assertFalse(row["dispatchable"])


class OwnerDraftTimelineTests(unittest.TestCase):
    def event(self, name, login="r0w4n", kind="User", at="2026-12-18T00:00:00Z", cid=1):
        return {"event": name, "actor": {"login": login, "type": kind},
                "created_at": at, "id": cid}

    def test_latest_owner_transition_owns_the_draft(self):
        self.assertFalse(review.owner_draft_hold_events([]))
        self.assertTrue(review.owner_draft_hold_events([self.event("convert_to_draft")]))
        self.assertFalse(review.owner_draft_hold_events(
            [self.event("convert_to_draft", at="2026-12-18T00:00:00Z"),
             self.event("ready_for_review", at="2026-12-18T01:00:00Z")]))
        self.assertTrue(review.owner_draft_hold_events(
            [self.event("ready_for_review"), self.event("convert_to_draft", cid=2)]))

    def test_only_owner_user_transitions_count(self):
        self.assertFalse(review.owner_draft_hold_events(
            [self.event("convert_to_draft", login="central-ai-publisher[bot]", kind="Bot")]))
        self.assertFalse(review.owner_draft_hold_events(
            [self.event("convert_to_draft", login="someone")]))


# ---------------------------------------------------------------------------
# Branch-sync targeting.
# ---------------------------------------------------------------------------

class BranchSyncTargetingTests(unittest.TestCase):
    def env(self, **change):
        return {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
                "AUTOMATION_PR_AUTHOR": APP, "PR_NUMBER": "42", **change}

    def test_discovery_keeps_owner_holds_and_admits_automation_drafts(self):
        rows = [driver_fixtures.pr(), {**driver_fixtures.pr(number=43), "draft": True},
                {**driver_fixtures.pr(number=47), "draft": True},
                {**driver_fixtures.pr(number=46), "labels": [{"name": "ai-no-merge"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, self.env(GITHUB_EVENT_NAME="push",
                                                GITHUB_REF="refs/heads/main",
                                                GITHUB_OUTPUT=str(output))), \
                    patch.object(sync.review, "pages", return_value=[rows]), \
                    patch.object(sync.review, "owner_draft_hold",
                                 side_effect=lambda p: p["number"] == 47):
                sync.discover()
            self.assertIn("prs=[42,43]", output.read_text())

    def test_automation_draft_is_not_continuously_updated(self):
        draft = {**driver_fixtures.pr(), "draft": True, "mergeable": True,
                 "mergeable_state": "blocked"}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, self.env(GITHUB_EVENT_NAME="push",
                                                CONTINUOUS_UPDATE="true",
                                                GITHUB_OUTPUT=str(output))), \
                    patch.object(sync, "current", return_value=draft), \
                    patch.object(sync, "busy", return_value=False), \
                    patch.object(sync, "base_tip", return_value=ADVANCED), \
                    patch.object(sync.review, "api",
                                 side_effect=[draft, {"status": "diverged"}, {"status": "ahead"}]), \
                    patch.object(sync.review, "gh") as gh, \
                    patch.object(sync.time, "sleep"):
                sync.run()
            gh.assert_not_called()
            self.assertIn("deferred", output.read_text())

    def test_automation_draft_updates_once_when_native_refresh_is_required(self):
        draft = {**driver_fixtures.pr(), "draft": True, "mergeable": True,
                 "mergeable_state": "behind"}
        updated = copy.deepcopy(draft)
        updated["head"]["sha"] = OLD
        updated["mergeable_state"] = "clean"
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, self.env(GITHUB_EVENT_NAME="push",
                                                CONTINUOUS_UPDATE="false",
                                                GITHUB_OUTPUT=str(output))), \
                    patch.object(sync, "current", side_effect=[draft, draft, updated]), \
                    patch.object(sync, "busy", return_value=False), \
                    patch.object(sync, "base_tip", return_value=ADVANCED), \
                    patch.object(sync.review, "api",
                                 side_effect=[draft, {"status": "diverged"},
                                              {"parents": [{"sha": HEAD}, {"sha": ADVANCED}]}]), \
                    patch.object(sync.review, "gh") as gh:
                sync.run()
            self.assertEqual(sum("update-branch" in str(call) for call in gh.call_args_list), 1)
            self.assertIn("expected_head_sha=" + HEAD, str(gh.call_args_list[0]))

    def test_refresh_predicate_separates_additive_advance_from_real_need(self):
        p = driver_fixtures.pr(base=BASE, mergeable=True, mergeable_state="blocked")
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            with patch.object(review, "api", return_value={"status": "ahead"}) as api:
                self.assertEqual(review.branch_refresh_required(p, ADVANCED), "")
                api.assert_called_once()
            with patch.object(review, "api", return_value={"status": "diverged"}):
                self.assertEqual(review.branch_refresh_required(p, ADVANCED), "base-diverged")
            self.assertEqual(review.branch_refresh_required(
                {**p, "mergeable_state": "behind"}, ADVANCED), "native-up-to-date")
            self.assertEqual(review.branch_refresh_required(
                {**p, "mergeable": False, "mergeable_state": "dirty"}, ADVANCED), "conflict")
            self.assertEqual(review.branch_refresh_required(
                {**p, "head": {"sha": "short"}}, ADVANCED), "unknown")


# ---------------------------------------------------------------------------
# Collection of trusted draft provenance.
# ---------------------------------------------------------------------------

class DraftProvenanceCollectionTests(unittest.TestCase):
    def collect(self, timeline):
        env = {"GITHUB_REPOSITORY": live_fixtures.REPO, "APPROVED_BASE": "main",
               "OWNER": "r0w4n", "AUTOMATION_PR_AUTHOR": APP, "REQUIRED_CHECKS": "[]"}
        pull = live_fixtures.pr(head_ref="ai/issue-362", login=APP, draft=True,
                                created=20, updated=10)
        pull["number"] = 260

        def api(endpoint):
            if endpoint.endswith("/git/ref/heads/main"):
                return {"object": {"sha": live_fixtures.BASE_TIP}}
            if endpoint == f"repos/{live_fixtures.REPO}":
                return {"allow_auto_merge": True}
            if endpoint.endswith("/rulesets?per_page=100"):
                return []
            if endpoint.endswith("/issues/362"):
                return {"number": 362, "labels": [], "state": "open"}
            if "/actions/workflows/" in endpoint:
                return {"workflow_runs": []}
            if "/actions/runs?" in endpoint:
                return {"total_count": 0, "workflow_runs": []}
            if "/commits/" in endpoint:
                return {"commit": {"committer": {"date": live_fixtures.at(10)}}}
            if "/pulls?state=closed" in endpoint:
                return []
            raise AssertionError(endpoint)

        def pages(endpoint):
            if "/pulls?state=open" in endpoint:
                return [[pull]]
            if "/issues/260/comments" in endpoint:
                return [[]]
            if "/pulls/260/reviews" in endpoint:
                return [[]]
            if "/check-runs" in endpoint:
                return [{"check_runs": []}]
            if "/statuses" in endpoint:
                return [[]]
            if "/timeline" in endpoint:
                return timeline()
            if "/issues?labels=ai-task" in endpoint:
                return [[]]
            raise AssertionError(endpoint)

        with patch.dict(os.environ, env):
            return watchdog.collect(api=api, pages=pages)

    def test_owner_conversion_is_collected_for_a_draft(self):
        observed = self.collect(lambda: [[{"event": "convert_to_draft", "id": 1,
                                           "created_at": STAMP,
                                           "actor": {"login": "r0w4n", "type": "User"}}]])
        self.assertIs(observed["pull_requests"][0]["owner_draft_hold"], True)

    def test_unreadable_timeline_is_unknown_not_automation(self):
        def timeline():
            raise ValueError("timeline unavailable")
        observed = self.collect(timeline)
        self.assertIsNone(observed["pull_requests"][0]["owner_draft_hold"])
        self.assertTrue(any("draft ownership" in row for row in observed["unknowns"]))


if __name__ == "__main__":
    unittest.main()
