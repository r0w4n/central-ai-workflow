"""Issue #529: exercise real orchestration with only GitHub API subprocesses faked."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import auto_merge
import review

REPO = "r0w4n/example"
APP = "central-ai-publisher[bot]"
HEAD, BASE, POLICY = "a" * 40, "b" * 40, "c" * 40
URL = f"https://api.github.com/repos/{REPO}/issues/42"
ENV = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "PR_NUMBER": "42",
       "AUTOMATION_PR_AUTHOR": APP, "CENTRAL_SHA": POLICY, "AUTO_MERGE_TOKEN": "token",
       "AI_POLICY_CHECK_CONTEXT": "central-ai/ai-policy", "ESCALATION_TOKEN": "token",
       "AI_POLICY_SHADOW": "true",
       "GITHUB_RUN_ID": "10", "GITHUB_EVENT_NAME": "issue_comment"}
ROW = {"title": "Policy publisher fails startup", "severity": "high", "repository": REPO,
       "paths": ["policy.yml", "publisher.yml"], "evidence": "Run 123 startup_failure",
       "impact": "Policy cannot publish", "scope_rationale": "Unchanged files",
       "suggested_action": "Investigate the trigger"}


class GitHub:
    def __init__(self):
        self.now = datetime.now(timezone.utc)
        self.pr = {"number": 42, "state": "open", "merged": False, "draft": False, "labels": [],
                   "node_id": "node", "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
                   "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
                   "body": "<!-- central-ai-generated-pr -->", "user": {"login": APP, "type": "Bot"}}
        self.issue = {"number": 3, "state": "open", "body": "Implement requirement", "labels": [],
                      "user": {"login": "r0w4n", "type": "User"}}
        self.comments, self.issues, self.writes = [], [], []
        self.native_armed = False
        self.policy = "pending"
        self.reviews = []
        self.comment("/ai review", owner=True)
        request = self.comment(f"<!-- central-ai-chain-review run=10 attempt=1 round=1 head={HEAD} base={BASE} -->")
        self.digest = review.context_digest({"issue": self.issue["body"], "issue_number": 3,
                                             "requirements_owner": review.OWNER})
        claim = self.comment(f"<!-- central-ai-advisory-review comment={request['id']} -->\n"
                             f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                             f"```text\nCoverage: 1 file\n```\n"
                             f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={self.digest} merge=1 -->")
        self.request, self.claim = str(request["id"]), str(claim["id"])
        result = {"requirements": [{"requirement": "Implement requirement", "source": "issue #3",
                                    "status": "met", "evidence": "a.py verified", "correction": ""}],
                  "coverage": ["a.py"], "findings": [], "limitations": [], "verdict": "pass"}
        self.comment(assessments.record(result, self.claim, HEAD, BASE, self.digest, POLICY,
                                        "d" * 40, {"a.py": "e" * 40}, chain_ready=True))

    def comment(self, body, owner=False, age=0):
        stamp = (self.now - timedelta(seconds=age)).isoformat()
        row = {"id": len(self.comments) + 1, "body": body, "issue_url": URL,
               "user": {"login": "r0w4n" if owner else "github-actions[bot]",
                        "type": "User" if owner else "Bot"},
               "created_at": stamp, "updated_at": stamp}
        self.comments.append(row)
        return row

    def rest(self, command, **kwargs):
        self.assert_gh(command)
        endpoint = command[2]
        if "-X" in command:
            method = command[command.index("-X") + 1]
            self.writes.append((method, endpoint, list(command)))
            if endpoint.endswith("/issues/42/comments") and method == "POST":
                return json.dumps(self.comment(next(x[5:] for x in command if x.startswith("body=")))).encode()
            if endpoint.endswith("/issues") and method == "POST":
                row = {"id": 800 + len(self.issues), "number": 800 + len(self.issues),
                       "user": {"login": APP, "type": "Bot"},
                       "html_url": f"https://github.com/{REPO}/issues/{800 + len(self.issues)}",
                       "body": next(x[5:] for x in command if x.startswith("body="))}
                self.issues.append(row)
                return json.dumps(row).encode()
            if method == "PATCH" and "/issues/comments/" in endpoint:
                row = self.comments[int(endpoint.rsplit("/", 1)[1]) - 1]
                row["body"] = next(x[5:] for x in command if x.startswith("body="))
                return json.dumps(row).encode()
            raise AssertionError(command)
        if endpoint.endswith("/pulls/42"):
            value = self.pr
        elif endpoint.endswith("/issues/3"):
            value = self.issue
        elif "/issues/comments/" in endpoint:
            value = self.comments[int(endpoint.rsplit("/", 1)[1]) - 1]
        elif "/issues/42/comments?" in endpoint:
            value = [self.comments]
        elif "/issues?state=" in endpoint:
            state = endpoint.split("state=")[1].split("&")[0]
            value = [[item for item in self.issues
                      if state == "all" or item.get("state", "open") == state]]
        elif "/commits/" in endpoint and "/check-runs?" in endpoint:
            value = [{"check_runs": []}]
        elif "/statuses?" in endpoint:
            value = [[{"context": ENV["AI_POLICY_CHECK_CONTEXT"], "state": self.policy}]]
        elif "/pulls/42/reviews?" in endpoint:
            value = [self.reviews]
        elif any(x in endpoint for x in ("/issues/3/comments?", "/pulls/42/comments?", "/timeline?")):
            value = [[]]
        else:
            raise AssertionError(endpoint)
        return json.dumps(value).encode()

    def graphql(self, command, **kwargs):
        self.assert_gh(command)
        query = next(x[6:] for x in command if x.startswith("query="))
        if "enablePullRequestAutoMerge" in query:
            self.writes.append(("arm", "graphql", command))
            self.native_armed = True
            value = {}
        elif "disablePullRequestAutoMerge" in query:
            self.writes.append(("disarm", "graphql", command))
            self.native_armed = False
            value = {}
        else:
            value = {"data": {"repository": {"pullRequest": {
                "id": "node", "headRefOid": HEAD, "baseRefOid": BASE, "isDraft": False,
                "autoMergeRequest": {"mergeMethod": "SQUASH"} if self.native_armed else None,
                "reviewDecision": "APPROVED"}}}}
        return subprocess.CompletedProcess(command, 0, json.dumps(value), "")

    @staticmethod
    def assert_gh(command):
        assert command[:2] == ["gh", "api"], command


class Liveness(unittest.TestCase):
    def setUp(self):
        self.hub = GitHub()
        for patcher in (patch.dict(os.environ, ENV),
                        patch.object(subprocess, "check_output", side_effect=self.hub.rest),
                        patch.object(subprocess, "run", side_effect=self.hub.graphql)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_reworded_prose_reuses_issue_at_api_boundary(self):
        changed = {**ROW, "title": "Required context absent after workflow startup failure",
                   "impact": "No status appears on the PR", "evidence": "New runs 456 and 789 failed",
                   "paths": list(reversed(ROW["paths"])), "severity": "critical"}
        a = review.escalate_out_of_scope(self.hub.pr, self.hub.claim, HEAD, BASE, [ROW])
        b = review.escalate_out_of_scope(self.hub.pr, self.hub.claim, HEAD, BASE, [changed])
        self.assertEqual(list(a), list(b))
        self.assertEqual(next(iter(a.values()))["url"], next(iter(b.values()))["url"])
        self.assertEqual(len(self.hub.issues), 1)
        self.assertEqual(len(self.hub.writes), 1)

    def test_legacy_fingerprint_is_reused_by_path_scope(self):
        self.hub.issues = [{"number": 525, "user": {"login": APP, "type": "Bot"},
                            "html_url": f"https://github.com/{REPO}/issues/525",
                            "body": f"<!-- {review.FINGERPRINT_TOKEN}{'0' * 64} origin={REPO}#42 head={HEAD} central={POLICY} -->\n"
                                    "**Paths:** `publisher.yml`, `policy.yml`"}]
        result = review.escalate_out_of_scope(self.hub.pr, self.hub.claim, HEAD, BASE, [ROW])
        self.assertEqual(next(iter(result.values()))["url"], self.hub.issues[0]["html_url"])
        self.assertEqual(self.hub.writes, [])

    def test_second_arm_is_noop_and_pending_recovery_precedes_escalation(self):
        auto_merge.arm(HEAD, BASE)
        self.assertTrue(self.hub.native_armed)
        self.assertEqual([x[0] for x in self.hub.writes], ["POST", "arm", "POST"])
        auto_merge.invalidate()
        auto_merge.arm(HEAD, BASE)
        self.assertEqual(len(self.hub.writes), 3)
        # An unchanged pending native request was disarmed or disappeared.
        self.hub.native_armed = False
        with self.assertRaises(auto_merge.AutoMergeDeclined):
            auto_merge.arm(HEAD, BASE)
        self.assertEqual(len(self.hub.writes), 3)
        self.hub.native_armed = True
        stamp = (self.hub.now - timedelta(seconds=auto_merge.PENDING_POLICY_SECONDS + 1)).isoformat()
        self.hub.comments[-1]["created_at"] = self.hub.comments[-1]["updated_at"] = stamp
        # The first timeout re-evaluates the same head instead of disarming.
        self.assertEqual(auto_merge.arm(HEAD, BASE), HEAD)
        self.assertTrue(self.hub.native_armed)
        recovery = self.hub.comments[-1]
        self.assertIn("central-ai-auto-merge-policy-recovery", recovery["body"])
        self.assertIn("attempt=1", recovery["body"])
        self.assertFalse(any("central-ai-auto-merge-policy-escalated" in c["body"]
                             for c in self.hub.comments))
        # A duplicate event inside the interval writes nothing new.
        writes = len(self.hub.writes)
        self.assertEqual(auto_merge.arm(HEAD, BASE), HEAD)
        self.assertEqual(len(self.hub.writes), writes)
        # The durable attempt survives a restart: after the interval the second
        # attempt is spent, then the bounded escalation is recorded exactly once.
        recovery["created_at"] = recovery["updated_at"] = stamp
        with self.assertRaises(auto_merge.AutoMergeDeclined):
            auto_merge.arm(HEAD, BASE)
        self.assertFalse(self.hub.native_armed)
        self.assertIn("attempt=2", self.hub.comments[-2]["body"])
        escalations = [c for c in self.hub.comments
                       if "central-ai-auto-merge-policy-escalated" in c["body"]]
        self.assertEqual(len(escalations), 1)
        with self.assertRaises(auto_merge.AutoMergeDeclined):
            auto_merge.arm(HEAD, BASE)
        self.assertEqual(sum("central-ai-auto-merge-policy-escalated" in c["body"]
                             for c in self.hub.comments), 1)
        # A later successful publication makes the timeout receipt moot.
        self.hub.policy = "success"
        self.assertEqual(auto_merge.arm(HEAD, BASE), HEAD)
        self.assertTrue(self.hub.native_armed)

    def test_owner_feedback_and_active_revision_block_arming(self):
        for body, owner in (("/ai revise Fix the race", True),
                            ("<!-- central-ai-revision comment=2 status=accepted run=123 -->", False),
                            ("<!-- central-ai-advisory-review comment=6 -->\n### Independent AI review: in progress", False)):
            with self.subTest(body=body):
                old = copy.deepcopy(self.hub.comments)
                self.hub.comment(body, owner=owner)
                with self.assertRaises(auto_merge.AutoMergeDeclined):
                    auto_merge.arm(HEAD, BASE)
                self.assertEqual(self.hub.writes, [])
                self.hub.comments = old

    def test_superseded_final_chain_never_posts_escalation(self):
        self.hub.comment("/ai revise Fix the race", owner=True)
        with tempfile.TemporaryDirectory() as root:
            event = Path(root, "event.json")
            event.write_text(json.dumps({"action": "created", "sender": {"login": "r0w4n"},
                                        "issue": {"number": 42, "pull_request": {"url": URL}},
                                        "comment": {"id": 1}}))
            env = {"GITHUB_EVENT_PATH": str(event), "FINAL_HEAD": HEAD, "FINAL_BASE": BASE,
                   "FINAL_REQUEST_ID": self.hub.request, "FINAL_CLAIM_ID": self.hub.claim,
                   "FINAL_RESULT": "failure", "FINAL_DECISION": "escalate", "FINAL_ROUND": "1",
                   "FINAL_CONTEXT_DIGEST": self.hub.digest}
            with patch.dict(os.environ, env):
                review.final_chain()
        self.assertEqual(self.hub.writes, [])

    def test_stale_claim_is_reported_as_supersession_not_human_escalation(self):
        stale = self.hub.comment(
            f"<!-- central-ai-advisory-review comment={self.hub.request} -->\n"
            f"### Independent AI review: stale\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
            "Issue or PR discussion changed during review. This review is "
            "superseded; bounded automatic review will re-drive for the current "
            "head. No owner command is required.")
        with tempfile.TemporaryDirectory() as root:
            event = Path(root, "event.json")
            event.write_text(json.dumps({"action": "created", "sender": {"login": "r0w4n"},
                                        "issue": {"number": 42, "pull_request": {"url": URL}},
                                        "comment": {"id": 1}}))
            env = {"GITHUB_EVENT_PATH": str(event), "FINAL_HEAD": HEAD, "FINAL_BASE": BASE,
                   "FINAL_REQUEST_ID": self.hub.request, "FINAL_CLAIM_ID": str(stale["id"]),
                   "FINAL_RESULT": "failure", "FINAL_DECISION": "escalate", "FINAL_ROUND": "1",
                   "FINAL_CONTEXT_DIGEST": self.hub.digest}
            with patch.dict(os.environ, env):
                review.final_chain()
        published = self.hub.comments[-1]["body"]
        self.assertIn("superseded; automatic review will re-drive", published)
        self.assertIn("supersession, not a human escalation", published)
        self.assertNotIn("escalated to human", published)
        self.assertNotIn("central-ai-handover-pending", published)

    def test_stale_claim_points_to_automatic_redrive(self):
        # The durable claim must not ask the owner to re-run what bounded
        # recovery re-drives itself. A moved head takes the stale branch.
        with patch.dict(os.environ, {"COMMENT_ID": self.hub.request,
                                     "REVIEW_CLAIM_ID": self.hub.claim,
                                     "REVIEW_SHA": "f" * 40, "REVIEW_BASE": BASE,
                                     "REVIEW_JOB_RESULT": "success",
                                     "REUSE_ASSESSMENT": "false"}):
            review.publish()
        body = self.hub.comments[int(self.hub.claim) - 1]["body"]
        self.assertIn("superseded", body)
        self.assertIn("automatic review will re-drive", body)
        self.assertNotIn("Post a new /ai review", body)
