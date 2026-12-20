"""Issue #536: a veto must revoke stale review evidence before (re-)arming.

The GitHub API boundary is faked; every decision below is real production code
(``review``, ``recovery_policy``, ``assessments`` and ``auto_merge``).
"""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments  # noqa: E402
import auto_merge  # noqa: E402
import merge  # noqa: E402
import review  # noqa: E402

REPO = "r0w4n/example"
APP = "central-ai-publisher[bot]"
HEAD, BASE, POLICY = "a" * 40, "b" * 40, "c" * 40
URL = f"https://api.github.com/repos/{REPO}/issues/42"
ENV = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "PR_NUMBER": "42",
       "AUTOMATION_PR_AUTHOR": APP, "CENTRAL_SHA": POLICY, "AUTO_MERGE_TOKEN": "token",
       "AI_POLICY_CHECK_CONTEXT": "central-ai/ai-policy",
       "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "10",
       "GITHUB_RUN_ATTEMPT": "1"}


class GitHub:
    """Live-shaped state behind the ``gh api`` boundary.

    ``rest_auto_merge`` models the read that a stale concurrent run made
    before another run armed the request: native state is newer than the REST
    pull-request row this process is holding.
    """

    def __init__(self):
        self.now = datetime.now(timezone.utc)
        self.pr = {"number": 42, "state": "open", "merged": False, "draft": False,
                   "labels": [], "node_id": "PR_node",
                   "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
                   "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
                   "body": "<!-- central-ai-generated-pr -->",
                   "user": {"login": APP, "type": "Bot"}}
        self.issue = {"number": 3, "state": "open", "body": "Implement the requirement",
                      "labels": [], "user": {"login": "r0w4n", "type": "User"}}
        self.comments, self.issue_comments, self.reviews, self.timeline = [], [], [], []
        self.writes = []
        self.native_armed = False
        self.rest_auto_merge = False
        self.policy = "success"
        self.native_review = "APPROVED"
        self.comment_on_arm = None

    def bootstrap(self):
        """Create the passing review after the subprocess boundary is faked."""
        self.owner = self.comment("/ai review", owner=True)
        self.request = self.comment(
            f"<!-- central-ai-chain-review run=10 attempt=1 round=1 head={HEAD} base={BASE} -->\n"
            "Independent review requested by the trusted workflow.")
        self.digest = review.context_digest(review.review_context(self.pr, self.issue,
                                                                 str(self.request["id"])))
        self.claim = self.comment(
            f"<!-- central-ai-advisory-review comment={self.request['id']} -->\n"
            f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
            "```text\nCoverage: 1 file\n```\n"
            f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 "
            f"digest={self.digest} merge=1 -->")
        result = {"requirements": [{"requirement": "Implement the requirement", "source": "issue #3",
                                    "status": "met", "evidence": "a.py verified", "correction": ""}],
                  "coverage": ["a.py"], "findings": [], "limitations": [], "verdict": "pass"}
        self.comment(assessments.record(result, str(self.claim["id"]), HEAD, BASE, self.digest,
                                        POLICY, "d" * 40, {"a.py": "e" * 40}, chain_ready=True))

    def comment(self, body, owner=False, age=0):
        stamp = (self.now - timedelta(seconds=age)).isoformat()
        row = {"id": len(self.comments) + len(self.issue_comments) + 1, "body": body,
               "issue_url": URL,
               "user": {"login": "r0w4n" if owner else "github-actions[bot]",
                        "type": "User" if owner else "Bot"},
               "created_at": stamp, "updated_at": stamp}
        self.comments.append(row)
        return row

    def pr_row(self):
        row = dict(self.pr)
        if self.rest_auto_merge:
            row["auto_merge"] = {"merge_method": "squash"} if self.native_armed else None
        return row

    def rest(self, command, **kwargs):
        endpoint = command[2]
        if "-X" in command:
            method = command[command.index("-X") + 1]
            self.writes.append((method, endpoint, list(command)))
            if endpoint.endswith("/issues/42/comments") and method == "POST":
                body = next(x[5:] for x in command if x.startswith("body="))
                return json.dumps(self.comment(body)).encode()
            raise AssertionError(command)
        if endpoint.endswith("/pulls/42"):
            value = self.pr_row()
        elif endpoint.endswith("/issues/3"):
            value = self.issue
        elif "/issues/comments/" in endpoint:
            value = self.comments[int(endpoint.rsplit("/", 1)[1]) - 1]
        elif "/issues/42/comments?" in endpoint:
            value = [self.comments]
        elif "/issues/3/comments?" in endpoint:
            value = [self.issue_comments]
        elif "/pulls/42/comments?" in endpoint:
            value = [[]]
        elif "/pulls/42/reviews?" in endpoint:
            value = [self.reviews]
        elif "/issues/42/timeline?" in endpoint:
            value = [self.timeline]
        elif "/commits/" in endpoint and "/check-runs?" in endpoint:
            value = [{"check_runs": []}]
        elif "/statuses?" in endpoint:
            value = [[{"context": ENV["AI_POLICY_CHECK_CONTEXT"], "state": self.policy}]]
        else:
            raise AssertionError(endpoint)
        return json.dumps(value).encode()

    def graphql(self, command, **kwargs):
        query = next(x[6:] for x in command if x.startswith("query="))
        if "enablePullRequestAutoMerge" in query:
            self.writes.append(("arm", "graphql", command))
            self.native_armed = True
            if self.comment_on_arm:
                self.comment(self.comment_on_arm, owner=True)
                self.comment_on_arm = None
            value = {}
        elif "disablePullRequestAutoMerge" in query:
            self.writes.append(("disarm", "graphql", command))
            self.native_armed = False
            value = {}
        else:
            value = {"data": {"repository": {"pullRequest": {
                "id": "PR_node", "headRefOid": HEAD, "baseRefOid": BASE,
                "isDraft": self.pr["draft"],
                "autoMergeRequest": {"mergeMethod": "SQUASH"} if self.native_armed else None,
                "reviewDecision": self.native_review}}}}
        return subprocess.CompletedProcess(command, 0, json.dumps(value), "")


class VetoTests(unittest.TestCase):
    def setUp(self):
        self.hub = GitHub()
        for patcher in (patch.dict(os.environ, ENV),
                        patch.object(subprocess, "check_output", side_effect=self.hub.rest),
                        patch.object(subprocess, "run", side_effect=self.hub.graphql)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.hub.bootstrap()

    def arm(self):
        return auto_merge.arm(HEAD, BASE)

    def assert_blocked_and_disarmed(self):
        with self.assertRaises(auto_merge.AutoMergeDeclined):
            self.arm()
        self.assertFalse(self.hub.native_armed)

    def test_owner_changes_required_after_pass_blocks_and_disarms(self):
        # #523 at 13:40:57: an owner changes-required peer review followed six
        # seconds later by an arm receipt for the previous head/claim. The
        # stale run's REST row predates the arm performed by another run.
        self.hub.native_armed = True
        self.hub.comment("Peer review (owner-requested): changes required - the "
                         "admission loop discards priority order on failure.", owner=True)
        self.assert_blocked_and_disarmed()

    def test_negative_independent_verdict_supersedes_the_older_pass(self):
        self.hub.native_armed = True
        self.hub.comment(f"<!-- central-ai-advisory-review comment={self.hub.request['id']} -->\n"
                         "### Independent AI review: changes_required\n"
                         f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                         "```text\nCoverage: 1 file\n```")
        self.assert_blocked_and_disarmed()

    def test_native_changes_requested_blocks_and_disarms(self):
        self.hub.native_armed = True
        self.hub.native_review = "CHANGES_REQUESTED"
        self.hub.reviews = [{"id": 1, "user": {"login": "r0w4n", "type": "User"},
                            "state": "CHANGES_REQUESTED"}]
        self.assert_blocked_and_disarmed()

    def test_ai_no_merge_label_blocks_and_disarms(self):
        self.hub.native_armed = True
        self.hub.pr["labels"] = [{"name": "ai-no-merge"}]
        self.assert_blocked_and_disarmed()

    def test_owner_draft_hold_blocks_and_disarms(self):
        self.hub.native_armed = True
        self.hub.timeline = [{"id": 1, "event": "convert_to_draft", "created_at": "2026-12-19T13:00:00Z",
                              "actor": {"login": "r0w4n", "type": "User"}}]
        self.assert_blocked_and_disarmed()

    def test_veto_arriving_during_the_arm_mutation_is_revoked(self):
        # The mutation is not atomic with the preceding read. A veto observed
        # immediately after arming must disarm instead of reporting success.
        self.hub.comment_on_arm = "Owner: changes required, stop delivery."
        with self.assertRaises(auto_merge.AutoMergeDeclined):
            self.arm()
        self.assertFalse(self.hub.native_armed)

    def test_fresh_review_after_a_veto_restores_eligibility(self):
        self.hub.comment("Owner: changes required.", owner=True)
        with self.assertRaises(auto_merge.AutoMergeDeclined):
            self.arm()
        owner_command = self.hub.comment("/ai review", owner=True)
        request = self.hub.comment(
            f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={HEAD} base={BASE} -->\n"
            "Independent review requested by the trusted workflow.")
        digest = review.context_digest(review.review_context(self.hub.pr, self.hub.issue,
                                                             str(request["id"])))
        claim = self.hub.comment(
            f"<!-- central-ai-advisory-review comment={request['id']} -->\n"
            f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
            "```text\nCoverage: 1 file\n```\n"
            f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 "
            f"digest={digest} merge=1 -->")
        result = {"requirements": [{"requirement": "Implement the requirement", "source": "issue #3",
                                    "status": "met", "evidence": "a.py verified", "correction": ""}],
                  "coverage": ["a.py"], "findings": [], "limitations": [], "verdict": "pass"}
        self.hub.comment(assessments.record(result, str(claim["id"]), HEAD, BASE, digest,
                                            POLICY, "d" * 40, {"a.py": "e" * 40}, chain_ready=True))
        self.assertGreater(request["id"], owner_command["id"])
        self.assertEqual(self.arm(), HEAD)
        self.assertTrue(self.hub.native_armed)


class PostArmRevalidationTests(unittest.TestCase):
    def setUp(self):
        patch.dict(os.environ, ENV).start()
        self.addCleanup(patch.stopall)

    def test_unreadable_revalidation_revokes_instead_of_authorising(self):
        pr = {"number": 42, "node_id": "PR_node", "state": "open", "merged": False,
              "draft": False, "labels": [],
              "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
              "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
              "user": {"login": APP, "type": "Bot"},
              "body": "<!-- central-ai-generated-pr -->"}
        state = {"id": "PR_node", "state": "open", "merged": False, "draft": False,
                 "head": HEAD, "expected_head": HEAD, "base": BASE, "expected_base": BASE,
                 "base_current": True, "base_ref": "main", "approved_base": "main",
                 "policy": "success",
                 "claim_current": True, "hold": False, "owner_draft_hold": False,
                 "manual_acceptance": False, "review_decision": "APPROVED",
                 "trusted_author": True, "claim": "51", "merge": "1", "feedback": False}
        native_row = {"id": "PR_node", "headRefOid": HEAD, "baseRefOid": BASE,
                      "isDraft": False, "reviewDecision": "APPROVED"}
        armed_native = {**native_row, "autoMergeRequest": {"mergeMethod": "SQUASH"}}
        disarmed_native = {**native_row, "autoMergeRequest": None}
        with patch.object(auto_merge.review, "pr", return_value=pr), \
                patch.object(auto_merge, "snapshot",
                             side_effect=[state, state,
                                          review.ReviewPolicyError("live state unavailable")]), \
                patch.object(auto_merge, "native", side_effect=[armed_native, disarmed_native]), \
                patch.object(auto_merge, "app_api", return_value={}) as api:
            with self.assertRaises(auto_merge.AutoMergeDeclined):
                auto_merge.arm(HEAD, BASE)
        self.assertIn("disablePullRequestAutoMerge", "".join(api.call_args.args))


class SharedSupersessionTests(unittest.TestCase):
    def setUp(self):
        patch.dict(os.environ, ENV).start()
        self.addCleanup(patch.stopall)
        self.p = {"number": 42, "base": {"sha": BASE, "repo": {"full_name": REPO}},
                  "head": {"sha": HEAD}}

    def row(self, body, ident):
        return {"id": ident, "user": {"login": "github-actions[bot]", "type": "Bot"},
                "issue_url": URL, "body": body}

    def test_newer_non_passing_chain_status_supersedes_but_its_own_record_does_not(self):
        newer = self.row("<!-- central-ai-chain-status run=8 -->\n"
                         "### Bounded AI review: escalated to human", 21)
        self.assertTrue(review.review_superseded(self.p, [newer], "1", "11"))
        intermediate = self.row("<!-- central-ai-chain-status run=8 -->\n"
                                "### Bounded AI review: escalated to human", 20)
        own = self.row(
            "<!-- central-ai-chain-status run=9 -->\n"
            f"<!-- central-ai-handover-pending head={HEAD} base={BASE} request=1 "
            f"claim=11 round=1 digest={'d' * 64} merge=1 -->\n"
            "### Bounded AI review: passed; handover pending", 22)
        # A failed attempt retried to a pass is history, not supersession.
        self.assertFalse(review.review_superseded(self.p, [intermediate, own], "1", "11"))
        # Additive base advance does not turn the record's own status into one.
        advanced = {**self.p, "base": {"sha": "f" * 40, "repo": {"full_name": REPO}}}
        self.assertFalse(review.review_superseded(advanced, [own], "1", "11"))
        # A non-passing status after the record's own publication does revoke it.
        later = self.row("<!-- central-ai-chain-status run=10 -->\n"
                         "### Bounded AI review: escalated to human", 23)
        self.assertTrue(review.review_superseded(self.p, [own, later], "1", "11"))
        # Only the owner's feedback can revoke; arbitrary users are context.
        other = {"id": 24, "user": {"login": "someone", "type": "User"},
                 "issue_url": URL, "body": "changes requested"}
        self.assertFalse(review.review_superseded(self.p, [other], "1", "11"))

    def test_merge_gate_rejects_a_newer_non_passing_chain_status(self):
        request = {"id": 50, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": URL, "created_at": "a", "updated_at": "a",
                   "body": f"<!-- central-ai-chain-review run=10 attempt=1 round=1 "
                           f"head={HEAD} base={BASE} -->\n"
                           "Independent review requested by the trusted workflow."}
        claim = {"id": 51, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "issue_url": URL, "body": review.marker("50") +
                 f"\n### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n"}
        newer = self.row("<!-- central-ai-chain-status run=8 -->\n"
                         "### Bounded AI review: escalated to human", 52)
        with patch.object(review, "api", side_effect=[request, claim]), \
                patch.object(review, "review_context", return_value={}), \
                patch.object(review, "context_digest", return_value="d" * 64), \
                patch.object(review, "pages", return_value=[[claim, newer]]), \
                patch.object(merge, "assessment_state", return_value="current"):
            with self.assertRaisesRegex(merge.MergeDeclined, "superseded"):
                merge.verify_context(self.p, {}, 1, HEAD, BASE, "d" * 64, "51", "50")


if __name__ == "__main__":
    unittest.main()
