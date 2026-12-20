"""Dormant native auto-merge armer and invalidation policy (Stage 4)."""
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import auto_merge  # noqa: E402
import review  # noqa: E402

spec = importlib.util.spec_from_file_location("auto_merge_handover", ROOT / "scripts/adversarial-review/handover.py")
handover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handover)

HEAD, BASE, OTHER = "a" * 40, "b" * 40, "c" * 40
REPO = "r0w4n/example"
PR = {"number": 42, "node_id": "PR_node", "state": "open", "merged": False, "draft": False,
      "labels": [], "user": {"login": "central-ai-publisher[bot]", "type": "Bot"},
      "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}}
ENV = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
       "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "PR_NUMBER": "42",
       "CENTRAL_SHA": "e" * 40, "AUTO_MERGE_TOKEN": "app-token",
       "AI_POLICY_CHECK_CONTEXT": "central-ai/policy"}


def eligible(**changes):
    state = {"id": "PR_node", "state": "open", "merged": False,
             "draft": False, "head": HEAD, "expected_head": HEAD,
             "base": BASE, "expected_base": BASE, "base_current": True, "base_ref": "main",
             "approved_base": "main", "policy": "success", "claim_current": True,
             "hold": False, "owner_draft_hold": False, "manual_acceptance": False,
             "review_decision": "APPROVED", "trusted_author": True, "claim": "51"}
    state.update(changes)
    return state


def armed(**changes):
    state = {"head": HEAD, "base": BASE, "base_ref": "main", "policy": "success",
             "review_decision": "APPROVED", "manual_acceptance": False}
    state.update(changes)
    return state


def current(**changes):
    state = {"head": HEAD, "base": BASE, "base_ref": "main", "state": "open",
             "merged": False, "draft": False, "owner_draft_hold": False, "hold": False,
             "manual_acceptance": False, "review_decision": "APPROVED",
             "policy": "success", "claim_current": True}
    state.update(changes)
    return state


class ArmerTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_no_cutover_configuration_exists(self):
        # #484: absence means native arming is on and the executor is gone.
        for name in ("configuration", "NATIVE_OPT_IN", "EXECUTOR_DISABLED",
                     "opt_in", "executor_enabled"):
            self.assertFalse(hasattr(auto_merge, name), name)
        self.assertEqual(auto_merge.arm_decision(eligible()), (True, "eligible"))
        before = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                  "autoMergeRequest": None}
        after = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                 "autoMergeRequest": {"mergeMethod": "SQUASH"}}
        with patch.dict(os.environ, {"NATIVE_AUTO_MERGE_ENABLED": "false",
                                    "DIRECT_MERGE_EXECUTOR_DISABLED": "false"}), \
                patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot", return_value=eligible()), \
                patch.object(auto_merge, "native", side_effect=[before, after]), \
                patch.object(auto_merge, "record_arm"), \
                patch.object(auto_merge, "app_api", return_value={}) as api:
            self.assertEqual(auto_merge.arm(HEAD, BASE), HEAD)
            self.assertTrue(api.called)

    def test_clean_status_completes_boundedly_only_when_all_gates_hold(self):
        # GitHub cannot enable auto-merge on an already-clean PR. The trusted
        # gate may complete it bounded instead (#477), but never arms it.
        clean = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                 "autoMergeRequest": None, "mergeStateStatus": "CLEAN",
                 "viewerCanMergeAsAdmin": False, "reviewDecision": "APPROVED",
                 "merged": False}
        state = eligible(merge="1", mergeable=True, mergeable_state="clean",
                         approved_base="main")
        refusal = review.ReviewPolicyError(
            "Auto-merge API request failed: gh: Pull request Pull request is in clean status")
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot", return_value=state), \
                patch.object(auto_merge, "native", return_value=clean), \
                patch.object(auto_merge, "comments_for", return_value=[]), \
                patch.object(auto_merge.review, "gh"), \
                patch.object(auto_merge, "record_arm") as record, \
                patch.object(auto_merge, "app_api",
                             side_effect=[refusal, {"merged": True, "sha": "d" * 40}]) as api:
            self.assertEqual(auto_merge.arm(HEAD, BASE), HEAD)
            record.assert_not_called()
            self.assertIn("/merge", api.call_args.args[0])
            self.assertIn("sha=" + HEAD, api.call_args.args)

    def test_clean_status_with_a_pending_policy_declines_without_merging(self):
        clean = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                 "autoMergeRequest": None, "mergeStateStatus": "CLEAN",
                 "viewerCanMergeAsAdmin": False, "reviewDecision": "APPROVED",
                 "merged": False}
        state = eligible(merge="1", mergeable=True, mergeable_state="clean",
                         approved_base="main", policy="pending")
        refusal = review.ReviewPolicyError(
            "Auto-merge API request failed: gh: Pull request Pull request is in clean status")
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot", return_value=state), \
                patch.object(auto_merge, "native", return_value=clean), \
                patch.object(auto_merge, "comments_for", return_value=[]), \
                patch.object(auto_merge.review, "gh") as gh, \
                patch.object(auto_merge, "app_api", side_effect=refusal) as api:
            with self.assertRaises(auto_merge.AutoMergeDeclined):
                auto_merge.arm(HEAD, BASE)
            gh.assert_called_once()
            self.assertIn("central-ai-auto-merge-policy-wait", gh.call_args.args[-1])
            self.assertEqual(api.call_count, 1)

    def test_arm_skips_a_non_candidate_instead_of_failing(self):
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot",
                             side_effect=review.ReviewPolicyError("Linked issue is not active and authorised")), \
                patch.object(auto_merge, "app_api") as api:
            self.assertIsNone(auto_merge.arm(HEAD, BASE))
            api.assert_not_called()

    def test_arm_requires_ready_policy_claim_hold_and_review(self):
        self.assertEqual(auto_merge.arm_decision(eligible()), (True, "eligible"))
        for change, reason in (({"draft": True}, "draft"),
                               ({"merged": True}, "not-open"),
                               ({"state": "closed"}, "not-open"),
                               ({"policy": "failure"}, "policy-check"),
                               ({"policy": "missing"}, "policy-check"),
                               ({"claim_current": False}, "claim"),
                               ({"hold": True}, "hold"),
                               ({"owner_draft_hold": True}, "hold"),
                               ({"manual_acceptance": True}, "manual-acceptance"),
                               ({"review_decision": "CHANGES_REQUESTED"}, "changes-requested"),
                               ({"trusted_author": False}, "untrusted-author"),
                               ({"base_ref": "release"}, "base-not-approved")):
            with self.subTest(change=change):
                self.assertEqual(auto_merge.arm_decision(eligible(**change)), (False, reason))

    def test_pending_policy_may_arm_but_missing_or_failed_may_not(self):
        # Option C: arm while the required AI-policy check is legitimately
        # pending; GitHub still refuses to merge until it passes.
        self.assertEqual(auto_merge.arm_decision(eligible(policy="pending")),
                         (True, "eligible"))
        for value in ("failure", "error", "unconfigured", "missing"):
            self.assertEqual(auto_merge.arm_decision(eligible(policy=value)),
                             (False, "policy-check"))

    def test_missing_or_malformed_labels_fail_closed(self):
        for labels in (None, {}, [{}], [{"name": None}]):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                auto_merge.has_hold(labels)

    def test_expected_head_and_base_mismatch_refuse_to_arm(self):
        self.assertEqual(auto_merge.arm_decision(eligible(expected_head=OTHER)),
                         (False, "head-mismatch"))
        self.assertEqual(auto_merge.arm_decision(eligible(base_current=False)),
                         (False, "base-mismatch"))
        # An additive base advance is represented by a contained reviewed base,
        # not by exact equality.
        self.assertEqual(auto_merge.arm_decision(
            eligible(expected_base=OTHER, base_current=True)), (True, "eligible"))
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot", return_value=eligible(expected_head=OTHER)), \
                patch.object(auto_merge, "app_api") as api:
            with self.assertRaises(auto_merge.AutoMergeDeclined):
                auto_merge.arm(OTHER, BASE)
            api.assert_not_called()

    def test_arm_uses_graphql_squash_with_expected_head_oid(self):
        before = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                  "autoMergeRequest": None}
        after = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                 "autoMergeRequest": {"enabledAt": "now", "mergeMethod": "SQUASH"}}
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot", return_value=eligible()), \
                patch.object(auto_merge, "native", side_effect=[before, after]), \
                patch.object(auto_merge, "record_arm") as record, \
                patch.object(auto_merge, "app_api", return_value={}) as api:
            self.assertEqual(auto_merge.arm(HEAD, BASE), HEAD)
            args = api.call_args.args
            joined = "".join(args)
            self.assertIn("enablePullRequestAutoMerge", joined)
            self.assertIn("mergeMethod:SQUASH", joined)
            self.assertIn("expectedHeadOid:$oid", joined)
            self.assertIn("oid=" + HEAD, args)
            self.assertIn("id=PR_node", args)
            record.assert_called_once()

    def test_unconfirmed_arming_is_an_error(self):
        before = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                  "autoMergeRequest": None}
        after = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                 "autoMergeRequest": {"mergeMethod": "MERGE"}}
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "snapshot", return_value=eligible()), \
                patch.object(auto_merge, "native", side_effect=[before, after]), \
                patch.object(auto_merge, "record_arm") as record, \
                patch.object(auto_merge, "app_api", return_value={}):
            with self.assertRaisesRegex(ValueError, "not confirmed"):
                auto_merge.arm(HEAD, BASE)
            # The durable record exists even though confirmation failed.
            record.assert_called_once()


class ArmReceiptTests(unittest.TestCase):
    """A durable arm receipt is written once per authoritative arm state."""

    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_unchanged_state_writes_one_receipt_and_a_new_claim_writes_one_more(self):
        comments = []

        def post(endpoint, *args):
            body = next(arg[5:] for arg in args if arg.startswith("body="))
            comments.append({"id": len(comments) + 1, "body": body,
                             "user": {"login": "github-actions[bot]", "type": "Bot"},
                             "issue_url": f"https://api.github.com/repos/{REPO}/issues/42"})
            return b"{}"

        state = {**eligible(), "number": 42, "claim": "51"}
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge.review, "pages",
                             side_effect=lambda endpoint: [list(comments)]), \
                patch.object(auto_merge.review, "gh", side_effect=post) as gh:
            for _ in range(3):
                auto_merge.record_arm(state)
            self.assertEqual(gh.call_count, 1)
            # A genuinely new review claim is a new obligation, recorded once.
            auto_merge.record_arm({**state, "claim": "52"})
            auto_merge.record_arm({**state, "claim": "52"})
            self.assertEqual(gh.call_count, 2)
            self.assertEqual(comments[-1]["body"].splitlines()[0].count("claim=52"), 1)


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_completion_requires_definitive_policy_current_claim_and_owner_gates(self):
        state = eligible(merge="1", mergeable=True, mergeable_state="clean",
                         approved_base="main")
        self.assertEqual(auto_merge.completion_decision(state), (True, "eligible"))
        for change, reason in (
                ({"policy": "pending"}, "policy-check"),
                ({"policy": "failure"}, "policy-check"),
                ({"policy": "missing"}, "policy-check"),
                ({"claim_current": False}, "claim"),
                ({"merge": "0"}, "claim"),
                ({"hold": True}, "hold"),
                ({"owner_draft_hold": True}, "hold"),
                ({"manual_acceptance": True}, "manual-acceptance"),
                ({"draft": True}, "draft"),
                ({"mergeable": False}, "mergeability"),
                ({"mergeable_state": "blocked"}, "mergeability"),
                ({"expected_head": OTHER}, "head-mismatch"),
                ({"escalated": True}, "escalated"),
                ({"review_decision": "CHANGES_REQUESTED"}, "changes-requested")):
            with self.subTest(reason=reason):
                ok, got = auto_merge.completion_decision({**state, **change})
                self.assertFalse(ok)
                self.assertEqual(got, reason)

    def test_completion_native_gates_reject_an_armed_or_moved_snapshot(self):
        state = eligible(merge="1")
        clean = {"merged": False, "headRefOid": HEAD, "baseRefOid": BASE,
                 "isDraft": False, "mergeStateStatus": "CLEAN",
                 "autoMergeRequest": None, "viewerCanMergeAsAdmin": False,
                 "reviewDecision": "APPROVED"}
        auto_merge.assert_completion_native(clean, state)
        for change in ({"autoMergeRequest": {"mergeMethod": "SQUASH"}},
                       {"headRefOid": OTHER}, {"isDraft": True},
                       {"mergeStateStatus": "BLOCKED"},
                       {"viewerCanMergeAsAdmin": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                auto_merge.assert_completion_native({**clean, **change}, state)

    def test_completion_reservation_precedes_one_exact_head_squash_merge(self):
        state = eligible(merge="1", claim="51")
        with patch.object(auto_merge, "comments_for", return_value=[]), \
                patch.object(auto_merge.review, "gh") as gh:
            self.assertEqual(auto_merge.reserve_completion(PR, state), "3")
        self.assertIn("central-ai-bounded-completion", gh.call_args.args[-1])
        with patch.object(auto_merge, "app_api",
                          return_value={"merged": True, "sha": "d" * 40}) as api:
            self.assertEqual(auto_merge.merge_reserved(PR, state, "3"), "d" * 40)
        self.assertIn("/merge", api.call_args.args[0])
        self.assertIn("sha=" + HEAD, api.call_args.args)
        self.assertIn("merge_method=squash", api.call_args.args)

    def test_a_reserved_completion_is_never_replayed(self):
        state = eligible(merge="1", claim="51")
        marker = (f"<!-- central-ai-bounded-completion head={HEAD} base={BASE} "
                  "claim=51 -->")
        comment = {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                   "body": marker + "\nreserved", "created_at": "a", "updated_at": "a"}
        with patch.object(auto_merge, "comments_for", return_value=[comment]), \
                patch.object(auto_merge.review, "gh") as gh:
            with self.assertRaises(auto_merge.AutoMergeDeclined):
                auto_merge.reserve_completion(PR, state)
            gh.assert_not_called()

    def test_completion_reserves_before_the_final_revalidation(self):
        state = eligible(merge="1", mergeable=True, mergeable_state="clean",
                         approved_base="main")
        events = []
        with patch.object(auto_merge, "clean_completion_snapshot",
                          side_effect=lambda *args: events.append("snapshot") or (PR, state)), \
                patch.object(auto_merge, "reserve_completion",
                             side_effect=lambda *args: events.append("reserve") or "3"), \
                patch.object(auto_merge, "merge_reserved",
                             side_effect=lambda *args: events.append("merge") or "d" * 40):
            self.assertEqual(auto_merge.clean_completion(HEAD, BASE), "d" * 40)
        self.assertEqual(events, ["snapshot", "reserve", "snapshot", "merge"])

    def test_state_change_after_reservation_still_blocks_the_merge(self):
        state = eligible(merge="1", mergeable=True, mergeable_state="clean",
                         approved_base="main")
        with patch.object(auto_merge, "clean_completion_snapshot",
                          side_effect=[(PR, state),
                                       auto_merge.AutoMergeDeclined(
                                           "hold", "An owner hold is present")]), \
                patch.object(auto_merge, "reserve_completion", return_value="3"), \
                patch.object(auto_merge, "merge_reserved") as merge:
            with self.assertRaises(auto_merge.AutoMergeDeclined):
                auto_merge.clean_completion(HEAD, BASE)
            merge.assert_not_called()

    def test_escalation_is_explicit_for_the_exact_snapshot_only(self):
        marker = (f"<!-- central-ai-chain-recovery-escalated head={HEAD} "
                  f"base={BASE} -->")
        comment = {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                   "body": marker + "\ndetail"}
        self.assertTrue(auto_merge.escalated([comment], PR))
        self.assertFalse(auto_merge.escalated(
            [comment], {**PR, "head": {**PR["head"], "sha": OTHER}}))
        self.assertFalse(auto_merge.escalated(
            [{**comment, "user": {"login": "attacker", "type": "User"}}], PR))

    def test_arming_source_only_completes_after_the_clean_refusal(self):
        source = Path(auto_merge.__file__).read_text()
        arm = source[source.index("def arm("):source.index("def disarm(")]
        self.assertIn('if "clean status" in str(exc):', arm)
        self.assertLess(arm.index('"clean status"'), arm.index("clean_completion("))
        # Exactly one merge call site in the whole source.
        self.assertEqual(source.count('/merge"'), 1)
        merge = source[source.index("def merge_reserved("):source.index(
            "def clean_completion_snapshot(")]
        self.assertIn('/merge"', merge)


class InvalidationTests(unittest.TestCase):
    def test_every_event_invalidates(self):
        self.assertIsNone(auto_merge.invalidation(armed(), current()))
        for change, reason in (({"head": OTHER}, "head-changed"),
                               ({"base": OTHER}, "base-changed"),
                               ({"base_ref": "release"}, "base-switched"),
                               ({"draft": True}, "draft"),
                               ({"owner_draft_hold": True}, "owner-draft-hold"),
                               ({"hold": True}, "hold"),
                               ({"manual_acceptance": True}, "manual-acceptance-changed"),
                               ({"review_decision": "CHANGES_REQUESTED"}, "review-verdict-changed"),
                               ({"escalated": True}, "escalated"),
                               ({"policy": "failure"}, "policy-check"),
                               ({"claim_current": False}, "claim"),
                               ({"state": "closed"}, "closed")):
            with self.subTest(change=change):
                self.assertEqual(auto_merge.invalidation(armed(), current(**change)), reason)
        self.assertEqual(auto_merge.invalidation(armed(), current(merged=True)), "merged")
        self.assertFalse(auto_merge.disarm_required("merged"))
        self.assertTrue(auto_merge.disarm_required("hold"))

    def test_missing_armed_or_current_field_fails_closed(self):
        missing = armed()
        del missing["base_ref"]
        self.assertEqual(auto_merge.invalidation(missing, current()), "unknown-state")
        self.assertEqual(auto_merge.invalidation(armed(), {"state": "open"}), "unknown-state")

    def test_untrusted_push_disarms_the_same_as_any_head_push(self):
        # The policy never trusts a pusher: any head move invalidates the OID
        # that was armed, including a push from an untrusted actor.
        self.assertEqual(auto_merge.invalidation(armed(), current(head=OTHER)), "head-changed")

    def test_explicit_disarm_command_removes_an_armed_request(self):
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "native", side_effect=[
                    {"autoMergeRequest": {"mergeMethod": "SQUASH"}, "id": "NODE"},
                    {"autoMergeRequest": None}]), \
                patch.object(auto_merge, "app_api", return_value={}) as api:
            auto_merge.disarm_live()
            self.assertIn("id=NODE", api.call_args.args)
        with patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "native",
                             return_value={"autoMergeRequest": None}), \
                patch.object(auto_merge, "disarm") as disarm:
            auto_merge.disarm_live()
            disarm.assert_not_called()

    def test_hold_after_arm_and_draft_after_arm_disarm_live(self):
        for change in ({"hold": True}, {"draft": True}, {"owner_draft_hold": True}):
            with self.subTest(change=change), patch.dict(os.environ, ENV), \
                    patch.object(auto_merge.review, "pr", return_value=PR), \
                    patch.object(auto_merge, "comments_for", return_value=[]), \
                    patch.object(auto_merge, "snapshot", return_value=current(**change)), \
                    patch.object(auto_merge, "native",
                                 side_effect=[{"autoMergeRequest": {"enabledAt": "now"}}, {"autoMergeRequest": None}]), \
                    patch.object(auto_merge, "app_api", return_value={}) as api:
                auto_merge.invalidate()
                self.assertIn("disablePullRequestAutoMerge", "".join(api.call_args.args))

    def test_reconcile_repairs_missed_events_and_unreadable_prs(self):
        armed_rows = [{"number": 1, **armed()}, {"number": 2, **armed()},
                      {"number": 3, **armed()}]
        current_rows = [{"number": 1, **current()},
                        {"number": 2, **current(base=OTHER)}]
        self.assertEqual(auto_merge.reconcile(armed_rows, current_rows),
                         [(2, "base-changed"), (3, "unavailable")])
        self.assertEqual(auto_merge.reconcile([], current_rows), [])

    def test_armed_marker_round_trip_is_trusted_only(self):
        state = {**eligible(), "manual_acceptance": False, "claim": "51"}
        marker = {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                  "body": auto_merge.armed_marker(state) + "\nTrusted."}
        self.assertEqual(auto_merge.armed_record([marker], PR),
                         {"head": HEAD, "base": BASE, "base_ref": "main",
                          "policy": "success", "review_decision": "APPROVED",
                          "manual_acceptance": False, "claim": "51"})
        self.assertIsNone(auto_merge.armed_record(
            [{**marker, "user": {"login": "attacker", "type": "User"}}], PR))
        moved = auto_merge.armed_record(
            [{**marker, "body": marker["body"].replace(HEAD, OTHER)}], PR)
        self.assertEqual(moved["head"], OTHER)
        self.assertEqual(auto_merge.invalidation(moved, current()), "head-changed")
        self.assertIsNone(auto_merge.armed_record(
            [{**marker, "body": marker["body"].replace("claim=51", "claim=short")}], PR))

    def test_real_snapshot_manual_acceptance_round_trips_and_invalidates(self):
        issue = {"number": 42, "state": "open", "labels": [],
                 "body": "- [ ] [manual] Owner must listen and approve"}
        record = {"head": HEAD, "base": BASE, "request": "50", "claim": "51", "digest": "d" * 64, "merge": "1"}
        env = {**ENV}
        with patch.dict(os.environ, env), \
                patch.object(auto_merge, "comments_for", return_value=[]), \
                patch.object(auto_merge, "pending_handover", return_value=record), \
                patch.object(auto_merge.review, "check_pr", return_value=issue), \
                patch.object(auto_merge.review, "review_context", return_value={}), \
                patch.object(auto_merge.review, "context_digest", return_value=record["digest"]), \
                patch.object(auto_merge, "policy_state", return_value="success"), \
                patch.object(auto_merge, "claim_current", return_value=True), \
                patch.object(auto_merge.review, "owner_draft_hold", return_value=False), \
                patch.object(auto_merge, "review_decision", return_value="APPROVED"):
            state = auto_merge.snapshot(PR)
        self.assertIs(state["manual_acceptance"], True)
        marker = {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                  "body": auto_merge.armed_marker(state) + "\nTrusted."}
        armed_state = auto_merge.armed_record([marker], PR)
        self.assertIs(armed_state["manual_acceptance"], True)
        self.assertEqual(auto_merge.invalidation(armed_state, state), "manual-acceptance")
        self.assertEqual(auto_merge.arm_decision(state), (False, "manual-acceptance"))

    def test_missing_trusted_armed_record_disarms(self):
        native = {"autoMergeRequest": {"enabledAt": "now"}}
        with patch.dict(os.environ, ENV), \
                patch.object(auto_merge.review, "pr", return_value=PR), \
                patch.object(auto_merge, "comments_for", return_value=[]), \
                patch.object(auto_merge, "snapshot", return_value=current()), \
                patch.object(auto_merge, "native", return_value=native), \
                patch.object(auto_merge, "disarm") as disarm:
            auto_merge.invalidate()
        disarm.assert_called_once_with(PR, native, "unrecorded")

    def test_reconcile_treats_an_incomplete_marker_as_unknown(self):
        partial = armed()
        del partial["manual_acceptance"]
        self.assertEqual(auto_merge.reconcile([{"number": 1, **partial}],
                                              [{"number": 1, **current()}]),
                         [(1, "unknown-state")])


class ClosureTests(unittest.TestCase):
    def base(self, **changes):
        state = {"merged": True, "merged_by": "central-ai-publisher[bot]",
                 "actor": "central-ai-publisher[bot]", "completion_policy": "merge",
                 "issue_state": "open", "reserved": False}
        state.update(changes)
        return state

    def test_closure_fallback_is_actor_bound_and_exactly_once(self):
        self.assertEqual(auto_merge.closure_decision(self.base()), "close")
        self.assertEqual(auto_merge.closure_decision(self.base(reserved=True)), "reserved")
        self.assertEqual(auto_merge.closure_decision(self.base(issue_state="closed")),
                         "already-closed")
        self.assertEqual(auto_merge.closure_decision(self.base(merged=False)), "not-merged")
        self.assertEqual(auto_merge.closure_decision(self.base(merged_by="r0w4n")),
                         "actor-mismatch")
        self.assertEqual(auto_merge.closure_decision(self.base(actor="")), "actor-mismatch")

    def test_deployment_completion_owns_closure(self):
        self.assertEqual(auto_merge.closure_decision(self.base(completion_policy="deployment")),
                         "deployment-managed")

    def test_closure_command_processes_a_merged_pr(self):
        merged = {**PR, "state": "closed", "merged": True,
                  "merged_by": {"login": "central-ai-publisher[bot]"},
                  "head": {**PR["head"]}}
        issue = {"number": 42, "state": "open"}
        with patch.dict(os.environ, ENV), \
                patch.object(auto_merge.review, "pr", return_value=merged), \
                patch.object(auto_merge.review, "check_pr", return_value=issue) as checked, \
                patch.object(auto_merge, "comments_for", return_value=[]), \
                patch.object(auto_merge.review, "gh") as gh, \
                patch.object(auto_merge.review, "api", return_value={"state": "closed"}), \
                patch("merge.patch_issue_closed") as close:
            self.assertEqual(auto_merge.closure(), "closed")
        checked.assert_called_once_with(merged, require_active=False)
        close.assert_called_once_with(f"repos/{REPO}/issues/42")
        self.assertIn("central-ai-auto-merge-closure", gh.call_args.args[-1])


def step_block(text, marker):
    """The workflow step containing one exact stripped marker line."""
    lines = text.splitlines()
    index = next(i for i, line in enumerate(lines) if line.strip() == marker)
    start = next(i for i in range(index, -1, -1) if lines[i].startswith("      - "))
    end = next((j for j in range(index + 1, len(lines))
                if lines[j].startswith("      - ")), len(lines))
    return "\n".join(lines[start:end])


class HandoverIntegrationTests(unittest.TestCase):
    def test_every_handover_invocation_receives_everything_the_hook_reads(self):
        # The hook silently returned for months because its step lacked these.
        # Both invocation paths carry them with their exact values: the
        # bounded review and the reconcile-review exact-snapshot retry.
        expected = {
            "AUTO_MERGE_TOKEN": "${{ steps.handover-token.outputs.token }}",
            "AI_POLICY_CHECK_CONTEXT": "central-ai/ai-policy",
        }
        for path, step_name in (
                ("bounded-review.yml", "Mark verified PR ready for human review"),
                ("reconcile-review.yml", "Retry trusted exact-snapshot handover")):
            with self.subTest(workflow=path):
                workflow = (ROOT / ".github/workflows" / path).read_text()
                step = step_block(workflow, f"- name: {step_name}")
                for name, value in expected.items():
                    self.assertIn(f"{name}: {value}", step)
                # enable/disablePullRequestAutoMerge need both scopes on this
                # token step: a pull-requests-only token is refused by GitHub.
                token = step_block(workflow, "id: handover-token")
                self.assertIn("permission-contents: write", token)
                self.assertIn("permission-pull-requests: write", token)

    def test_hook_arms_an_authorised_automatic_handover_without_a_switch(self):
        # #484: absence of any cutover variable means arming is on.
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(auto_merge, "arm") as arm:
            handover.arm_native_auto_merge(HEAD, BASE, "1", False)
            arm.assert_called_once_with(HEAD, BASE)

    def test_hook_never_arms_a_manual_acceptance_or_merge_zero_handover(self):
        for merge_flag, manual in (("1", True), ("0", False)):
            with self.subTest(merge_flag=merge_flag, manual=manual), \
                    patch.dict(os.environ, {}, clear=True), \
                    patch.object(auto_merge, "arm") as arm:
                handover.arm_native_auto_merge(HEAD, BASE, merge_flag, manual)
                arm.assert_not_called()

    def test_hold_disarms_a_previously_armed_native_auto_merge_unconditionally(self):
        armed_current = {"autoMergeRequest": {"mergeMethod": "SQUASH"}, "id": "PR_node"}
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(handover.review, "pr", return_value=PR), \
                patch.object(auto_merge, "native", return_value=armed_current), \
                patch.object(auto_merge, "disarm") as disarm:
            handover.ensure_native_auto_merge_disarmed("manual-acceptance")
            disarm.assert_called_once_with(PR, armed_current, "manual-acceptance")

    def test_hold_does_not_disarm_when_nothing_is_armed(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(handover.review, "pr", return_value=PR), \
                patch.object(auto_merge, "native", return_value={"autoMergeRequest": None}), \
                patch.object(auto_merge, "disarm") as disarm:
            handover.ensure_native_auto_merge_disarmed("manual-acceptance")
            disarm.assert_not_called()

    def test_hook_never_raises_from_a_policy_decline(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(auto_merge, "arm", side_effect=auto_merge.AutoMergeDeclined(
                    "hold", "owner hold")):
            handover.arm_native_auto_merge(HEAD, BASE, "1", False)


class PolicyStateTests(unittest.TestCase):
    def test_unconfigured_policy_check_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(auto_merge.policy_state(HEAD), "unconfigured")

    def test_policy_check_reads_exact_head_check_runs(self):
        env = {"GITHUB_REPOSITORY": REPO, "AI_POLICY_CHECK_CONTEXT": "central-ai/policy"}
        checks = {"check_runs": [
            {"name": "central-ai/policy", "head_sha": HEAD, "status": "completed",
             "conclusion": "success"},
            {"name": "central-ai/policy", "head_sha": OTHER, "status": "completed",
             "conclusion": "failure"}]}
        with patch.dict(os.environ, env), \
                patch.object(auto_merge.review, "pages", side_effect=[[checks], [[]]]):
            self.assertEqual(auto_merge.policy_state(HEAD), "success")
        checks["check_runs"][0]["conclusion"] = "failure"
        with patch.dict(os.environ, env), \
                patch.object(auto_merge.review, "pages", side_effect=[[checks], [[]]]):
            self.assertEqual(auto_merge.policy_state(HEAD), "failure")
        checks["check_runs"] = []
        with patch.dict(os.environ, env), \
                patch.object(auto_merge.review, "pages", side_effect=[[checks], [[]]]):
            self.assertEqual(auto_merge.policy_state(HEAD), "missing")



def job_block(text, name):
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == f"  {name}:")
    end = next((j for j in range(start + 1, len(lines))
                if lines[j].startswith("  ") and lines[j].rstrip().endswith(":")
                and not lines[j].startswith("   ")), len(lines))
    return "\n".join(lines[start:end])


class ReconcilerWiringTests(unittest.TestCase):
    def setUp(self):
        self.reusable = (ROOT / ".github/workflows/reconcile-review.yml").read_text()
        self.caller = (ROOT / ".github/workflows/central-ai-reconciliation.yml").read_text()

    def test_arming_reconciliation_runs_without_a_switch_and_is_scoped(self):
        # #495: installing the caller is the opt-in; there is no workflow switch.
        self.assertNotIn("native_auto_merge", self.reusable)
        self.assertNotIn("native_auto_merge", self.caller)
        block = job_block(self.reusable, "reconcile_auto_merge")
        self.assertIn("actions/create-github-app-token", block)
        self.assertIn("auto_merge.py invalidate", block)
        self.assertIn("auto_merge.py arm", block)
        # Unconditional disarm: a hold or moved head is removed before arming.
        self.assertLess(block.index("auto_merge.py invalidate"),
                        block.index("auto_merge.py arm"))
        for name in ("NATIVE_AUTO_MERGE_ENABLED", "DIRECT_MERGE_EXECUTOR_DISABLED"):
            self.assertNotIn(name, block)
        # The reconciliation pass never runs the legacy direct executor.
        self.assertNotIn("adversarial-review/merge.py", block)
        # The only guard is the caller's reconciliation mode (default true),
        # never an arming opt-in: a policy-only caller must not mint the App
        # token it was not given.
        discover = job_block(self.reusable, "discover_auto_merge")
        self.assertIn("if: inputs.reconcile_reviews", discover)
        self.assertNotIn("native_auto_merge", discover)
        # Workflow-level discovery is event-scoped like the script paths: the
        # trusted script resolves the trigger's pull requests, and no inline
        # open-PR listing can fan out the arming matrix again.
        self.assertIn("auto_merge.py discover", discover)
        self.assertIn("job.workflow_sha", discover)
        self.assertNotIn("gh pr list", discover)

    def test_no_workflow_example_or_doc_declares_the_removed_switch(self):
        for path in [*(ROOT / ".github/workflows").glob("*.yml"),
                     *(ROOT / "examples").glob("*.yml")]:
            text = path.read_text()
            self.assertIsNone(re.search(r"\bnative_auto_merge\s*:", text), path.name)
            self.assertIsNone(re.search(r"inputs\.native_auto_merge\b", text), path.name)
        for path in [*(ROOT / "docs").glob("*.md"), ROOT / "README.md", ROOT / "TESTING.md"]:
            text = path.read_text()
            # Test-module names such as test_native_auto_merge are unrelated.
            self.assertIsNone(re.search(r"native_auto_merge(?=[:\s`])", text), path.name)

    def test_cutover_variables_are_absent_from_callers_examples_and_docs(self):
        # #484: absence is the contract. No caller or example passes them and no
        # document tells a consumer to create them.
        names = ("NATIVE_AUTO_MERGE_ENABLED", "DIRECT_MERGE_EXECUTOR_DISABLED")
        callers = [*(ROOT / ".github/workflows").glob("*.yml"),
                   *(ROOT / "examples").glob("*.yml")]
        self.assertTrue(callers)
        for path in callers:
            text = path.read_text()
            for name in names:
                with self.subTest(path=path.name, name=name):
                    self.assertNotIn(name, text)
        for path in [*(ROOT / "docs").glob("*.md"), ROOT / "README.md",
                     ROOT / "TESTING.md", ROOT / "SECURITY.md"]:
            text = path.read_text()
            for name in names:
                with self.subTest(path=path.name, name=name):
                    self.assertNotIn(name, text)
        for path in (ROOT / "scripts/adversarial-review").glob("*.py"):
            text = path.read_text()
            for name in names:
                with self.subTest(path=path.name, name=name):
                    self.assertNotIn(name, text)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "output"
        self.event = Path(self.tmp.name) / "event.json"
        env = patch.dict(os.environ, {"GITHUB_OUTPUT": str(self.output),
                                     "GITHUB_REPOSITORY": "owner/example",
                                     "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]"})
        env.start()
        self.addCleanup(env.stop)

    def rows(self):
        return [{**PR, "number": number,
                 "head": {**PR["head"], "sha": f"{number:040d}", "ref": f"ai/issue-{issue}"}}
                for number, issue in ((42, 3), (43, 4), (44, 5))]

    def discover(self, name, event):
        self.event.write_text(json.dumps(event))
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": name,
                                     "GITHUB_EVENT_PATH": str(self.event)}), \
                patch.object(auto_merge.review, "pages", return_value=[self.rows()]):
            auto_merge.discover()
        value = json.loads(self.output.read_text().split("prs=", 1)[1].strip())
        self.output.unlink()
        return value

    def test_event_discovery_targets_only_the_changed_pr(self):
        # One completion re-arms one PR, not every open AI PR.
        self.assertEqual(self.discover(
            "workflow_run", {"workflow_run": {"head_sha": f"{43:040d}"}}), [43])
        self.assertEqual(self.discover(
            "pull_request_target", {"pull_request": {"number": 44}}), [44])
        # A readable event that names nothing is a no-op, never a rescan.
        self.assertEqual(self.discover(
            "workflow_run", {"workflow_run": {"head_sha": "f" * 40}}), [])

    def test_scheduled_discovery_is_the_bounded_full_scan(self):
        self.assertEqual(self.discover("schedule", {}), [42, 43, 44])

    def test_foreign_or_non_ai_pull_requests_are_not_targets(self):
        rows = self.rows() + [
            {**PR, "number": 45, "head": {**PR["head"], "ref": "feature"}},
            {**PR, "number": 46, "user": {"login": "someone", "type": "User"}},
        ]
        with patch.object(auto_merge.review, "pages", return_value=[rows]):
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
                auto_merge.discover()
        self.assertEqual(json.loads(self.output.read_text().split("prs=", 1)[1].strip()),
                         [42, 43, 44])


class AppApiDiagnosticsTests(unittest.TestCase):
    def test_failure_surfaces_githubs_static_diagnostic(self):
        import subprocess
        failed = subprocess.CompletedProcess(
            ["gh"], 1, "", "GraphQL: Pull request is in unstable status (enablePullRequestAutoMerge)")
        with patch.dict(os.environ, {"AUTO_MERGE_TOKEN": "app-token"}), \
                patch.object(auto_merge.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(ValueError, "unstable status"):
                auto_merge.app_api("graphql", "-f", "query=x")
        ok = subprocess.CompletedProcess(["gh"], 0, '{"data": {"ok": true}}', "")
        with patch.dict(os.environ, {"AUTO_MERGE_TOKEN": "app-token"}), \
                patch.object(auto_merge.subprocess, "run", return_value=ok):
            self.assertEqual(auto_merge.app_api("graphql", "-f", "query=x"),
                             {"data": {"ok": True}})


class PolicySequenceTests(unittest.TestCase):
    """The complete reader -> arming -> invalidation sequence together."""

    def setUp(self):
        patcher = patch.dict(os.environ, {"AI_POLICY_CHECK_CONTEXT": "central-ai/ai-policy",
                                        "GITHUB_REPOSITORY": REPO})
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, status):
        pages = [[{"check_runs": []}],
                 [[{"context": "central-ai/ai-policy", "state": status}]]]
        with patch.object(auto_merge.review, "pages", side_effect=pages):
            return auto_merge.policy_state(HEAD)

    def test_pending_is_read_armed_and_retained(self):
        state = self.read("pending")
        self.assertEqual(state, "pending")
        self.assertEqual(auto_merge.arm_decision(eligible(policy=state)),
                         (True, "eligible"))
        record = {"head": HEAD, "base": BASE, "base_ref": "main", "policy": state,
                  "review_decision": "APPROVED", "manual_acceptance": False, "claim": "1"}
        self.assertIsNone(auto_merge.invalidation(record, current(policy=state)))

    def test_failure_is_read_rejected_and_invalidated(self):
        state = self.read("failure")
        self.assertEqual(state, "failure")
        self.assertEqual(auto_merge.arm_decision(eligible(policy=state)),
                         (False, "policy-check"))
        record = {"head": HEAD, "base": BASE, "base_ref": "main", "policy": "success",
                  "review_decision": "APPROVED", "manual_acceptance": False, "claim": "1"}
        self.assertEqual(auto_merge.invalidation(record, current(policy=state)),
                         "policy-check")

    def test_missing_context_is_still_rejected(self):
        pages = [[{"check_runs": []}], []]
        with patch.object(auto_merge.review, "pages", side_effect=pages):
            state = auto_merge.policy_state(HEAD)
        self.assertEqual(state, "missing")
        self.assertEqual(auto_merge.arm_decision(eligible(policy=state)),
                         (False, "policy-check"))

if __name__ == "__main__":
    unittest.main()
