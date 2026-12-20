"""Regression: one canonical frozen requirements context for review and policy.

The incident (PR #523 / issue #507) had identical issue text and owner comment
IDs/text in the frozen claim and the live issue, but the live API comments
carried extra metadata. Review hashed the frozen reduced schema while required
policy hashed the live full schema, so a valid review was reported as
"Requirements or PR discussion changed since review".

These tests mock only external GitHub boundaries; claim verification, context
construction, digesting, review validity and policy assessment are production.
"""
import base64
import json
import os
import sys
import unittest
import zlib
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import assessments
import handover
import issue_contract
import policy_status
import review

REPO = "r0w4n/central-ai-workflow"
HEAD, BASE, POLICY = "a" * 40, "b" * 40, "c" * 40
APP = "central-ai-publisher[bot]"
ISSUE_NUMBER, PR_NUMBER = 507, 523
CLAIM_ID, REQUEST_ID, VERDICT_ID = 99, 1, 2
TS = "2026-12-19T00:00:00Z"
ISSUE_URL = f"https://api.github.com/repos/{REPO}/issues/{PR_NUMBER}"
ENV = {"GITHUB_REPOSITORY": REPO, "AUTOMATION_PR_AUTHOR": APP,
       "APPROVED_BASE": "main", "PR_NUMBER": str(PR_NUMBER),
       "CENTRAL_SHA": POLICY, "GITHUB_SERVER_URL": "https://github.com",
       "GITHUB_RUN_ID": "123"}
BOT = {"login": "github-actions[bot]", "type": "Bot"}
OWNER = {"login": "r0w4n", "type": "User"}

# The frozen claim stores the reduced owner-comment schema produced by
# issue_contract.owner_comments.
FROZEN_ISSUE = {
    "issue": ISSUE_NUMBER, "repository": REPO,
    "title": "Owner requirements title",
    "body": "## Acceptance criteria\n- Deliver the requested behaviour",
    "author": "r0w4n",
    "comments": [
        {"id": 7864311790, "body": "First owner amendment", "html_url": "u1",
         "created_at": TS, "author": "r0w4n", "author_type": "User"},
        {"id": 7865821416, "body": "Second owner amendment", "html_url": "u2",
         "created_at": TS, "author": "r0w4n", "author_type": "User"},
        {"id": 7865871960, "body": "Third owner amendment", "html_url": "u3",
         "created_at": TS, "author": "r0w4n", "author_type": "User"},
    ],
    "labels": [{"name": "ai-task"}],
}
FROZEN_SHA = issue_contract.digest(FROZEN_ISSUE)


def live_issue_comment(frozen):
    """The same owner comment as the live API returns it: extra metadata only."""
    return {"id": frozen["id"], "body": frozen["body"], "html_url": frozen["html_url"],
            "created_at": frozen["created_at"], "updated_at": frozen["created_at"],
            "submitted_at": None, "state": None, "path": None, "line": None,
            "original_line": None, "commit_id": None, "in_reply_to_id": None,
            "author_association": "OWNER", "user": dict(OWNER),
            "author": "r0w4n", "author_type": "User"}


class Fixture(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.live_issue = {
            "number": ISSUE_NUMBER, "state": "open",
            "title": FROZEN_ISSUE["title"], "body": FROZEN_ISSUE["body"],
            "html_url": f"https://github.com/{REPO}/issues/{ISSUE_NUMBER}",
            "user": dict(OWNER), "labels": [{"name": "ai-task"}],
            "status": {"category": "started"},
        }
        self.live_issue_comments = [live_issue_comment(c) for c in FROZEN_ISSUE["comments"]]
        self.pr = {"number": PR_NUMBER, "state": "open", "merged": False, "draft": False,
                   "head": {"sha": HEAD, "ref": f"ai/issue-{ISSUE_NUMBER}",
                            "repo": {"full_name": REPO}},
                   "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
                   "user": {"login": APP, "type": "Bot"}, "labels": [],
                   "body": ("<!-- central-ai-generated-pr -->\n"
                            f"<!-- central-ai-issue-claim id={CLAIM_ID} sha256={FROZEN_SHA} -->\n\n"
                            f"Closes #{ISSUE_NUMBER}")}
        payload = base64.b64encode(
            zlib.compress(issue_contract.canonical(FROZEN_ISSUE), level=9)).decode()
        self.claim = {
            "id": CLAIM_ID, "user": dict(BOT),
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{ISSUE_NUMBER}",
            "created_at": TS, "updated_at": TS,
            "body": (f"<!-- central-ai-issue-claim v=1 issue={ISSUE_NUMBER} sha256={FROZEN_SHA} -->\n"
                     f"<!-- payload={payload} -->\n{issue_contract.NOTICE}"),
        }
        self.pr_comments, self.pr_reviews, self.pr_review_comments = [], [], []
        self.timeline = []

    def frozen_issue(self):
        # The same overlay check_pr applies: frozen owner scope, live
        # administrative fields.
        return {**self.live_issue, "title": FROZEN_ISSUE["title"],
                "body": FROZEN_ISSUE["body"],
                "_claim_comments": FROZEN_ISSUE["comments"], "_claim_id": CLAIM_ID}

    # External boundaries only.
    def pages(self, endpoint):
        if f"/issues/{ISSUE_NUMBER}/comments?" in endpoint:
            return [self.live_issue_comments]
        if f"/issues/{PR_NUMBER}/comments?" in endpoint:
            return [self.pr_comments]
        if f"/pulls/{PR_NUMBER}/reviews?" in endpoint:
            return [self.pr_reviews]
        if f"/pulls/{PR_NUMBER}/comments?" in endpoint:
            return [self.pr_review_comments]
        if f"/issues/{PR_NUMBER}/timeline?" in endpoint:
            return [self.timeline]
        raise AssertionError(endpoint)

    def review_api(self, endpoint):
        if endpoint == f"repos/{REPO}/issues/{ISSUE_NUMBER}":
            return dict(self.live_issue)
        if endpoint == f"repos/{REPO}/pulls/{PR_NUMBER}":
            return dict(self.pr)
        if f"/compare/" in endpoint:
            return {"status": "ahead"}
        if endpoint == f"repos/{REPO}":
            return {"default_branch": "main"}
        raise AssertionError(endpoint)

    def claim_api(self, endpoint):
        if endpoint == f"repos/{REPO}/issues/comments/{CLAIM_ID}":
            return dict(self.claim)
        raise AssertionError(endpoint)

    def boundaries(self):
        @contextmanager
        def scope():
            with patch.object(review, "pages", side_effect=self.pages), \
                 patch.object(review, "api", side_effect=self.review_api), \
                 patch.object(issue_contract, "api", side_effect=self.claim_api):
                yield
        return scope()

    def context(self, issue=None, cid=str(REQUEST_ID)):
        return review.review_context(self.pr, issue or self.frozen_issue(), cid)

    def digest(self, issue=None):
        return review.context_digest(self.context(issue))

    def evidence(self, digest):
        """A trusted passing claim, its assessment and the final handover."""
        verdict = {
            "id": VERDICT_ID, "user": dict(BOT), "issue_url": ISSUE_URL,
            "created_at": TS, "updated_at": TS,
            "body": (f"<!-- central-ai-advisory-review comment={REQUEST_ID} -->\n"
                     "### Independent AI review: pass\n"
                     f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                     "```text\nCoverage: 1 changed file(s) reviewed.\n```"),
        }
        obj = {"verdict": "pass", "coverage": ["src/file.py"],
               "requirements": [{"requirement": "Deliver the requested behaviour",
                                  "source": "Issue acceptance criteria", "status": "met",
                                  "evidence": "src/file.py implements it", "correction": ""}],
               "findings": [], "limitations": []}
        assessment = {
            "id": 40, "user": dict(BOT), "issue_url": ISSUE_URL,
            "created_at": TS, "updated_at": TS,
            "body": assessments.record(obj, str(VERDICT_ID), HEAD, BASE, digest, POLICY,
                                       "e" * 40, {"src/file.py": "f" * 40}, chain_ready=True),
        }
        handover = {
            "id": 50, "user": dict(BOT), "issue_url": ISSUE_URL,
            "created_at": TS, "updated_at": TS,
            "body": ("<!-- central-ai-chain-status run=1 -->\n"
                     f"<!-- central-ai-handover-pending head={HEAD} base={BASE} "
                     f"request={REQUEST_ID} claim={VERDICT_ID} round=1 digest={digest} merge=0 -->\n"
                     "### Bounded AI review: passed"),
        }
        return [verdict, assessment, handover]

    def assess(self):
        return policy_status.assess(self.pr, comments=self.evidence(self.digest()),
                                    repository=REPO, expected_app=APP)


class RequirementsAgreementTests(Fixture):
    def test_claim_verification_and_policy_agree_with_the_metadata_discrepancy(self):
        with self.boundaries():
            # Production verification of the real claim comment, then the
            # frozen requirements view both consumers use.
            frozen, checksum = issue_contract.load(REPO, ISSUE_NUMBER, CLAIM_ID, FROZEN_SHA)
            self.assertEqual((frozen, checksum), (FROZEN_ISSUE, FROZEN_SHA))
            frozen_issue = self.frozen_issue()
            digest = self.digest(frozen_issue)
            decision = self.assess()
            # A caller that passes live issue comments cannot silently hash a
            # different requirements schema.
            with self.assertRaisesRegex(review.ReviewPolicyError, "verified frozen claim"):
                self.context(self.live_issue)
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "success"))
        self.assertEqual(decision.details["record"]["digest"], digest)

    def test_metadata_only_and_post_claim_live_edits_do_not_change_frozen_scope(self):
        with self.boundaries():
            initial = self.digest()
            # Metadata on live issue comments changes, and the live issue is
            # edited after the claim.
            self.live_issue_comments[0]["author_association"] = "MEMBER"
            self.live_issue_comments[0]["updated_at"] = "2026-12-19T01:00:00Z"
            self.live_issue_comments[0]["commit_id"] = "d" * 40
            self.live_issue["body"] = "A later live edit that is follow-up work"
            self.live_issue["title"] = "A later live title"
            self.live_issue_comments.append(live_issue_comment(
                {"id": 7869999999, "body": "Later live comment", "html_url": "u9",
                 "created_at": TS}))
            self.assertEqual(initial, self.digest())
            self.assertEqual(self.assess().state, "success")

    def test_pr_comment_metadata_does_not_change_the_canonical_digest(self):
        base = {"id": 7, "body": "Owner feedback", "author": "r0w4n", "author_type": "User"}
        context = {"issue": "scope", "issue_number": ISSUE_NUMBER,
                   "requirements_owner": "r0w4n",
                   "issue_comments": [dict(base, created_at=TS, html_url="u")],
                   "pr_comments": [dict(base, updated_at=TS, author_association="OWNER")],
                   "pr_reviews": [dict(base, state="APPROVED", submitted_at=TS)],
                   "pr_review_comments": [dict(base, path="a.py", line=1, commit_id="d" * 40)]}
        metadata_only = json.loads(json.dumps(context))
        metadata_only["issue_comments"][0]["updated_at"] = "later"
        metadata_only["pr_comments"][0]["author_association"] = "MEMBER"
        metadata_only["pr_reviews"][0]["submitted_at"] = "later"
        metadata_only["pr_review_comments"][0]["original_line"] = 9
        self.assertEqual(review.context_digest(context),
                         review.context_digest(metadata_only))
        # Content, identity and a native review verdict remain authoritative.
        for key, change in (("pr_comments", {"body": "Changed feedback"}),
                            ("pr_reviews", {"state": "CHANGES_REQUESTED"}),
                            ("issue_comments", {"id": 8})):
            with self.subTest(key=key):
                changed = json.loads(json.dumps(context))
                changed[key][0].update(change)
                self.assertNotEqual(review.context_digest(context),
                                    review.context_digest(changed))

    def test_meaningful_authorised_pr_feedback_invalidates_the_pass(self):
        with self.boundaries():
            initial = self.digest()
            evidence = self.evidence(initial)
            self.pr_comments.append({"id": 60, "body": "Please also handle tablets",
                                     "user": dict(OWNER), "created_at": TS})
            self.assertNotEqual(initial, self.digest())
            decision = policy_status.assess(self.pr, comments=evidence, repository=REPO,
                                            expected_app=APP)
        self.assertEqual(decision.state, "pending")
        self.assertIn("changed since review", decision.description)

    def test_owner_review_command_is_excluded_from_requirements(self):
        with self.boundaries():
            context = self.context()
        command = {"id": 61, "body": "/ai review", "author": "r0w4n", "author_type": "User"}
        self.assertEqual(review.context_digest(context),
                         review.context_digest({**context, "pr_comments":
                                                context["pr_comments"] + [command]}))

    def test_before_review_both_consumers_wait_without_a_false_change(self):
        with self.boundaries():
            decision = policy_status.assess(self.pr, comments=[],
                                            repository=REPO, expected_app=APP)
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "pending"))
        self.assertIn("Awaiting an independent bounded review pass", decision.description)


class CompatibilityTests(Fixture):
    def test_legacy_digest_is_accepted_only_while_its_inputs_are_unchanged(self):
        with self.boundaries():
            context = self.context()
            legacy = review.legacy_context_digest(context)
            self.assertNotEqual(legacy, review.context_digest(context))
            self.assertTrue(review.context_matches(context, legacy))
            self.pr_comments.append({"id": 60, "body": "New owner feedback",
                                     "user": dict(OWNER)})
            changed = self.context()
            self.assertFalse(review.context_matches(changed, legacy))
            self.assertFalse(review.context_matches(context, "not-a-digest"))

    def test_legacy_handover_digest_still_reaches_a_passing_decision(self):
        with self.boundaries():
            legacy = review.legacy_context_digest(self.context())
            state, description, _ = policy_status.review_pass(
                self.pr, self.evidence(legacy), self.frozen_issue())
        self.assertEqual(state, "pass", description)

    def test_carried_forward_record_uses_the_canonical_digest(self):
        with self.boundaries():
            context = self.context()
        legacy = review.legacy_context_digest(context)
        canonical = review.context_digest(context)
        record = review.rebind_context({"claim": str(VERDICT_ID), "head": HEAD,
                                        "base": BASE, "digest": legacy}, context)
        self.assertEqual(record["digest"], canonical)
        self.assertEqual(record["legacy_digest"], legacy)
        fresh = review.rebind_context({"claim": str(VERDICT_ID), "head": HEAD,
                                       "base": BASE, "digest": canonical}, context)
        self.assertIsNone(fresh["legacy_digest"])
        rows = self.evidence(legacy)
        latest = assessments.latest(rows, ISSUE_URL, claim=str(VERDICT_ID))
        self.assertEqual(assessments.passing_state(latest, record, POLICY,
                                                   assessments.review_policy()), "current")
        # Only the pre-existing legacy assessment may use the legacy identity.
        self.assertEqual(assessments.passing_state(
            latest, {**record, "legacy_digest": None}, POLICY,
            assessments.review_policy()), "invalid")

    def test_handover_rebinds_legacy_evidence_before_writing_forward(self):
        context = {"issue": "scope", "issue_number": ISSUE_NUMBER,
                   "requirements_owner": "r0w4n", "issue_comments": [],
                   "pr_comments": [{"id": 7, "body": "Owner feedback", "author": "r0w4n",
                                    "author_type": "User", "updated_at": TS,
                                    "author_association": "OWNER"}],
                   "pr_reviews": [], "pr_review_comments": []}
        legacy = review.legacy_context_digest(context)
        canonical = review.context_digest(context)
        pr = {"number": PR_NUMBER, "state": "open", "merged": False, "draft": True,
              "head": {"sha": HEAD, "ref": f"ai/issue-{ISSUE_NUMBER}",
                       "repo": {"full_name": REPO}},
              "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
              "user": {"login": APP, "type": "Bot"}, "body": ""}
        request = {"id": REQUEST_ID, "user": dict(BOT), "issue_url": ISSUE_URL,
                   "created_at": TS, "updated_at": TS,
                   "body": (f"<!-- central-ai-chain-review run=11 attempt=1 round=1 "
                            f"head={HEAD} base={BASE} -->\n"
                            "Independent review requested by the trusted workflow.")}
        claim = {"id": VERDICT_ID, "user": dict(BOT), "issue_url": ISSUE_URL,
                 "created_at": TS, "updated_at": TS,
                 "body": (f"<!-- central-ai-advisory-review comment={REQUEST_ID} -->\n"
                          "### Independent AI review: pass\n"
                          f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                          "```text\nCoverage: 1 file\n"
                          f"<!-- central-ai-review-ready head={HEAD} base={BASE} "
                          f"round=1 digest={legacy} merge=0 -->")}
        status = {"id": 50, "user": dict(BOT), "issue_url": ISSUE_URL,
                  "created_at": TS, "updated_at": TS,
                  "body": ("<!-- central-ai-chain-status run=11 -->\n"
                           f"<!-- central-ai-handover-pending head={HEAD} base={BASE} "
                           f"request={REQUEST_ID} claim={VERDICT_ID} round=1 "
                           f"digest={legacy} merge=0 -->")}
        obj = {"requirements": [{"requirement": "Preserve behaviour", "source": "issue",
                                  "status": "met", "evidence": "a.py", "correction": ""}],
               "findings": [], "verdict": "pass", "coverage": ["a.py"], "limitations": []}
        assessment = {**status, "id": 40, "body": assessments.record(
            obj, str(VERDICT_ID), HEAD, BASE, legacy, POLICY, "1" * 40,
            {"a.py": "2" * 40}, chain_ready=True)}
        rows = [request, claim, assessment, status]
        env = {**ENV, "EXPECTED_HEAD": HEAD, "EXPECTED_BASE": BASE,
               "EXPECTED_REQUEST_ID": str(REQUEST_ID), "EXPECTED_CLAIM_ID": str(VERDICT_ID),
               "EXPECTED_ROUND": "1", "EXPECTED_CONTEXT_DIGEST": legacy,
               "EXPECTED_AUTO_MERGE": "0", "REQUIRED_CHECKS": '["CI"]',
               "HANDOVER_TOKEN": "app-token"}
        ready = {**pr, "draft": False}
        with patch.dict(os.environ, env), \
             patch.object(handover.review, "pr", side_effect=[pr, pr, pr, ready, ready, ready]), \
             patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
             patch.object(handover.review, "pages", return_value=[rows]), \
             patch.object(handover.review, "api", side_effect=lambda endpoint: {
                 f"repos/{REPO}/issues/comments/{REQUEST_ID}": request,
                 f"repos/{REPO}/issues/comments/{VERDICT_ID}": claim}[endpoint]), \
             patch.object(handover.review, "review_context", return_value=context), \
             patch.object(handover.review, "required_checks_green", return_value=True), \
             patch.object(handover.review, "owner_draft_hold", return_value=False), \
             patch("auto_merge.native", return_value={"autoMergeRequest": None}), \
             patch.object(handover, "assessment_state",
                          wraps=handover.assessment_state) as state, \
             patch.object(handover.subprocess, "check_call") as call:
            handover.handover()
            call.assert_called_once()
        bound = state.call_args.args[2]
        self.assertEqual(bound["digest"], canonical)
        self.assertEqual(bound["legacy_digest"], legacy)


class FailClosedTests(Fixture):
    def test_missing_or_tampered_claim_is_rejected(self):
        with self.boundaries():
            self.claim["body"] = self.claim["body"].replace("payload=", "payload=!")
            decision = self.assess()
        self.assertEqual((decision.kind, decision.state), ("ai-invalid-claim", "failure"))
        missing = {**self.pr, "body": "<!-- central-ai-generated-pr -->\n\nCloses #507"}
        with self.boundaries():
            decision = policy_status.assess(missing, comments=[],
                                            repository=REPO, expected_app=APP)
        self.assertEqual((decision.kind, decision.state), ("ai-legacy-no-claim", "failure"))
        malformed = {**self.pr, "body": "<!-- central-ai-issue-claim broken -->"}
        with self.boundaries():
            decision = policy_status.assess(malformed, comments=[],
                                            repository=REPO, expected_app=APP)
        self.assertEqual((decision.kind, decision.state), ("ai-invalid-claim", "failure"))

    def test_closed_issue_is_rejected(self):
        self.live_issue["state"] = "closed"
        with self.boundaries():
            decision = self.assess()
        self.assertEqual((decision.kind, decision.state), ("ai-invalid-claim", "failure"))

    def test_live_holds_still_block_a_frozen_claim(self):
        self.live_issue["labels"] = [{"name": "ai-task"}, {"name": "ai-no-merge"}]
        with self.boundaries():
            decision = self.assess()
        self.assertEqual((decision.kind, decision.state), ("ai-valid", "failure"))
        self.assertIn("AI policy hold", decision.description)

    def test_native_change_request_and_owner_draft_block(self):
        self.pr_reviews.append({"id": 70, "user": dict(OWNER), "state": "CHANGES_REQUESTED",
                                "body": ""})
        with self.boundaries():
            decision = self.assess()
        self.assertEqual(decision.state, "failure")
        self.assertIn("outstanding human change request", decision.description)
        self.pr_reviews.clear()
        self.pr["draft"] = True
        self.timeline = [{"event": "convert_to_draft", "id": 1, "created_at": TS,
                          "actor": {"login": "r0w4n", "type": "User"}}]
        with self.boundaries():
            decision = self.assess()
        self.assertEqual(decision.state, "failure")
        self.assertIn("draft", decision.description)
        # Automation publishes AI drafts; draft state alone is not an owner hold.
        self.timeline = []
        with self.boundaries():
            decision = self.assess()
        self.assertEqual(decision.state, "success")

    def test_stale_head_and_superseded_evidence_do_not_pass(self):
        with self.boundaries():
            digest = self.digest()
            moved = self.evidence(digest)
            moved[-1] = {**moved[-1], "body": moved[-1]["body"].replace(
                f"head={HEAD}", "head=" + "9" * 40)}
            state, description, _ = policy_status.review_pass(
                self.pr, moved, self.frozen_issue())
            self.assertEqual(state, "pending")
            self.assertIn("Awaiting", description)
            newer = {"id": 80, "user": dict(BOT), "issue_url": ISSUE_URL,
                     "created_at": TS, "updated_at": TS,
                     "body": ("<!-- central-ai-advisory-review comment=1 -->\n"
                              "### Independent AI review: changes_required")}
            state, description, _ = policy_status.review_pass(
                self.pr, self.evidence(digest) + [newer], self.frozen_issue())
            self.assertEqual(state, "pending")
            self.assertIn("superseded", description)
            obsolete = self.evidence(digest)
            obsolete[1] = {**obsolete[1], "body": obsolete[1]["body"].replace(
                f"context={digest}", "context=" + "0" * 64, 1)}
            state, description, _ = policy_status.review_pass(
                self.pr, obsolete, self.frozen_issue())
            self.assertEqual(state, "pending")
            self.assertIn("Awaiting", description)

    def test_ordinary_fork_and_bot_provenance_are_unchanged(self):
        ordinary = {**self.pr, "head": {**self.pr["head"], "ref": "feature/thing"},
                    "user": {"login": "developer", "type": "User"}, "body": ""}
        fork = {**self.pr, "head": {**self.pr["head"], "ref": "feature/thing",
                                   "repo": {"full_name": "other/repo"}},
                "user": {"login": "developer", "type": "User"}, "body": ""}
        bot = {**self.pr, "head": {**self.pr["head"], "ref": "dependabot/npm/thing"},
               "user": {"login": "dependabot[bot]", "type": "Bot"}, "body": ""}
        for p, kind in ((ordinary, "ordinary"), (fork, "fork"), (bot, "bot")):
            with self.subTest(kind=kind):
                decision = policy_status.assess(p, comments=[], repository=REPO,
                                                expected_app=APP)
                self.assertEqual((decision.kind, decision.state), (kind, "success"))


if __name__ == "__main__":
    unittest.main()
