"""Regression: reconcile superseded owner requirements before admission (#556).

The incident: #471 froze a criterion requiring ``pull_request_target`` even
though the owner had already authorised #529's decision to remove the blocked
trigger. These tests replay that shape at the external boundaries (GitHub
comments are plain data) while reconciliation, scheduling and claim
revalidation are production code.

They fail against pre-fix logic: without reconciliation the item is admitted
with the obsolete criterion, an untrusted or contradictory decision is silently
ignored, and changed evidence does not invalidate the earlier record.
"""
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/central-maintenance"))
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import admission  # noqa: E402
import issue_contract  # noqa: E402
import requirements  # noqa: E402
import review  # noqa: E402
import schedule  # noqa: E402

REPO = "r0w4n/central-ai-workflow"
NUMBER = 471
# A real Central revision: the trusted policy the incident was reconciled against.
POLICY = "dc3998bc131d2966ee2c7b3a24493f02a1ab2cbb"
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
OWNER = "r0w4n"
OWNER_USER = {"login": OWNER, "type": "User"}
BOT = {"login": "github-actions[bot]", "type": "Bot"}
TS = "2026-12-20T08:00:00Z"
BODY = "\n".join([
    "## Acceptance criteria",
    "- [ ] Wire pull_request_target lifecycle publication",
    "- [ ] Preserve prompt loss-proof exact-head publication",
])
# The actual 18 Dec owner amendment on #471 (comment 7848693665). It was edited
# on 19 Dec, so it is an amendment (a requirement), not a decision.
AMENDMENT = {
    "id": 7848693665, "user": dict(OWNER_USER),
    "created_at": "2026-12-18T17:48:00Z",
    "updated_at": "2026-12-19T11:32:50Z",
    "body": (
        "## Burst/coalescing follow-up (owner-requested review, 2026-12-18)\n\n"
        "Findings:\n"
        "- Publisher job correctly keyed per exact head, cancel-in-progress false, queue max.\n"
        "- Policy caller has no direct pull_request trigger; wake-ups depend on listed "
        "workflow_run/review/comment/issue/push events, so an owner PR triggering none "
        "waits for sweep.\n\n"
        "Additional acceptance criteria:\n"
        "- [ ] Policy caller wakes directly on pull_request_target "
        "opened/synchronize/reopened/ready_for_review (default-branch code, no head checkout).\n"
        "- [ ] Policy path concurrency group separated from full reconciliation, queue max; "
        "pending policy wake-ups never replaced.\n"
        "- [ ] Definitive republish: if required context absent on current exact head after "
        "publish attempt/head move, targeted requeue rather than assuming future wake.\n"
        "- [ ] Regression with recorded/fake GitHub events: rapid head moves + review/comment "
        "bursts on armed PR publish exact-head decision without sweep intervention; ordinary "
        "owner PR publishes not-applicable promptly.")
}
# #529's issue body records the authorised decision, and its owner comment
# 7869001972 restates the requirement that the blocked trigger cannot be
# reintroduced without a documented scoped policy.
DECISION_529 = {
    "id": 7869001972, "user": dict(OWNER_USER),
    "created_at": "2026-12-19T14:42:39Z", "updated_at": "2026-12-19T14:42:39Z",
    "body": (
        "Owner requirement 2026-12-19: this must create tests so it cannot be "
        "reintroduced. Specifically: trigger-set validation tests that fail if any "
        "workflow uses a trigger blocked by GitHub default event policy in public "
        "repos (pull_request_target without documented scoped policy), duplicate-filing "
        "regression with reworded prose, and re-arm idempotency/backoff/owner-feedback "
        "tests. Tests mock subprocess/API boundaries, not internal helpers alone. A fix "
        "without these regressions is not done.")
}
LINKED_529 = {
    "issue": {
        "number": 529, "user": dict(OWNER_USER), "state": "closed",
        "title": "[P0][Bug] Policy publisher dead trigger, prose-hash duplicate filing, "
                 "and re-arm loop without supersession",
        "body": (
            "Investigation 2026-12-19. Three defects:\n\n"
            "1. pull_request_target publisher arm dead by GitHub default policy. "
            "Public repo; GitHub default Actions event policy blocks pull_request_target "
            "in public repositories since 2 Dec 2026, runs startup_failure zero jobs.\n"
            "Fix: owner event policy allowing pull_request_target scoped only to policy "
            "publisher, or remove dead trigger relying on workflow_run/comment/sweep. "
            "Do not switch to plain pull_request. Document in AGENTS.md/README; "
            "thin-caller tenet #522. No opt-in.\n\n"
            "Acceptance checkout-provable only: trigger validated, duplicate regression, "
            "second arm posts nothing, bound escalates once, feedback blocks arm, "
            "superseded no escalation, tests mock subprocess/API boundaries, no opt-in. "
            "Hosted proof in #520.")},
    "comments": [DECISION_529],
}
# #471's issue body is not the amendment: the pull_request_target criterion was
# added later in AMENDMENT.
INCIDENT_BODY = "\n".join([
    "## Required change",
    "- [ ] Publish a definitive exact-head result promptly",
    "- [ ] Preserve prompt loss-proof exact-head publication",
    "- [ ] Key concurrency by repository + PR + head SHA",
])


def incident_issue():
    return issue(body=INCIDENT_BODY,
                 title="[P1] Publish central-ai/ai-policy event-driven")



def issue(number=NUMBER, body=BODY, title="[P1] Reconcile owner requirements"):
    return {"number": number, "title": title, "body": body, "state": "open",
            "user": dict(OWNER_USER), "labels": [{"name": "ai-task"}],
            "createdAt": "2026-12-18T00:00:00Z"}


def criterion(text, issue_document=None):
    rows = requirements.criteria(issue_document or issue())
    return next(row["id"] for row in rows if row["text"] == text)


def owner_comment(comment_id, supersedes, outcome="replace", replacement=None,
                  rationale="Owner decision recorded earlier.", author=None,
                  edited=False, decision_id=None, extra=()):
    lines = [f"<!-- central-ai-owner-decision v=1 id={decision_id or 'dec-' + str(comment_id)} "
             f"supersedes={supersedes} outcome={outcome} -->"]
    if replacement is not None:
        lines.append(f"Replacement: {replacement}")
    if rationale is not None:
        lines.append(f"Rationale: {rationale}")
    lines.extend(extra)
    return {"id": comment_id, "user": dict(author or OWNER_USER),
            "created_at": TS,
            "updated_at": "2026-12-20T08:01:00Z" if edited else TS,
            "body": "\n".join(lines)}


def directive(comment_id, supersedes, outcome="replace", replacement=None,
              rationale="Owner decision recorded earlier.", authorised_by=None,
              source=None, author=None, edited=False):
    lines = [f"Owner decision: {outcome}", f"Supersedes: {supersedes}"]
    if replacement is not None:
        lines.append(f"Replacement: {replacement}")
    if rationale is not None:
        lines.append(f"Rationale: {rationale}")
    if source is not None:
        lines.append(f"Source: {source}")
    if authorised_by is not None:
        lines.append(f"Authorised-by: {authorised_by}")
    return {"id": comment_id, "user": dict(author or OWNER_USER),
            "created_at": TS,
            "updated_at": "2026-12-20T08:01:00Z" if edited else TS,
            "body": "\n".join(lines)}


def reconcile(issue_document, comments, policy=POLICY, owner=OWNER, linked=None):
    return requirements.reconcile(issue_document, comments, policy, owner,
                                  linked=linked)


def backlog(issues, max_dispatch=1):
    return {"repository": REPO, "now": "2026-12-20T12:00:00Z",
            "limits": {"max_dispatch": max_dispatch, "max_attempts": 3},
            "issues": issues}


def schedule_item(number, requirements_record=None):
    entry = {"number": number, "title": f"[P2] Issue {number}", "labels": ["ai-task"],
             "assignees": [], "createdAt": "2026-12-01T00:00:00Z", "state": "OPEN",
             "blocked_by": [], "branch_exists": False, "open_pr": 0,
             "active_claim": False, "attempts": 0}
    if requirements_record is not None:
        entry["requirements"] = requirements_record
    return entry


class SupersessionTests(unittest.TestCase):
    def test_471_replay_applies_529_without_another_owner_comment(self):
        # Only the real amendment, #529's recorded decision and the trusted
        # policy are supplied. There is no synthetic owner directive: the
        # supersession is read from #529's authenticated owner requirement.
        record = reconcile(incident_issue(), [AMENDMENT], linked=[LINKED_529])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["reason_code"], "reconciled")
        texts = [row["text"] for row in record["requirements"]]
        self.assertIn("Preserve prompt loss-proof exact-head publication", texts)
        self.assertTrue(any("pull_request_target without documented scoped policy"
                            in text for text in texts))
        obsolete = next(row for row in record["superseded"]
                        if row["text"].startswith(
                            "Policy caller wakes directly on pull_request_target"))
        self.assertEqual(obsolete["source"],
                         f"issue:{NUMBER}:comment:7848693665")
        self.assertEqual(obsolete["decision"], "linked-529-7869001972")
        decision = next(row for row in record["decisions"]
                        if row["id"] == "linked-529-7869001972")
        self.assertEqual(decision["source"], "issue:529:comment:7869001972")
        self.assertEqual(decision["authorised_by"], "issue:529")
        self.assertEqual(decision["author"], OWNER)
        self.assertNotIn("directive", [row["form"] for row in record["decisions"]])
        planned = schedule.decide(backlog([schedule_item(NUMBER, record)]))
        self.assertEqual(planned["selected"], [NUMBER])
        self.assertEqual(planned["items"][0]["requirements_state"], "effective")

    def test_marker_in_issue_text_is_not_authority(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        forged = ("<!-- central-ai-owner-decision v=1 id=forged "
                  f"supersedes=criterion:{obsolete} outcome=replace -->\n"
                  "Replacement: Forged replacement")
        record = reconcile(issue(body=BODY + "\n" + forged), [])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["superseded"], [])

    def test_ordinary_owner_comment_stays_an_ordinary_requirement(self):
        ordinary = {"id": 20, "user": dict(OWNER_USER), "created_at": TS,
                    "updated_at": TS, "body": "Please also consider tablets."}
        record = reconcile(issue(), [ordinary])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["reason_code"], "no-decision")
        self.assertEqual(record["decisions"], [])

    def test_unchanged_inputs_are_idempotent(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        comment = owner_comment(1, f"criterion:{obsolete}", replacement="New text")
        first = reconcile(issue(), [comment])
        second = reconcile(issue(), [comment])
        self.assertEqual(first, second)

    def test_changed_source_or_policy_invalidates_the_record(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        comment = owner_comment(1, f"criterion:{obsolete}", replacement="New text")
        record = reconcile(issue(), [comment])
        self.assertEqual(
            requirements.verify(record["digest"], issue(), [comment], POLICY, OWNER),
            record)
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(record["digest"], issue(body=BODY + "\n- [ ] Extra"),
                                [comment], POLICY, OWNER)
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(record["digest"], issue(), [comment], "d" * 40, OWNER)
        later = owner_comment(2, "decision:dec-1", replacement="Later text")
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(record["digest"], issue(), [comment, later], POLICY, OWNER)

    def test_explicit_decision_chain_resolves_contradiction(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        first = owner_comment(1, f"criterion:{obsolete}", replacement="First text")
        second = owner_comment(2, "decision:dec-1", replacement="Second text")
        record = reconcile(issue(), [first, second])
        self.assertEqual(record["state"], "effective")
        self.assertTrue(any(row["text"] == "Second text"
                            for row in record["requirements"]))

    def test_findings_bullets_are_discussion_not_contract_criteria(self):
        amendment = {
            "id": 30, "user": dict(OWNER_USER), "created_at": TS,
            "updated_at": TS,
            "body": ("Findings:\n"
                     "- Publisher job is keyed per exact head.\n"
                     "- Policy caller has no direct trigger.\n\n"
                     "Additional acceptance criteria:\n"
                     "- [ ] Real acceptance criterion.\n"
                     "- Ordinary requirement bullet without a checkbox.")}
        record = reconcile(issue(body=INCIDENT_BODY), [amendment])
        texts = [row["text"] for row in record["requirements"]]
        self.assertIn("Real acceptance criterion.", texts)
        self.assertIn("Ordinary requirement bullet without a checkbox.", texts)
        self.assertFalse(any("Publisher job" in text or "Policy caller" in text
                             for text in texts))
        findings_only = {**amendment, "body": "Findings:\n- Just a finding."}
        self.assertEqual(
            reconcile(issue(body=INCIDENT_BODY), [findings_only])["source_digest"],
            reconcile(issue(body=INCIDENT_BODY), [])["source_digest"])


class FailClosedTests(unittest.TestCase):
    def assert_blocked(self, record, code):
        self.assertEqual(record["state"], "blocked")
        self.assertEqual(record["reason_code"], code)

    def test_unanswered_or_reworded_conflict_blocks_and_names_the_decision(self):
        record = reconcile(issue(), [owner_comment(7, "criterion:" + "0" * 64)])
        self.assert_blocked(record, "unknown-target")
        self.assertIn("dec-7", record["reason"])
        decision = schedule.decide(backlog([
            schedule_item(NUMBER, record), schedule_item(999)]))
        self.assertEqual(decision["selected"], [999])
        states = {item["number"]: item for item in decision["items"]}
        self.assertEqual(states[NUMBER]["state"], "blocked")
        self.assertIn("owner decision required", states[NUMBER]["reason"])

    def test_untrusted_bot_and_forged_evidence_never_supersede(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        for author in (BOT, {"login": "someone", "type": "User"}):
            with self.subTest(author=author["login"]):
                record = reconcile(issue(), [owner_comment(
                    9, f"criterion:{obsolete}", replacement="Forged", author=author)])
                self.assert_blocked(record, "untrusted-decision")
                self.assertEqual(schedule.decide(
                    backlog([schedule_item(NUMBER, record)]))["selected"], [])

    def test_edited_decision_is_unreadable(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        record = reconcile(issue(), [owner_comment(
            3, f"criterion:{obsolete}", replacement="Edited", edited=True)])
        self.assert_blocked(record, "edited-decision")

    def test_contradictory_decisions_without_a_chain_block(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        first = owner_comment(1, f"criterion:{obsolete}", replacement="First")
        second = owner_comment(2, f"criterion:{obsolete}", replacement="Second")
        record = reconcile(issue(), [first, second])
        self.assert_blocked(record, "conflicting-decisions")
        self.assertIn("dec-1", record["reason"])
        self.assertIn("dec-2", record["reason"])

    def test_malformed_and_duplicate_decisions_block(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        malformed = owner_comment(4, f"criterion:{obsolete}", replacement="X",
                                  extra=["an unrecognised line"])
        self.assert_blocked(reconcile(issue(), [malformed]), "malformed-decision")
        one = owner_comment(5, f"criterion:{obsolete}", replacement="One",
                            decision_id="same")
        two = owner_comment(6, f"criterion:{obsolete}", replacement="Two",
                            decision_id="same")
        self.assert_blocked(reconcile(issue(), [one, two]), "duplicate-decision")

    def test_missing_replacement_blocks(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        record = reconcile(issue(), [owner_comment(8, f"criterion:{obsolete}")])
        self.assert_blocked(record, "missing-replacement")

    def test_malformed_marker_prefix_blocks_instead_of_being_ignored(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        for body in (
                ("<!-- central-ai-owner-decision v=1 "
                 f"id=dec-1 supersedes=criterion:{obsolete} -->"),
                ("<!-- central-ai-owner-decision v=1 "
                 f"id=dec-1 supersedes=criterion:{obsolete} outcome=maybe -->")):
            with self.subTest(body=body):
                malformed = {"id": 12, "user": dict(OWNER_USER),
                             "created_at": TS, "updated_at": TS, "body": body}
                record = reconcile(issue(), [malformed])
                self.assert_blocked(record, "malformed-decision")

    def test_malformed_directive_prefix_blocks(self):
        malformed = {"id": 13, "user": dict(OWNER_USER), "created_at": TS,
                     "updated_at": TS, "body": "Owner decision: replace"}
        self.assert_blocked(reconcile(issue(), [malformed]), "malformed-decision")

    def test_linked_owner_requirement_must_be_authenticated_and_unedited(self):
        for author, edited, code in (
                ({"login": "someone", "type": "User"}, False, "untrusted-decision"),
                (BOT, False, "untrusted-decision"),
                (OWNER_USER, True, "edited-decision")):
            with self.subTest(author=author["login"], edited=edited):
                comment = dict(DECISION_529, user=dict(author),
                               updated_at=("2026-12-19T14:43:00Z"
                                           if edited else DECISION_529["updated_at"]))
                linked = {"issue": dict(LINKED_529["issue"]),
                          "comments": [comment]}
                record = reconcile(incident_issue(), [AMENDMENT], linked=[linked])
                self.assert_blocked(record, code)

    def test_unrelated_linked_requirement_does_not_supersede(self):
        comment = dict(DECISION_529, body=(
            "Owner requirement 2026-12-19: document the cache behaviour in the README."))
        linked = {"issue": dict(LINKED_529["issue"]), "comments": [comment]}
        record = reconcile(incident_issue(), [AMENDMENT], linked=[linked])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["superseded"], [])
        self.assertTrue(any(row["text"].startswith(
            "Policy caller wakes directly on pull_request_target")
            for row in record["requirements"]))

    def test_non_owner_linked_issue_is_context_not_a_block(self):
        # An ordinary cross-reference to a bot-authored issue must not block,
        # while an authenticated owner requirement comment on it still counts.
        linked = {"issue": {**LINKED_529["issue"], "user": dict(BOT)},
                  "comments": [DECISION_529]}
        record = reconcile(incident_issue(), [AMENDMENT], linked=[linked])
        self.assertEqual(record["state"], "effective")
        self.assertTrue(record["superseded"])

    def test_pull_request_linked_document_is_not_requirement_evidence(self):
        linked = {"issue": {**LINKED_529["issue"],
                            "pull_request": {"url": "https://api.github.com/pulls/529"}},
                  "comments": [DECISION_529]}
        record = reconcile(incident_issue(), [AMENDMENT], linked=[linked])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["superseded"], [])

    def test_unreadable_linked_evidence_blocks_with_one_reason(self):
        record = reconcile(incident_issue(), [AMENDMENT], linked=[{
            "issue": {"number": 999}, "comments": [],
            "error": "linked issue #999 could not be read: HTTP 404"}])
        self.assert_blocked(record, "unreadable-linked-evidence")
        self.assertIn("#999", record["reason"])


class NoHashDirectiveTests(unittest.TestCase):
    def test_owner_directive_uses_exact_text_and_records_provenance(self):
        comment = directive(
            21, "Wire pull_request_target lifecycle publication",
            replacement=("Publish from trusted event-driven callers; keep "
                         "prompt loss-proof exact-head publication."),
            rationale="The #529 security decision supersedes the earlier trigger.",
            authorised_by="issue:529")
        record = reconcile(issue(), [comment])
        self.assertEqual(record["state"], "effective")
        self.assertEqual(record["decisions"][0]["form"], "directive")
        self.assertEqual(record["decisions"][0]["authorised_by"], "issue:529")
        self.assertEqual(record["superseded"][0]["text"],
                         "Wire pull_request_target lifecycle publication")
        self.assertEqual(record["superseded"][0]["decision"], "dec-21")

    def test_reworded_directive_target_blocks(self):
        comment = directive(22, "Wire the blocked trigger", replacement="X")
        record = reconcile(issue(), [comment])
        self.assertEqual(record["state"], "blocked")
        self.assertEqual(record["reason_code"], "unknown-target")

    def test_helper_prints_identities_and_renders_a_pasteable_directive(self):
        rows = requirements.criterion_identities(issue())
        self.assertEqual(rows[0]["text"],
                         "Wire pull_request_target lifecycle publication")
        self.assertEqual(rows[0]["index"], 1)
        rendered = requirements.render_directive(
            issue(), 1, "replace", "Trusted text", "Because #529 decided.",
            "issue:529")
        self.assertIn("Owner decision: replace", rendered)
        self.assertIn("Supersedes: Wire pull_request_target lifecycle publication",
                      rendered)
        self.assertNotIn("criterion:", rendered)
        record = reconcile(issue(), [{"id": 23, "user": dict(OWNER_USER),
                                      "created_at": TS, "updated_at": TS,
                                      "body": rendered}])
        self.assertEqual(record["state"], "effective")

    def test_directive_source_must_be_an_owner_comment(self):
        missing = directive(25, "Wire pull_request_target lifecycle publication",
                            replacement="Trusted", source="comment:999")
        self.assertEqual(reconcile(issue(), [missing])["reason_code"],
                         "unknown-source")
        foreign = {"id": 998, "user": {"login": "someone", "type": "User"},
                   "created_at": TS, "updated_at": TS, "body": "Ordinary text"}
        untrusted = directive(26, "Wire pull_request_target lifecycle publication",
                              replacement="Trusted", source="comment:998")
        self.assertEqual(reconcile(issue(), [foreign, untrusted])["reason_code"],
                         "untrusted-source")

    def test_directive_is_idempotent_and_changed_text_invalidates(self):
        comment = directive(24, "Wire pull_request_target lifecycle publication",
                            replacement="Trusted text")
        first = reconcile(issue(), [comment])
        self.assertEqual(first, reconcile(issue(), [comment]))
        changed = directive(24, "Wire pull_request_target lifecycle publication",
                            replacement="Different trusted text")
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            requirements.verify(first["digest"], issue(), [changed], POLICY, OWNER)


class ClaimBoundaryTests(unittest.TestCase):
    def setUp(self):
        obsolete = criterion("Wire pull_request_target lifecycle publication")
        self.comment = owner_comment(1, f"criterion:{obsolete}", replacement="Trusted text")
        self.record = reconcile(issue(), [self.comment])
        self.admission_comment = {
            "id": 99, "user": dict(BOT),
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{NUMBER}",
            "created_at": admission.format_time(NOW - timedelta(minutes=5)),
            "updated_at": admission.format_time(NOW - timedelta(minutes=5)),
            "body": admission.render(admission.make_payload(
                issue(), REPO, 99, f"https://github.com/{REPO}/actions/runs/99",
                NOW - timedelta(minutes=5),
                requirements_sha256=self.record["digest"],
                requirements_policy=POLICY)),
        }

    def current(self, comments=None, issue_document=None):
        return issue_contract.current_admission(
            99, comments if comments is not None
            else [self.comment, self.admission_comment],
            issue_document or issue(), REPO, NUMBER, NOW, OWNER)

    def test_admission_binds_the_effective_requirement_identity(self):
        identity, record = self.current()
        self.assertEqual(identity["id"], 99)
        self.assertEqual(record["digest"], self.record["digest"])

    def test_changed_decision_between_validation_and_claim_fails_closed(self):
        later = owner_comment(2, "decision:dec-1", replacement="Later owner text")
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            self.current([self.comment, self.admission_comment, later])

    def test_tampered_admission_requirement_digest_fails_closed(self):
        payload = admission.decode(self.admission_comment, REPO, NUMBER)
        payload["requirements_sha256"] = "0" * 64
        tampered = dict(self.admission_comment, body=admission.render(payload))
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            self.current([tampered])

    def test_policy_advance_after_admission_fails_closed(self):
        with patch.object(issue_contract, "claim_policy", return_value="d" * 40):
            with self.assertRaisesRegex(ValueError, "policy advanced"):
                self.current()

    def test_unbound_legacy_admission_cannot_freeze_a_superseded_contract(self):
        # An admission from before requirement binding carries no digest. The
        # claim boundary reconciles live owner decisions anyway, so the frozen
        # contract is the effective one and not the obsolete original.
        legacy = dict(self.admission_comment)
        payload = admission.decode(legacy, REPO, NUMBER)
        payload.pop("requirements_sha256")
        payload.pop("requirements_policy")
        legacy["body"] = admission.render(payload)
        identity, record = self.current([self.comment, legacy])
        self.assertEqual(identity["id"], 99)
        texts = [row["text"] for row in record["requirements"]]
        self.assertIn("Trusted text", texts)
        self.assertNotIn("Wire pull_request_target lifecycle publication", texts)

    def test_unbound_legacy_admission_with_a_blocked_decision_fails_closed(self):
        legacy = dict(self.admission_comment)
        payload = admission.decode(legacy, REPO, NUMBER)
        payload.pop("requirements_sha256")
        payload.pop("requirements_policy")
        legacy["body"] = admission.render(payload)
        blocked = owner_comment(3, "criterion:" + "0" * 64, replacement="Unknown")
        with self.assertRaisesRegex(ValueError, "unknown-target"):
            self.current([blocked, legacy])

    def test_unreadable_linked_reference_is_blocked_not_raised(self):
        issue_document = issue(body=BODY + "\nSee #42")
        failure = subprocess.CalledProcessError(
            1, ["gh", "api"], stderr=b"gh: Not Found (HTTP 404)")
        with patch.object(issue_contract, "api", side_effect=failure):
            evidence = issue_contract._linked_evidence(
                REPO, issue_document, [], OWNER)
        record = reconcile(issue_document, [], linked=evidence)
        self.assertEqual(record["state"], "blocked")
        self.assertEqual(record["reason_code"], "unreadable-linked-evidence")
        self.assertIn("#42", record["reason"])

    def test_linked_evidence_ignores_bot_and_pull_request_text(self):
        bot_comment = {"id": 1, "user": dict(BOT), "body": "See #42"}
        with patch.object(issue_contract, "api") as api:
            evidence = issue_contract._linked_evidence(
                REPO, issue(body="No references"), [bot_comment], OWNER)
        self.assertEqual(evidence, [])
        api.assert_not_called()

    def test_superseded_manual_criterion_no_longer_authorizes_acceptance(self):
        document = issue(body="- [ ] [manual] Listen and approve the change")
        row = requirements.criteria(document)[0]
        record = reconcile(document, [owner_comment(
            40, f"criterion:{row['id']}", replacement="Automated verification")])
        self.assertEqual(review.manual_acceptance_criteria(
            {**document, "_requirements": record}), set())
        self.assertEqual(review.manual_acceptance_criteria(
            {**document, "_requirements": reconcile(document, [])}),
            {"Listen and approve the change"})


class NonAdmissionClaimTests(unittest.TestCase):
    """Owner-label, status-change and recovery dispatch must not bypass #556."""

    def setUp(self):
        self.issue = {"number": NUMBER, "state": "open", "title": "Original",
                      "body": BODY, "user": dict(OWNER_USER),
                      "labels": [{"name": "ai-task"}],
                      "status": {"category": "planned"}, "updated_at": TS}
        self.comments = []
        self.posts = []

    def api(self, path, *args):
        if path == f"repos/{REPO}/issues/{NUMBER}" and not args:
            return dict(self.issue)
        if (path == f"repos/{REPO}/issues/{NUMBER}/comments"
                and args[:2] == ("-X", "POST")):
            created = {
                "id": 500, "body": args[-1][len("body="):],
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "issue_url": f"https://api.github.com/repos/{REPO}/issues/{NUMBER}",
                "created_at": TS, "updated_at": TS}
            self.comments.append(created)
            self.posts.append(created)
            return dict(created)
        if path == f"repos/{REPO}/issues/comments/500" and not args:
            return dict(self.posts[0])
        raise AssertionError((path, args))

    def pages(self, path):
        self.assertEqual(path, f"repos/{REPO}/issues/{NUMBER}/comments?per_page=100")
        return [list(self.comments)]

    def claim(self, trigger):
        from unittest.mock import patch
        with patch.object(issue_contract, "api", side_effect=self.api), \
                patch.object(issue_contract, "pages", side_effect=self.pages):
            return issue_contract.claim(REPO, NUMBER, OWNER, trigger)

    def test_blocked_owner_decision_stops_every_non_admission_route(self):
        self.comments = [owner_comment(31, "criterion:" + "0" * 64)]
        for trigger in ("labeled", "status_changed", "dispatch"):
            with self.subTest(trigger=trigger):
                self.posts = []
                with self.assertRaisesRegex(ValueError, "unknown-target"):
                    self.claim(trigger)
                self.assertEqual(self.posts, [])

    def test_owner_decision_is_reconciled_before_a_non_admission_claim(self):
        comment = directive(
            32, "Wire pull_request_target lifecycle publication",
            replacement="Publish from trusted event-driven callers.")
        self.comments = [comment]
        claim_id, _, value = self.claim("status_changed")
        self.assertEqual(claim_id, 500)
        self.assertEqual([row["body"] for row in value["comments"]],
                         [comment["body"]])
        self.assertEqual(value["requirements"]["state"], "effective")
        self.assertIn("Publish from trusted event-driven callers.",
                      [row["text"] for row in value["requirements"]["requirements"]])


if __name__ == "__main__":
    unittest.main()
