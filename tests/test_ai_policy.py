"""Universal AI-policy shadow check: classification, review validity, parity."""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import issue_contract
import policy_status

HEAD, BASE, OLD_BASE, POLICY = "a" * 40, "b" * 40, "c" * 40, "d" * 40
APP = "central-ai-publisher[bot]"
ISSUE = {"number": 3, "state": "open", "user": {"login": "r0w4n", "type": "User"}, "labels": []}
PR = {"number": 42, "state": "open", "merged": False, "draft": False,
      "head": {"sha": HEAD, "ref": "feature/ordinary", "repo": {"full_name": "example/repo"}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": "example/repo"}},
      "user": {"login": "developer", "type": "User"}, "body": "", "labels": []}
AI_PR = {**PR, "head": {**PR["head"], "ref": "ai/issue-3"},
         "user": {"login": APP, "type": "Bot"},
         "body": "<!-- central-ai-generated-pr -->\n<!-- central-ai-issue-claim id=11 sha256="
                 + "e" * 64 + " -->\n\nCloses #3"}
FROZEN = {"author": "r0w4n", "title": "Issue title", "body": "Issue requirements", "comments": []}
ENV = {"GITHUB_REPOSITORY": "example/repo", "AUTOMATION_PR_AUTHOR": APP,
       "APPROVED_BASE": "main", "PR_NUMBER": "42", "CENTRAL_SHA": POLICY,
       "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "123",
       "AI_POLICY_SHADOW": "true"}


class Base(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assess(self, p, comments=None):
        return policy_status.assess(p, comments=[] if comments is None else comments,
                                    repository=ENV["GITHUB_REPOSITORY"], expected_app=APP)


class ClassificationTests(Base):
    def test_ordinary_owner_and_third_party_prs_are_not_applicable(self):
        for p, kind in (
                (PR, "ordinary"),
                ({**PR, "user": {"login": "r0w4n", "type": "User"}}, "ordinary"),
                ({**PR, "user": {"login": "dependabot[bot]", "type": "Bot"},
                  "head": {**PR["head"], "ref": "dependabot/npm/thing"}}, "bot")):
            with self.subTest(kind=kind):
                decision = self.assess(p)
                self.assertEqual((decision.kind, decision.state), (kind, "success"))
                self.assertIn("Not applicable", decision.description)

    def test_ordinary_fork_passes_but_ai_provenance_on_a_fork_fails_closed(self):
        fork = {**PR, "head": {**PR["head"], "repo": {"full_name": "other/repo"}}}
        self.assertEqual(self.assess(fork).kind, "fork")
        self.assertEqual(self.assess(fork).state, "success")
        claimed = {**fork, "head": {**fork["head"], "ref": "ai/issue-3"}}
        self.assertEqual((self.assess(claimed).kind, self.assess(claimed).state),
                         ("ai-fork-provenance", "failure"))

    def test_ai_looking_provenance_without_the_trusted_app_fails_closed(self):
        for p, kind in (
                ({**PR, "head": {**PR["head"], "ref": "ai/issue-3"}}, "ai-branch-non-app"),
                ({**PR, "body": "<!-- central-ai-issue-claim id=11 sha256=" + "e" * 64 + " -->"},
                 "ai-spoofed-marker"),
                ({**PR, "body": "<!-- central-ai-generated-pr -->"}, "ai-spoofed-marker")):
            with self.subTest(kind=kind):
                decision = self.assess(p)
                self.assertEqual((decision.kind, decision.state), (kind, "failure"))

    def test_app_pr_without_a_claim_or_on_another_branch_fails_closed(self):
        for p, kind in (
                ({**AI_PR, "body": "<!-- central-ai-generated-pr -->\n\nCloses #3"},
                 "ai-legacy-no-claim"),
                ({**AI_PR, "body": ""}, "ai-app-no-claim"),
                ({**AI_PR, "head": {**AI_PR["head"], "ref": "feature/other"}},
                 "ai-app-other-branch"),
                ({**AI_PR, "body": "<!-- central-ai-issue-claim broken -->"}, "ai-invalid-claim")):
            with self.subTest(kind=kind):
                decision = self.assess(p)
                self.assertEqual((decision.kind, decision.state), (kind, "failure"))

    def test_valid_claim_requires_trusted_frozen_issue(self):
        with patch.object(policy_status.review, "api", return_value=ISSUE), \
             patch.object(policy_status.issue_contract, "load",
                          side_effect=ValueError("Issue claim content changed")):
            self.assertEqual(self.assess(AI_PR).kind, "ai-invalid-claim")
        with patch.object(policy_status.review, "api", return_value=ISSUE), \
             patch.object(policy_status.issue_contract, "load",
                          return_value=({"author": "attacker"}, "e" * 64)):
            self.assertEqual(self.assess(AI_PR).kind, "ai-invalid-claim")

    def test_valid_ai_pr_is_pending_until_review_then_passes_without_a_hold(self):
        with patch.object(policy_status.review, "api", return_value=ISSUE), \
             patch.object(policy_status.issue_contract, "load",
                          return_value=(FROZEN, "e" * 64)), \
             patch.object(policy_status, "review_pass",
                          return_value=("pending", "Awaiting review", None)):
            self.assertEqual(self.assess(AI_PR).state, "pending")
        with patch.object(policy_status.review, "api", return_value=ISSUE), \
             patch.object(policy_status.issue_contract, "load",
                          return_value=(FROZEN, "e" * 64)), \
             patch.object(policy_status, "review_pass",
                          return_value=("pass", "Review passed", {"claim": "11"})), \
             patch.object(policy_status, "holds", return_value=[]):
            decision = self.assess(AI_PR)
            self.assertEqual((decision.kind, decision.state), ("ai-valid", "success"))
        with patch.object(policy_status.review, "api", return_value=ISSUE), \
             patch.object(policy_status.issue_contract, "load",
                          return_value=(FROZEN, "e" * 64)), \
             patch.object(policy_status, "review_pass",
                          return_value=("pass", "Review passed", {"claim": "11"})), \
             patch.object(policy_status, "holds", return_value=["ai-no-merge label on linked issue"]):
            decision = self.assess(AI_PR)
            self.assertEqual((decision.kind, decision.state), ("ai-valid", "failure"))


class ReviewValidityTests(Base):
    def test_base_drift_is_tolerated_only_when_the_base_only_advanced(self):
        for state, expected in (("ahead", True), ("identical", True), ("diverged", False),
                                 ("behind", False)):
            with self.subTest(state=state), \
                 patch.object(policy_status.review, "api", return_value={"status": state}):
                self.assertEqual(policy_status.base_contains(OLD_BASE, BASE), expected)
        with patch.object(policy_status.review, "api") as api:
            self.assertTrue(policy_status.base_contains(BASE, BASE))
            api.assert_not_called()

    def test_head_bound_review_survives_base_advance_but_not_divergence(self):
        record = {"head": HEAD, "base": OLD_BASE, "claim": "11", "request": "1", "comment": 20,
                  "digest": "f" * 64}
        with patch.object(policy_status, "handover_records", return_value=[record]), \
             patch.object(policy_status, "base_contains", return_value=True), \
             patch.object(policy_status.review, "review_context", return_value={}), \
             patch.object(policy_status.review, "context_digest", return_value="f" * 64), \
             patch.object(policy_status.assessments, "latest", return_value={"id": 1}), \
             patch.object(policy_status.assessments, "passing_state", return_value="current"):
            self.assertEqual(policy_status.review_pass(PR, [], ISSUE)[0], "pass")
        with patch.object(policy_status, "handover_records", return_value=[record]), \
             patch.object(policy_status, "base_contains", return_value=False):
            self.assertEqual(policy_status.review_pass(PR, [], ISSUE)[0], "pending")

    def test_newer_changes_required_claim_supersedes_an_older_pass(self):
        record = {"head": HEAD, "base": BASE, "claim": "11", "request": "1", "comment": 20,
                  "digest": "f" * 64}
        newer = {"id": 21, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "issue_url": "https://api.github.com/repos/example/repo/issues/42",
                 "body": "<!-- central-ai-advisory-review comment=1 -->\n"
                         "### Independent AI review: changes_required"}
        with patch.object(policy_status, "handover_records", return_value=[record]), \
             patch.object(policy_status, "base_contains", return_value=True), \
             patch.object(policy_status.assessments, "latest") as latest:
            decision = policy_status.review_pass(PR, [newer], ISSUE)
            self.assertEqual(decision[0], "pending")
            self.assertIn("superseded", decision[1])
            latest.assert_not_called()

    def test_newer_non_passing_chain_status_supersedes_an_older_pass(self):
        record = {"head": HEAD, "base": BASE, "claim": "11", "request": "1", "comment": 20,
                  "digest": "f" * 64}
        newer = {"id": 21, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "issue_url": "https://api.github.com/repos/example/repo/issues/42",
                 "body": "<!-- central-ai-chain-status run=8 -->\n"
                         "### Bounded AI review: escalated to human"}
        with patch.object(policy_status, "handover_records", return_value=[record]), \
             patch.object(policy_status, "base_contains", return_value=True):
            self.assertEqual(policy_status.review_pass(PR, [newer], ISSUE)[0], "pending")

    def test_changed_owner_context_invalidates_a_pass(self):
        record = {"head": HEAD, "base": BASE, "claim": "11", "request": "1", "comment": 20,
                  "digest": "f" * 64}
        with patch.object(policy_status, "handover_records", return_value=[record]), \
             patch.object(policy_status, "base_contains", return_value=True), \
             patch.object(policy_status.review, "review_context", return_value={}), \
             patch.object(policy_status.review, "context_digest", return_value="0" * 64), \
             patch.object(policy_status.assessments, "latest") as latest:
            decision = policy_status.review_pass(PR, [], ISSUE)
            self.assertEqual(decision[0], "pending")
            self.assertIn("changed since review", decision[1])
            latest.assert_not_called()

    def test_holds_include_draft_owner_hold_and_labels(self):
        with patch.object(policy_status.review, "owner_draft_hold", return_value=True), \
             patch.object(policy_status, "human_veto", return_value=False):
            reasons = policy_status.holds({**PR, "draft": True},
                                          {**ISSUE, "labels": [{"name": "ai-no-merge"}]})
        self.assertEqual(len(reasons), 2)
        # A draft published by the automation is a delivery state, not a hold.
        with patch.object(policy_status.review, "owner_draft_hold", return_value=False), \
             patch.object(policy_status, "human_veto", return_value=False):
            self.assertEqual(policy_status.holds({**PR, "draft": True}, ISSUE), [])

    def test_holds_include_an_outstanding_human_change_request(self):
        rows = [{"id": 1, "user": {"login": "r0w4n", "type": "User"},
                 "state": "CHANGES_REQUESTED"},
                {"id": 2, "user": {"login": "r0w4n", "type": "User"}, "state": "APPROVED"}]
        with patch.object(policy_status.review, "owner_draft_hold", return_value=False), \
             patch.object(policy_status.review, "pages", return_value=[rows[:1]]):
            self.assertIn("outstanding human change request", policy_status.holds(PR, ISSUE))
        # A later approval by the same owner clears the outstanding change request.
        with patch.object(policy_status.review, "owner_draft_hold", return_value=False), \
             patch.object(policy_status.review, "pages", return_value=[rows]):
            self.assertNotIn("outstanding human change request", policy_status.holds(PR, ISSUE))

    def test_changed_head_is_not_covered_by_an_older_handover(self):
        comment = {"id": 9, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": "https://api.github.com/repos/example/repo/issues/42",
                   "created_at": "a", "updated_at": "a",
                   "body": "<!-- central-ai-chain-status run=7 -->\n"
                           f"<!-- central-ai-handover-pending head={HEAD} base={BASE} request=1 "
                           "claim=2 round=1 digest=" + "f" * 64 + " -->"}
        self.assertEqual(len(policy_status.handover_records(PR, [comment])), 1)
        moved = {**PR, "head": {**PR["head"], "sha": "0" * 40}}
        self.assertEqual(policy_status.handover_records(moved, [comment]), [])


class PublicationTests(Base):
    def test_untrusted_same_name_context_never_satisfies_the_check(self):
        untrusted = {"context": policy_status.CONTEXT, "state": "success", "description": "Passed",
                     "creator": {"login": "attacker"}}
        with patch.object(policy_status.review, "pages", return_value=[[untrusted]]), \
             patch.object(policy_status.review, "gh") as post:
            self.assertTrue(policy_status.publish(HEAD, "success", "Passed"))
            self.assertIn("context=" + policy_status.CONTEXT, post.call_args.args)
        trusted = {**untrusted, "creator": {"login": "github-actions[bot]"}}
        with patch.object(policy_status.review, "pages", return_value=[[trusted]]), \
             patch.object(policy_status.review, "gh") as post:
            self.assertFalse(policy_status.publish(HEAD, "success", "Passed"))
            post.assert_not_called()
        with patch.object(policy_status.review, "pages", return_value=[[untrusted, trusted]]), \
             patch.object(policy_status.review, "gh") as post:
            self.assertTrue(policy_status.publish(HEAD, "success", "Passed"))
            self.assertIn("context=" + policy_status.CONTEXT, post.call_args.args)

    def test_source_pin_binds_only_the_central_revision(self):
        self.assertEqual(policy_status.verify_source(ENV), POLICY)
        # GitHub always sets GITHUB_WORKFLOW_SHA to the caller's workflow
        # revision, which downstream is the consumer's own SHA. It is not
        # evidence about the trusted Central revision and must be ignored.
        self.assertEqual(
            policy_status.verify_source({**ENV, "GITHUB_WORKFLOW_SHA": "e" * 40}), POLICY)
        with self.assertRaisesRegex(ValueError, "trusted Central revision"):
            policy_status.verify_source({**ENV, "CENTRAL_SHA": "main"})

    def test_shadow_is_opt_in(self):
        self.assertFalse(policy_status.shadow_enabled({}))
        self.assertTrue(policy_status.shadow_enabled({"AI_POLICY_SHADOW": "true"}))
        with patch.dict(os.environ, {"AI_POLICY_SHADOW": "false"}), \
             patch.object(policy_status, "publish") as publish:
            self.assertIsNone(policy_status.one(PR))
            publish.assert_not_called()

    def test_closed_pr_is_skipped_before_any_expensive_read(self):
        for change in ({"state": "closed"}, {"merged": True}):
            with self.subTest(change=change), \
                    patch.dict(os.environ, {"AI_POLICY_SHADOW": "true"}), \
                    patch.object(policy_status, "verify_source"), \
                    patch.object(policy_status, "provenance") as provenance, \
                    patch.object(policy_status, "assess") as assess:
                self.assertIsNone(policy_status.one({**PR, **change}))
                provenance.assert_not_called()
                assess.assert_not_called()

    def targets(self, rows, event_name="schedule", event=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "event.json"
            path.write_text(json.dumps(event or {}))
            output = Path(folder) / "output"
            with patch.object(policy_status.review, "pages", return_value=[rows]), \
                 patch.dict(os.environ, {"GITHUB_EVENT_NAME": event_name,
                                         "GITHUB_EVENT_PATH": str(path),
                                         "GITHUB_OUTPUT": str(output)}):
                policy_status.targets()
            return json.loads(output.read_text().split("=", 1)[1])

    def test_sweep_covers_every_open_pr_class(self):
        rows = [PR,
                {**PR, "number": 43, "user": {"login": "dependabot[bot]", "type": "Bot"}},
                {**PR, "number": 44, "head": {**PR["head"], "repo": {"full_name": "other/repo"}}},
                {**PR, "number": 45, "head": {**PR["head"], "ref": "ai/issue-9"}}]
        self.assertEqual(self.targets(rows), [
            {"pr": 42, "head": HEAD, "shared_ai": True},
            {"pr": 43, "head": HEAD, "shared_ai": True},
            {"pr": 44, "head": HEAD, "shared_ai": True},
            {"pr": 45, "head": HEAD, "shared_ai": False}])

    def test_events_scope_publication_to_the_named_pull_request(self):
        rows = [PR, {**PR, "number": 43}]
        for name in ("pull_request_target", "pull_request_review"):
            with self.subTest(name=name):
                self.assertEqual([item["pr"] for item in
                                  self.targets(rows, name, {"pull_request": {"number": 43}})], [43])
        # An issue comment only wakes when it belongs to a pull request.
        self.assertEqual(self.targets(rows, "issue_comment", {"issue": {"number": 43}}), [])
        self.assertEqual([item["pr"] for item in self.targets(
            rows, "issue_comment", {"issue": {"number": 43, "pull_request": {}}})], [43])
        # A closed or unknown pull request is not a target.
        self.assertEqual(self.targets(rows, "pull_request_target",
                                      {"pull_request": {"number": 99}}), [])

    def test_pull_request_lifecycle_actions_wake_their_exact_head(self):
        # opened/synchronize/reopened/ready_for_review all name the pull
        # request; the matrix item is still the live head, never the payload.
        rows = [PR, {**PR, "number": 43, "head": {**PR["head"], "sha": "9" * 40}}]
        for action in ("opened", "synchronize", "reopened", "ready_for_review"):
            with self.subTest(action=action):
                self.assertEqual(
                    self.targets(rows, "pull_request_target",
                                 {"action": action, "pull_request": {"number": 43}}),
                    [{"pr": 43, "head": "9" * 40, "shared_ai": False}])

    def test_ordinary_pr_referencing_an_ai_issue_is_not_applicable_without_reading_it(self):
        # A frozen AI claim elsewhere (or an AI issue reference in this PR's
        # text) must not turn an ordinary pull request into a pending AI
        # decision.
        p = {**PR, "body": "Related to #3"}
        with patch.object(policy_status.review, "api") as api, \
                patch.object(policy_status, "comments_for") as comments:
            decision = self.assess(p)
        self.assertEqual((decision.kind, decision.state), ("ordinary", "success"))
        self.assertIn("Not applicable", decision.description)
        api.assert_not_called()
        comments.assert_not_called()

    def test_duplicate_publication_for_one_head_is_an_idempotent_no_op(self):
        trusted = {"context": policy_status.CONTEXT, "state": "success",
                   "description": "Not applicable to an ordinary pull request",
                   "creator": {"login": "github-actions[bot]"}}
        with patch.object(policy_status.review, "pages", return_value=[[trusted]]), \
                patch.object(policy_status.review, "gh") as gh:
            for _ in range(3):
                self.assertFalse(policy_status.publish(
                    HEAD, "success", "Not applicable to an ordinary pull request"))
            gh.assert_not_called()

    def test_a_stale_event_cannot_overwrite_a_newer_head_decision(self):
        newer = {**PR, "head": {**PR["head"], "sha": "0" * 40}}
        with patch.object(policy_status, "verify_source"), \
                patch.object(policy_status.review, "pr", return_value=newer), \
                patch.object(policy_status, "trusted_status",
                             return_value={"state": "success"}) as trusted, \
                patch.object(policy_status, "publish") as publish:
            self.assertIsNone(policy_status.one(PR, expected_head=HEAD))
            publish.assert_not_called()
            trusted.assert_not_called()

    def test_issue_events_resolve_only_the_linked_ai_pull_request(self):
        rows = [PR, {**PR, "number": 45, "head": {**PR["head"], "ref": "ai/issue-9"}}]
        self.assertEqual([item["pr"] for item in
                          self.targets(rows, "issues", {"issue": {"number": 9}})], [45])
        self.assertEqual(self.targets(rows, "issues", {"issue": {"number": 8}}), [])

    def test_workflow_run_events_resolve_the_pull_request_by_head(self):
        rows = [PR, {**PR, "number": 43, "head": {**PR["head"], "sha": "9" * 40}}]
        self.assertEqual([item["pr"] for item in self.targets(
            rows, "workflow_run", {"workflow_run": {"head_sha": HEAD}})], [42])
        self.assertEqual(self.targets(
            rows, "workflow_run", {"workflow_run": {"head_sha": "0" * 40}}), [])

    def test_workflow_run_title_resolves_a_default_branch_dispatch(self):
        # central-ai-review is dispatched from the default branch, so its run
        # head is not an open PR head; its run-name names the reviewed PR.
        rows = [PR, {**PR, "number": 43, "head": {**PR["head"], "sha": "9" * 40}}]
        self.assertEqual([item["pr"] for item in self.targets(
            rows, "workflow_run",
            {"workflow_run": {"head_sha": "0" * 40,
                              "display_title": "Central AI review PR #43"}})], [43])

    def test_a_targeted_dispatch_publication_scopes_to_its_pull_request(self):
        rows = [PR, {**PR, "number": 43}]
        self.assertEqual([item["pr"] for item in self.targets(
            rows, "workflow_dispatch",
            {"inputs": {"pr_number": "43", "requeue_depth": "1"}})], [43])
        self.assertEqual(self.targets(
            rows, "workflow_dispatch", {"inputs": {"pr_number": "nope"}}), [])
        # No pull request input is the full sweep.
        self.assertEqual(len(self.targets(rows, "workflow_dispatch", {"inputs": {}})), 2)

    def test_requeue_dispatches_for_a_moved_unpublished_head_within_a_bound(self):
        moved = {**PR, "head": {**PR["head"], "sha": "0" * 40}}
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status, "trusted_status", return_value=None), \
             patch.object(policy_status.review, "api",
                          return_value={"default_branch": "main"}), \
             patch.object(policy_status.review, "gh") as gh, \
             patch.dict(os.environ, {"CALLER_WORKFLOW": "central-ai-policy.yml"}):
            self.assertTrue(policy_status.requeue("0", HEAD))
        self.assertIn("/actions/workflows/central-ai-policy.yml/dispatches",
                      gh.call_args.args[0])
        self.assertIn("inputs[pr_number]=42", gh.call_args.args)
        self.assertIn("inputs[requeue_depth]=1", gh.call_args.args)
        # A burst can outrun one hop: the dispatched run may itself see a newer
        # head, so the chain continues with an incremented depth.
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status, "trusted_status", return_value=None), \
             patch.object(policy_status.review, "api",
                          return_value={"default_branch": "main"}), \
             patch.object(policy_status.review, "gh") as gh, \
             patch.dict(os.environ, {"CALLER_WORKFLOW": "central-ai-policy.yml"}):
            self.assertTrue(policy_status.requeue("1", HEAD))
        self.assertIn("inputs[requeue_depth]=2", gh.call_args.args)
        # The chain is bounded: the last allowed hop never dispatches again,
        # but exhaustion is not silent: it records an error and leaves a
        # fail-closed pending diagnostic for the live head.
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status, "trusted_status", return_value=None), \
             patch.object(policy_status, "fallback") as fallback, \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.requeue(str(policy_status.MAX_REQUEUE_DEPTH), HEAD))
            gh.assert_not_called()
            fallback.assert_called_once()
            self.assertIn("exhausted", fallback.call_args.args[0])
        # A malformed depth fails closed.
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.requeue("not-a-depth", HEAD))
            gh.assert_not_called()
        # A head that already has a trusted status is not requeued.
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status, "trusted_status", return_value={"state": "pending"}), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.requeue("0", HEAD))
            gh.assert_not_called()
        # An unchanged head, or a sweep with no expected head, does nothing.
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.requeue("0", HEAD))
            gh.assert_not_called()
        with patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status.review, "gh") as gh:
            self.assertFalse(policy_status.requeue("0", ""))
            gh.assert_not_called()

    def test_publication_is_bound_to_the_discovered_head(self):
        # A head moved between discovery and job start must not publish its
        # new decision under the old head's concurrency key.
        with patch.object(policy_status, "verify_source"), \
             patch.object(policy_status, "assess") as assess, \
             patch.object(policy_status, "publish") as publish:
            self.assertIsNone(policy_status.one(PR, expected_head="0" * 40))
            assess.assert_not_called()
            publish.assert_not_called()

    def test_a_moved_head_is_not_overwritten_by_a_stale_event(self):
        moved = {**PR, "head": {**PR["head"], "sha": "0" * 40}}
        with patch.object(policy_status, "verify_source"), \
             patch.object(policy_status.review, "pr", return_value=moved), \
             patch.object(policy_status, "publish") as publish:
            self.assertIsNone(policy_status.one(PR))
            publish.assert_not_called()

    def test_fallback_publishes_only_when_nothing_is_published(self):
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status, "trusted_status", return_value=None), \
             patch.object(policy_status, "publish") as publish:
            self.assertTrue(policy_status.fallback("evaluation failed"))
            publish.assert_called_once_with(HEAD, "pending", "evaluation failed")
        # A retry failure never overwrites an earlier trusted result.
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status, "trusted_status",
                          return_value={"state": "success"}), \
             patch.object(policy_status, "publish") as publish:
            self.assertFalse(policy_status.fallback("evaluation failed"))
            publish.assert_not_called()
        # Never write a head this run was not keyed for.
        with patch.object(policy_status.review, "pr", return_value=PR), \
             patch.object(policy_status, "trusted_status") as trusted, \
             patch.object(policy_status, "publish") as publish:
            self.assertFalse(policy_status.fallback("evaluation failed",
                                                    expected_head="0" * 40))
            trusted.assert_not_called()
            publish.assert_not_called()
        with patch.object(policy_status.review, "pr",
                          return_value={**PR, "state": "closed"}), \
             patch.object(policy_status, "publish") as publish:
            self.assertFalse(policy_status.fallback("evaluation failed"))
            publish.assert_not_called()

    def test_fallback_ignores_an_untrusted_same_name_status(self):
        untrusted = {"context": policy_status.CONTEXT, "state": "success",
                     "creator": {"login": "attacker"}}
        with patch.object(policy_status.review, "pages", return_value=[[untrusted]]):
            self.assertIsNone(policy_status.trusted_status(HEAD))

    def test_ordinary_pr_sharing_an_ai_head_does_not_publish(self):
        with patch.dict(os.environ, {"SHARED_AI_HEAD": "true"}), \
                patch.object(policy_status, "publish") as publish, \
                patch.object(policy_status, "assess") as assess:
            self.assertIsNone(policy_status.one(PR))
            publish.assert_not_called()
            assess.assert_not_called()

    def test_parity_explains_known_disagreements_and_flags_unknown(self):
        self.assertTrue(policy_status.parity("ordinary", "success", "success")[0])
        self.assertTrue(policy_status.parity("ordinary", "success", "not-applicable")[0])
        self.assertTrue(policy_status.parity("ai-valid", "pending", "failure")[0])
        self.assertTrue(policy_status.parity("ai-valid", "failure", "pending")[0])
        self.assertTrue(policy_status.parity("ai-valid", "success", "pending")[0])
        self.assertTrue(policy_status.parity("ai-valid", "success", "error")[0])
        self.assertFalse(policy_status.parity("ai-valid", "failure", "success")[0])

    def test_check_never_reads_aggregate_merge_state(self):
        source = Path(policy_status.__file__).read_text()
        for forbidden in ("mergeStateStatus", "mergeable_state", "native_pr(", "merge_candidate("):
            self.assertNotIn(forbidden, source)


class WakeTests(Base):
    """#538: a trusted review completion dispatches exact-PR policy publication."""

    def wake(self, event_name, event, workflow="central-ai-policy.yml"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "event.json"
            path.write_text(json.dumps(event))
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": event_name,
                                         "GITHUB_EVENT_PATH": str(path),
                                         "CALLER_WORKFLOW": workflow}), \
                 patch.object(policy_status.review, "api",
                              return_value={"default_branch": "main"}), \
                 patch.object(policy_status.review, "gh") as gh:
                policy_status.wake()
                return gh

    def test_an_issue_comment_wakes_its_own_pull_request(self):
        gh = self.wake("issue_comment", {"issue": {"number": 42, "pull_request": {}}})
        self.assertIn("repos/example/repo/actions/workflows/central-ai-policy.yml/dispatches",
                      gh.call_args.args[0])
        self.assertIn("ref=main", gh.call_args.args)
        self.assertIn("inputs[pr_number]=42", gh.call_args.args)

    def test_a_dispatch_input_wakes_the_named_pull_request(self):
        gh = self.wake("workflow_dispatch", {"inputs": {"pr_number": "42"}})
        self.assertIn("inputs[pr_number]=42", gh.call_args.args)

    def test_no_dispatch_without_a_valid_pull_request_target(self):
        cases = (("issue_comment", {"issue": {"number": 7}}),
                 ("workflow_dispatch", {"inputs": {"pr_number": "nope"}}),
                 ("workflow_dispatch", {"inputs": {"pr_number": "0"}}),
                 ("workflow_dispatch", {}),
                 ("push", {"ref": "refs/heads/main"}))
        for event_name, event in cases:
            with self.subTest(event_name=event_name, event=event), \
                 tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "event.json"
                path.write_text(json.dumps(event))
                with patch.dict(os.environ, {"GITHUB_EVENT_NAME": event_name,
                                             "GITHUB_EVENT_PATH": str(path),
                                             "CALLER_WORKFLOW": "central-ai-policy.yml"}), \
                     patch.object(policy_status.review, "gh") as gh:
                    with self.assertRaises(ValueError):
                        policy_status.wake()
                    gh.assert_not_called()

    def test_a_wake_requires_a_caller_workflow_and_carries_no_authority(self):
        event = {"issue": {"number": 42, "pull_request": {}}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "event.json"
            path.write_text(json.dumps(event))
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "issue_comment",
                                         "GITHUB_EVENT_PATH": str(path),
                                         "CALLER_WORKFLOW": "../escape.yml"}), \
                 patch.object(policy_status.review, "gh") as gh:
                with self.assertRaises(ValueError):
                    policy_status.wake()
                gh.assert_not_called()
        # Only a default-branch read and a dispatch: never a status write or a
        # policy decision made from the event.
        with patch.object(policy_status, "publish") as publish:
            gh = self.wake("issue_comment", event)
            self.assertEqual(gh.call_count, 1)
            publish.assert_not_called()


class GitHubBoundary:
    """Fake GitHub API/CLI responses; all policy logic remains production."""

    def __init__(self, pr, issue, comments, claim, reviews=None):
        self.pr, self.issue, self.comments, self.claim = pr, issue, comments, claim
        self.reviews = reviews or []
        self.writes = []

    @staticmethod
    def value(row):
        return json.dumps(row).encode()

    def __call__(self, command, **kwargs):
        self.assert_command(command)
        endpoint = command[2]
        method = command[command.index("-X") + 1] if "-X" in command else "GET"
        if method == "POST":
            self.writes.append((endpoint, list(command)))
            return b"{}"
        if endpoint == "repos/example/repo/pulls?state=open&per_page=100":
            return self.value([self.pr])
        if endpoint == "repos/example/repo/pulls/42":
            return self.value(self.pr)
        if endpoint == "repos/example/repo/issues/3":
            return self.value(self.issue)
        if endpoint == "repos/example/repo/issues/comments/11":
            return self.value(self.claim)
        if endpoint == "repos/example/repo/issues/42/comments?per_page=100":
            return self.value([self.comments])
        if endpoint in ("repos/example/repo/issues/3/comments?per_page=100",
                        "repos/example/repo/pulls/42/comments?per_page=100",
                        "repos/example/repo/issues/42/timeline?per_page=100",
                        f"repos/example/repo/commits/{HEAD}/statuses?per_page=100"):
            return self.value([])  # No pages: an empty resource.
        if endpoint == "repos/example/repo/pulls/42/reviews?per_page=100":
            return self.value([self.reviews])
        raise AssertionError(endpoint)

    @staticmethod
    def assert_command(command):
        assert command[:2] == ["gh", "api"], command


class ReviewCompletionPublicationTests(Base):
    """#538: a dispatched exact-PR run publishes the authoritative decision."""

    def targets(self, rows, event):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "event.json"
            path.write_text(json.dumps(event))
            output = Path(folder) / "output"
            with patch.object(policy_status.review, "pages", return_value=[rows]), \
                 patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch",
                                         "GITHUB_EVENT_PATH": str(path),
                                         "GITHUB_OUTPUT": str(output)}):
                policy_status.targets()
            return json.loads(output.read_text().split("=", 1)[1])

    def fixture(self):
        issue = {"number": 3, "state": "open", "user": {"login": "r0w4n", "type": "User"},
                 "labels": [], "body": "Implement it",
                 "html_url": "https://github.com/example/repo/issues/3"}
        # A frozen claim with no owner comments keeps the requirements digest
        # identical between the claim and live state (the #537 boundary).
        value = {"issue": 3, "repository": "example/repo", "title": "Requirement",
                 "body": "Implement it", "author": "r0w4n", "comments": [], "labels": []}
        checksum = issue_contract.digest(value)
        payload = base64.b64encode(
            zlib.compress(issue_contract.canonical(value), level=9)).decode()
        claim = {"id": 11, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "issue_url": "https://api.github.com/repos/example/repo/issues/3",
                 "created_at": "2026-12-19T00:00:00Z",
                 "updated_at": "2026-12-19T00:00:00Z",
                 "body": f"<!-- central-ai-issue-claim v=1 issue=3 sha256={checksum} -->\n"
                         f"<!-- payload={payload} -->\ncentral-ai claim"}
        body = ("<!-- central-ai-generated-pr -->\n"
                f"<!-- central-ai-issue-claim id=11 sha256={checksum} -->\n\nCloses #3")
        pr = {"number": 42, "state": "open", "merged": False, "draft": False,
              "head": {"sha": HEAD, "ref": "ai/issue-3",
                       "repo": {"full_name": "example/repo"}},
              "base": {"sha": BASE, "ref": "main", "repo": {"full_name": "example/repo"}},
              "user": {"login": APP, "type": "Bot"}, "body": body, "labels": []}
        context = {"issue": "Implement it", "issue_number": 3,
                   "requirements_owner": "r0w4n", "issue_comments": [],
                   "pr_comments": [], "pr_reviews": [], "pr_review_comments": []}
        digest = policy_status.review.context_digest(context)
        handover = {"id": 2, "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": "https://api.github.com/repos/example/repo/issues/42",
                    "created_at": "2026-12-19T00:00:00Z",
                    "updated_at": "2026-12-19T00:00:00Z",
                    "body": "<!-- central-ai-advisory-review comment=1 -->\n"
                            "### Independent AI review: pass\n"
                            f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                            "```text\nCoverage: 1 file\n```\n"
                            f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 "
                            f"digest={digest} merge=1 -->"}
        result = {"requirements": [{"requirement": "Implement it", "source": "issue #3",
                                    "status": "met", "evidence": "a.py verified",
                                    "correction": ""}],
                  "coverage": ["a.py"], "findings": [], "limitations": [], "verdict": "pass"}
        assessment = {"id": 3, "user": {"login": "github-actions[bot]", "type": "Bot"},
                      "issue_url": "https://api.github.com/repos/example/repo/issues/42",
                      "created_at": "2026-12-19T00:00:01Z",
                      "updated_at": "2026-12-19T00:00:01Z",
                      "body": assessments.record(result, "2", HEAD, BASE, digest, POLICY,
                                                 "d" * 40, {"a.py": "e" * 40},
                                                 chain_ready=True)}
        return pr, issue, [handover, assessment], claim

    def publication(self, reviews=None):
        pr, issue, comments, claim = self.fixture()
        hub = GitHubBoundary(pr, issue, comments, claim, reviews)
        with patch.object(subprocess, "check_output", side_effect=hub), \
             patch.object(policy_status, "direct_decision",
                          return_value=("not-applicable", "parity adapter fixture")):
            items = self.targets([pr], {"inputs": {"pr_number": "42"}})
            self.assertEqual(items, [{"pr": 42, "head": HEAD, "shared_ai": False}])
            decision = policy_status.one(pr, expected_head=items[0]["head"])
        posts = [command for endpoint, command in hub.writes
                 if endpoint == f"repos/example/repo/statuses/{HEAD}"]
        return decision, posts

    def test_a_review_completion_republishes_success_for_the_exact_head(self):
        decision, posts = self.publication()
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "success"))
        self.assertEqual(len(posts), 1)
        self.assertIn("context=" + policy_status.CONTEXT, posts[0])
        self.assertIn("state=success", posts[0])

    def test_an_owner_change_request_keeps_the_same_head_blocked(self):
        veto = [{"id": 1, "user": {"login": "r0w4n", "type": "User"},
                 "state": "CHANGES_REQUESTED"}]
        decision, posts = self.publication(reviews=veto)
        # The owner's change request invalidates the recorded review context
        # (pending) or trips the explicit hold (failure); either way the exact
        # head never publishes success.
        self.assertNotEqual(decision.state, "success")
        self.assertEqual(len(posts), 1)
        self.assertNotIn("state=success", posts[0])


ROOT = Path(__file__).resolve().parents[1]


class BurstHub:
    """Fake GitHub boundary for a pull request whose head moves during a burst.

    Only API/CLI responses are faked; discovery, exact-head binding,
    assessment, idempotent publication and bounded requeue are production code.
    """

    def __init__(self, pr):
        self.pr = pr
        self.statuses = {}
        self.dispatches = []
        self.writes = []

    def move(self, sha):
        self.pr = {**self.pr, "head": {**self.pr["head"], "sha": sha}}

    def pages(self, endpoint):
        if "/statuses" in endpoint:
            sha = endpoint.split("/commits/", 1)[1].split("/", 1)[0]
            return [self.statuses.get(sha, [])]
        if endpoint.startswith("repos/example/repo/pulls?"):
            return [[self.pr]]
        raise AssertionError(endpoint)

    def gh(self, endpoint, *args):
        if endpoint.startswith("repos/example/repo/statuses/"):
            sha = endpoint.rsplit("/", 1)[1]
            values = {arg.split("=", 1)[0]: arg.split("=", 1)[1]
                      for arg in args if "=" in arg}
            self.statuses.setdefault(sha, []).insert(0, {
                "context": values["context"], "state": values["state"],
                "description": values["description"],
                "creator": {"login": "github-actions[bot]"}})
            self.writes.append((sha, values["state"]))
        elif endpoint.endswith("/dispatches"):
            self.dispatches.append(list(args))
        else:
            raise AssertionError(endpoint)

    def api(self, endpoint):
        assert endpoint == "repos/example/repo", endpoint
        return {"default_branch": "main"}

    def patches(self, test):
        for patcher in (
                patch.object(policy_status.review, "pages", side_effect=self.pages),
                patch.object(policy_status.review, "gh", side_effect=self.gh),
                patch.object(policy_status.review, "api", side_effect=self.api),
                patch.object(policy_status.review, "pr", side_effect=lambda: self.pr),
                patch.dict(os.environ, {"CALLER_WORKFLOW": "central-ai-policy.yml"})):
            patcher.start()
            test.addCleanup(patcher.stop)


class BurstRegressionTests(Base):
    """#471: rapid head moves and event bursts leave the live head definitive."""

    H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40

    def setUp(self):
        super().setUp()
        self.hub = BurstHub({**PR, "head": {**PR["head"], "sha": self.H1}})
        self.hub.patches(self)

    def test_rapid_head_moves_never_strand_or_overwrite_the_live_head(self):
        # Event for H1 discovers the then-live head.
        h1 = policy_status.target_rows([self.hub.pr], None)[0]["head"]
        self.assertEqual(h1, self.H1)
        # Before the H1 publish job starts, the head moves twice.
        self.hub.move(self.H2)
        h2 = policy_status.target_rows([self.hub.pr], None)[0]["head"]
        self.hub.move(self.H3)

        # The H1 job publishes nothing for H1 and does not assume H3 wakes
        # itself: it dispatches a bounded republish for the live head.
        self.assertIsNone(policy_status.one(PR, expected_head=h1))
        self.assertTrue(policy_status.requeue("0", h1))
        self.assertEqual(len(self.hub.dispatches), 1)
        self.assertIn("inputs[pr_number]=42", self.hub.dispatches[0])
        self.assertIn("inputs[requeue_depth]=1", self.hub.dispatches[0])
        # The H2 event is stale by the time it runs, with the same outcome.
        self.assertIsNone(policy_status.one(PR, expected_head=h2))
        self.assertTrue(policy_status.requeue("1", h2))
        self.assertIn("inputs[requeue_depth]=2", self.hub.dispatches[1])

        # The dispatched run re-discovers H3 and publishes its decision.
        h3 = policy_status.target_rows([self.hub.pr], None)[0]["head"]
        self.assertEqual(h3, self.H3)
        self.assertEqual(policy_status.one(self.hub.pr, expected_head=h3).state, "success")
        # Duplicate and out-of-order events are idempotent no-ops.
        self.assertEqual(policy_status.one(self.hub.pr, expected_head=h3).state, "success")
        self.assertIsNone(policy_status.one(PR, expected_head=h1))
        self.assertFalse(policy_status.requeue("0", h1))
        self.assertEqual([write for write in self.hub.writes if write[0] != self.H3], [])
        self.assertEqual([write for write in self.hub.writes if write[0] == self.H3],
                         [(self.H3, "success")])

    def test_the_requeue_chain_is_bounded_under_a_continuous_burst(self):
        for depth in range(policy_status.MAX_REQUEUE_DEPTH):
            self.hub.move(str(depth + 4) * 40)
            self.assertTrue(policy_status.requeue(str(depth), self.H1))
        self.hub.move("f" * 40)
        self.assertFalse(policy_status.requeue(
            str(policy_status.MAX_REQUEUE_DEPTH), self.H1))
        self.assertEqual(len(self.hub.dispatches), policy_status.MAX_REQUEUE_DEPTH)
        # Exhaustion is visible on the live head, never a silent green no-op.
        self.assertIn(("f" * 40, "pending"), self.hub.writes)


def job(text, name):
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == f"  {name}:")
    end = next((j for j in range(start + 1, len(lines))
                if re.match(r"^  [A-Za-z0-9_-]+:$", lines[j])), len(lines))
    return "\n".join(lines[start:end])


class ShadowWiringTests(unittest.TestCase):
    def setUp(self):
        self.reusable = (ROOT / ".github/workflows/reconcile-review.yml").read_text()
        self.caller = (ROOT / ".github/workflows/central-ai-reconciliation.yml").read_text()
        self.policy_caller = (ROOT / ".github/workflows/central-ai-policy.yml").read_text()

    def test_shadow_publisher_is_opt_in_and_advisory_only(self):
        self.assertIn("      publish_ai_policy_shadow:\n", self.reusable)
        shadow = job(self.reusable, "ai_policy_shadow")
        self.assertIn("statuses: write", shadow)
        self.assertNotIn("contents: write", shadow)
        self.assertNotIn("pull-requests: write", shadow)
        self.assertIn("AI_POLICY_SHADOW: 'true'", shadow)
        self.assertIn("policy_status.py publish", shadow)
        self.assertIn('test "$(git -C automation rev-parse HEAD)" = "$CENTRAL_SHA"', shadow)
        discover = job(self.reusable, "discover_policy_shadow")
        self.assertIn("if: inputs.publish_ai_policy_shadow", discover)
        self.assertIn("policy_status.py targets", discover)

    def test_reusable_publishers_do_not_compare_the_caller_revision(self):
        # github.workflow_sha is the caller's workflow revision. Downstream
        # that is the consumer's own SHA, never Central's, so comparing it
        # would fail every consumer publication. CENTRAL_SHA
        # (job.workflow_sha) is the trusted revision and the checkout is
        # asserted against it.
        policy = (ROOT / ".github/workflows/ai-policy.yml").read_text()
        for text in (self.reusable, policy):
            self.assertNotIn("GITHUB_WORKFLOW_SHA: ${{ github.workflow_sha }}", text)

    def test_central_enables_the_shadow_but_it_stays_advisory(self):
        self.assertIn("      publish_ai_policy_shadow: true\n", self.caller)

    def test_publication_is_keyed_by_exact_head_and_never_cancelled(self):
        shadow = job(self.reusable, "ai_policy_shadow")
        self.assertIn("group: ai-policy-${{ github.repository }}-"
                      "${{ matrix.item.pr }}-${{ matrix.item.head }}", shadow)
        self.assertIn("cancel-in-progress: false", shadow)
        # Not the shared implementation/review writer queue.
        self.assertNotIn("central-ai-branch-", shadow)

    def test_publication_failure_leaves_an_explicit_diagnostic(self):
        shadow = job(self.reusable, "ai_policy_shadow")
        self.assertIn("policy_status.py fallback", shadow)
        self.assertIn("|| true", shadow)
        self.assertIn("EXPECTED_HEAD: ${{ matrix.item.head }}", shadow)

    def test_policy_caller_cannot_reach_review_reconciliation(self):
        # The event caller reaches only the dedicated policy reusable, so it
        # cannot duplicate review or stale-status reconciliation.
        self.assertIn("uses: ./.github/workflows/ai-policy.yml", self.policy_caller)
        self.assertNotIn("reconcile-review.yml", self.policy_caller)
        # The recovery sweep keeps its opt-in and event gating in the
        # reconciliation caller.
        self.assertIn("      publish_ai_policy_shadow: true\n", self.caller)
        for name in ("discover_status", "reserve_review", "discover_reviews"):
            self.assertIn("inputs.reconcile_reviews", job(self.reusable, name))

    def test_event_caller_is_prompt_and_never_checks_out_the_head(self):
        for trigger in ("workflow_run:",
                        "issue_comment:", "issues:", "push:", "workflow_dispatch:"):
            self.assertIn(trigger, self.policy_caller)
        self.assertNotIn("  pull_request_target:", self.policy_caller)
        self.assertNotIn("  pull_request:\n", self.policy_caller)
        # GitHub executes a review event from the pull request revision, which
        # would let a candidate run its own privileged copy of this caller.
        self.assertNotIn("  pull_request_review:", self.policy_caller)
        self.assertIn("uses: ./.github/workflows/ai-policy.yml", self.policy_caller)
        # Base-branch code only: no step and no checkout runs candidate content.
        self.assertNotIn("actions/checkout", self.policy_caller)
        self.assertNotIn("github.event.pull_request.head.sha", self.policy_caller)
        self.assertIn("statuses: write", self.policy_caller)
        self.assertNotIn("contents: write", self.policy_caller)

    def test_policy_publication_has_its_own_lossless_concurrency_domain(self):
        reusable = (ROOT / ".github/workflows/ai-policy.yml").read_text()
        publish = job(reusable, "publish")
        self.assertIn("group: ai-policy-${{ github.repository }}-"
                      "${{ matrix.item.pr }}-${{ matrix.item.head }}", publish)
        self.assertIn("cancel-in-progress: false", publish)
        self.assertIn("queue: max", publish)
        # Separated from the full reconciliation's coalescing domain.
        self.assertNotIn("review-reconcile-", reusable)

    def test_a_targeted_requeue_is_bounded_and_authority_free(self):
        reusable = (ROOT / ".github/workflows/ai-policy.yml").read_text()
        publish = job(reusable, "publish")
        self.assertIn("policy_status.py requeue", publish)
        self.assertIn("REQUEUE_DEPTH: ${{ github.event.inputs.requeue_depth || '0' }}", publish)
        self.assertIn("CALLER_WORKFLOW: ${{ inputs.caller_workflow }}", publish)
        self.assertIn("caller_workflow: central-ai-policy.yml", self.policy_caller)
        # A failed requeue is visible, not a warning-only fallback to the sweep.
        self.assertIn("::error::Targeted AI-policy requeue failed", publish)
        self.assertNotIn("::warning::Targeted AI-policy requeue", publish)

    def test_duplicate_wakeups_coalesce_per_target_without_replacement(self):
        reusable = (ROOT / ".github/workflows/ai-policy.yml").read_text()
        self.assertIn("group: ai-policy-wake-${{ github.repository }}-${{ github.event_name }}-"
                      "${{ github.event.pull_request.number || github.event.issue.number || "
                      "github.event.inputs.pr_number || github.event.workflow_run.head_sha || 'sweep' }}",
                      reusable)
        self.assertIn("queue: single", reusable)
        self.assertIn("cancel-in-progress: false", reusable)

    def test_review_completion_wakes_exact_pull_request_policy_publication(self):
        review_caller = (ROOT / ".github/workflows/central-ai-review.yml").read_text()
        wake = job(review_caller, "wake_policy")
        self.assertIn("needs: chain", wake)
        self.assertIn("needs.chain.result != 'skipped'", wake)
        self.assertIn("actions: write", wake)
        self.assertIn("contents: read", wake)
        self.assertNotIn("contents: write", wake)
        self.assertIn("CALLER_WORKFLOW: central-ai-policy.yml", wake)
        self.assertIn("policy_status.py wake", wake)
        self.assertIn("github.event.issue.pull_request", wake)
        # Trusted default-branch code only: never check out the review candidate.
        self.assertIn("ref: ${{ github.sha }}", wake)
        self.assertNotIn("github.event.pull_request.head.sha", wake)


if __name__ == "__main__":
    unittest.main()
