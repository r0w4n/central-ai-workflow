"""Fail-closed regression tests for the trusted automatic merge gate."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

review = load("merge_review_policy", "scripts/adversarial-review/review.py")
with patch.dict(sys.modules, {"review": review}):
    merge = load("trusted_merge_gate", "scripts/adversarial-review/merge.py")

HEAD, BASE, COMMIT, DIGEST = "a"*40, "b"*40, "c"*40, "d"*64
SKIPPED = {"result": "skipped", "outputs": {}}
PASS = {"result": "success", "outputs": {"decision": "ready", "reviewed_head": HEAD,
        "reviewed_base": BASE, "reviewed_context_digest": DIGEST, "review_claim_id": "51"}}
ENV = {"GITHUB_REPOSITORY": "r0w4n/example", "PR_NUMBER": "42", "APPROVED_BASE": "main",
       "CENTRAL_SHA": "e" * 40,
       "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "AUTO_MERGE_ENABLED": "true",
       "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1", "FINAL_HEAD": HEAD,
       "FINAL_BASE": BASE, "REQUIRED_CHECKS": '["CI"]', "REVIEW1": json.dumps(PASS),
       "REVIEW2": json.dumps(SKIPPED), "REVIEW3": json.dumps(SKIPPED),
       "REQUEST1": "50", "REQUEST2": "", "REQUEST3": "", "MERGE_TOKEN": "test"}
NATIVE = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False, "merged": False,
          "mergeStateStatus": "CLEAN", "viewerCanMergeAsAdmin": False, "reviewDecision": None}
PR = {"number": 42, "state": "open", "merged": False, "draft": False,
      "mergeable": True, "mergeable_state": "clean", "labels": [],
      "body": "<!-- central-ai-generated-pr -->\n\nCloses #3\n",
      "user": {"type": "Bot", "login": ENV["AUTOMATION_PR_AUTHOR"]},
      "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": ENV["GITHUB_REPOSITORY"]}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": ENV["GITHUB_REPOSITORY"]}}}

class MergeGateTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, ENV))

    def test_recovery_uses_durable_original_merge_opt_in(self):
        bot = {"user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42"}
        claim = {**bot, "id": 51,
                 "body": f"<!-- central-ai-advisory-review comment=50 -->\n"
                         f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                         f"```text\nCoverage: 1 file\n```\n"
                         f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={DIGEST} merge=1 -->"}
        with patch.dict(os.environ, {"MERGE_RECOVERY": "true"}), \
                patch.object(review, "pr", return_value=PR), \
                patch.object(review, "pages", return_value=[[claim]]):
            self.assertEqual(merge.selected_review(), (1, HEAD, BASE, DIGEST, "51", "50"))
            denied = {**claim, "body": claim["body"].replace("merge=1", "merge=0")}
            with patch.object(review, "pages", return_value=[[denied]]):
                with self.assertRaisesRegex(ValueError, "opt-in"):
                    merge.selected_review()

    def test_latest_review_only(self):
        self.assertEqual(merge.selected_review(), (1, HEAD, BASE, DIGEST, "51", "50"))
        for later in ({"result": "failure"}, {"result": "cancelled"},
                      {"result": "success", "outputs": {}},
                      {"result": "success", "outputs": {"decision": "revise"}}):
            with patch.dict(os.environ, {"REVIEW2": json.dumps(later)}):
                with self.assertRaises(ValueError):
                    merge.selected_review()
        with patch.dict(os.environ, {"REVIEW3": json.dumps(PASS), "REQUEST3": "60"}):
            self.assertEqual(merge.selected_review()[0], 3)
        with patch.dict(os.environ, {"FINAL_BASE": COMMIT}):
            with self.assertRaises(ValueError):
                merge.selected_review()

    def test_opt_in_and_rerun(self):
        for change in ({"AUTO_MERGE_ENABLED": "false"}, {"GITHUB_RUN_ATTEMPT": "2"}):
            with patch.dict(os.environ, change), patch.object(merge, "app_api") as api:
                with self.assertRaises(ValueError):
                    merge.merge_candidate()
                api.assert_not_called()

    def test_merge_queue_preserves_pending_prs(self):
        workflow = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        merge_job = workflow.split("\n  merge:\n", 1)[1]
        self.assertIn("group: central-ai-merge-", merge_job)
        self.assertIn("cancel-in-progress: false\n      queue: max", merge_job)

    def test_native_checks(self):
        merge.check_native(NATIVE, HEAD, BASE)
        for change in ({"headRefOid": COMMIT}, {"baseRefOid": COMMIT}, {"isDraft": True},
                       {"merged": True}, {"mergeStateStatus": "BLOCKED"},
                       {"viewerCanMergeAsAdmin": True}, {"viewerCanMergeAsAdmin": None},
                       {"reviewDecision": "CHANGES_REQUESTED"}):
            with self.assertRaises(ValueError):
                merge.check_native({**NATIVE, **change}, HEAD, BASE)
        rules = [{"type": "required_status_checks", "parameters": {
            "strict_required_status_checks_policy": True, "required_status_checks": [{"context": "CI"}]}}]
        with patch.object(review, "pages", return_value=[rules]):
            merge.native_strict_checks(NATIVE, ["CI"])
            with self.assertRaises(ValueError):
                merge.native_strict_checks(NATIVE, ["CI", "security"])
        with patch.object(review, "pages", return_value=[[]]):
            with self.assertRaises(ValueError):
                merge.native_strict_checks(NATIVE, ["CI"])
            legacy = {"requiresStatusChecks": True, "requiresStrictStatusChecks": True,
                      "requiredStatusCheckContexts": ["CI"]}
            merge.native_strict_checks({**NATIVE, "baseRef": {"branchProtectionRule": legacy}}, ["CI"])

    def test_ai_delivery_policy_does_not_consult_github_mergeability(self):
        unstable = {**NATIVE, "mergeStateStatus": "UNSTABLE"}
        with self.assertRaisesRegex(merge.MergeDeferred, "merge state"):
            merge.check_native(unstable, HEAD, BASE)
        for change in ({"mergeStateStatus": "BLOCKED"}, {"mergeStateStatus": "DIRTY"},
                       {"reviewDecision": "CHANGES_REQUESTED"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                merge.check_native({**NATIVE, **change}, HEAD, BASE)
        with patch.object(review, "check_pr", return_value={"labels": []}), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "native_pr") as native:
            for state in ("unstable", "dirty", "blocked", "unknown"):
                candidate = {**PR, "mergeable": None, "mergeable_state": state}
                merge.assert_delivery_policy(candidate, HEAD, BASE)
                with self.assertRaisesRegex(merge.MergeDeferred, "mergeability"):
                    merge.assert_live_candidate(candidate, HEAD, BASE)
            native.assert_not_called()
            with self.assertRaisesRegex(ValueError, "hold on linked issue"):
                with patch.object(review, "check_pr", return_value={"labels": [{"name": "ai-no-merge"}]}):
                    merge.assert_delivery_policy({**PR, "mergeable_state": "unstable"}, HEAD, BASE)

    def test_live_candidate(self):
        with patch.object(review, "check_pr", return_value={"labels": []}), patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}), \
             patch.object(merge, "open_incidents", return_value=[]):
            merge.assert_live_candidate(PR, HEAD, BASE)
            for change in ({"draft": True}, {"mergeable": None}, {"mergeable_state": "behind"},
                           {"labels": [{"name": "ai-no-merge"}]}, {"state": "closed"},
                           {"user": {"type": "User"}}, {"head": {**PR["head"], "sha": COMMIT}}):
                with self.assertRaises(ValueError):
                    merge.assert_live_candidate({**PR, **change}, HEAD, BASE)
        with patch.object(review, "check_pr", return_value={"labels": []}), patch.object(review, "assert_chain_origin"), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(review, "api", return_value={"object": {"sha": COMMIT}}):
            with self.assertRaises(ValueError):
                merge.assert_live_candidate(PR, HEAD, BASE)

    def test_linked_issue_merge_hold_and_missing_labels(self):
        with patch.object(review, "check_pr") as check, \
             patch.object(review, "assert_chain_origin"), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}):
            for labels in ([], [{"name": "ai-task"}]):
                check.return_value = {"labels": labels}
                merge.assert_live_candidate(PR, HEAD, BASE)
            for labels in ([{"name": "ai-no-merge"}], [{"name": "AI-NO-MERGE"}]):
                check.return_value = {"labels": labels}
                with self.assertRaisesRegex(ValueError, "hold on linked issue"):
                    merge.assert_live_candidate(PR, HEAD, BASE)
            check.return_value = {"labels": [{"name": "ai-deployment-incident"}]}
            with self.assertRaisesRegex(ValueError, "deployment incident holds"):
                merge.assert_live_candidate(PR, HEAD, BASE)
            for invalid in ({}, {"labels": None}, {"labels": [{}]}):
                check.return_value = invalid
                with self.assertRaisesRegex(ValueError, "linked issue labels unavailable"):
                    merge.assert_live_candidate(PR, HEAD, BASE)

    def test_only_trusted_canonical_issue_reference_can_close(self):
        issue = {"number": 3}
        self.assertEqual(merge.linked_issue_number(PR, issue), 3)
        for body in ("Summary only", "Closes #4", "Closes #3\nFixes #4",
                     "Closes #3\nResolves other/repo#4", "Closes: #3",
                     "Closes #3\nCloses #3", "Closes #3\nMore prose"):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "issue-closing"):
                merge.linked_issue_number({**PR, "body": body}, issue)
        with self.assertRaisesRegex(ValueError, "does not match AI branch"):
            merge.linked_issue_number(PR, {"number": 4})

    def test_human_veto(self):
        human = {"type": "User", "login": "owner"}
        change = {"id": 1, "user": human, "state": "CHANGES_REQUESTED"}
        with patch.object(review, "pages", return_value=[[change]]):
            with self.assertRaises(ValueError):
                merge.human_veto(PR)
        with patch.object(review, "pages", return_value=[[change, {**change, "id": 2, "state": "APPROVED"}]]):
            merge.human_veto(PR)
        with patch.object(review, "owner_draft_hold", return_value=True), patch.object(review, "pages") as pages:
            with self.assertRaisesRegex(ValueError, "draft hold"):
                merge.human_veto(PR)
            pages.assert_not_called()

    def test_verdict_and_discussion_are_bound_to_run(self):
        bot = {"user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42"}
        request = {**bot, "body": review.chain_marker("review", 1, HEAD, BASE) +
                   "\nIndependent review requested by the trusted workflow.",
                   "created_at": "2026-12-06T09:00:00Z", "updated_at": "2026-12-06T09:00:00Z"}
        claim = {**bot, "body": review.marker("50") +
                 f"\n### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n"}
        def verify(req, verdict, digest):
            with patch.object(review, "api", side_effect=[req, verdict]), \
                 patch.object(review, "review_context", return_value={}), \
                 patch.object(review, "context_digest", return_value=digest), \
                 patch.object(review, "pages", return_value=[[{**verdict, "id": 51}]]), \
                 patch.object(merge, "assessment_state", return_value="current"):
                merge.verify_context(PR, {}, 1, HEAD, BASE, DIGEST, "51", "50")
        verify(request, claim, DIGEST)
        recovery_claim = {**claim, "body": claim["body"] +
                          f"\n```text\nCoverage: 1 file\n```\n"
                          f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={DIGEST} merge=1 -->"}
        with patch.dict(os.environ, {"MERGE_RECOVERY": "true"}):
            verify(request, recovery_claim, DIGEST)
            with self.assertRaisesRegex(ValueError, "handover authorisation"):
                verify(request, {**recovery_claim, "body": recovery_claim["body"].replace("merge=1", "merge=0")}, DIGEST)
        for req, verdict, digest in (({**request, "body": "forged"}, claim, DIGEST),
                    (request, {**claim, "body": claim["body"].replace("pass", "incomplete")}, DIGEST),
                    (request, claim, COMMIT*2)):
            with self.assertRaises(ValueError):
                verify(req, verdict, digest)

        with patch.object(review, "api", side_effect=[request, claim]), \
             patch.object(review, "review_context", return_value={}), \
             patch.object(review, "context_digest", return_value=DIGEST), \
             patch.object(review, "pages", return_value=[[{**claim, "id": 51}]]), \
             patch.object(merge, "assessment_state", return_value="stale-policy"):
            with self.assertRaisesRegex(merge.MergeDeclined, "Central review policy changed"):
                merge.verify_context(PR, {}, 1, HEAD, BASE, DIGEST, "51", "50")
        for newer in (
            {"id": 52, "user": {"login": "r0w4n", "type": "User"},
             "body": "/ai review", "issue_url": bot["issue_url"]},
            {**bot, "id": 52, "body": review.marker("80") + "\n### Independent AI review: fail"},
        ):
            with patch.object(review, "api", side_effect=[request, claim]), \
                 patch.object(review, "review_context", return_value={}), \
                 patch.object(review, "context_digest", return_value=DIGEST), \
                 patch.object(review, "pages", return_value=[[{**claim, "id": 51}, newer]]):
                with self.assertRaisesRegex(ValueError, "superseded"):
                    merge.verify_context(PR, {}, 1, HEAD, BASE, DIGEST, "51", "50")

    def test_delivery_digest_accepts_admitted_automation_claim(self):
        pr = {**PR, "body": PR["body"] + "<!-- central-ai-issue-claim id=11 sha256=" + "a" * 64 + " -->"}
        issue = {"number": 3, "body": "live"}
        for author in ("r0w4n", "github-actions[bot]"):
            frozen = {"author": author, "title": "t", "body": "frozen", "comments": []}
            with patch.object(merge.issue_contract, "marker_from_pr", return_value=(11, "a" * 64)), \
                 patch.object(merge.issue_contract, "load", return_value=(frozen, "a" * 64)):
                self.assertEqual(merge.delivery_body_digest(pr, issue),
                                 merge.issue_body_digest("frozen"))
        attacker = {"author": "attacker", "title": "t", "body": "frozen", "comments": []}
        with patch.object(merge.issue_contract, "marker_from_pr", return_value=(11, "a" * 64)), \
             patch.object(merge.issue_contract, "load", return_value=(attacker, "a" * 64)):
            with self.assertRaisesRegex(ValueError, "not authorised"):
                merge.delivery_body_digest(pr, issue)

    def test_deployment_merge_never_uses_a_native_closing_keyword(self):
        self.assertEqual(merge.merge_commit_message(3), "Closes #3")
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment"}):
            self.assertEqual(merge.merge_commit_message(3), "Related to #3")

    def test_deployment_completion_keeps_the_issue_open_until_verified(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(merge, "deployment_snapshot", return_value=(
                 {"state": "awaiting", "issues": {3: "await"}, "close_issues": []}, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "deployment_status") as status, \
             patch.object(merge, "patch_issue_closed") as close:
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")), "merged; awaiting deployment")
            close.assert_not_called()
            self.assertEqual(status.call_args.args[2], "awaiting-deployment")

    def test_merge_mode_reconciliation_resumes_recorded_deployment_policy(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        marker = {"event": "commented",
                  "body": f"<!-- central-ai-deployment-status issue=3 commit={COMMIT} "
                          "state=awaiting-deployment -->\n### Merged; awaiting-deployment"}
        evidence = {"state": "awaiting", "issues": {3: "await"}, "close_issues": []}
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[[marker]]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])) as snapshot, \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "deployment_status"), \
             patch.object(merge, "patch_issue_closed") as close:
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")), "merged; awaiting deployment")
            close.assert_not_called()
            self.assertEqual(snapshot.call_args.args[3]["environments"], ("production",))

    def test_merge_mode_reconciliation_resumes_after_central_native_reopen(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        marker = {"event": "commented",
                  "body": f"<!-- central-ai-deployment-status issue=3 commit={COMMIT} "
                          "state=awaiting-deployment -->\n### Merged; awaiting-deployment"}
        central_reopen = {"event": "reopened", "created_at": "2026-12-06T19:30:00Z",
                          "actor": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"}}
        evidence = {"state": "satisfied", "issues": {3: "close"}, "close_issues": [3]}
        closed = {**issue, "state": "closed", "state_reason": "completed"}
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[[marker, central_reopen]]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "open_fix_forwards", return_value={}), \
             patch.object(merge, "deployment_status"), \
             patch.object(merge, "apply_deployment_plan"), \
             patch.object(merge, "patch_issue_closed", return_value=closed) as close:
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")),
                "closed as completed after verified deployment")
            close.assert_called_once()

    def test_verified_deployment_closes_and_recovers_the_incident(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        closed = {**issue, "state": "closed", "state_reason": "completed"}
        evidence = {"state": "satisfied", "issues": {3: "close"}, "close_issues": [3]}
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                 [], 0, json.dumps(closed), "")), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "open_fix_forwards", return_value={}), \
             patch.object(merge, "apply_deployment_plan") as plan, \
             patch.object(merge, "deployment_status"):
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")),
                "closed as completed after verified deployment")
            plan.assert_called_once()

    def test_already_closed_verified_deployment_still_recovers_the_incident(self):
        closed_issue = {"number": 3, "state": "closed", "state_reason": "completed",
                        "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        evidence = {"state": "satisfied", "issues": {3: "close"}, "close_issues": [3],
                    "environments": {"production": {
                        "state": "satisfied", "deployment": 12, "sha": COMMIT,
                        "created_at": "2026-12-06T20:00:00Z"}}}
        incidents = [{"key": "k", "state": "open", "deployment": 11,
                      "environment": "production", "incident_issue": 90}]
        deployments = [{"id": 11, "sha": BASE, "environment": "production",
                        "created_at": "2026-12-06T19:30:00Z"},
                       {"id": 12, "sha": COMMIT, "environment": "production",
                        "created_at": "2026-12-06T20:00:00Z"}]
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, closed_issue]), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, deployments)), \
             patch.object(merge, "open_incidents", return_value=incidents), \
             patch.object(merge, "open_fix_forwards", return_value={}), \
             patch.object(merge, "apply_deployment_plan") as plan, \
             patch.object(merge, "patch_issue_closed") as close:
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")), "already closed")
            close.assert_not_called()
            plan.assert_called_once()
            applied = plan.call_args.args[0]
            self.assertEqual([row["action"] for row in applied["actions"]],
                             ["close-incident", "resume"])
            self.assertEqual(applied["actions"][0]["issue"], 90)

    def test_failed_deployment_creates_no_closure_and_plans_recovery(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        evidence = {"state": "failed", "issues": {3: "blocked"},
                    "environments": {"production": {"state": "failed",
                                                    "deployment": 11, "sha": BASE}},
                    "close_issues": []}
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "open_fix_forwards", return_value={}), \
             patch.object(merge, "apply_deployment_plan") as plan, \
             patch.object(merge, "deployment_status") as status, \
             patch.object(merge, "patch_issue_closed") as close:
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")),
                "merged; awaiting verified deployment (incident)")
            close.assert_not_called()
            plan.assert_called_once()
            self.assertEqual(status.call_args.args[2], "blocked")

    def test_native_closing_keyword_is_reopened_without_deployment_evidence(self):
        issue = {"number": 3, "state": "closed", "user": {"login": review.OWNER}, "body": "spec"}
        reopened = {**issue, "state": "open"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        evidence = {"state": "awaiting", "issues": {3: "await"}, "close_issues": []}
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", side_effect=[
                 [[{"event": "closed", "commit_id": COMMIT}]],
                 [[{"event": "reopened", "created_at": "2026-12-06T19:30:00Z"}]]]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "patch_issue_state", return_value=reopened) as patch_state, \
             patch.object(merge, "deployment_status"):
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")), "merged; awaiting deployment")
            patch_state.assert_called_once_with("repos/r0w4n/example/issues/3", "open")

    def test_central_reopen_is_not_a_deliberate_owner_reopen(self):
        merged_at = "2026-12-06T19:24:07Z"
        central = {"event": "reopened", "created_at": "2026-12-06T19:30:00Z",
                   "actor": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"}}
        owner = {"event": "reopened", "created_at": "2026-12-06T19:30:00Z",
                 "actor": {"login": review.OWNER, "type": "User"}}
        self.assertTrue(merge.central_reopen(central))
        self.assertFalse(merge.central_reopen(owner))
        self.assertFalse(merge.central_reopen({"event": "reopened"}))
        self.assertFalse(merge.deliberate_reopen([central], merged_at))
        self.assertTrue(merge.deliberate_reopen([central, owner], merged_at))
        self.assertFalse(merge.deliberate_reopen(
            [{**owner, "created_at": "2026-12-06T19:00:00Z"}], merged_at))

    def test_native_close_reopen_then_verified_deployment_closes_once(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        reopened = [{"event": "reopened", "created_at": "2026-12-06T19:30:00Z",
                     "actor": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"}}]
        evidence = {"state": "satisfied", "issues": {3: "close"}, "close_issues": [3]}
        closed = {**issue, "state": "closed", "state_reason": "completed"}
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[reopened]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "open_fix_forwards", return_value={}), \
             patch.object(merge, "patch_issue_closed", return_value=closed) as close, \
             patch.object(merge, "deployment_status"), \
             patch.object(merge, "apply_deployment_plan"):
            self.assertEqual(merge.complete_issue(
                PR, 3, COMMIT, merge.issue_body_digest("spec")),
                "closed as completed after verified deployment")
            close.assert_called_once()

    def test_owner_reopen_still_blocks_deployment_closure(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        reopened = [{"event": "reopened", "created_at": "2026-12-06T19:30:00Z",
                     "actor": {"login": review.OWNER, "type": "User"}}]
        evidence = {"state": "satisfied", "issues": {3: "close"}, "close_issues": [3]}
        with patch.dict(os.environ, {"COMPLETION_POLICY": "deployment",
                                    "ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[reopened]), \
             patch.object(merge, "deployment_snapshot", return_value=(evidence, [])), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(merge, "patch_issue_closed") as close:
            with self.assertRaisesRegex(ValueError, "deliberately reopened"):
                merge.complete_issue(merged, 3, COMMIT, merge.issue_body_digest("spec"))
            close.assert_not_called()

    def test_live_incident_holds_ordinary_merge_but_not_remediation(self):
        incident = [{"key": "deployment:r0w4n/example:production:11", "state": "open"}]
        with patch.object(review, "check_pr", return_value={"labels": [], "body": "spec"}), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}), \
             patch.object(merge, "open_incidents", return_value=incident):
            with self.assertRaisesRegex(ValueError, "deployment incident holds"):
                merge.assert_delivery_policy(PR, HEAD, BASE)
            fix = {"labels": [],
                   "body": "<!-- central-ai-fix-forward incident=k -->\nrecover"}
            with patch.object(review, "check_pr", return_value=fix):
                merge.assert_delivery_policy(PR, HEAD, BASE)

    def test_replayed_incident_reapplies_the_hold(self):
        plan = {"actions": [{"action": "reuse-incident", "key": "k",
                             "environment": "production", "deployment": 11,
                             "sha": BASE}]}
        with patch.object(merge, "ensure_fix_forward", return_value=90) as ensure, \
             patch.object(merge, "apply_hold") as hold:
            merge.apply_deployment_plan(plan, [], {})
            ensure.assert_called_once()
            hold.assert_called_once_with(90)

    def test_close_only_verified_merged_issue(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT, "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        closed = {**issue, "state": "closed", "state_reason": "completed"}
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue, closed]), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                 [], 0, json.dumps(closed), "")) as api:
            self.assertEqual(merge.complete_issue(PR, 3, COMMIT, merge.issue_body_digest("spec")), "closed as completed")
            args, kwargs = api.call_args
            self.assertEqual(args[0], ["gh", "api", "repos/r0w4n/example/issues/3", "-X", "PATCH",
                                       "-f", "state=closed", "-f", "state_reason=completed"])
            self.assertEqual(kwargs["env"]["GH_TOKEN"], "closure-only")
        with patch.object(review, "api", side_effect=[merged, repo, closed]), \
             patch.object(merge, "patch_issue_closed") as api:
            self.assertEqual(merge.complete_issue(PR, 3, COMMIT, merge.issue_body_digest("spec")), "already closed")
            api.assert_not_called()
        with patch.dict(os.environ, {"NATIVE_CLOSURE_GRACE": "true"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue, closed]), \
             patch.object(merge.time, "sleep") as wait, \
             patch.object(merge, "patch_issue_closed") as api:
            self.assertEqual(merge.complete_issue(PR, 3, COMMIT, merge.issue_body_digest("spec")), "already closed")
            wait.assert_called_once_with(2)
            api.assert_not_called()
        for candidate, repository, linked in (
            ({**merged, "merged": False}, repo, issue),
            (merged, {"default_branch": "other"}, issue),
            (merged, repo, {**issue, "number": 4}),
            (merged, repo, {**issue, "body": "changed"}),
        ):
            with patch.object(review, "api", side_effect=[candidate, repository, linked]), \
                 patch.object(merge, "patch_issue_closed") as api:
                with self.assertRaises(ValueError):
                    merge.complete_issue(PR, 3, COMMIT, merge.issue_body_digest("spec"))
                api.assert_not_called()
        with patch.object(review, "api", side_effect=[merged, repo, issue]), \
             patch.object(review, "pages", return_value=[[{"event": "reopened", "created_at": merged["merged_at"]}]]), \
             patch.object(merge, "patch_issue_closed") as api:
            with self.assertRaisesRegex(ValueError, "reopened"):
                merge.complete_issue(PR, 3, COMMIT, merge.issue_body_digest("spec"))
            api.assert_not_called()

    def test_close_accepts_admitted_automation_issue_author(self):
        issue = {"number": 3, "state": "open",
                 "user": {"login": "github-actions[bot]"}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_at": "2026-12-06T19:24:07Z"}
        repo = {"default_branch": "main"}
        closed = {**issue, "state": "closed", "state_reason": "completed"}
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(review, "api", side_effect=[merged, repo, issue, closed]), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                 [], 0, json.dumps(closed), "")):
            self.assertEqual(merge.complete_issue(PR, 3, COMMIT,
                                                  merge.issue_body_digest("spec")),
                             "closed as completed")

    def test_scheduled_closure_requires_trusted_matching_reservation(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_by": PR["user"], "merged_at": "2026-12-06T19:24:07Z"}
        marker = {"user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                  "body": f"<!-- central-ai-merge-attempt head={HEAD} base={BASE} claim=51 -->\n"
                          "Trusted merge gate reserved one native merge attempt.\n"
                          f"<!-- central-ai-issue-close issue=3 body={merge.issue_body_digest('spec')} -->"}
        for comment, events, expected in (
            (marker, [], True),
            ({**marker, "user": PR["user"]}, [], False),
            ({**marker, "body": marker["body"].replace("issue=3", "issue=4")}, [], False),
            (marker, [{"event": "reopened", "created_at": merged["merged_at"]}], False),
            (marker, [{"event": "reopened", "created_at": merged["merged_at"],
                       "actor": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"}}], True),
        ):
            with patch.object(review, "api", side_effect=[{"default_branch": "main"}, merged]), \
                 patch.object(review, "pages", side_effect=[[[issue]], [[PR]], [[comment]], [events]]), \
                 patch.object(merge, "complete_issue", return_value="closed as completed") as close:
                self.assertEqual(merge.recover_issue_closures(), 0)
                if expected:
                    close.assert_called_once_with(merged, 3, COMMIT, merge.issue_body_digest("spec"))
                else:
                    close.assert_not_called()

    def test_merge_reports_closure_failure_then_recovery_closes_without_remerge(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        digest = merge.issue_body_digest(issue["body"])
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_by": PR["user"], "merged_at": "2026-12-06T19:24:07Z"}
        with patch.object(merge, "merge_candidate",
                          return_value=(COMMIT, HEAD, BASE, PR, 3, digest)) as native, \
             patch.object(merge, "report") as report, \
             patch.object(merge, "report_capability") as capability, \
             patch.object(merge, "complete_issue",
                          side_effect=merge.ClosureCapabilityUnavailable("grant Issues: write")):
            # Missing issue capability is a structured decline, not a red run.
            self.assertEqual(merge.main(), 0)
            native.assert_called_once()
            report.assert_called_once()
            self.assertIn("Automatically squash-merged", report.call_args.args[0])
            capability.assert_called_once()
        with patch.object(merge, "closure_candidates",
                          return_value=[(issue, merged, digest)]), \
             patch.object(merge, "complete_issue", return_value="closed as completed") as close, \
             patch.object(merge, "merge_candidate") as remerge:
            self.assertEqual(merge.recover_issue_closures(), 0)
            close.assert_called_once_with(merged, 3, COMMIT, digest)
            remerge.assert_not_called()

    def test_missing_issue_token_does_not_fall_back_to_merge_token(self):
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": ""}), patch.object(subprocess, "run") as api:
            with self.assertRaisesRegex(ValueError, "installation owner has approved"):
                merge.patch_issue_closed("repos/r0w4n/example/issues/3")
            api.assert_not_called()

    def test_expected_policy_states_are_structured_declines(self):
        with patch.object(review, "check_pr", return_value={"labels": []}), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}):
            for change, reason in (({"draft": True}, "draft"),
                                   ({"labels": [{"name": "ai-no-merge"}]}, "owner-hold")):
                with self.assertRaises(merge.MergeDeclined) as caught:
                    merge.assert_delivery_policy({**PR, **change}, HEAD, BASE)
                self.assertEqual(caught.exception.reason, reason)
            with patch.object(review, "check_pr", return_value={
                    "labels": [], "body": "- [ ] [manual] Listen and approve"}):
                with self.assertRaises(merge.MergeDeclined) as caught:
                    merge.assert_delivery_policy(PR, HEAD, BASE)
                self.assertEqual(caught.exception.reason, "manual-acceptance")
        with patch.object(review, "pages", return_value=[[{
                "id": 1, "user": {"type": "User", "login": "owner"},
                "state": "CHANGES_REQUESTED"}]]):
            with self.assertRaises(merge.MergeDeclined) as caught:
                merge.human_veto(PR)
            self.assertEqual(caught.exception.reason, "human-veto")

    def test_main_declines_and_noops_do_not_fail_the_run(self):
        for outcome in (merge.MergeDeclined("owner-hold", "Owner hold"),
                        merge.MergeNoop("PR is already merged")):
            with patch.object(merge, "merge_candidate", side_effect=outcome), \
                 patch.object(merge, "report_declined") as report:
                self.assertEqual(merge.main(), 0)
                self.assertEqual(report.call_count, 1 if isinstance(outcome, merge.MergeDeclined) else 0)

    def test_merge_output_distinguishes_native_merge_from_successful_noop(self):
        for outcome, expected in (
                (merge.MergeDeclined("stale", "Old policy"), "waiting"),
                (merge.MergeDeclined("owner-hold", "Owner hold"), "blocked"),
                (merge.MergeDeferred("mergeability", "GitHub not ready"), "waiting"),
                (merge.MergeNoop("PR is closed"), "skipped")):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "out"
                with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "MERGE_RECOVERY": "false"}), \
                     patch.object(merge, "merge_candidate", side_effect=outcome), \
                     patch.object(merge, "report_declined"), patch.object(merge, "report_deferred"):
                    self.assertEqual(merge.main(), 0)
                self.assertIn(f"merge_status={expected}\n", output.read_text())
                self.assertNotIn("merge_status=succeeded", output.read_text())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "MERGE_RECOVERY": "false"}), \
                 patch.object(merge, "merge_candidate", return_value=(COMMIT, HEAD, BASE, PR, 3, DIGEST)), \
                 patch.object(merge, "complete_issue", return_value="closed"), patch.object(merge, "report"):
                self.assertEqual(merge.main(), 0)
            self.assertIn("merge_status=succeeded\n", output.read_text())

    def test_decline_report_is_deduplicated(self):
        posted, comments = [], []

        def gh(endpoint, *args):
            posted.append(next(a[5:] for a in args if a.startswith("body=")))
            return b"{}"

        with patch.object(review, "pr", return_value=PR), \
             patch.object(review, "pages", side_effect=lambda _: [comments]), \
             patch.object(review, "gh", side_effect=gh):
            merge.report_declined("owner-hold", "Owner placed an auto-merge hold on PR")
            self.assertEqual(len(posted), 1)
            comments.append({"user": {"login": "github-actions[bot]", "type": "Bot"},
                             "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                             "body": posted[0]})
            merge.report_declined("owner-hold", "Owner placed an auto-merge hold on PR")
            self.assertEqual(len(posted), 1)

    def test_closure_capability_backoff_and_gate(self):
        marker = {"user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                  "created_at": "2026-12-06T10:00:00Z", "updated_at": "2026-12-06T10:00:00Z",
                  "body": "<!-- central-ai-closure-capability pr=42 -->"}
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        self.assertTrue(merge.closure_backoff_active([marker], PR, now))
        self.assertFalse(merge.closure_backoff_active([marker], PR, now + timedelta(hours=7)))
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            recent = {**marker, "created_at": datetime.now(timezone.utc).isoformat(),
                      "updated_at": datetime.now(timezone.utc).isoformat()}
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), \
                 patch.object(review, "pr", return_value=PR), \
                 patch.object(review, "pages", return_value=[[recent]]):
                merge.closure_gate()
            self.assertIn("mint=false", output.read_text())

    def test_recovery_distinguishes_capability_from_genuine_failure(self):
        issue = {"number": 3, "state": "open", "user": {"login": review.OWNER}, "body": "spec"}
        merged = {**PR, "merged": True, "merge_commit_sha": COMMIT,
                  "merged_by": PR["user"], "merged_at": "2026-12-06T19:24:07Z"}
        digest = merge.issue_body_digest(issue["body"])
        with patch.object(merge, "closure_candidates", return_value=[(issue, merged, digest)]), \
             patch.object(merge, "complete_issue",
                          side_effect=merge.ClosureCapabilityUnavailable("grant Issues: write")), \
             patch.object(merge, "report_capability") as capability:
            self.assertEqual(merge.recover_issue_closures(), 0)
            capability.assert_called_once()
        with patch.object(merge, "closure_candidates", return_value=[(issue, merged, digest)]), \
             patch.object(merge, "complete_issue",
                          side_effect=subprocess.TimeoutExpired("gh", 60)):
            self.assertEqual(merge.recover_issue_closures(), 1)

    def test_issue_closure_http_errors_are_classified(self):
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": "t"}):
            for stderr, capability in (("gh: HTTP 403", True), ("gh: HTTP 500", False)):
                with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                        [], 1, "", stderr)):
                    with self.assertRaises(ValueError) as caught:
                        merge.patch_issue_closed("repos/r0w4n/example/issues/3")
                    self.assertEqual(isinstance(caught.exception,
                                                 merge.ClosureCapabilityUnavailable), capability)


    def test_workflow_closure_token_is_scoped_in_all_three_paths(self):
        for name, job in (("bounded-review", "merge"),
                          ("reconcile-review", "recover_merge"),
                          ("reconcile-review", "recover_issue_closures")):
            with self.subTest(name=name, job=job):
                workflow = (ROOT / f".github/workflows/{name}.yml").read_text()
                block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  \w+:|\Z)", workflow).group(1)
                step = re.search(r"(?ms)^        id: closure-token\n(.*?)(?=^      - |\Z)", block).group(1)
                self.assertIn("uses: actions/create-github-app-token@", step)
                self.assertIn("continue-on-error: true", step)
                self.assertIn("repositories: ${{ github.event.repository.name }}", step)
                self.assertEqual(re.findall(r"(?m)^          (permission-[\w-]+: .*?)$", step),
                                 ["permission-issues: write"])
                self.assertIn("ISSUE_CLOSURE_TOKEN: ${{ steps.closure-token.outputs.token }}", block)
                self.assertNotIn("          issues: write", block)
                if job != "recover_issue_closures":
                    self.assertIn("MERGE_TOKEN: ${{ steps.merge-token.outputs.token }}", block)
                    merge_step = re.search(
                        r"(?ms)^        id: merge-token\n(.*?)(?=^      - |\Z)", block
                    ).group(1)
                    self.assertIn("repositories: ${{ github.event.repository.name }}", merge_step)
                    self.assertEqual(
                        re.findall(r"(?m)^          (permission-[\w-]+: .*?)$", merge_step),
                        ["permission-contents: write", "permission-pull-requests: write",
                         "permission-issues: write"],
                    )
                    self.assertIn("NATIVE_CLOSURE_GRACE: 'true'", block)
                else:
                    self.assertNotIn("MERGE_TOKEN:", block)

    def test_native_merge_called_once_only_after_checks(self):
        with patch.object(review, "pr", return_value=PR), \
             patch.object(merge, "assert_live_candidate", return_value={"number": 3, "body": "spec"}), \
             patch.object(merge, "verify_context"), patch.object(merge, "human_veto"), \
             patch.object(review, "api", side_effect=[{"status": "ahead", "behind_by": 0,
                                                      "merge_base_commit": {"sha": BASE}}]*2 + [{"default_branch": "main"}]), \
             patch.object(merge, "native_pr", return_value=NATIVE), \
             patch.object(merge, "native_strict_checks"), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(review, "gh"), \
             patch.object(review, "required_checks_green", side_effect=[True, True]), \
             patch.object(merge, "app_api", return_value={"merged": True, "sha": COMMIT}) as api:
            self.assertEqual(merge.merge_candidate(), (COMMIT, HEAD, BASE, PR, 3, merge.issue_body_digest("spec")))
            api.assert_called_once_with("repos/r0w4n/example/pulls/42/merge", "-X", "PUT",
                                        "-f", "sha=" + HEAD, "-f", "merge_method=squash", "-f", "commit_message=Closes #3")
        attempt = {"user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                   "body": f"<!-- central-ai-merge-attempt head={HEAD} base={BASE} claim=51 -->"}
        with patch.object(review, "pr", return_value=PR), \
             patch.object(merge, "assert_live_candidate", return_value={"number": 3, "body": "spec"}), \
             patch.object(merge, "verify_context"), patch.object(merge, "human_veto"), \
             patch.object(review, "api", side_effect=[{"status": "ahead", "behind_by": 0,
                                                      "merge_base_commit": {"sha": BASE}}]*2 + [{"default_branch": "main"}]), \
             patch.object(merge, "native_pr", return_value=NATIVE), \
             patch.object(merge, "native_strict_checks"), \
             patch.object(review, "pages", return_value=[[attempt]]), \
             patch.object(review, "required_checks_green", return_value=True), \
             patch.object(merge, "app_api") as api:
            with self.assertRaises(merge.MergeDeclined) as caught:
                merge.merge_candidate()
            self.assertEqual(caught.exception.reason, "merge-attempted")
            api.assert_not_called()
        with patch.object(review, "pr", return_value=PR), \
             patch.object(merge, "assert_live_candidate", return_value={}), \
             patch.object(merge, "verify_context"), \
             patch.object(review, "required_checks_green", return_value=False), \
             patch.object(merge, "app_api") as api:
            with self.assertRaises(ValueError):
                merge.merge_candidate()
            api.assert_not_called()

    def test_final_human_veto_and_strict_protection_are_rechecked(self):
        comparison = {"status": "ahead", "behind_by": 0,
                      "merge_base_commit": {"sha": BASE}}
        for gate, side_effect in (("human_veto", [None, ValueError("new human change request")]),
                                  ("native_strict_checks", [None, ValueError("protection changed")])):
            with patch.object(review, "pr", return_value=PR), \
                 patch.object(merge, "assert_live_candidate", return_value={}), \
                 patch.object(merge, "verify_context"), \
                 patch.object(review, "api", return_value=comparison), \
                 patch.object(merge, "native_pr", return_value=NATIVE), \
                 patch.object(merge, "human_veto"), \
             patch.object(merge, "assert_trust_boundary"), \
                 patch.object(merge, "native_strict_checks"), \
                 patch.object(review, "required_checks_green", return_value=True), \
                 patch.object(merge, "app_api") as api:
                with patch.object(merge, gate, side_effect=side_effect):
                    with self.assertRaises(ValueError):
                        merge.merge_candidate()
                api.assert_not_called()

    def test_transient_merge_state_is_deferred_once_per_snapshot(self):
        with patch.object(review, "check_pr", return_value={"labels": []}), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(merge, "open_incidents", return_value=[]), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}):
            with self.assertRaisesRegex(merge.MergeDeferred, "mergeability") as raised:
                merge.assert_live_candidate({**PR, "mergeable_state": "blocked"}, HEAD, BASE)
            self.assertEqual(raised.exception.reason, "mergeability")
            with self.assertRaisesRegex(merge.MergeDeferred, "base moved") as raised:
                merge.assert_live_candidate({**PR, "base": {**PR["base"], "sha": COMMIT}}, HEAD, BASE)
            self.assertEqual(raised.exception.reason, "base")
        marker = (f"<!-- central-ai-merge-deferred head={HEAD} base={BASE} "
                  "reason=checks -->")
        existing = {"user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                    "body": marker + "\n### Automatic merge deferred"}
        with patch.object(review, "pr", return_value=PR), \
             patch.object(review, "pages", return_value=[[existing]]), \
             patch.object(review, "gh") as publish:
            merge.report_deferred("checks", "Mandatory CI is not green")
            publish.assert_not_called()
        with patch.object(review, "pr", return_value=PR), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(review, "gh") as publish:
            merge.report_deferred("checks", "Mandatory CI is not green")
            self.assertIn(marker, publish.call_args.args[-1])

    def test_deferred_gate_never_attempts_native_merge(self):
        with patch.object(merge, "merge_candidate", side_effect=merge.MergeDeferred("checks", "CI pending")), \
             patch.object(merge, "report_deferred") as report, \
             patch.object(merge, "app_api") as api:
            self.assertEqual(merge.main(), 0)
            report.assert_called_once_with("checks", "CI pending")
            api.assert_not_called()

    def test_trust_boundary_requires_current_owner_approval(self):
        files = [[{"filename": ".github/workflows/central-ai-task.yml"},
                  {"filename": "docs/readme.md"}]]
        approval = {"id": 1, "user": {"login": "r0w4n", "type": "User"},
                    "state": "APPROVED", "commit_id": HEAD}
        with patch.object(review, "pages", side_effect=[files, [[approval]]]):
            merge.assert_trust_boundary(PR, HEAD)
        with patch.object(review, "pages", side_effect=[files, [[approval]]]):
            with self.assertRaisesRegex(ValueError, "trust-boundary"):
                merge.assert_trust_boundary(PR, BASE)
        for later in ({**approval, "id": 2, "state": "DISMISSED"},
                      {**approval, "id": 2, "state": "CHANGES_REQUESTED"}):
            with patch.object(review, "pages", side_effect=[files, [[approval, later]]]):
                with self.assertRaisesRegex(ValueError, "trust-boundary"):
                    merge.assert_trust_boundary(PR, HEAD)

    def test_trust_boundary_ignores_ordinary_files(self):
        with patch.object(review, "pages",
                          return_value=[[{"filename": "docs/readme.md"}]]):
            merge.assert_trust_boundary(PR, HEAD)

    def test_trust_paths_are_narrow_and_cover_the_authority(self):
        patterns = merge.trust_patterns("# comment\n\nscripts/central-maintenance/*\n")
        self.assertEqual(patterns, ["scripts/central-maintenance/*"])
        real = merge.trust_patterns()
        for path in (".github/workflows/central-ai-task.yml",
                     "scripts/opencode-ai-task/authorise.sh",
                     "scripts/opencode-ai-task/validate-changes.sh",
                     "scripts/opencode-ai-task/export-changes.sh",
                     "scripts/opencode-ai-task/apply-validated.sh",
                     "scripts/opencode-ai-task/publish-pr.sh",
                     "scripts/opencode-ai-task/lib.sh",
                     ".github/maintenance-trust-paths.txt",
                     "scripts/adversarial-review/merge.py",
                     "scripts/central-maintenance/admission.py"):
            self.assertTrue(any(merge.fnmatchcase(path, pattern) for pattern in real),
                            path)
        self.assertFalse(any(merge.fnmatchcase("docs/readme.md", pattern)
                             for pattern in real))


if __name__ == "__main__":
    unittest.main()
