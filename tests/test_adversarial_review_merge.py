"""Fail-closed regression tests for the trusted automatic merge gate."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import unittest
from contextlib import ExitStack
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
       "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "AUTO_MERGE_ENABLED": "true",
       "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1", "FINAL_HEAD": HEAD,
       "FINAL_BASE": BASE, "REQUIRED_CHECKS": '["CI"]', "REVIEW1": json.dumps(PASS),
       "REVIEW2": json.dumps(SKIPPED), "REVIEW3": json.dumps(SKIPPED),
       "REQUEST1": "50", "REQUEST2": "", "REQUEST3": "", "MERGE_TOKEN": "test"}
NATIVE = {"headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False, "merged": False,
          "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
          "viewerCanMergeAsAdmin": False, "reviewDecision": None}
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

    def test_advisory_status_does_not_block_its_own_assessment(self):
        unstable = {**NATIVE, "mergeStateStatus": "UNSTABLE"}
        merge.check_native(unstable, HEAD, BASE, status_only=True)
        with self.assertRaisesRegex(merge.MergeDeferred, "merge state"):
            merge.check_native(unstable, HEAD, BASE)
        for change in ({"mergeable": "CONFLICTING"}, {"mergeable": "UNKNOWN"},
                       {"mergeStateStatus": "BLOCKED"}, {"mergeStateStatus": "DIRTY"},
                       {"reviewDecision": "CHANGES_REQUESTED"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                merge.check_native({**unstable, **change}, HEAD, BASE, status_only=True)
        with patch.object(review, "check_pr", return_value={"labels": []}), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}):
            unstable_pr = {**PR, "mergeable_state": "unstable"}
            merge.assert_live_candidate(unstable_pr, HEAD, BASE, status_only=True)
            with self.assertRaisesRegex(merge.MergeDeferred, "mergeability"):
                merge.assert_live_candidate(unstable_pr, HEAD, BASE)
            with self.assertRaisesRegex(merge.MergeDeferred, "mergeability"):
                merge.assert_live_candidate({**PR, "mergeable_state": "blocked"},
                                            HEAD, BASE, status_only=True)
            with self.assertRaisesRegex(ValueError, "hold on linked issue"):
                with patch.object(review, "check_pr", return_value={"labels": [{"name": "ai-no-merge"}]}):
                    merge.assert_live_candidate(unstable_pr, HEAD, BASE, status_only=True)

    def test_status_only_policy_reuses_live_evidence_without_merging(self):
        unstable_pr = {**PR, "mergeable_state": "unstable"}
        unstable_native = {**NATIVE, "mergeStateStatus": "UNSTABLE"}
        ref = {"object": {"sha": BASE}}
        comparison = {"status": "ahead", "behind_by": 0,
                      "merge_base_commit": {"sha": BASE}}
        issue = {"number": 3, "labels": [], "body": "spec"}
        with patch.object(review, "pr", return_value=unstable_pr), \
             patch.object(review, "check_pr", return_value=issue), \
             patch.object(review, "manual_acceptance_criteria", return_value=[]), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(review, "same_snapshot", return_value=True), \
             patch.object(review, "required_checks_green", return_value=True), \
             patch.object(review, "api", side_effect=[ref, comparison, ref, comparison,
                                                     {"default_branch": "main"}]), \
             patch.object(merge, "verify_context"), \
             patch.object(merge, "human_veto"), \
             patch.object(merge, "native_pr", return_value=unstable_native), \
             patch.object(merge, "native_strict_checks"), \
             patch.object(merge, "app_api") as api:
            self.assertEqual(merge.merge_candidate(dry_run=True), (HEAD, BASE, unstable_pr, 3))
            api.assert_not_called()
        with patch.object(review, "pr", return_value=unstable_pr), \
             patch.object(review, "check_pr", return_value=issue), \
             patch.object(review, "manual_acceptance_criteria", return_value=[]), \
             patch.object(review, "assert_chain_origin"), \
             patch.object(review, "same_snapshot", return_value=True), \
             patch.object(merge, "app_api") as api:
            with self.assertRaisesRegex(merge.MergeDeferred, "mergeability"):
                merge.merge_candidate()
            api.assert_not_called()

    def test_live_candidate(self):
        with patch.object(review, "check_pr", return_value={"labels": []}), patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}):
            merge.assert_live_candidate(PR, HEAD, BASE)
            for change in ({"draft": True}, {"mergeable": None}, {"mergeable_state": "behind"},
                           {"labels": [{"name": "ai-no-merge"}]}, {"state": "closed"},
                           {"user": {"type": "User"}}, {"head": {**PR["head"], "sha": COMMIT}}):
                with self.assertRaises(ValueError):
                    merge.assert_live_candidate({**PR, **change}, HEAD, BASE)
        with patch.object(review, "check_pr", return_value={"labels": []}), patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": COMMIT}}):
            with self.assertRaises(ValueError):
                merge.assert_live_candidate(PR, HEAD, BASE)

    def test_linked_issue_merge_hold_and_missing_labels(self):
        with patch.object(review, "check_pr") as check, \
             patch.object(review, "assert_chain_origin"), \
             patch.object(review, "api", return_value={"object": {"sha": BASE}}):
            for labels in ([], [{"name": "ai-task"}]):
                check.return_value = {"labels": labels}
                merge.assert_live_candidate(PR, HEAD, BASE)
            for labels in ([{"name": "ai-no-merge"}], [{"name": "AI-NO-MERGE"}]):
                check.return_value = {"labels": labels}
                with self.assertRaisesRegex(ValueError, "hold on linked issue"):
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
                 patch.object(review, "pages", return_value=[[{**verdict, "id": 51}]]):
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
        closed = {**issue, "state": "closed", "state_reason": "completed"}
        repo = {"default_branch": "main"}
        marker = {"user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                  "body": f"<!-- central-ai-merge-attempt head={HEAD} base={BASE} claim=51 -->\n"
                          "Trusted merge gate reserved one native merge attempt.\n"
                          f"<!-- central-ai-issue-close issue=3 body={digest} -->"}
        results = [subprocess.CompletedProcess([], 1, "", "gh: Resource not accessible (HTTP 403)"),
                   subprocess.CompletedProcess([], 0, json.dumps(closed), "")]
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": "closure-only"}), \
             patch.object(merge, "merge_candidate", return_value=(COMMIT, HEAD, BASE, PR, 3, digest)) as native, \
             patch.object(merge, "report") as report, \
             patch.object(review, "api", side_effect=[merged, repo, issue, repo, merged, merged, repo, issue, closed]), \
             patch.object(review, "pages", side_effect=[[[]], [[issue]], [[PR]], [[marker]], [[]], [[]]]), \
             patch.object(subprocess, "run", side_effect=results) as api:
            self.assertEqual(merge.main(), 1)
            self.assertIn("succeeded; issue closure was not verified", report.call_args.args[0])
            self.assertIn("Issues: Read and write", report.call_args.args[0])
            self.assertEqual(merge.recover_issue_closures(), 0)
            native.assert_called_once()
            self.assertEqual(api.call_count, 2)

    def test_missing_issue_token_does_not_fall_back_to_merge_token(self):
        with patch.dict(os.environ, {"ISSUE_CLOSURE_TOKEN": ""}), patch.object(subprocess, "run") as api:
            with self.assertRaisesRegex(ValueError, "installation owner has approved"):
                merge.patch_issue_closed("repos/r0w4n/example/issues/3")
            api.assert_not_called()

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
            with self.assertRaisesRegex(ValueError, "already attempted"):
                merge.merge_candidate()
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
                 patch.object(merge, "native_strict_checks"), \
                 patch.object(review, "required_checks_green", return_value=True), \
                 patch.object(merge, "app_api") as api:
                with patch.object(merge, gate, side_effect=side_effect):
                    with self.assertRaises(ValueError):
                        merge.merge_candidate()
                api.assert_not_called()

    def test_transient_merge_state_is_deferred_once_per_snapshot(self):
        with patch.object(review, "check_pr", return_value={}), \
             patch.object(review, "assert_chain_origin"):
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

if __name__ == "__main__":
    unittest.main()
