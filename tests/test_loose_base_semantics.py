"""One loose-base snapshot contract across review, handover, policy, arming,
status and recovery (#540).

Only GitHub/API/CLI boundaries are mocked: the production ancestry predicate,
record parsing, arm/invalidation decisions, policy assessment and recovery
classification run for real.
"""
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
sys.path.insert(0, str(ROOT / "tests"))

import assessments  # noqa: E402
import auto_merge  # noqa: E402
import handover  # noqa: E402
import merge  # noqa: E402
import policy_status  # noqa: E402
import recovery_driver as driver  # noqa: E402
import recovery_policy  # noqa: E402
import review  # noqa: E402
import status  # noqa: E402
import test_recovery_driver as recovery_fixtures  # noqa: E402

HEAD, BASE = "a" * 40, "b" * 40
ADVANCED, DIVERGED = "c" * 40, "f" * 40
REPO = "r0w4n/example"
POLICY = "e" * 40
DIGEST = "d" * 64
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
ISSUE_URL = f"https://api.github.com/repos/{REPO}/issues/42"
BOT = {"login": "github-actions[bot]", "type": "Bot"}
APP = "central-ai-publisher[bot]"
ENV = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
       "AUTOMATION_PR_AUTHOR": APP, "CENTRAL_SHA": POLICY,
       "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "10",
       "AI_POLICY_SHADOW": "true"}


def pr(base=BASE, head=HEAD, **changes):
    row = {"number": 42, "node_id": "PR_node", "state": "open", "merged": False,
           "draft": False, "labels": [], "user": {"login": APP, "type": "Bot"},
           "body": "<!-- central-ai-generated-pr -->",
           "head": {"sha": head, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
           "base": {"sha": base, "ref": "main", "repo": {"full_name": REPO}}}
    row.update(changes)
    return row


def trusted_comment(body, cid=9, created="2026-12-18T10:00:00Z"):
    return {"id": cid, "body": body, "user": dict(BOT), "issue_url": ISSUE_URL,
            "created_at": created, "updated_at": created}


def handover_status(base=BASE, head=HEAD, cid=9, claim="8", request="7", merge=1):
    return trusted_comment(
        f"<!-- central-ai-chain-status run=11 -->\n"
        f"<!-- central-ai-handover-pending head={head} base={base} request={request} "
        f"claim={claim} round=1 digest={DIGEST} merge={merge} -->", cid)


def passing_claim(base=BASE, head=HEAD, cid=8, merge=1):
    return trusted_comment(
        f"<!-- central-ai-advisory-review comment=7 -->\n"
        f"### Independent AI review: pass\n"
        f"Reviewed commit: `{head}` (base `{base}`).\n\n"
        f"```text\nCoverage: 1 file\n```\n"
        f"<!-- central-ai-review-ready head={head} base={base} round=1 "
        f"digest={DIGEST} merge={merge} -->", cid)


def request(base=BASE, head=HEAD, cid=7):
    return trusted_comment(
        f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={head} base={base} -->\n"
        "Independent review requested by the trusted workflow.", cid)


class SharedAncestryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_equal_base_short_circuits_without_an_api_read(self):
        with patch.object(review, "api") as api:
            self.assertTrue(review.base_contains(BASE, BASE))
            api.assert_not_called()

    def test_only_an_additive_advance_is_contained(self):
        for state, expected in (("ahead", True), ("identical", True),
                                ("behind", False), ("diverged", False), ("unknown", False)):
            with self.subTest(state=state), \
                    patch.object(review, "api", return_value={"status": state}):
                self.assertEqual(review.base_contains(BASE, ADVANCED), expected)

    def test_missing_or_malformed_commits_fail_closed(self):
        with patch.object(review, "api", return_value={"status": "ahead"}) as api:
            for reviewed, current in ((None, ADVANCED), (BASE, ""), ("short", ADVANCED),
                                      (BASE, "not-a-sha")):
                self.assertFalse(review.base_contains(reviewed, current))
            api.assert_not_called()

    def test_snapshot_validity_is_head_exact_and_base_loose(self):
        p = pr(base=ADVANCED)
        with patch.object(review, "api", return_value={"status": "ahead"}):
            self.assertTrue(review.snapshot_valid(p, HEAD, BASE))
            self.assertFalse(review.snapshot_valid(p, DIVERGED, BASE))
        with patch.object(review, "api", return_value={"status": "diverged"}):
            self.assertFalse(review.snapshot_valid(p, HEAD, BASE))
        self.assertFalse(review.snapshot_valid({**p, "state": "closed"}, HEAD, BASE))


class HandoverRecordTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_newest_record_for_the_head_is_selected_across_a_base_advance(self):
        p = pr(base=ADVANCED)
        self.assertEqual(recovery_policy.pending_handover(p, [handover_status()])["base"], BASE)
        newer = handover_status(base=ADVANCED, cid=10)
        self.assertEqual(recovery_policy.pending_handover(
            p, [handover_status(), newer])["base"], ADVANCED)

    def test_a_moved_head_or_untrusted_record_is_not_selected(self):
        p = pr(base=ADVANCED)
        self.assertIsNone(recovery_policy.pending_handover(
            p, [handover_status(head=DIVERGED)]))
        spoofed = {**handover_status(), "user": {"login": "attacker", "type": "User"}}
        self.assertIsNone(recovery_policy.pending_handover(p, [spoofed]))

    def test_stale_pending_is_base_aware(self):
        rows = [handover_status()]
        p = pr(base=ADVANCED)
        with patch.object(review, "api", return_value={"status": "ahead"}):
            self.assertFalse(handover.stale_pending(rows, p))
        with patch.object(review, "api", return_value={"status": "diverged"}):
            self.assertTrue(handover.stale_pending(rows, p))
        # A different head is stale regardless of base ancestry.
        with patch.object(review, "api", return_value={"status": "ahead"}):
            self.assertTrue(handover.stale_pending(
                rows, {**p, "head": {"sha": DIVERGED}}))


def arm_state(**changes):
    state = {"id": "PR_node", "number": 42, "state": "open", "merged": False,
             "draft": False, "head": HEAD, "expected_head": HEAD,
             "base": ADVANCED, "expected_base": BASE, "base_current": True,
             "base_ref": "main", "approved_base": "main", "policy": "success",
             "claim_current": True, "hold": False, "owner_draft_hold": False,
             "manual_acceptance": False, "review_decision": "APPROVED",
             "trusted_author": True, "claim": "51", "merge": "1", "feedback": False,
             "escalated": False}
    state.update(changes)
    return state


class ArmingTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_arm_decision_uses_containment_not_exact_base(self):
        self.assertEqual(auto_merge.arm_decision(arm_state()), (True, "eligible"))
        self.assertEqual(auto_merge.arm_decision(arm_state(base_current=False)),
                         (False, "base-mismatch"))
        # Missing ancestry evidence fails closed rather than falling back to
        # exact equality.
        self.assertEqual(auto_merge.arm_decision(arm_state(base_current=None)),
                         (False, "base-mismatch"))

    def test_invalidation_keeps_an_additive_advance_and_disarms_divergence(self):
        armed = {"head": HEAD, "base": BASE, "base_ref": "main", "policy": "success",
                 "review_decision": "APPROVED", "manual_acceptance": False}
        current = {"head": HEAD, "base": ADVANCED, "base_ref": "main", "state": "open",
                   "merged": False, "draft": False, "owner_draft_hold": False,
                   "hold": False, "manual_acceptance": False,
                   "review_decision": "APPROVED", "policy": "success",
                   "claim_current": True}
        self.assertIsNone(auto_merge.invalidation(
            armed, current, lambda reviewed, live: True))
        self.assertEqual(auto_merge.invalidation(
            armed, current, lambda reviewed, live: False), "base-changed")
        # Without an ancestry boundary a moved base still fails closed.
        self.assertEqual(auto_merge.invalidation(armed, current), "base-changed")

    def test_claim_current_accepts_a_contained_base(self):
        record = {"head": HEAD, "base": BASE, "claim": "51", "digest": DIGEST}
        with patch.object(review, "api", return_value={"status": "ahead"}), \
                patch.object(auto_merge, "assessment_state", return_value="current"):
            self.assertTrue(auto_merge.claim_current(pr(base=ADVANCED), [], record))
        with patch.object(review, "api", return_value={"status": "diverged"}):
            self.assertFalse(auto_merge.claim_current(pr(base=ADVANCED), [], record))

    def test_an_arm_receipt_is_not_duplicated_after_an_additive_advance(self):
        marker = (f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} "
                  f"base_ref=main policy=success review=APPROVED manual=0 claim=51 -->")
        row = trusted_comment(marker + "\nTrusted workflow armed native squash auto-merge.")
        state = arm_state()
        with patch.object(auto_merge.review, "pr", return_value=pr(base=ADVANCED)), \
                patch.object(auto_merge, "comments_for", return_value=[row]), \
                patch.object(review, "api", return_value={"status": "ahead"}), \
                patch.object(auto_merge.review, "gh") as gh:
            auto_merge.record_arm(state)
            gh.assert_not_called()

    def test_policy_timeout_escalation_survives_an_additive_base(self):
        row = trusted_comment(
            f"<!-- central-ai-auto-merge-policy-escalated head={HEAD} "
            f"base={ADVANCED} claim=51 -->")
        record = {"head": HEAD, "base": BASE, "claim": "51"}
        with patch.object(review, "api", return_value={"status": "ahead"}):
            self.assertIsNotNone(recovery_policy.arm_policy_escalation(
                [row], pr(base=ADVANCED), record, review.base_contains))
        with patch.object(review, "api", return_value={"status": "diverged"}):
            self.assertIsNone(recovery_policy.arm_policy_escalation(
                [row], pr(base=ADVANCED), record, review.base_contains))

    def test_invalidate_keeps_an_armed_request_across_an_additive_advance(self):
        row = trusted_comment(
            auto_merge.armed_marker(arm_state(base=BASE)) + "\nTrusted.")
        armed_native = {"id": "PR_node", "autoMergeRequest": {"enabledAt": "now"}}
        for comparison, disarms in (("ahead", False), ("diverged", True)):
            with self.subTest(comparison=comparison), \
                    patch.object(auto_merge.review, "pr", return_value=pr(base=ADVANCED)), \
                    patch.object(auto_merge, "comments_for", return_value=[row]), \
                    patch.object(auto_merge, "snapshot",
                                 return_value=arm_state(base=ADVANCED)), \
                    patch.object(auto_merge, "native",
                                 side_effect=[armed_native,
                                              {**armed_native, "autoMergeRequest": None}]), \
                    patch.object(review, "api", return_value={"status": comparison}), \
                    patch.object(auto_merge, "app_api", return_value={}) as api:
                auto_merge.invalidate()
                self.assertEqual(api.called, disarms)

    def test_post_arm_base_race_revokes_instead_of_reporting_success(self):
        state = arm_state()
        before = {"id": "PR_node", "headRefOid": HEAD, "baseRefOid": ADVANCED,
                  "isDraft": False, "autoMergeRequest": None,
                  "reviewDecision": "APPROVED"}
        after = {**before, "baseRefOid": DIVERGED,
                 "autoMergeRequest": {"mergeMethod": "SQUASH"}}
        with patch.object(auto_merge.review, "pr", return_value=pr(base=ADVANCED)), \
                patch.object(auto_merge, "snapshot", return_value=state), \
                patch.object(auto_merge, "native",
                             side_effect=[before, after, {**after, "autoMergeRequest": None}]), \
                patch.object(review, "base_contains", return_value=False), \
                patch.object(auto_merge, "record_arm") as record, \
                patch.object(auto_merge, "app_api", return_value={}) as api:
            with self.assertRaises(auto_merge.AutoMergeDeclined):
                auto_merge.arm()
        record.assert_not_called()
        self.assertEqual(api.call_count, 2)


class PolicyPublicationRaceTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_one(self, current_base, compare):
        p = pr()
        live = pr(base=current_base)
        decision = policy_status.Decision(
            "ai-valid", "success", "Frozen claim, bounded review and no hold verified",
            {"claim": "7", "record": {"base": BASE}})
        with patch.object(policy_status, "comments_for", return_value=[]), \
                patch.object(policy_status, "assess", return_value=decision), \
                patch.object(policy_status.review, "pr", return_value=live), \
                patch.object(review, "api", return_value={"status": compare}), \
                patch.object(policy_status, "publish") as publish, \
                patch.object(policy_status, "direct_decision",
                             return_value=("pending", "parity")), \
                patch.object(policy_status, "report_parity"):
            policy_status.one(p)
        return publish

    def test_a_racing_force_push_downgrades_success_to_pending(self):
        publish = self.run_one(DIVERGED, "diverged")
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[1], "pending")
        self.assertIn("not contained", publish.call_args.args[2])

    def test_an_additive_race_keeps_success(self):
        publish = self.run_one(ADVANCED, "ahead")
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[1], "success")

    def test_a_policy_version_advance_still_requires_a_fresh_review(self):
        record = {"head": HEAD, "base": BASE, "claim": "11", "request": "1",
                  "digest": DIGEST}
        with patch.object(policy_status, "handover_records", return_value=[record]), \
                patch.object(review, "api", return_value={"status": "ahead"}), \
                patch.object(policy_status.review, "review_context", return_value={}), \
                patch.object(policy_status.review, "context_digest", return_value=DIGEST), \
                patch.object(policy_status.assessments, "latest", return_value={"id": 1}), \
                patch.object(policy_status.assessments, "passing_state",
                             return_value="stale-policy"):
            state, description, _ = policy_status.review_pass(pr(base=ADVANCED), [], {})
        self.assertEqual(state, "pending")
        self.assertIn("policy changed", description)


class StatusAndMergeTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.record = {"head": HEAD, "base": BASE, "round": "1", "digest": DIGEST,
                       "claim": "51", "request": "50", "merge": "1"}
        self.assessment = {"claim": "51", "head": HEAD, "base": BASE,
                           "context": DIGEST, "policy": POLICY, "chain_ready": True,
                           "verdict": "pass", "criteria": []}

    def engineering(self, compare, base=ADVANCED, head=HEAD):
        p = pr(base=base, head=head)

        def api(endpoint):
            if "/compare/" in endpoint:
                return {"status": compare}
            return {"object": {"sha": base}}

        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
                patch.object(status.merge, "linked_issue_number", return_value=3), \
                patch.object(status, "pending_handover", return_value=self.record), \
                patch.object(status.assessments, "latest", return_value=self.assessment), \
                patch.object(status.assessments, "passing_state", return_value="current"), \
                patch.object(status.merge, "verify_context"), \
                patch.object(status.review, "api", side_effect=api), \
                patch.object(status.review, "pr", return_value=p), \
                patch.object(status.review, "manual_acceptance_criteria", return_value=False):
            return status.engineering(p, [])

    def test_engineering_accepts_a_contained_base(self):
        state, description, record = self.engineering("ahead")
        self.assertEqual(state, "success")
        self.assertIs(record, self.record)

    def test_engineering_rejects_divergence_and_a_new_head(self):
        with self.assertRaises(ValueError):
            self.engineering("diverged")
        with self.assertRaises(ValueError):
            self.engineering("ahead", head=DIVERGED)

    def test_status_publication_continues_across_an_additive_advance(self):
        p = pr()
        live = pr(base=ADVANCED)
        with patch.object(status, "engineering",
                          return_value=("success", "passed", self.record)), \
                patch.object(status, "delivery", return_value=("success", "ready")), \
                patch.object(status, "comments_for", return_value=[]), \
                patch.object(status.review, "pr", return_value=live), \
                patch.object(review, "api", return_value={"status": "ahead"}), \
                patch.object(status, "publish") as publish:
            status.one(p)
        self.assertEqual([c.args[1] for c in publish.call_args_list],
                         [status.ENGINEERING, status.DELIVERY])

    def test_status_publication_downgrades_on_a_racing_divergence(self):
        p = pr()
        live = pr(base=DIVERGED)
        with patch.object(status, "engineering",
                          return_value=("success", "passed", self.record)), \
                patch.object(status, "delivery", return_value=("success", "ready")), \
                patch.object(status, "comments_for", return_value=[]), \
                patch.object(status.review, "pr", return_value=live), \
                patch.object(review, "api", return_value={"status": "diverged"}), \
                patch.object(status, "publish") as publish:
            status.one(p)
        self.assertEqual([(c.args[1], c.args[2]) for c in publish.call_args_list],
                         [(status.ENGINEERING, "pending"),
                          (status.DELIVERY, "pending")])

    def test_merge_policy_accepts_a_contained_base_and_defers_divergence(self):
        p = pr(base=ADVANCED)

        def api(endpoint):
            if "/compare/" in endpoint:
                return {"status": "ahead"}
            return {"object": {"sha": ADVANCED}}

        with patch.object(merge.policy, "check_pr", return_value={"labels": []}), \
                patch.object(merge.policy, "assert_chain_origin"), \
                patch.object(merge.policy, "manual_acceptance_criteria", return_value=False), \
                patch.object(merge.policy, "api", side_effect=api):
            merge.assert_delivery_policy(p, HEAD, BASE)
        with patch.object(merge.policy, "check_pr", return_value={"labels": []}), \
                patch.object(merge.policy, "assert_chain_origin"), \
                patch.object(merge.policy, "manual_acceptance_criteria", return_value=False), \
                patch.object(merge.policy_status, "base_contains", return_value=False):
            with self.assertRaises(merge.MergeDeferred):
                merge.assert_delivery_policy(p, HEAD, BASE)


class HandoverIntegrationTests(unittest.TestCase):
    """The durable handover proceeds on a contained base."""

    def setUp(self):
        self.env = patch.dict(os.environ, {
            **ENV, "EXPECTED_HEAD": HEAD, "EXPECTED_BASE": BASE,
            "EXPECTED_REQUEST_ID": "7", "EXPECTED_CLAIM_ID": "8",
            "EXPECTED_ROUND": "1", "EXPECTED_CONTEXT_DIGEST": DIGEST,
            "EXPECTED_AUTO_MERGE": "0", "REQUIRED_CHECKS": '["CI"]',
            "HANDOVER_TOKEN": "app-token", "PR_NUMBER": "42"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.request = request()
        self.claim = passing_claim(merge=0)
        self.status = handover_status(merge=0)
        obj = {"requirements": [{"requirement": "Preserve behaviour", "source": "issue #3",
                                  "status": "met", "evidence": "a.py", "correction": ""}],
               "findings": [], "verdict": "pass", "coverage": ["a.py"], "limitations": []}
        self.assessment = {**self.status, "id": 11, "body": assessments.record(
            obj, "8", HEAD, BASE, DIGEST, POLICY, "1" * 40,
            {"a.py": "2" * 40}, chain_ready=True)}
        self.rows = [self.request, self.claim, self.status, self.assessment]

    def run_handover(self, comparison):
        draft = pr(base=ADVANCED, draft=True)
        ready = {**draft, "draft": False}

        def api(endpoint):
            if "/compare/" in endpoint:
                return {"status": comparison}
            return {f"repos/{REPO}/issues/comments/7": self.request,
                    f"repos/{REPO}/issues/comments/8": self.claim}[endpoint]

        with patch.object(handover.review, "pr", side_effect=[draft, draft, ready, ready]), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[self.rows]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.review, "review_context", return_value={}), \
                patch.object(handover.review, "context_digest", return_value=DIGEST), \
                patch.object(handover.review, "required_checks_green", return_value=True), \
                patch.object(handover.review, "owner_draft_hold", return_value=False), \
                patch("auto_merge.native", return_value={"autoMergeRequest": None}), \
                patch.object(handover.subprocess, "check_call") as mark_ready:
            handover.handover()
        return mark_ready

    def test_handover_marks_ready_when_the_base_only_advanced(self):
        self.run_handover("ahead").assert_called_once()

    def test_handover_stops_on_a_diverged_base(self):
        with self.assertRaises(ValueError):
            self.run_handover("diverged")


class RecoveryClassificationTests(unittest.TestCase):
    """Base compatibility reaches the real recovery classifier."""

    def setUp(self):
        env = {**ENV, "GITHUB_REPOSITORY": recovery_fixtures.REPO,
               "CENTRAL_SHA": recovery_fixtures.POLICY}
        self.env = patch.dict(os.environ, env)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.other = "c" * 40

    def classify(self, rows, contained, recorded=None, **changes):
        p = recovery_fixtures.pr(base=self.other, **changes)
        return driver.classify(
            p, rows, recovery_fixtures.observation(), recovery_fixtures.NOW,
            policy_revision=recovery_fixtures.POLICY, recorded=recorded,
            base_contains=lambda reviewed, live: contained)

    def passing_rows(self):
        return [recovery_fixtures.passing_claim(),
                recovery_fixtures.assessment(verdict="pass", chain_ready=True,
                                             claim=80, statuses=(("met", ""),),
                                             policy=recovery_fixtures.POLICY,
                                             context=DIGEST)]

    def test_contained_base_keeps_the_pass_and_divergence_refreshes_once(self):
        rows = self.passing_rows()
        self.assertEqual(self.classify(rows, True)["class"], "handover")
        refresh = self.classify(rows, False)
        self.assertEqual((refresh["class"], refresh["reason"], refresh["dispatchable"]),
                         ("review", "review-invalid-handover", True))
        again = self.classify(rows, False, recorded={refresh["episode"]["key"]})
        self.assertFalse(again["dispatchable"])

    def test_a_dirty_conflict_still_owns_the_transition(self):
        row = self.classify(self.passing_rows(), True,
                            mergeable=False, mergeable_state="dirty")
        self.assertEqual(row["class"], "conflict-remediation")

