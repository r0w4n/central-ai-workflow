"""Claim creation, immutable reuse, and downstream contract binding."""
import base64
import copy
import inspect
import json
import os
import subprocess
import sys
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
sys.path.insert(0, str(ROOT / "scripts/central-maintenance"))
import admission
import issue_contract
import review
import merge

REPO = "r0w4n/example"
NUMBER = 7
ISSUE = {"number": NUMBER, "state": "open", "title": "Original title", "body": "Original acceptance",
         "user": {"login": "r0w4n", "type": "User"}, "labels": [{"name": "ai-task"}],
         "status": {"category": "planned"}}
OWNER_COMMENT = {"id": 10, "body": "Add keyboard use", "html_url": "https://github.com/r0w4n/example/issues/7#issuecomment-10",
                 "created_at": "2026-12-11T12:00:00Z", "user": {"login": "r0w4n", "type": "User"}}
CLAIM_NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.comments = [OWNER_COMMENT]
        self.live = dict(ISSUE)
        self.created = None
        self.dependencies = {}

    def admit(self, comment_id=99):
        payload = admission.make_payload(
            self.live, REPO, comment_id,
            f"https://github.com/{REPO}/actions/runs/{comment_id}", CLAIM_NOW)
        created = admission.format_time(CLAIM_NOW)
        self.comments.append({
            "id": comment_id, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{NUMBER}",
            "created_at": created, "updated_at": created,
            "body": admission.render(payload)})
        return comment_id

    def pages(self, path):
        self.assertEqual(path, f"repos/{REPO}/issues/{NUMBER}/comments?per_page=100")
        return [list(self.comments)]

    def api(self, path, *args):
        if path == f"repos/{REPO}/issues/{NUMBER}" and not args:
            return dict(self.live)
        if path == f"repos/{REPO}/issues/{NUMBER}/comments" and args[:2] == ("-X", "POST"):
            self.created = {"id": 11, "body": args[-1][5:], "user": {"login": "github-actions[bot]", "type": "Bot"},
                            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{NUMBER}",
                            "created_at": "2026-12-11T12:01:00Z", "updated_at": "2026-12-11T12:01:00Z"}
            self.comments.append(self.created)
            return dict(self.created)
        if path == f"repos/{REPO}/issues/comments/11" and not args:
            return dict(self.created)
        prefix = f"repos/{REPO}/issues/"
        if path.startswith(prefix) and not args:
            number = int(path[len(prefix):])
            if number in self.dependencies:
                return copy.deepcopy(self.dependencies[number])
            raise subprocess.CalledProcessError(
                1, ["gh", "api", path], stderr=b"gh: Not Found (HTTP 404)")
        raise AssertionError((path, args))

    def test_protected_criterion_blocks_an_ordinary_claim(self):
        self.live["body"] = "Modify .github/workflows/x.yml to add a job"
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "protected-authority"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
        # Refused, but not silently: exactly one durable blocked record.
        self.assertIn("central-ai-protected-authority-blocked", self.created["body"])
        self.assertNotIn("central-ai-issue-claim", self.created["body"])
        # A repeat wake with the same blocked set writes nothing new.
        marker = self.created["body"].splitlines()[0]
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "protected-authority"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
        blocked = [c for c in self.comments
                   if "central-ai-protected-authority-blocked" in (c.get("body") or "")]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["body"].splitlines()[0], marker)

    def test_hosted_criterion_is_partitioned_not_silently_dropped(self):
        record = {"requirements": [
            {"id": "AC-1", "text": "Add the unit test"},
            {"id": "AC-2", "text": "Run the hosted drill and attach the receipt"}]}
        partition = issue_contract.route_requirements(record, REPO)
        self.assertIn("Add the unit test", partition["checkout"])
        self.assertIn("Run the hosted drill and attach the receipt", partition["hosted"])

    def test_hosted_partition_is_recorded_once_and_does_not_block(self):
        record = {"requirements": [
            {"id": "AC-1", "text": "Add the unit test"},
            {"id": "AC-2", "text": "Run the hosted drill and attach the receipt"}]}
        with patch.object(issue_contract, "api", side_effect=self.api), \
                patch.object(issue_contract, "pages", side_effect=self.pages):
            partition = issue_contract.route_requirements(record, REPO, NUMBER)
            self.assertIn("Run the hosted drill and attach the receipt",
                          partition["hosted"])
            self.assertIn("Add the unit test", partition["checkout"])
            self.assertTrue(self.created["body"].startswith(
                "<!-- central-ai-authority-partition"))
            # An unchanged partition writes nothing new.
            issue_contract.route_requirements(record, REPO, NUMBER)
        records = [c for c in self.comments
                   if "central-ai-authority-partition" in (c.get("body") or "")]
        self.assertEqual(len(records), 1)

    def test_reverted_partition_is_recorded_again(self):
        first = {"requirements": [{"id": "AC-1", "text": "Run the hosted drill X"}]}
        second = {"requirements": [{"id": "AC-1", "text": "Run the hosted drill Y"}]}
        counter = {"id": 100}

        def unique_api(path, *args):
            # The production API returns a distinct id per comment; the base
            # fake reuses one, which would make "newest" ambiguous.
            row = self.api(path, *args)
            if path.endswith("/comments") and args[:2] == ("-X", "POST"):
                counter["id"] += 1
                row = {**row, "id": counter["id"]}
                self.comments[-1] = row
            return row

        with patch.object(issue_contract, "api", side_effect=unique_api), \
                patch.object(issue_contract, "pages", side_effect=self.pages):
            issue_contract.route_requirements(first, REPO, NUMBER)
            issue_contract.route_requirements(second, REPO, NUMBER)
            issue_contract.route_requirements(first, REPO, NUMBER)
        records = [c for c in self.comments
                   if "central-ai-authority-partition" in (c.get("body") or "")]
        # A -> B -> A must not be suppressed by the historical A record.
        self.assertEqual(len(records), 3)
        self.assertIn("hosted drill X", records[-1]["body"])

    def test_no_checkout_work_blocks_an_ordinary_claim(self):
        self.live["body"] = "Run the hosted drill and attach the receipt"
        with patch.object(issue_contract, "api", side_effect=self.api), \
                patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "no independently useful checkout"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
        # The obligation is recorded before the refusal, not silently dropped.
        self.assertIn("central-ai-authority-partition", self.created["body"])
        self.assertNotIn("central-ai-issue-claim", self.created["body"])

    def test_checkout_only_contract_writes_no_partition(self):
        record = {"requirements": [{"id": "AC-1", "text": "Add the unit test"}]}
        with patch.object(issue_contract, "api", side_effect=self.api), \
                patch.object(issue_contract, "pages", side_effect=self.pages):
            partition = issue_contract.route_requirements(record, REPO, NUMBER)
        self.assertEqual(list(partition["hosted"]), [])
        self.assertIsNone(self.created)

    def test_ambiguous_criterion_blocks_only_with_a_specific_reason(self):
        record = {"requirements": [
            {"id": "AC-1", "text": "Update .github/workflows/x.yml, but do not change .github/workflows/x.yml."}]}
        with self.assertRaisesRegex(ValueError, "protected-authority: 1 criterion"):
            issue_contract.route_requirements(record, REPO)

    def test_claim_is_reused_and_later_edits_do_not_change_contract(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            claim_id, checksum, value = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.assertEqual((claim_id, value["body"], value["comments"][0]["body"]),
                             (11, "Original acceptance", "Add keyboard use"))
            self.live["body"] = "Later request"
            self.comments.append({**OWNER_COMMENT, "id": 12, "body": "Later comment"})
            self.assertEqual(issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")[:2], (claim_id, checksum))
            self.assertEqual(issue_contract.load(REPO, NUMBER, claim_id, checksum)[0], value)

    def test_edited_claim_and_duplicate_claim_fail_closed(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.created["updated_at"] = "2026-12-11T12:02:00Z"
            with self.assertRaisesRegex(ValueError, "unedited trusted"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.created["updated_at"] = self.created["created_at"]
            self.comments.append({**self.created, "id": 12})
            with self.assertRaisesRegex(ValueError, "Multiple issue claims"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")

    def test_uncertain_post_is_reconciled_without_second_claim(self):
        def uncertain(path, *args):
            value = self.api(path, *args)
            if path.endswith("/comments") and args[:2] == ("-X", "POST"):
                raise OSError("response lost after GitHub stored the comment")
            return value
        with patch.object(issue_contract, "api", side_effect=uncertain), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaises(OSError):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            claim_id, _, _ = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.assertEqual(claim_id, 11)
            self.assertEqual(len([c for c in self.comments if c.get("id") == 11]), 1)

    def test_labeled_trigger_keeps_existing_status_policy(self):
        self.live["status"] = {"category": "backlog"}
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            self.assertEqual(issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")[0], 11)
        self.comments = [OWNER_COMMENT]
        self.created = None
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "status is no longer valid"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")

    def dependency(self, number, state, title="Blocker", reason=None):
        return {"number": number, "state": state, "title": title,
                "state_reason": reason, "user": {"login": "r0w4n"}}

    def test_open_title_dependency_holds_a_manually_labelled_claim(self):
        self.live["title"] = "[P1][#9] Dependent slice"
        self.dependencies[9] = self.dependency(9, "open")
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, r"title dependency #9 is open"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")
        self.assertIsNone(self.created)

    def test_completed_title_dependency_unblocks_the_next_claim(self):
        self.live["title"] = "[P1][#9] Dependent slice"
        self.dependencies[9] = self.dependency(9, "closed", reason="completed")
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            self.assertEqual(issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")[0], 11)

    def test_unfinished_or_missing_title_dependencies_stay_held(self):
        self.live["title"] = "[P1][#9] Dependent slice"
        self.dependencies[9] = self.dependency(9, "closed", reason="not_planned")
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, r"closed as not_planned"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")
            del self.dependencies[9]
            with self.assertRaisesRegex(ValueError, r"issue #9 does not exist"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")

    def test_invalid_title_dependency_markers_never_admit(self):
        cases = {
            "[P1][#7] Self reference": "cannot depend on itself",
            "[P1][other/repo#9] Cross repository": "cross-repository",
            "[P1][#abc] Malformed": "expected exactly",
        }
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            for title, reason in cases.items():
                self.live["title"] = title
                with self.assertRaisesRegex(ValueError, reason):
                    issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")

    def test_title_dependency_cycles_report_every_member(self):
        self.live["title"] = "[P1][#9] First"
        self.dependencies[9] = self.dependency(9, "open", title="[P1][#10] Second")
        self.dependencies[10] = self.dependency(10, "open", title="[P1][#9] Back")
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, r"cycle #9 -> #10 -> #9"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "labeled")

    def test_public_author_title_marker_confers_no_hold(self):
        issue = {"number": NUMBER, "title": "[P1][#9] Public proposal",
                 "user": {"login": "someone-else"}}
        self.assertIsNone(issue_contract.title_dependency_hold(issue, REPO, "r0w4n"))

    def test_verified_admission_replaces_the_owner_status_gate(self):
        self.live["status"] = {"category": "backlog"}
        admission_id = self.admit()
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "status is no longer valid"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "dispatch")
            self.assertEqual(issue_contract.claim(
                REPO, NUMBER, "r0w4n", "admitted", admission_id, now=CLAIM_NOW)[0], 11)

    def test_admitted_trigger_accepts_a_trusted_bot_author(self):
        self.live["user"] = {"login": "github-actions[bot]"}
        self.live["status"] = {"category": "backlog"}
        admission_id = self.admit()
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            with self.assertRaisesRegex(ValueError, "owner-authored"):
                issue_contract.claim(REPO, NUMBER, "r0w4n", "dispatch")
            claim_id, _, value = issue_contract.claim(
                REPO, NUMBER, "r0w4n", "admitted", admission_id, now=CLAIM_NOW)
            self.assertEqual(claim_id, 11)
            self.assertEqual(value["author"], "github-actions[bot]")

    def test_invalid_payload_and_marker_fail_closed(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            claim_id, checksum, _ = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            with self.assertRaisesRegex(ValueError, "digest changed"):
                issue_contract.load(REPO, NUMBER, claim_id, "0" * 64)
            self.created["body"] = self.created["body"].splitlines()[0] + "\n<!-- payload=invalid! -->\n" + issue_contract.NOTICE
            with self.assertRaisesRegex(ValueError, "Invalid issue claim payload"):
                issue_contract.load(REPO, NUMBER, claim_id, checksum)
            with self.assertRaisesRegex(ValueError, "claim marker"):
                issue_contract.marker_from_pr("<!-- central-ai-issue-claim broken -->")

    def test_review_uses_claimed_body_and_comments(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            claim_id, checksum, value = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
            self.live["body"] = "Later request"
            # Model labels are mutable operational policy, not frozen requirements.
            self.live["labels"] = [{"name": "ai-task"}, {"name": "ai-model:glm-5.3"}]
            pr = {"number": 8, "state": "open", "merged": False,
                  "body": f"<!-- central-ai-generated-pr -->\n<!-- central-ai-issue-claim id={claim_id} sha256={checksum} -->\n\nCloses #7",
                  "user": {"login": "central-ai-publisher[bot]"},
                  "head": {"ref": "ai/issue-7", "repo": {"full_name": REPO}},
                  "base": {"ref": "main"}}
            env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main", "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]"}
            with patch.dict(os.environ, env), patch.object(review, "api", return_value=self.live), \
                 patch.object(review, "discussion") as discussion:
                frozen = review.check_pr(pr)
                context = review.review_context(pr, frozen, "99")
                self.assertEqual(context["issue"], value["body"])
                self.assertEqual(context["issue_comments"], value["comments"])
                self.assertEqual(context["effective_requirements"], value["requirements"])
                self.assertEqual(context["effective_requirements"]["state"], "effective")
                self.assertEqual(merge.delivery_body_digest(pr, self.live), merge.issue_body_digest(value["body"]))
                self.assertNotIn("Later request", context["issue"])
                self.assertEqual(frozen["labels"], self.live["labels"])
                # PR conversation remains live; issue comments are frozen.
                self.assertEqual(discussion.call_count, 3)

    def test_tampered_effective_requirements_fail_closed(self):
        with patch.object(issue_contract, "api", side_effect=self.api), patch.object(issue_contract, "pages", side_effect=self.pages):
            _, _, value = issue_contract.claim(REPO, NUMBER, "r0w4n", "status_changed")
        changed = copy.deepcopy(value)
        changed["requirements"]["requirements"][0]["text"] = "Rewritten by hand"
        checksum = issue_contract.digest(changed)
        payload = base64.b64encode(zlib.compress(
            issue_contract.canonical(changed), level=9)).decode()
        forged = {**self.created, "body": (
            f"<!-- central-ai-issue-claim v=1 issue={NUMBER} sha256={checksum} -->\n"
            f"<!-- payload={payload} -->\n{issue_contract.NOTICE}")}
        with self.assertRaisesRegex(ValueError, "Requirement record changed"):
            issue_contract.decode(forged, REPO, NUMBER)

    def test_owner_draft_hold_survives_bot_ready_until_owner_releases_it(self):
        owner = {"login": "r0w4n", "type": "User"}
        bot = {"login": "central-ai-publisher[bot]", "type": "Bot"}
        events = [{"id": 1, "event": "convert_to_draft", "actor": owner, "created_at": "2026-12-11T12:00:00Z"},
                  {"id": 2, "event": "ready_for_review", "actor": bot, "created_at": "2026-12-11T12:01:00Z"}]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), patch.object(review, "pages", return_value=[events]):
            self.assertTrue(review.owner_draft_hold({"number": 8}))
            events.append({"id": 3, "event": "ready_for_review", "actor": owner,
                           "created_at": "2026-12-11T12:02:00Z"})
            self.assertFalse(review.owner_draft_hold({"number": 8}))


ADMISSION_REPO = "r0w4n/central-ai-workflow"
ADMISSION_NUMBER = 504
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
ISSUE_URL = (f"https://api.github.com/repos/{ADMISSION_REPO}/issues/"
             f"{ADMISSION_NUMBER}")
BOT = {"login": "github-actions[bot]", "type": "Bot"}
OWNER = {"login": "r0w4n", "type": "User"}
ORIGINAL_ISSUE = {
    "number": ADMISSION_NUMBER, "state": "open",
    "title": "[P0][Bug] Failed recovery dispatch must be visible",
    "body": "Original acceptance criteria",
    "user": {"login": "r0w4n", "type": "User"},
    "labels": [{"name": "bug"}, {"name": "ai-task"}],
    "status": {"category": "planned"},
}
AMENDED_ISSUE = {
    **ORIGINAL_ISSUE,
    "title": "[P0][Bug] Failed recovery dispatch must be visible and bounded",
    "body": "Amended acceptance criteria without the impossible hosted proof",
}


def admission_comment(comment_id, issue, created, attempt=1, ttl=120,
                      author=None, edited=False):
    payload = admission.make_payload(
        issue, ADMISSION_REPO, comment_id,
        f"https://github.com/{ADMISSION_REPO}/actions/runs/{comment_id}",
        created, ttl, attempt)
    created_at = admission.format_time(created)
    return {
        "id": comment_id, "user": dict(author or BOT), "issue_url": ISSUE_URL,
        "created_at": created_at,
        "updated_at": (admission.format_time(created + timedelta(minutes=1))
                       if edited else created_at),
        "body": admission.render(payload),
    }


def release_comment(comment_id, claim_id, created, author=None, edited=False):
    created_at = admission.format_time(created)
    return {
        "id": comment_id, "user": dict(author or BOT), "issue_url": ISSUE_URL,
        "created_at": created_at,
        "updated_at": (admission.format_time(created + timedelta(minutes=1))
                       if edited else created_at),
        "body": (f"<!-- central-ai-admission-released claim={claim_id} -->\n"
                 "### Central admission released\n"),
    }


def contract_comment(comment_id, issue, created, admission_identity=None):
    value = {
        "issue": ADMISSION_NUMBER, "repository": ADMISSION_REPO,
        "title": issue["title"], "body": issue["body"],
        "author": issue["user"]["login"], "comments": [],
        "labels": [{"name": label["name"]} for label in issue["labels"]],
    }
    if admission_identity is not None:
        value["admission"] = admission_identity
    checksum = issue_contract.digest(value)
    payload = base64.b64encode(
        zlib.compress(issue_contract.canonical(value), level=9)).decode()
    body = (f"<!-- central-ai-issue-claim v=1 issue={ADMISSION_NUMBER} "
            f"sha256={checksum} -->\n<!-- payload={payload} -->\n"
            f"{issue_contract.NOTICE}")
    created_at = admission.format_time(created)
    return {
        "id": comment_id, "user": dict(BOT), "issue_url": ISSUE_URL,
        "created_at": created_at, "updated_at": created_at, "body": body,
    }


class FakeGitHub:
    """Deterministic GitHub boundary for the issue-claim lifecycle."""

    def __init__(self, issue, comments):
        self.issue = copy.deepcopy(issue)
        self.comments = copy.deepcopy(comments)
        self.branch_exists = False
        self.branch_head = ""
        self.open_prs = []
        self.next_id = 900
        self.posted_at = admission.format_time(NOW + timedelta(seconds=30))
        self.post_hook = None

    def pages(self, path):
        if path == f"repos/{ADMISSION_REPO}/issues/{ADMISSION_NUMBER}/comments?per_page=100":
            return [copy.deepcopy(self.comments)]
        raise AssertionError(path)

    def api(self, path, *args):
        issue_path = f"repos/{ADMISSION_REPO}/issues/{ADMISSION_NUMBER}"
        if path == issue_path and not args:
            return copy.deepcopy(self.issue)
        if path == issue_path + "/comments" and args[:2] == ("-X", "POST"):
            assert args[-1].startswith("body="), args
            comment = {
                "id": self.next_id, "user": dict(BOT), "issue_url": ISSUE_URL,
                "created_at": self.posted_at, "updated_at": self.posted_at,
                "body": args[-1][len("body="):],
            }
            self.next_id += 1
            self.comments.append(comment)
            if self.post_hook:
                self.post_hook(comment)
            return copy.deepcopy(comment)
        if path.startswith(f"repos/{ADMISSION_REPO}/issues/comments/"):
            comment_id = int(path.rsplit("/", 1)[1])
            matches = [c for c in self.comments if c["id"] == comment_id]
            if len(matches) == 1:
                return copy.deepcopy(matches[0])
        if path == f"repos/{ADMISSION_REPO}/branches/ai/issue-{ADMISSION_NUMBER}":
            if self.branch_exists:
                return {"name": f"ai/issue-{ADMISSION_NUMBER}",
                        "commit": {"sha": self.branch_head}}
            raise subprocess.CalledProcessError(
                1, ["gh", "api", path], stderr=b"gh: Not Found (HTTP 404)")
        if path == (f"repos/{ADMISSION_REPO}/pulls?state=open&"
                    f"head=r0w4n:ai/issue-{ADMISSION_NUMBER}"):
            return copy.deepcopy(self.open_prs)
        raise AssertionError((path, args))


class AdmissionBoundClaimTests(unittest.TestCase):
    """The #504 incident: a retired admission must not freeze later work."""

    def setUp(self):
        self.admission_a = admission_comment(
            100, ORIGINAL_ISSUE, NOW - timedelta(minutes=30))
        self.admission_b = admission_comment(
            200, AMENDED_ISSUE, NOW - timedelta(minutes=5))
        self.admission_c = admission_comment(
            201, AMENDED_ISSUE, NOW - timedelta(minutes=4))
        self.legacy = contract_comment(
            300, ORIGINAL_ISSUE, NOW - timedelta(minutes=29))
        self.release_a = release_comment(150, 100, NOW - timedelta(minutes=10))
        self.gh = FakeGitHub(AMENDED_ISSUE, [])

    def claims(self):
        return [c for c in self.gh.comments
                if (c.get("user") or {}).get("login") == "github-actions[bot]"
                and (c.get("body") or "").startswith(
                    f"<!-- central-ai-issue-claim v=1 issue={ADMISSION_NUMBER} ")]

    def run_claim(self, admission_id=None, trigger="admitted"):
        with patch.object(issue_contract, "api", side_effect=self.gh.api), \
             patch.object(issue_contract, "pages", side_effect=self.gh.pages):
            if admission_id is None:
                return issue_contract.claim(
                    ADMISSION_REPO, ADMISSION_NUMBER, "r0w4n", trigger, now=NOW)
            return issue_contract.claim(
                ADMISSION_REPO, ADMISSION_NUMBER, "r0w4n", trigger,
                admission_id, now=NOW)

    def run_claim_compat(self, admission_id):
        """Run the incident regression against the old or new claim API.

        The pre-fix implementation has no admission identity parameter. Calling
        it without one is exactly the production defect: it reuses the frozen
        claim of a retired delivery.
        """
        with patch.object(issue_contract, "api", side_effect=self.gh.api), \
             patch.object(issue_contract, "pages", side_effect=self.gh.pages):
            if "admission_id" not in inspect.signature(
                    issue_contract.claim).parameters:
                return issue_contract.claim(
                    ADMISSION_REPO, ADMISSION_NUMBER, "r0w4n", "admitted")
            return issue_contract.claim(
                ADMISSION_REPO, ADMISSION_NUMBER, "r0w4n", "admitted",
                admission_id, now=NOW)

    def load_claim(self, claim_id, checksum):
        with patch.object(issue_contract, "api", side_effect=self.gh.api):
            return issue_contract.load(
                ADMISSION_REPO, ADMISSION_NUMBER, claim_id, checksum)

    def bound_old_claim(self, comment_id=301):
        identity = {"id": 100, "sha256": admission.digest(
            admission.decode(self.admission_a, ADMISSION_REPO, ADMISSION_NUMBER))}
        record = contract_comment(
            comment_id, ORIGINAL_ISSUE, NOW - timedelta(minutes=29),
            admission_identity=identity)
        _, checksum = issue_contract.decode(record, ADMISSION_REPO, ADMISSION_NUMBER)
        return record, checksum

    def disposition(self, comment_id, head, created=None, author=None, edited=False,
                    issue_url=None, marker_issue=None, marker_head=None,
                    branch=None, snapshot=None):
        created_at = admission.format_time(created or NOW - timedelta(minutes=8))
        body = (
            f"<!-- central-ai-slot-disposition issue={marker_issue or ADMISSION_NUMBER} "
            f"key={'a' * 64} head={marker_head or head} "
            f"branch={branch or f'ai/issue-{ADMISSION_NUMBER}'} "
            f"snapshot={snapshot or admission.snapshot_sha256(ORIGINAL_ISSUE)} "
            f"blockers={'b' * 64} admission=100 -->\n### Central delivery slot released\n")
        return {"id": comment_id, "user": dict(author or BOT),
                "issue_url": issue_url or ISSUE_URL, "created_at": created_at,
                "updated_at": (admission.format_time(NOW - timedelta(minutes=7))
                               if edited else created_at), "body": body}

    def release_evidence(self, comment_id, head, created=None, author=None,
                         edited=False, issue_url=None, marker_issue=None,
                         marker_head=None, branch=None, snapshot=None):
        created_at = admission.format_time(created or NOW - timedelta(minutes=8))
        body = (
            "<!-- central-ai-admission-released claim=100 -->\n"
            "### Central admission released\n\n"
            f"<!-- central-ai-slot-evidence issue={marker_issue or ADMISSION_NUMBER} "
            f"head={marker_head or head} "
            f"branch={branch or f'ai/issue-{ADMISSION_NUMBER}'} "
            f"snapshot={snapshot or admission.snapshot_sha256(ORIGINAL_ISSUE)} "
            f"blockers={'b' * 64} -->\n")
        return {"id": comment_id, "user": dict(author or BOT),
                "issue_url": issue_url or ISSUE_URL, "created_at": created_at,
                "updated_at": (admission.format_time(NOW - timedelta(minutes=7))
                               if edited else created_at), "body": body}

    def preserved_pr(self, head):
        self.gh.issue = AMENDED_ISSUE
        self.gh.branch_exists = True
        self.gh.branch_head = head
        self.gh.open_prs = [{"number": 524, "head": {
            "ref": f"ai/issue-{ADMISSION_NUMBER}", "sha": head}}]

    def verify_publication(self, claim_id, checksum):
        with patch.object(issue_contract, "api", side_effect=self.gh.api), \
             patch.object(issue_contract, "pages", side_effect=self.gh.pages):
            return issue_contract.verify_publication(
                ADMISSION_REPO, ADMISSION_NUMBER, claim_id, checksum)

    def incident(self):
        self.gh.comments = [self.admission_a, self.legacy,
                            self.release_a, self.admission_b]

    def test_initial_admission_creates_one_immutable_contract(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a]
        claim_id, checksum, value = self.run_claim(100)
        self.assertEqual(claim_id, 900)
        self.assertEqual(value["title"], ORIGINAL_ISSUE["title"])
        self.assertEqual(value["admission"], {
            "id": 100,
            "sha256": admission.digest(admission.decode(
                self.admission_a, ADMISSION_REPO, ADMISSION_NUMBER)),
        })
        self.assertEqual(value["requirements"]["state"], "effective")
        frozen = issue_contract.frozen_issue(
            self.gh.issue, value, claim_id)
        self.assertEqual(frozen["_requirements"], value["requirements"])
        self.assertEqual(len(self.claims()), 1)
        self.assertEqual(self.load_claim(claim_id, checksum)[0], value)

    def test_duplicate_admission_is_idempotent(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a]
        first = self.run_claim(100)
        second = self.run_claim(100)
        self.assertEqual(first, second)
        self.assertEqual(len(self.claims()), 1)

    def test_issue_edit_during_active_implementation_keeps_frozen_contract(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a]
        first = self.run_claim(100)
        self.gh.issue = AMENDED_ISSUE
        second = self.run_claim(100)
        self.assertEqual(first, second)
        self.assertEqual(second[2]["title"], ORIGINAL_ISSUE["title"])
        self.assertEqual(len(self.claims()), 1)

    def test_revision_or_review_reads_the_original_pr_bound_contract(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a]
        claim_id, checksum, value = self.run_claim(100)
        self.gh.issue = AMENDED_ISSUE
        body = (f"<!-- central-ai-generated-pr -->\n"
                f"<!-- central-ai-issue-claim id={claim_id} sha256={checksum} -->\n"
                f"Closes #{ADMISSION_NUMBER}")
        marker = issue_contract.marker_from_pr(body)
        self.assertEqual(marker, (claim_id, checksum))
        frozen, _ = self.load_claim(*marker)
        self.assertEqual(frozen, value)
        self.assertEqual(frozen["title"], ORIGINAL_ISSUE["title"])

    def test_504_incident_fresh_admission_after_release_creates_new_contract(self):
        self.incident()
        claim_id, checksum, value = self.run_claim_compat(200)
        self.assertNotEqual(claim_id, self.legacy["id"])
        self.assertEqual(value["title"], AMENDED_ISSUE["title"])
        self.assertEqual(value["admission"]["id"], 200)
        self.assertEqual(len(self.claims()), 2)
        self.assertEqual(self.load_claim(claim_id, checksum)[0], value)

    def run_claim_at_subprocess_boundary(self, branch_error):
        """Exercise real api()/pages(), including check_output's stderr semantics."""
        check_output = subprocess.check_output

        def gh_command(args, **kwargs):
            self.assertEqual(args[:2], ["gh", "api"])
            if args[2:4] == ["--paginate", "--slurp"]:
                return json.dumps(self.gh.pages(args[4])).encode()
            path = args[2]
            if path == f"repos/{ADMISSION_REPO}/branches/ai/issue-{ADMISSION_NUMBER}":
                # Use a real child process to emit the gh diagnostic. Without
                # stderr=PIPE, CalledProcessError.stderr really is None.
                return check_output(
                    [sys.executable, "-c",
                     "import sys; print(sys.argv[1], file=sys.stderr); sys.exit(1)",
                     branch_error],
                    **kwargs)
            return json.dumps(self.gh.api(path, *args[3:])).encode()

        with patch.object(subprocess, "check_output", side_effect=gh_command):
            return issue_contract.claim(
                ADMISSION_REPO, ADMISSION_NUMBER, "r0w4n", "admitted", 200,
                now=NOW)

    def test_deleted_branch_404_creates_replacement_via_real_api_wrapper(self):
        self.incident()
        claim_id, checksum, value = self.run_claim_at_subprocess_boundary(
            "gh: Not Found (HTTP 404)")
        self.assertNotEqual(claim_id, self.legacy["id"])
        self.assertEqual(value["body"], AMENDED_ISSUE["body"])
        self.assertEqual(value["admission"]["id"], 200)
        self.assertEqual(len(self.claims()), 2)
        self.assertEqual(self.load_claim(claim_id, checksum)[0], value)

    def test_other_branch_lookup_failures_do_not_retire_contract(self):
        for detail in ("gh: Forbidden (HTTP 403)",
                       "gh: Internal Server Error (HTTP 500)",
                       "gh: connection timed out"):
            with self.subTest(detail=detail):
                self.incident()
                with self.assertRaises(subprocess.CalledProcessError):
                    self.run_claim_at_subprocess_boundary(detail)
                self.assertEqual(len(self.claims()), 1)
                self.assertEqual(self.gh.next_id, 900)

    def test_replacement_pr_references_the_new_contract(self):
        self.incident()
        claim_id, checksum, value = self.run_claim_compat(200)
        body = (f"<!-- central-ai-generated-pr -->\n"
                f"<!-- central-ai-issue-claim id={claim_id} sha256={checksum} -->\n"
                f"Closes #{ADMISSION_NUMBER}")
        self.assertEqual(issue_contract.marker_from_pr(body), (claim_id, checksum))
        self.assertEqual(self.load_claim(claim_id, checksum)[0], value)
        self.assertEqual(value["admission"]["id"], 200)

    def test_historical_pr_still_reads_its_original_contract(self):
        self.incident()
        old_value, old_checksum = issue_contract.decode(
            self.legacy, ADMISSION_REPO, ADMISSION_NUMBER)
        self.run_claim_compat(200)
        historical, _ = self.load_claim(self.legacy["id"], old_checksum)
        self.assertEqual(historical, old_value)
        self.assertEqual(historical["title"], ORIGINAL_ISSUE["title"])
        self.assertNotIn("admission", historical)

    def test_unreleased_admission_keeps_its_active_contract(self):
        self.gh.comments = [self.admission_a, self.legacy, self.admission_b]
        with self.assertRaisesRegex(ValueError, "active issue claim"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_expired_but_unreleased_admission_keeps_its_contract(self):
        expired = admission_comment(
            102, ORIGINAL_ISSUE, NOW - timedelta(hours=4))
        old = contract_comment(
            303, ORIGINAL_ISSUE, NOW - timedelta(hours=3, minutes=59))
        self.gh.comments = [expired, old, self.admission_b]
        with self.assertRaisesRegex(ValueError, "active issue claim"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_released_admission_cannot_create_a_new_contract(self):
        self.gh.comments = [self.admission_a, self.legacy, self.release_a,
                            self.admission_b,
                            release_comment(152, 200, NOW - timedelta(minutes=1))]
        with self.assertRaisesRegex(ValueError, "Admission was released"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_edited_admission_cannot_replace_a_contract(self):
        edited = admission_comment(
            204, AMENDED_ISSUE, NOW - timedelta(minutes=3), edited=True)
        self.gh.comments = [self.admission_a, self.legacy,
                            self.release_a, edited]
        with self.assertRaisesRegex(ValueError, "edited"):
            self.run_claim(204)
        self.assertEqual(len(self.claims()), 1)

    def test_conflicting_branch_blocks_replacement(self):
        self.incident()
        self.gh.branch_exists = True
        with self.assertRaisesRegex(ValueError, "active issue claim"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_open_pull_request_blocks_replacement(self):
        self.incident()
        self.gh.open_prs = [{"number": 524, "head": {"ref": "ai/issue-504"}}]
        with self.assertRaisesRegex(ValueError, "active issue claim"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_forged_release_receipt_does_not_retire_the_contract(self):
        for receipt in (
                release_comment(151, 100, NOW - timedelta(minutes=9), author=OWNER),
                release_comment(152, 100, NOW - timedelta(minutes=8), edited=True)):
            with self.subTest(receipt=receipt["id"]):
                self.gh.comments = [self.admission_a, self.legacy,
                                    receipt, self.admission_b]
                with self.assertRaisesRegex(ValueError, "active issue claim"):
                    self.run_claim(200)
                self.assertEqual(len(self.claims()), 1)

    def test_stale_admission_cannot_replace_a_contract(self):
        stale = admission_comment(
            202, AMENDED_ISSUE, NOW - timedelta(hours=4))
        self.gh.comments = [self.admission_a, self.legacy,
                            self.release_a, stale]
        with self.assertRaisesRegex(ValueError, "not current"):
            self.run_claim(202)
        self.assertEqual(len(self.claims()), 1)

    def test_unauthorised_admission_cannot_replace_a_contract(self):
        forged = admission_comment(
            203, AMENDED_ISSUE, NOW - timedelta(minutes=3), author=OWNER)
        self.gh.comments = [self.admission_a, self.legacy,
                            self.release_a, forged]
        with self.assertRaisesRegex(ValueError, "automation identity"):
            self.run_claim(203)
        self.assertEqual(len(self.claims()), 1)

    def test_missing_admission_comment_fails_closed(self):
        self.incident()
        with self.assertRaisesRegex(ValueError, "Admission comment was not found"):
            self.run_claim(999)
        self.assertEqual(len(self.claims()), 1)

    def test_bound_claim_with_missing_admission_fails_closed(self):
        bound = contract_comment(
            301, ORIGINAL_ISSUE, NOW - timedelta(minutes=29),
            admission_identity={"id": 999, "sha256": "0" * 64})
        self.gh.comments = [bound, self.admission_b]
        with self.assertRaisesRegex(ValueError, "unknown admission"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_concurrent_claim_after_post_is_rejected(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a]

        def duplicate(comment):
            self.gh.comments.append(dict(comment, id=901))

        self.gh.post_hook = duplicate
        with self.assertRaisesRegex(ValueError, "Concurrent issue claim"):
            self.run_claim(100)

    def test_peer_claim_for_the_same_admission_is_reconciled(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a]
        identity = {"id": 100, "sha256": admission.digest(admission.decode(
            self.admission_a, ADMISSION_REPO, ADMISSION_NUMBER))}
        peer = contract_comment(
            901, ORIGINAL_ISSUE, NOW - timedelta(minutes=1),
            admission_identity=identity)
        reads = {"count": 0}

        def pages(path):
            reads["count"] += 1
            return [list([self.admission_a] if reads["count"] == 1
                         else [self.admission_a, peer])]

        with patch.object(issue_contract, "api", side_effect=self.gh.api), \
             patch.object(issue_contract, "pages", side_effect=pages):
            claim_id, _, value = issue_contract.claim(
                ADMISSION_REPO, ADMISSION_NUMBER, "r0w4n", "admitted", 100, now=NOW)
        self.assertEqual(claim_id, peer["id"])
        self.assertEqual(value["admission"], identity)
        self.assertEqual(self.gh.next_id, 900)

    def test_second_active_admission_cannot_create_a_competing_contract(self):
        self.incident()
        self.gh.comments.append(self.admission_c)
        first = self.run_claim(200)
        with self.assertRaisesRegex(ValueError, "active issue claim"):
            self.run_claim(201)
        self.assertEqual(len(self.claims()), 2)
        self.assertEqual(self.claims()[-1]["id"], first[0])

    def test_admission_identity_is_only_valid_for_an_admitted_trigger(self):
        with self.assertRaisesRegex(ValueError, "requires an admission comment ID"):
            self.run_claim(None, trigger="admitted")
        with self.assertRaisesRegex(ValueError, "requires an admitted trigger"):
            self.run_claim(100, trigger="labeled")

    def test_legacy_claim_is_reused_for_its_same_active_admission(self):
        self.gh.issue = ORIGINAL_ISSUE
        self.gh.comments = [self.admission_a, self.legacy]
        claim_id, _, value = self.run_claim_compat(100)
        self.assertEqual(claim_id, self.legacy["id"])
        self.assertEqual(value["title"], ORIGINAL_ISSUE["title"])
        self.assertEqual(len(self.claims()), 1)

    def test_ambiguous_legacy_claim_fails_closed(self):
        second_admission = admission_comment(
            101, ORIGINAL_ISSUE, NOW - timedelta(minutes=30, seconds=-30))
        self.gh.comments = [
            self.admission_a, second_admission, self.legacy,
            release_comment(150, 100, NOW - timedelta(minutes=10)),
            release_comment(151, 101, NOW - timedelta(minutes=9)),
            self.admission_b,
        ]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_verified_disposition_allows_fresh_claim_on_preserved_pr(self):
        head = "c" * 40
        old, old_identity = self.bound_old_claim()
        self.preserved_pr(head)
        self.gh.comments = [self.admission_a, old, self.disposition(400, head)]
        with self.assertRaisesRegex(ValueError, "Admission was released"):
            self.verify_publication(old["id"], old_identity)
        self.gh.comments.append(self.admission_b)
        claim_id, checksum, value = self.run_claim(200)
        self.assertEqual(value["title"], AMENDED_ISSUE["title"])
        self.assertEqual(value["admission"]["id"], 200)
        self.assertEqual(len(self.claims()), 2)
        # The preserved ref and head remain untouched.
        self.assertTrue(self.gh.branch_exists)
        self.assertEqual(self.gh.open_prs[0]["head"]["sha"], head)
        self.assertEqual(self.verify_publication(claim_id, checksum)[0], value)
        with self.assertRaisesRegex(ValueError, "released|superseded"):
            self.verify_publication(old["id"], old_identity)

    def test_forged_or_mismatched_disposition_does_not_replace_preserved(self):
        head = "c" * 40
        old, _ = self.bound_old_claim()
        variants = {
            "foreign": self.disposition(400, head, author=OWNER),
            "edited": self.disposition(400, head, edited=True),
            "wrong-issue-url": self.disposition(
                400, head,
                issue_url=f"https://api.github.com/repos/{ADMISSION_REPO}/issues/99"),
            "wrong-marker-issue": self.disposition(400, head, marker_issue=99),
            "wrong-head": self.disposition(400, head, marker_head="d" * 40),
            "wrong-branch": self.disposition(400, head, branch="ai/issue-99"),
            "after-admission": self.disposition(
                400, head, created=NOW - timedelta(minutes=1)),
        }
        for name, witness in variants.items():
            with self.subTest(witness=name):
                self.preserved_pr(head)
                self.gh.next_id = 900
                self.gh.comments = [self.admission_a, old, witness, self.admission_b]
                with self.assertRaisesRegex(ValueError, "active issue claim"):
                    self.run_claim(200)
                self.assertEqual(len(self.claims()), 1)

    def test_trusted_branch_release_evidence_allows_resume(self):
        head = "d" * 40
        old, old_identity = self.bound_old_claim()
        self.gh.issue = AMENDED_ISSUE
        self.gh.branch_exists = True
        self.gh.branch_head = head
        self.gh.comments = [self.admission_a, old,
                            self.release_evidence(400, head), self.admission_b]
        claim_id, checksum, value = self.run_claim(200)
        self.assertEqual(value["admission"]["id"], 200)
        self.assertEqual(len(self.claims()), 2)
        self.assertEqual(self.verify_publication(claim_id, checksum)[0], value)
        with self.assertRaisesRegex(ValueError, "released|superseded"):
            self.verify_publication(old["id"], old_identity)
        for name, witness in {
                "foreign": self.release_evidence(400, head, author=OWNER),
                "edited": self.release_evidence(400, head, edited=True),
                "wrong-head": self.release_evidence(400, head, marker_head="e" * 40),
                "wrong-issue": self.release_evidence(400, head, marker_issue=99),
                "wrong-branch": self.release_evidence(400, head, branch="ai/issue-99"),
        }.items():
            with self.subTest(witness=name):
                self.gh.comments = [self.admission_a, old, witness, self.admission_b]
                with self.assertRaisesRegex(ValueError, "active issue claim"):
                    self.run_claim(200)

    def test_legacy_claim_without_admission_evidence_is_preserved(self):
        old = contract_comment(302, ORIGINAL_ISSUE, NOW - timedelta(hours=5))
        self.gh.comments = [self.admission_a, old, self.release_a,
                            self.admission_b]
        with self.assertRaisesRegex(ValueError, "active issue claim"):
            self.run_claim(200)
        self.assertEqual(len(self.claims()), 1)

    def test_legacy_claim_remains_readable(self):
        self.gh.comments = [self.legacy]
        value, checksum = issue_contract.decode(
            self.legacy, ADMISSION_REPO, ADMISSION_NUMBER)
        self.assertEqual(self.load_claim(self.legacy["id"], checksum)[0], value)


if __name__ == "__main__":
    unittest.main()
