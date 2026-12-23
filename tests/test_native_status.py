"""Native statuses report trusted AI policy without aggregate GitHub readiness."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import issue_reference
import status

HEAD, BASE, DIGEST, POLICY = "a" * 40, "b" * 40, "c" * 64, "d" * 40
PR = {"number": 42, "state": "open", "merged": False,
      "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": "example/repo"}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": "example/repo"}}}
RECORD = {"head": HEAD, "base": BASE, "round": "1", "digest": DIGEST,
          "claim": "51", "request": "50", "merge": "1"}
ASSESSMENT = {"claim": "51", "head": HEAD, "base": BASE, "context": DIGEST,
              "policy": POLICY, "chain_ready": True, "verdict": "pass"}
ENV = {"GITHUB_REPOSITORY": "example/repo", "APPROVED_BASE": "main",
       "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "PR_NUMBER": "42",
       "CENTRAL_SHA": POLICY, "REQUIRED_CHECKS": '["CI"]',
       "AUTO_MERGE_ENABLED": "true", "GITHUB_RUN_ID": "123",
       "GITHUB_SERVER_URL": "https://github.com"}


class NativeStatusTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_agent_issue_references_are_neutralized(self):
        text = "Fixes #9 and CLOSES: other/repo#11; resolved #12."
        safe = issue_reference.neutralize(text)
        self.assertNotIn("Fixes #9", safe)
        self.assertNotIn("CLOSES:", safe)
        self.assertTrue(issue_reference.valid("Summary\n" + safe + "\n\nCloses #3\n", 3))
        self.assertFalse(issue_reference.valid("Summary\n" + text + "\n\nCloses #3\n", 3))

    def early_draft(self):
        return {**PR, "draft": True, "changed_files": 0,
                "user": {"login": ENV["AUTOMATION_PR_AUTHOR"]},
                "body": "<!-- central-ai-generated-pr -->\n"
                        "<!-- central-ai-implementation-pending -->\n\nRelated to #3"}

    def test_empty_implementation_draft_publishes_both_statuses_pending(self):
        p = self.early_draft()
        with patch.object(status.review, "check_pr", return_value={"number": 3}) as authorised, \
             patch.object(status, "comments_for", return_value=[]), \
             patch.object(status, "pending_handover") as handover, \
             patch.object(status.review, "pr", return_value=p), \
             patch.object(status, "publish") as published:
            status.one(p)
            authorised.assert_called_once_with(p)
            handover.assert_not_called()
            self.assertEqual([(c.args[0], c.args[1], c.args[2])
                              for c in published.call_args_list],
                             [(HEAD, status.ENGINEERING, "pending"),
                              (HEAD, status.DELIVERY, "pending")])

    def test_only_verified_empty_draft_defers_closing_reference_validation(self):
        p = self.early_draft()
        invalid = (
            {**p, "draft": False},
            {**p, "changed_files": 1},
            {**p, "changed_files": None},
            {**p, "changed_files": False},
            {**p, "body": p["body"].replace("Related to #3", "Related to #4")},
            {**p, "body": "Fixes #9\n" + p["body"]},
            {**p, "body": p["body"].replace("<!-- central-ai-implementation-pending -->", "")},
            {**p, "body": p["body"].replace("<!-- central-ai-generated-pr -->", "")},
        )
        with patch.object(status.review, "check_pr", return_value={"number": 3}):
            for invalid_pr in invalid:
                with self.subTest(pr=invalid_pr):
                    with self.assertRaisesRegex(ValueError, "issue-closing references"):
                        status.engineering(invalid_pr, [])

    def test_lifecycle_reporting_reuses_native_status_decisions(self):
        p = self.early_draft()
        with patch.dict(os.environ, {"REPORT_DELIVERY_LIFECYCLE": "true"}), \
             patch.object(status.review, "pr", return_value=p), \
             patch.object(status, "comments_for", return_value=[]), \
             patch.object(status, "engineering", return_value=("pending", "CI pending", None)), \
             patch.object(status, "delivery", return_value=("pending", "Review pending")), \
             patch.object(status, "publish"), \
             patch.object(status, "report_lifecycle") as report:
            status.one(p)
            report.assert_called_once_with(p, ("pending", "CI pending"), ("pending", "Review pending"))

    def test_early_draft_does_not_bypass_authorisation(self):
        p = self.early_draft()
        with patch.object(status.review, "check_pr", side_effect=ValueError("Unapproved base")), \
             patch.object(status, "comments_for", return_value=[]), \
             patch.object(status.review, "pr", return_value=p), \
             patch.object(status, "publish") as published:
            status.one(p)
            self.assertEqual([c.args[2] for c in published.call_args_list], ["error", "error"])

    def test_published_implementation_uses_normal_review_policy(self):
        p = {**self.early_draft(), "changed_files": 1,
             "body": "<!-- central-ai-generated-pr -->\n\nCloses #3"}
        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
             patch.object(status, "pending_handover", return_value=None) as handover, \
             patch.object(status.assessments, "latest", return_value=None):
            self.assertEqual(status.engineering(p, [])[0], "pending")
            handover.assert_called_once_with(p, [])

    def test_engineering_pass_and_manual_acceptance_are_distinct(self):
        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
             patch.object(status.merge, "linked_issue_number", return_value=3), \
             patch.object(status, "pending_handover", return_value=RECORD), \
             patch.object(status.merge, "verify_context"), \
             patch.object(status.assessments, "latest", return_value=ASSESSMENT), \
             patch.object(status.review, "required_checks_green") as ci, \
             patch.object(status.review, "api", return_value={"object": {"sha": BASE}}), \
             patch.object(status.review, "same_snapshot", return_value=True), \
             patch.object(status.review, "pr", return_value=PR), \
             patch.object(status.review, "manual_acceptance_criteria", side_effect=[[], ["Listen and approve"]]):
            self.assertEqual(status.engineering(PR, [])[0], "success")
            state, description, _ = status.engineering(PR, [])
            self.assertEqual(state, "success")
            self.assertIn("manual acceptance", description)
            ci.assert_not_called()

    def test_failed_review_and_stale_evidence_never_pass(self):
        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
             patch.object(status.merge, "linked_issue_number", return_value=3), \
             patch.object(status, "pending_handover", return_value=None), \
             patch.object(status.assessments, "latest", return_value={**ASSESSMENT, "verdict": "incomplete"}):
            self.assertEqual(status.engineering(PR, [])[0], "failure")
        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
             patch.object(status.merge, "linked_issue_number", return_value=3), \
             patch.object(status, "pending_handover", return_value=RECORD), \
             patch.object(status.merge, "verify_context"), \
             patch.object(status.assessments, "latest", return_value={**ASSESSMENT, "policy": "0" * 40}):
            state, description, record = status.engineering(PR, [])
            self.assertEqual(state, "pending")
            self.assertIn("Central review policy changed", description)
            self.assertIsNone(record)

    def test_newer_incomplete_review_does_not_hide_stale_passing_obligation(self):
        stale = {**ASSESSMENT, "policy": "0" * 40}
        for verdict, criteria, expected in (
                ("incomplete", [], "pending"),
                ("pass", [], "pending"),  # assessment written before claim completion
                ("changes_required", [], "failure"),
                ("incomplete", [{"status": "owner_clarification_required"}], "failure")):
            newer = {**ASSESSMENT, "claim": "52", "verdict": verdict, "criteria": criteria}
            def latest(comments, endpoint, claim=None):
                return stale if claim == RECORD["claim"] else newer
            with self.subTest(verdict=verdict, criteria=criteria), \
                 patch.object(status.review, "check_pr", return_value={"number": 3}), \
                 patch.object(status.merge, "linked_issue_number", return_value=3), \
                 patch.object(status, "pending_handover", return_value=RECORD), \
                 patch.object(status.assessments, "latest", side_effect=latest), \
                 patch.object(status.merge, "verify_context") as verify:
                state, _, record = status.engineering(PR, [])
                self.assertEqual(state, expected)
                self.assertIsNone(record)
                verify.assert_not_called()

    def escalation(self, base=BASE, cid=500):
        return {"id": cid, "user": {"login": "github-actions[bot]", "type": "Bot"},
                "issue_url": "https://api.github.com/repos/example/repo/issues/42",
                "created_at": "a", "updated_at": "a",
                "body": f"<!-- central-ai-chain-recovery-escalated head={HEAD} "
                        f"base={base} signature={'d' * 64} scope={'e' * 64} "
                        f"reason=scope -->"}

    def engineering_with(self, comments, base_contains=True, error=None):
        patches = [patch.object(status.review, "check_pr", return_value={"number": 3}),
                   patch.object(status.merge, "linked_issue_number", return_value=3),
                   patch.object(status, "pending_handover", return_value=None),
                   patch.object(status.assessments, "latest", return_value=None),
                   patch.object(status.review, "base_contains", return_value=base_contains)]
        if error is None:
            patches.append(patch.object(status.recovery_policy, "final_report",
                                        wraps=status.recovery_policy.final_report))
        else:
            patches.append(patch.object(status.recovery_policy, "final_report",
                                        side_effect=error))
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            return status.engineering(PR, comments)

    def test_terminal_execution_is_reported_instead_of_pending(self):
        # A real trusted escalation record through the production policy.
        state, description, _ = self.engineering_with([self.escalation()])
        self.assertEqual(state, "failure")
        self.assertIn("bounded recovery is exhausted", description)
        # An additive base advance keeps the evidence valid (shared contract).
        moved = {**PR, "base": {**PR["base"], "sha": "e" * 40}}
        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
             patch.object(status.merge, "linked_issue_number", return_value=3), \
             patch.object(status, "pending_handover", return_value=None), \
             patch.object(status.assessments, "latest", return_value=None), \
             patch.object(status.review, "base_contains", return_value=True):
            state, _, _ = status.engineering(moved, [self.escalation()])
        self.assertEqual(state, "failure")
        # Without proof of ancestry the evidence is not current: pending.
        self.assertEqual(self.engineering_with([self.escalation(base="c" * 40)],
                                               base_contains=False)[0], "pending")
        # Unreadable evidence fails closed to pending, never success.
        self.assertEqual(self.engineering_with([], error=OSError("boom"))[0], "pending")

    def test_owner_clarification_blocks_engineering(self):
        ambiguous = {**ASSESSMENT, "verdict": "incomplete",
                     "criteria": [{"status": "owner_clarification_required"}]}
        with patch.object(status.review, "check_pr", return_value={"number": 3}), \
             patch.object(status.merge, "linked_issue_number", return_value=3), \
             patch.object(status, "pending_handover", return_value=None), \
             patch.object(status.assessments, "latest", return_value=ambiguous):
            state, description, _ = status.engineering(PR, [])
        self.assertEqual(state, "failure")
        self.assertIn("clarification", description)

    def test_delivery_checks_ai_policy_without_github_merge_readiness(self):
        with patch.object(status.review, "pr", return_value=PR), \
             patch.object(status.merge, "assert_delivery_policy", return_value={"number": 3}) as policy, \
             patch.object(status.merge, "linked_issue_number", return_value=3), \
             patch.object(status.merge, "verify_context"), \
             patch.object(status.merge, "human_veto"), \
             patch.object(status.merge, "native_pr") as native, \
             patch.object(status.merge, "merge_candidate") as gate:
            self.assertEqual(status.delivery(PR, "success", RECORD)[0], "success")
            policy.assert_called_once_with(PR, HEAD, BASE)
            native.assert_not_called()
            gate.assert_not_called()
        self.assertEqual(status.delivery(PR, "success", {**RECORD, "merge": "0"})[0], "failure")
        with patch.object(status.review, "pr", return_value=PR), \
             patch.object(status.merge, "assert_delivery_policy",
                          side_effect=status.merge.MergeDeferred("base", "Base moved")):
            self.assertEqual(status.delivery(PR, "success", RECORD), ("pending", "Base moved"))
        with patch.object(status.review, "pr", return_value=PR), \
             patch.object(status.merge, "assert_delivery_policy", side_effect=ValueError("ai-no-merge")):
            self.assertEqual(status.delivery(PR, "success", RECORD)[0], "failure")

    def test_existing_trusted_status_is_not_republished(self):
        existing = {"context": status.ENGINEERING, "state": "success", "description": "Passed",
                    "creator": {"login": "github-actions[bot]"}}
        with patch.object(status.review, "pages", return_value=[[existing]]), \
             patch.object(status.review, "gh") as post:
            status.publish(HEAD, status.ENGINEERING, "success", "Passed")
            post.assert_not_called()
            status.publish(HEAD, status.ENGINEERING, "failure", "Changed requirements")
            self.assertIn("state=failure", post.call_args.args)

    def test_issue_event_targets_only_linked_ai_pr(self):
        rows = [{**PR, "user": {"login": ENV["AUTOMATION_PR_AUTHOR"]},
                 "body": "<!-- central-ai-generated-pr -->"},
                {**PR, "number": 43, "head": {**PR["head"], "ref": "ai/issue-4"},
                 "user": {"login": ENV["AUTOMATION_PR_AUTHOR"]},
                 "body": "<!-- central-ai-generated-pr -->"}]
        with tempfile.TemporaryDirectory() as folder:
            event = Path(folder) / "event.json"
            event.write_text(json.dumps({"issue": {"number": 3}}))
            output = Path(folder) / "output"
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "issues", "GITHUB_EVENT_PATH": str(event),
                                      "GITHUB_OUTPUT": str(output)}), \
                 patch.object(status.review, "pages", return_value=[rows]):
                status.discover()
            self.assertEqual(output.read_text(), "prs=[42]\n")

    def test_changed_body_and_base_still_route_for_invalidation(self):
        mutated = {**PR, "base": {**PR["base"], "ref": "other"},
                   "body": "Closes #999", "user": {"login": ENV["AUTOMATION_PR_AUTHOR"]}}
        self.assertTrue(status.candidate(mutated))
        with patch.object(status.review, "check_pr", side_effect=ValueError("Unapproved base")), \
             patch.object(status.review, "pr", return_value=mutated), \
             patch.object(status, "publish") as published:
            status.one(mutated)
            self.assertEqual(published.call_args_list[0].args[2], "error")
            self.assertEqual(published.call_args_list[1].args[2], "error")

    def test_ordinary_and_ambiguous_prs_are_not_marked_ai_eligible(self):
        for candidate in ({**PR, "user": {"login": "developer"}},
                          {**PR, "user": {"login": ENV["AUTOMATION_PR_AUTHOR"]},
                           "head": {**PR["head"], "ref": "feature/ordinary"}},
                          {**PR, "user": {"login": ENV["AUTOMATION_PR_AUTHOR"]},
                           "head": {**PR["head"], "repo": {"full_name": "other/repo"}}}):
            with self.subTest(candidate=candidate), patch.object(status, "publish") as published:
                status.one(candidate)
                published.assert_not_called()

    def test_status_publication_is_opt_in_for_existing_consumers(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("bounded-review.yml", "reconcile-review.yml"):
            text = (root / ".github/workflows" / name).read_text()
            self.assertIn("publish_native_statuses:", text)
            self.assertIn("default: false", text)
        for name in ("bounded-review.yml", "reconcile-review.yml"):
            self.assertIn("publish_native_statuses: true", (root / "examples" / name).read_text())
        for name, job in (("bounded-review.yml", "publish_status"),
                          ("reconcile-review.yml", "publish_status_checks")):
            workflow = (root / ".github/workflows" / name).read_text()
            block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  [a-zA-Z_][\w-]*:|\Z)",
                              workflow).group(1)
            self.assertIn("statuses: write", block)
            self.assertNotIn("MERGE_TOKEN:", block)
            self.assertNotIn("Mint merge-policy App identity", block)
            if name == "reconcile-review.yml":
                self.assertIn("checks: read", block)
                self.assertIn("pull-requests: write", block)
                self.assertIn("REPORT_DELIVERY_LIFECYCLE:", block)
            else:
                self.assertNotIn("checks: read", block)


if __name__ == "__main__":
    unittest.main()
