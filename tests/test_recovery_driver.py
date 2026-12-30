"""Deterministic recovery classification and episode keying (#478).

Fixtures model the three live Rudiment stuck patterns, an owner hold, a clean
ready PR and a genuine owner-blocked decision, plus ambiguity and idempotency.
The OwnershipGate, DispatchLease, EpisodeRelease and predicate-parity classes
cover the #677 ownership regression: the driver never claims remediation on a
pull request Central does not own, a dispatched episode is a bounded lease,
and recorded claims on non-owned pull requests are released once.
"""
import copy
import json
import os
import re
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import assessments  # noqa: E402
import liveness  # noqa: E402
import recovery_driver as driver  # noqa: E402
import recovery_policy as policy  # noqa: E402
from recovery_policy import first  # noqa: E402
import watchdog  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
REPO = "r0w4n/Rudiment"
OWNER = "r0w4n"
AUTHOR = "central-ai-publisher[bot]"
HEAD, BASE = "a" * 40, "b" * 40
POLICY = "c" * 40
OTHER_POLICY = "e" * 40
REQUIRED = ["review-policy", "OpenCode AI task security regression tests"]


def at(minutes_ago=0):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def issue_url(number):
    return f"https://api.github.com/repos/{REPO}/issues/{number}"


def comment(body, cid, minutes_ago=10, login="github-actions[bot]", kind="Bot", number=42):
    stamp = at(minutes_ago)
    return {"id": cid, "body": body, "user": {"login": login, "type": kind},
            "issue_url": issue_url(number), "created_at": stamp, "updated_at": stamp,
            "html_url": f"https://github.com/{REPO}/pull/{number}#issuecomment-{cid}"}


def owner_comment(body, cid, number=42, minutes_ago=5):
    return comment(body, cid, minutes_ago, login=OWNER, kind="User", number=number)


def check(name, conclusion="success", status="completed", head=HEAD, minutes_ago=10):
    return {"name": name, "status": status, "conclusion": conclusion,
            "head_sha": head, "updated_at": at(minutes_ago),
            "html_url": f"https://github.com/{REPO}/actions/runs/1/job/2"}


def green_checks(head=HEAD, names=REQUIRED):
    return [check(name, head=head) for name in names]


def status(state="success", head=HEAD):
    return {"context": "central-ai/ai-policy", "state": state, "head_sha": head,
            "updated_at": at(10), "target_url": "https://example.test/policy"}


def pr(number=42, head=HEAD, base=BASE, draft=False, labels=(), mergeable=True,
       mergeable_state="clean", checks=None, statuses=None, auto_merge=None,
       reviews=(), runs=(), body=None, updated=10, **extra):
    return {
        "number": number, "state": "open", "merged": False, "draft": draft,
        "owner_draft_hold": False,
        "user": {"login": AUTHOR, "type": "Bot"},
        "body": body if body is not None else "<!-- central-ai-generated-pr -->",
        "labels": [{"name": name} for name in labels],
        "head": {"ref": f"ai/issue-{number}", "sha": head, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": base, "repo": {"full_name": REPO}},
        "mergeable": mergeable, "mergeable_state": mergeable_state,
        "auto_merge": auto_merge, "reviews": list(reviews), "runs": list(runs),
        "checks": green_checks(head) if checks is None else checks,
        "statuses": [status(head=head)] if statuses is None else statuses,
        "created_at": at(600), "updated_at": at(updated), "head_committed_at": at(updated),
        **extra,
    }


def observation(required=REQUIRED, owner=OWNER, repository=REPO):
    return {"repository": repository, "owner": owner, "automation_author": AUTHOR,
            "approved_base": "main", "required_checks": required,
            "policy_context": "central-ai/ai-policy", "now": at()}


def review_claim(cid, head=HEAD, base=BASE, verdict="changes_required", number=42):
    return comment(f"<!-- central-ai-advisory-review comment={cid} -->\n"
                   f"### Independent AI review: {verdict}\n"
                   f"Reviewed commit: `{head}` (base `{base}`).\n\n"
                   f"```text\nCoverage: a.py\n```", cid, number=number)


def passing_claim(cid=80, head=HEAD, base=BASE, merge="1", number=42):
    return comment(f"<!-- central-ai-advisory-review comment={cid} -->\n"
                   f"### Independent AI review: pass\n"
                   f"Reviewed commit: `{head}` (base `{base}`).\n\n"
                   f"```text\nCoverage: a.py\n```\n"
                   f"<!-- central-ai-review-ready head={head} base={base} round=1 "
                   f"digest={'d' * 64} merge={merge} -->", cid, number=number)


def finding(severity="high", path="a.py"):
    return {"severity": severity, "path": path, "line": 1, "evidence": "bad",
            "impact": "breaks delivery", "correction": "fix it"}


def evidence_receipt(obligation, result="passed", head=HEAD, base=BASE, run=31, cid=960):
    return comment(f"<!-- central-ai-verification-evidence obligation={obligation} "
                   f"scenario=handover-policy-pending result={result} head={head} "
                   f"base={base} run={run} -->", cid)


def assessment(head=HEAD, base=BASE, claim=80, policy=POLICY,
               statuses=(("unmet", ""),), verdict="changes_required",
               findings=(), chain_ready=False, cid=900, number=42,
               context="f" * 64):
    requirements = [
        {"requirement": f"Requirement {index}", "source": "issue #3",
         "status": status, "evidence": "a.py", "correction": correction}
        for index, (status, correction) in enumerate(statuses)
    ]
    obj = {"requirements": requirements, "findings": list(findings),
           "verdict": verdict, "coverage": ["a.py"], "limitations": []}
    body = assessments.record(obj, str(claim), head, base, context, policy,
                              "0" * 40, {"a.py": "1" * 40}, chain_ready=chain_ready)
    return comment(body, cid, number=number)


def remediation(number=42, head=HEAD, attempt=1, maximum=3, status="escalated",
                kind=None, identity=None, run=50174652867, cid=500, reason="",
                minutes_ago=10):
    marker = (f"<!-- central-ai-remediation pr={number} episode={head} "
              f"attempt={attempt} max={maximum} status={status} run={run} head={head}")
    if kind:
        marker += f" kind={kind} identity={identity or '0' * 64}"
    return comment(marker + " -->" + (f"\n{reason}" if reason else ""),
                   cid, minutes_ago=minutes_ago, number=number)


def paused(number=42, head=HEAD, cid=501):
    return comment(f"<!-- central-ai-remediation-paused pr={number} kind=ci "
                   f"identity=none head={head} reason=9a438a8b76c3195b -->",
                   cid, number=number)


# --- The three live Rudiment patterns -------------------------------------

R466_HEAD, R466_BASE = "1" * 40, "2" * 40
R352_HEAD, R352_BASE = "3" * 40, "4" * 40
R446_HEAD, R446_BASE = "5" * 40, "6" * 40


def rudiment_466(remediation_attempt=1):
    """Scope-rejected CI remediation with an assessment full of unmet criteria."""
    rows = [remediation(number=466, head=R466_HEAD, attempt=remediation_attempt,
                        maximum=3, status="escalated", cid=500)]
    rows.append(review_claim(600, head=R466_HEAD, base=R466_BASE, number=466))
    rows.append(assessment(head=R466_HEAD, base=R466_BASE, claim=600,
                           statuses=tuple(("unmet", f"Correct criterion {i}")
                                          for i in range(17)),
                           cid=901, number=466))
    checks = [check("Browser correctness and accessibility", "failure", head=R466_HEAD, minutes_ago=30),
              check("Code quality, unit tests, and build", head=R466_HEAD, minutes_ago=30)]
    return (pr(number=466, head=R466_HEAD, base=R466_BASE, draft=True, checks=checks),
            rows,
            observation(required=["Browser correctness and accessibility",
                                  "Code quality, unit tests, and build"]))


def rudiment_352(clarification=True):
    """Conflict remediation exhausted, with the owner clarification recorded."""
    rows = [comment(f"<!-- central-ai-chain-recovery-escalated head={R352_HEAD} "
                    f"base={R352_BASE} signature={'7' * 64} scope={'8' * 64} "
                    f"reason=signature -->", 400, number=352),
            remediation(number=352, head=R352_HEAD, attempt=3, maximum=3,
                        status="escalated", kind="conflict", identity="9" * 64,
                        cid=500)]
    rows.append(review_claim(600, head=R352_HEAD, base=R352_BASE, number=352))
    rows.append(assessment(head=R352_HEAD, base=R352_BASE, claim=600, cid=901,
                           statuses=(("owner_clarification_required", "Decide install scope"),),
                           verdict="changes_required", number=352))
    if clarification:
        rows.append(owner_comment(
            "Owner revision request: deliver issue #264 as written, resolving "
            "conflicts onto current main.", 950, number=352))
    rows.append(comment("<!-- central-ai-revision comment=951 status=failed run=50084841244 -->",
                        980, number=352))
    return pr(number=352, head=R352_HEAD, base=R352_BASE, draft=True,
              mergeable=False, mergeable_state="dirty", updated=60), rows, observation()


def rudiment_446():
    """Green checks and a stale paused remediation, but no review on this head."""
    rows = [remediation(number=446, head=R446_HEAD, attempt=1, maximum=3,
                        status="ready-for-review", cid=500),
            paused(number=446, head=R446_HEAD, cid=501)]
    rows.append(owner_comment("Recovery request: re-run the trusted review chain "
                              "on the exact current head.", 700, number=446))
    return pr(number=446, head=R446_HEAD, base=R446_BASE, draft=True,
              updated=120), rows, observation()


class Classification(unittest.TestCase):
    def classify(self, fixture, **kwargs):
        pull, rows, seen = fixture
        return driver.classify(pull, rows, seen, NOW, policy_revision=POLICY, **kwargs)

    def test_466_scope_rejected_remediation_is_redriven_not_absorbed(self):
        row = self.classify(rudiment_466())
        self.assertEqual(row["class"], "ci-remediation")
        self.assertTrue(row["dispatchable"])
        self.assertEqual(row["reason"], "ci-remediation-budget-remaining")
        self.assertEqual(row["transition"], "ci")

    def test_466_exhausted_scope_rejection_names_the_static_reason(self):
        pull, rows, seen = rudiment_466(remediation_attempt=3)
        # The production scope gate writes this static reason and does not put
        # the offending paths in the durable status; they stay in the job log.
        rows[0] = remediation(
            number=466, head=R466_HEAD, attempt=3, maximum=3,
            status="escalated", cid=500,
            reason="#### Diagnosis\n\n"
                   "Trusted scope validation rejected the candidate; no patch was "
                   "published. Inspect the scope gate log and file separate "
                   "follow-up work if needed.")
        row = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "escalated")
        self.assertIn("Trusted scope validation rejected the candidate", row["detail"])
        self.assertIn("Trusted scope validation rejected the candidate",
                      row["owner_decision"])

    def test_mechanism_rejection_ignores_check_names_and_agent_findings(self):
        row = {"body": "<!-- marker -->\n"
                       "#### Failing checks\n\n"
                       "- Merge blocked by branch protection\n\n"
                       "#### Diagnosis\n\n"
                       "Trusted scope validation rejected the candidate; no patch "
                       "was published.\n\n"
                       "#### Agent findings (no patch published)\n\n"
                       "The candidate was rejected for src/unrelated.py, which "
                       "violates the claimed scope.\n"}
        self.assertEqual(driver.mechanism_rejection(row),
                         "Trusted scope validation rejected the candidate; no patch "
                         "was published.")

    def test_mechanism_rejection_preserves_named_paths_beyond_the_old_cap(self):
        paths = [f"tests/e2e/adaptive-handoff-dense-{n:02d}.spec.ts"
                 for n in range(8)]
        line = ("Trusted scope validation rejected the candidate; no patch was "
                "published. Remediation would exceed issue/PR path scope: ["
                + ", ".join(paths) + "]")
        row = {"body": "<!-- marker -->\n"
                       "#### Diagnosis\n\n"
                       + line + "\n\n"
                       "#### Agent findings (no patch published)\n\n"
                       "Ignore: Trusted scope validation rejected by the agent.\n"}
        rejection = driver.mechanism_rejection(row)
        self.assertGreater(len(line), 300)
        self.assertEqual(rejection, line)
        for path in paths:
            self.assertIn(path, rejection)

    def test_352_recorded_clarification_creates_a_fresh_conflict_episode(self):
        blocked = self.classify(rudiment_352(clarification=False))
        self.assertEqual(blocked["class"], "escalated")
        self.assertFalse(blocked["dispatchable"])
        self.assertIn("conflict", blocked["owner_decision"])
        fresh = self.classify(rudiment_352(clarification=True))
        self.assertEqual(fresh["class"], "conflict-remediation")
        self.assertTrue(fresh["dispatchable"])
        self.assertEqual(fresh["reason"], "conflict-owner-input")
        self.assertNotEqual(blocked["episode"]["key"], fresh["episode"]["key"])

    def test_352_clarification_is_not_demanded_again(self):
        row = self.classify(rudiment_352(clarification=True))
        self.assertNotIn("clarification", row["owner_decision"].lower())
        self.assertEqual(row["class"], "conflict-remediation")

    def test_446_green_checks_with_missing_review_dispatches_review(self):
        row = self.classify(rudiment_446())
        self.assertEqual(row["class"], "review")
        self.assertTrue(row["dispatchable"])
        self.assertEqual(row["reason"], "review-missing")

    def test_held_ai_no_merge_is_a_deliberate_hold(self):
        pull = pr(labels=("ai-no-merge",))
        row = driver.classify(pull, [], observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "held")
        self.assertFalse(row["dispatchable"])
        self.assertEqual(row["hold"], "Owner merge hold (ai-no-merge label)")

    def test_clean_ready_pr_completes_and_unarmed_pr_hands_over(self):
        accepted = assessment(claim=80, context="d" * 64, statuses=(("met", ""),),
                              verdict="pass", chain_ready=True, cid=901)
        rows = [passing_claim(), accepted, comment(
            f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} base_ref=main "
            f"policy=pass review=pass manual=0 claim=80 -->", 950)]
        clean = pr(auto_merge={"enabled_by": "armer"}, checks=green_checks(),
                   statuses=[status()])
        row = driver.classify(clean, rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "clean-completion")
        self.assertTrue(row["dispatchable"])
        handover = driver.classify({**clean, "draft": True}, rows, observation(), NOW,
                                   policy_revision=POLICY)
        self.assertEqual(handover["class"], "handover")
        pending = driver.classify({**clean, "statuses": [status("pending")]}, rows,
                                  observation(), NOW, policy_revision=POLICY)
        self.assertEqual(pending["class"], "handover")
        self.assertEqual(pending["reason"], "handover-policy-pending")

    def test_passed_record_requires_a_current_validated_assessment(self):
        armed = comment(
            f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} base_ref=main "
            f"policy=pass review=pass manual=0 claim=80 -->", 950)
        clean = pr(auto_merge={"enabled_by": "armer"}, checks=green_checks(),
                   statuses=[status()])
        # A handover record without its assessment is never a passing dispatch.
        bare = driver.classify(clean, [passing_claim(), armed], observation(), NOW,
                               policy_revision=POLICY)
        self.assertEqual(bare["class"], "review")
        self.assertEqual(bare["reason"], "review-invalid-handover")
        # A stale-policy assessment re-opens exact-head review, not handover.
        stale = assessment(claim=80, context="d" * 64, statuses=(("met", ""),),
                           verdict="pass", chain_ready=True, cid=901, policy=OTHER_POLICY)
        old = driver.classify(clean, [passing_claim(), stale, armed], observation(), NOW,
                              policy_revision=POLICY)
        self.assertEqual(old["class"], "review")
        self.assertEqual(old["reason"], "review-stale-policy")
        # A recorded key is explicitly not dispatchable again.
        recorded = {row["episode"]["key"] for row in (bare, old)}
        repeated = driver.classify(clean, [passing_claim(), armed], observation(), NOW,
                                   policy_revision=POLICY, recorded=recorded)
        self.assertTrue(repeated["episode_recorded"])
        self.assertFalse(repeated["dispatchable"])

    def test_517_evidence_pending_waits_and_wakes_once(self):
        pull = pr()
        rows = [review_claim(600, verdict="incomplete"),
                assessment(claim=600, statuses=(("met", ""), ("unverified", "")),
                           verdict="incomplete", cid=901)]
        waiting = driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY)
        # A valid assessment with only hosted-evidence gaps is not a code
        # verdict: it must never dispatch a revision or an owner escalation.
        self.assertEqual(waiting["class"], "waiting")
        self.assertEqual(waiting["reason"], "review-awaiting-evidence")
        self.assertFalse(waiting["dispatchable"])
        info = driver.evidence_pending(rows, pull, claim="600")
        self.assertIsNotNone(info)
        obligation = comment(policy.verification_obligation(info, pull), 910)
        good = evidence_receipt(info["obligation"])
        # A previously escalated PR wakes on the fresh evidence instead of
        # staying absorbed by the old unknown-failure escalation.
        prior = comment(f"<!-- central-ai-chain-recovery-escalated head={HEAD} base={BASE} "
                        f"signature={'7' * 64} scope={'8' * 64} reason=signature -->", 400)
        woken = driver.classify(pull, rows + [prior, obligation, good], observation(), NOW,
                                policy_revision=POLICY)
        self.assertEqual(woken["class"], "review")
        self.assertEqual(woken["reason"], "review-evidence-received")
        self.assertTrue(woken["dispatchable"])
        again = driver.classify(pull, rows + [prior, obligation, good], observation(), NOW,
                                policy_revision=POLICY)
        self.assertEqual(woken["episode"]["key"], again["episode"]["key"])
        for bad in (evidence_receipt(info["obligation"], result="failed", cid=961),
                    evidence_receipt(info["obligation"], head="c" * 40, cid=962),
                    evidence_receipt("0" * 64, cid=963),
                    {**evidence_receipt(info["obligation"], cid=964),
                     "user": {"login": OWNER, "type": "User"}}):
            row = driver.classify(pull, rows + [obligation, bad], observation(), NOW,
                                  policy_revision=POLICY)
            self.assertEqual(row["class"], "waiting")
            self.assertEqual(row["reason"], "review-awaiting-evidence")

    def test_genuinely_owner_blocked_is_an_explicit_named_decision(self):
        rows = [review_claim(600),
                assessment(claim=600, cid=901,
                           statuses=(("owner_clarification_required",
                                      "Choose whether offline mode is in scope"),))]
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "escalated")
        self.assertFalse(row["dispatchable"])
        self.assertIn("Choose whether offline mode is in scope", row["owner_decision"])

    def test_554_owner_answer_requests_reassessment_not_a_coding_revision(self):
        # The accepted assessment has no blocking findings or criteria, only an
        # outstanding owner clarification. The owner's answer is new requirement
        # context: request one fresh independent review on the same head instead
        # of an automatic revision that churns the head.
        rows = [review_claim(600),
                assessment(claim=600, cid=901, verdict="incomplete",
                           statuses=(("owner_clarification_required",
                                      "Is the existing security decision acceptable?"),))]
        question = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(question["class"], "escalated")
        answer = owner_comment(
            "Yes. Keep the existing security and merge gates; they still satisfy #529.",
            950)
        row = driver.classify(pr(), rows + [answer], observation(), NOW,
                              policy_revision=POLICY)
        self.assertEqual(row["class"], "review")
        self.assertEqual(row["reason"], "review-clarification-reassessment")
        self.assertTrue(row["dispatchable"])
        # The same material inputs stay a no-op instead of dispatching twice.
        again = driver.classify(pr(), rows + [answer], observation(), NOW,
                                policy_revision=POLICY, recorded={row["episode"]["key"]})
        self.assertTrue(again["episode_recorded"])
        self.assertFalse(again["dispatchable"])

    def test_554_clarification_with_objective_blockers_still_revises(self):
        # Mixed feedback keeps the genuine requested change: a blocking finding
        # or unmet criterion invokes the bounded revision, never a review-only
        # disposition.
        for extra in ({"statuses": (("owner_clarification_required", "Scope?"),
                                    ("unmet", "Fix the regression"))},
                      {"statuses": (("owner_clarification_required", "Scope?"),),
                       "findings": (finding(),)}):
            with self.subTest(extra=extra):
                rows = [review_claim(600),
                        assessment(claim=600, cid=901,
                                   verdict="changes_required", **extra)]
                answer = owner_comment("Keep the old scope but address the failure.", 950)
                row = driver.classify(pr(), rows + [answer], observation(), NOW,
                                      policy_revision=POLICY)
                self.assertEqual(row["class"], "revision")
                self.assertTrue(row["dispatchable"])
                self.assertEqual(row["reason"], "revision-clarification")

    def test_554_explicit_commands_choose_the_matching_mechanism(self):
        rows = [review_claim(600),
                assessment(claim=600, cid=901, verdict="incomplete",
                           statuses=(("owner_clarification_required", "Scope?"),))]
        review = driver.classify(pr(), rows + [owner_comment("/ai review", 950)],
                                 observation(), NOW, policy_revision=POLICY)
        self.assertEqual(review["class"], "review")
        self.assertEqual(review["reason"], "review-clarification-reassessment")
        revise = driver.classify(pr(), rows + [owner_comment("/ai revise apply #529", 950)],
                                 observation(), NOW, policy_revision=POLICY)
        self.assertEqual(revise["class"], "revision")
        # An unknown or malformed command never silently clears the question.
        unknown = driver.classify(pr(), rows + [owner_comment("/ai assist", 950)],
                                  observation(), NOW, policy_revision=POLICY)
        self.assertEqual(unknown["class"], "escalated")
        self.assertFalse(unknown["dispatchable"])
        # A genuine owner hold still wins over either command.
        held = driver.classify(pr(labels=("ai-no-merge",)),
                               rows + [owner_comment("/ai review", 950)],
                               observation(), NOW, policy_revision=POLICY)
        self.assertEqual(held["class"], "held")
        self.assertFalse(held["dispatchable"])

    def test_554_malformed_commands_fail_closed_and_prose_changes_revise(self):
        rows = [review_claim(600),
                assessment(claim=600, cid=901, verdict="incomplete",
                           statuses=(("owner_clarification_required", "Scope?"),))]
        # A bare, padded, unknown or case/format variant of a command never
        # clears the outstanding clarification and never spends a revision.
        for body in ("/ai revise", "/ai revise   ", "/AI review",
                     "/ai review/please", "/ai"):
            with self.subTest(body=body):
                row = driver.classify(pr(), rows + [owner_comment(body, 950)],
                                      observation(), NOW, policy_revision=POLICY)
                self.assertEqual(row["class"], "escalated")
                self.assertFalse(row["dispatchable"])
        # A plain-language request for a concrete change invokes the bounded
        # revision instead of a review-only reassessment.
        for body in ("Please fix the flaky retry test.",
                     "Fix the flaky retry test.",
                     "Could you also handle the null case?"):
            with self.subTest(body=body):
                row = driver.classify(pr(), rows + [owner_comment(body, 950)],
                                      observation(), NOW, policy_revision=POLICY)
                self.assertEqual(row["class"], "revision")
                self.assertTrue(row["dispatchable"])
                self.assertEqual(row["reason"], "revision-clarification")
        # A question without a change request stays a reassessment.
        row = driver.classify(
            pr(), rows + [owner_comment("Could you explain why this retriggers?", 950)],
            observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "review")
        self.assertEqual(row["reason"], "review-clarification-reassessment")

    def test_owner_hold_wins_before_during_and_after_feedback(self):
        rows = [review_claim(600),
                assessment(claim=600, cid=901, verdict="incomplete",
                           statuses=(("owner_clarification_required", "Scope?"),))]
        worker = comment("<!-- central-ai-revision comment=7 status=accepted run=11 -->", 960)
        for extra in ([], [owner_comment("/ai review", 950)],
                      [owner_comment("Please fix the regression.", 950)],
                      [owner_comment("/ai revise fix it", 950)],
                      [worker, owner_comment("/ai review", 951)]):
            with self.subTest(inputs=len(extra)):
                held = driver.classify(pr(labels=("ai-no-merge",)), rows + extra,
                                       observation(), NOW, policy_revision=POLICY)
                self.assertEqual(held["class"], "held")
                self.assertFalse(held["dispatchable"])

    def test_ambiguous_state_escalates_and_never_dispatches(self):
        pull = pr(checks_unavailable=True)
        row = driver.classify(pull, [], observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "escalated")
        self.assertFalse(row["dispatchable"])
        self.assertTrue(row["class_is_ambiguous"])
        # An owned PR with an invalid snapshot escalates; the ownership gate
        # runs first, so the head ref must stay present in the fixture.
        bad = {**pr(), "head": {**pr()["head"], "sha": "not-a-sha"}}
        row = driver.classify(bad, [], observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "escalated")
        self.assertFalse(row["dispatchable"])

    def test_check_without_exact_head_binding_is_not_trusted(self):
        unbound = [{"name": name, "status": "completed", "conclusion": "success",
                    "updated_at": at(5)} for name in REQUIRED]
        pull = pr(checks=unbound, updated=30)
        row = driver.classify(pull, [], observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "ci-remediation")
        self.assertEqual(row["reason"], "required-check-missing")


class Episodes(unittest.TestCase):
    def test_same_material_key_is_idempotent(self):
        pull, rows, seen = rudiment_466()
        first = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        again = driver.classify(copy.deepcopy(pull), copy.deepcopy(rows), seen, NOW,
                                policy_revision=POLICY)
        self.assertEqual(first["episode"]["key"], again["episode"]["key"])
        self.assertTrue(driver.no_op(first["episode"], [first["episode"]["key"]]))
        self.assertFalse(driver.no_op(first["episode"], []))

    def test_non_material_central_sha_move_keeps_the_episode_key(self):
        # #564: the episode is keyed by verified policy identity, not the raw
        # Central SHA. An unrelated deployment must stay a durable no-op...
        pull, rows, seen = rudiment_446()
        pull = {**pull, "comments": rows}
        identity = "1" * 64
        first = driver.classify_observation(
            {**seen, "pull_requests": [pull]}, now=NOW,
            policy_revision=POLICY, policy_identity=identity)[0]
        moved = driver.classify_observation(
            {**seen, "pull_requests": [copy.deepcopy(pull)]}, now=NOW,
            policy_revision=OTHER_POLICY, policy_identity=identity)[0]
        self.assertEqual(first["episode"]["key"], moved["episode"]["key"])
        self.assertEqual(moved["episode"]["provenance"]["policy_revision"],
                         OTHER_POLICY)
        # ...while a material policy change still mints a fresh bounded episode.
        material = driver.classify_observation(
            {**seen, "pull_requests": [copy.deepcopy(pull)]}, now=NOW,
            policy_revision=OTHER_POLICY,
            policy_identity="2" * 64)[0]
        self.assertNotEqual(first["episode"]["key"], material["episode"]["key"])
        # Without a verified identity the moved SHA remains the fail-closed key.
        fallback = driver.classify_observation(
            {**seen, "pull_requests": [copy.deepcopy(pull)]}, now=NOW,
            policy_revision=OTHER_POLICY)[0]
        self.assertNotEqual(first["episode"]["key"], fallback["episode"]["key"])

    def test_material_changes_mint_a_new_episode(self):
        pull, rows, seen = rudiment_466()
        baseline = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        moved = driver.classify({**pull, "head": {**pull["head"], "sha": "7" * 40}},
                                rows, seen, NOW, policy_revision=POLICY)
        policy = driver.classify(pull, rows, seen, NOW, policy_revision=OTHER_POLICY)
        clarified = driver.classify(
            pull, rows + [owner_comment("Please continue with the implementation.", 950)],
            seen, NOW, policy_revision=POLICY)
        keys = {baseline["episode"]["key"], moved["episode"]["key"],
                policy["episode"]["key"], clarified["episode"]["key"]}
        self.assertEqual(len(keys), 4)
        # Owner prose older than the assessment that could have seen it is
        # history, not a fresh material input.
        historical = driver.classify(
            pull, rows + [owner_comment("Earlier unrelated note.", 800)],
            seen, NOW, policy_revision=POLICY)
        self.assertEqual(historical["episode"]["key"], baseline["episode"]["key"])

    def test_recorded_escalation_no_ops_and_reevaluates_on_new_key(self):
        pull, rows, seen = rudiment_352(clarification=False)
        row = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "escalated")
        recorded = {row["episode"]["key"]}
        same = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY,
                               recorded=recorded)
        self.assertEqual(same["class"], "escalated")
        fresh = driver.classify(pull, rows, seen, NOW, policy_revision=OTHER_POLICY,
                                recorded=recorded)
        # A new policy revision is a fresh episode, not a no-op, even when the
        # exhausted conflict mechanism still classifies as an escalation.
        self.assertNotEqual(fresh["episode"]["key"], row["episode"]["key"])
        self.assertFalse(driver.no_op(fresh["episode"], recorded))

    def test_policy_revision_redrives_review_after_chain_escalation(self):
        rows = [comment(f"<!-- central-ai-chain-recovery-escalated head={HEAD} "
                        f"base={BASE} signature={'7' * 64} scope={'8' * 64} "
                        f"reason=signature -->", 400)]
        recorded = {driver.classify(pr(), rows, observation(), NOW,
                                    policy_revision=POLICY)["episode"]["key"]}
        same = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY,
                               recorded=recorded)
        self.assertEqual(same["class"], "escalated")
        fresh = driver.classify(pr(), rows, observation(), NOW,
                                policy_revision=OTHER_POLICY, recorded=recorded)
        self.assertEqual(fresh["class"], "review")
        self.assertTrue(fresh["dispatchable"])

    def test_episode_key_binds_claim_and_work_signature(self):
        pull, rows, seen = rudiment_466()
        claimed = {**pull, "body": pull["body"] +
                   f"\n<!-- central-ai-issue-claim id=12 sha256={'a' * 64} -->"}
        one = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        two = driver.classify(claimed, rows, seen, NOW, policy_revision=POLICY)
        three = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY,
                                work={"signature": "f" * 64, "scope": "0" * 64})
        self.assertEqual(len({one["episode"]["key"], two["episode"]["key"],
                              three["episode"]["key"]}), 3)

    def test_classify_observation_is_read_only_and_deterministic(self):
        pull, rows, seen = rudiment_446()
        pull = {**pull, "comments": rows}
        first = driver.classify_observation({**seen, "pull_requests": [pull]},
                                            now=NOW, policy_revision=POLICY)
        second = driver.classify_observation({**seen, "pull_requests": [copy.deepcopy(pull)]},
                                             now=NOW, policy_revision=POLICY)
        self.assertEqual([row["class"] for row in first], ["review"])
        self.assertEqual(first[0]["episode"]["key"], second[0]["episode"]["key"])
        self.assertNotIn("central-ai", first[0]["detail"])


class EpisodeLedger(unittest.TestCase):
    """Durable, auditable re-evaluation of already-escalated PRs (#479)."""

    def classify(self, pull, rows, policy_revision=POLICY):
        return driver.classify(pull, rows, observation(), NOW,
                               policy_revision=policy_revision)

    def recorded(self, classification, cid=990, number=42):
        return comment(driver.episode_body(classification, ["initial"]), cid,
                       number=number)

    def test_episode_marker_reads_legacy_sha_and_verified_identity(self):
        pull, rows, _ = rudiment_352(clarification=False)
        number = pull["number"]
        legacy = driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY)
        parsed = driver.episode_records(
            [self.recorded(legacy, number=number)], pull)
        self.assertEqual(parsed[0]["policy"], POLICY)
        identified = driver.classify(pull, rows, observation(), NOW,
                                     policy_revision=OTHER_POLICY,
                                     policy_identity="1" * 64)
        parsed = driver.episode_records(
            [self.recorded(identified, cid=991, number=number)], pull)
        self.assertEqual(parsed[0]["policy"], "1" * 64)

    def test_escalated_pr_reevaluates_on_policy_revision_without_owner_comment(self):
        pull, rows, _ = rudiment_352(clarification=False)
        old = self.classify(pull, rows)
        self.assertEqual(old["class"], "escalated")
        rows = rows + [self.recorded(old, number=352)]
        unchanged = driver.episode_decision(self.classify(pull, rows), rows, pull)
        self.assertEqual(unchanged["action"], "no-op")
        fresh = self.classify(pull, rows, policy_revision=OTHER_POLICY)
        decision = driver.episode_decision(fresh, rows, pull)
        self.assertEqual(decision["action"], "create")
        self.assertIn("policy", decision["changed"])
        self.assertEqual(decision["previous"]["key"], old["episode"]["key"])

    def test_head_base_and_clarification_are_material_without_looping(self):
        pull, rows, _ = rudiment_352(clarification=False)
        old = self.classify(pull, rows)
        rows = rows + [self.recorded(old, number=352)]
        moved = self.classify({**pull, "head": {**pull["head"], "sha": "a" * 40}}, rows)
        self.assertIn("head", driver.episode_decision(moved, rows, pull)["changed"])
        clarified_rows = rows + [owner_comment("Please continue as written.", 950, number=352)]
        clarified = self.classify(pull, clarified_rows)
        decision = driver.episode_decision(clarified, clarified_rows, pull)
        self.assertEqual(decision["action"], "create")
        self.assertIn("clarification", decision["changed"])
        # Recording the fresh episode closes it: the same inputs no longer loop.
        closed = clarified_rows + [self.recorded(clarified, cid=991, number=352)]
        self.assertEqual(driver.episode_decision(
            self.classify(pull, closed), closed, pull)["action"], "no-op")

    def test_duplicate_triggers_are_idempotent(self):
        pull = pr()
        classification = self.classify(pull, [])
        self.assertEqual(classification["class"], "review")
        decision = driver.episode_decision(classification, [], pull)
        store = []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store))
            store.append(row)
            return row

        first = driver.ensure_episode(pull, decision, read, write)
        second = driver.ensure_episode(pull, decision, read, write)
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(store), 1)
        self.assertEqual(driver.episode_decision(
            self.classify(pull, store), store, pull)["action"], "no-op")
        # A duplicate record with the same key collapses in the ledger.
        store.append({**store[0], "id": 2000})
        self.assertEqual(len(driver.episode_ledger(store, pull)), 1)

    def test_concurrent_duplicates_converge_on_the_earliest_record(self):
        pull = pr()
        decision = driver.episode_decision(self.classify(pull, []), [], pull)
        store = []

        def read():
            return list(store)

        def write(body):
            # A concurrent trigger lands first while this writer is in POST.
            store.append(comment(body, 999))
            mine = comment(body, 1000)
            store.append(mine)
            return mine

        result = driver.ensure_episode(pull, decision, read, write)
        self.assertFalse(result["created"])
        self.assertTrue(result["lost_race"])
        self.assertEqual(result["winner"], 999)
        self.assertEqual(len(driver.episode_ledger(store, pull)), 1)

    def test_claim_work_and_repository_are_reported_material_inputs(self):
        pull, rows, _ = rudiment_352(clarification=False)
        old = self.classify(pull, rows)
        rows = rows + [self.recorded(old, number=352)]
        claimed = {**pull, "body": pull["body"] +
                   f"\n<!-- central-ai-issue-claim id=12 sha256={'a' * 64} -->"}
        decision = driver.episode_decision(self.classify(claimed, rows), rows, pull)
        self.assertIn("claim", decision["changed"])
        worked = driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY,
                                 work={"signature": "f" * 64, "scope": "0" * 64})
        self.assertIn("work", driver.episode_decision(worked, rows, pull)["changed"])
        # A repository change is now stronger than a material input (#677):
        # the pull request lives in another repository, so it is not owned
        # and no episode is claimed or created for it at all.
        other_repo = driver.classify(pull, rows, observation(repository="r0w4n/other"),
                                     NOW, policy_revision=POLICY)
        self.assertEqual(other_repo["class"], "not-owned")
        self.assertEqual(driver.episode_decision(other_repo, rows, pull)["action"],
                         "skip")

    def test_malformed_trusted_record_cannot_no_op_an_episode(self):
        pull = pr()
        classification = self.classify(pull, [])
        valid = self.recorded(classification)
        malformed = {**valid, "body": valid["body"].replace(
            "class=review", "class=bogus", 1)}
        self.assertEqual(driver.episode_records([malformed], pull), [])
        self.assertEqual(driver.episode_decision(classification, [malformed], pull)["action"],
                         "create")
        unknown_outcome = {**valid, "body": valid["body"].replace(
            "outcome=planned", "outcome=guessed", 1)}
        self.assertEqual(driver.episode_records([unknown_outcome], pull), [])

    def test_ledger_adapter_reevaluates_without_owner_comment(self):
        rows = [comment(f"<!-- central-ai-chain-recovery-escalated head={HEAD} "
                        f"base={BASE} signature={'7' * 64} scope={'8' * 64} "
                        f"reason=signature -->", 400)]
        first = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(first["class"], "escalated")
        stored = rows + [self.recorded(first)]
        self.assertEqual(driver.classify_with_ledger(
            pr(), stored, observation(), NOW, policy_revision=POLICY)["class"], "escalated")
        fresh = driver.classify_with_ledger(
            pr(), stored, observation(), NOW, policy_revision=OTHER_POLICY)
        self.assertEqual(fresh["class"], "review")
        self.assertTrue(fresh["dispatchable"])

    def test_holds_never_create_an_episode(self):
        for pull in (pr(labels=("ai-no-merge",)),
                     pr(assignees=[{"login": OWNER}])):
            row = self.classify(pull, [])
            self.assertEqual(row["class"], "held")
            self.assertEqual(driver.episode_decision(row, [], pull)["action"], "skip")

    def test_episode_record_is_auditable_and_parses_back(self):
        pull = pr()
        classification = self.classify(pull, [])
        marker = self.recorded(classification)
        records = driver.episode_records([marker], pull)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["key"], classification["episode"]["key"])
        self.assertEqual(records[0]["class"], "review")
        self.assertEqual(records[0]["outcome"], "planned")
        self.assertEqual(records[0]["policy"], POLICY)
        self.assertEqual(records[0]["head"], HEAD)
        self.assertEqual(records[0]["base"], BASE)
        self.assertEqual(records[0]["repo"], REPO)
        self.assertEqual(records[0]["claim"], driver.short("none"))
        self.assertIn("Episode key", marker["body"])


def workflow_inputs(text):
    """Parse workflow_dispatch inputs (name -> required/options) without YAML deps."""
    rows, current, in_inputs = {}, None, False
    for line in text.splitlines():
        if re.match(r"^  workflow_dispatch:\s*$", line):
            in_inputs, current = False, None
            continue
        if in_inputs and re.match(r"^[A-Za-z]", line):
            break  # left the on: block
        if re.match(r"^    inputs:\s*$", line):
            in_inputs, current = True, None
            continue
        if not in_inputs:
            continue
        match = re.match(r"^      ([a-z_][a-z0-9_]*):\s*$", line)
        if match:
            current = match[1]
            rows[current] = {"required": False, "options": []}
            continue
        if current is None:
            continue
        match = re.match(r"^        required: (true|false)\s*$", line)
        if match:
            rows[current]["required"] = match[1] == "true"
        match = re.match(r"^        options: \[(.*)\]\s*$", line)
        if match:
            rows[current]["options"] = [value.strip() for value in match[1].split(",")]
    return rows


class TransitionDispatch(unittest.TestCase):
    """Exactly one bounded transition per episode (#480)."""

    def classify(self, fixture, policy_revision=POLICY):
        pull, rows, seen = fixture
        return driver.classify(pull, rows, seen, NOW, policy_revision=policy_revision)

    def test_each_transition_maps_to_one_existing_mechanism(self):
        review = driver.dispatch_request(self.classify(rudiment_446()))
        self.assertEqual(review["mechanism"], "review")
        self.assertEqual(review["workflow"], "central-ai-review.yml")
        self.assertTrue(review["requires_reservation"])
        self.assertEqual(review["inputs"]["expected_head"], R446_HEAD)
        ci = driver.dispatch_request(self.classify(rudiment_466()))
        self.assertEqual((ci["mechanism"], ci["workflow"]), ("remediate", "central-ai-task.yml"))
        self.assertEqual(ci["inputs"]["remediation_event"], "checks-failed")
        conflict = driver.dispatch_request(self.classify(rudiment_352(clarification=True)))
        self.assertEqual(conflict["inputs"]["conflict_head"], R352_HEAD)
        self.assertEqual(conflict["inputs"]["conflict_base"], R352_BASE)
        rows = [review_claim(600),
                assessment(claim=600, cid=901,
                           statuses=(("unmet", "Finish the criterion"),))]
        revision = driver.dispatch_request(
            driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY))
        self.assertEqual(revision["mechanism"], "revise")
        self.assertEqual(revision["inputs"]["task_mode"], "revision")

    def test_one_transition_per_episode(self):
        pull, rows, seen = rudiment_446()
        classification = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        decision = driver.episode_decision(classification, rows, pull)
        store, calls = [], []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store), number=pull["number"])
            store.append(row)
            return row

        def dispatch(request):
            calls.append(request)
            return {"workflow": request["workflow"]}

        first = driver.execute_episode(pull, classification, decision, read, write, dispatch)
        self.assertTrue(first["dispatched"])
        later_rows = rows + store
        again = driver.episode_decision(
            driver.classify(pull, later_rows, seen, NOW, policy_revision=POLICY),
            later_rows, pull)
        second = driver.execute_episode(pull, classification, again, read, write, dispatch)
        self.assertFalse(second["dispatched"])
        self.assertEqual(len(calls), 1)

    def test_concurrent_transitions_do_not_both_dispatch(self):
        pull = pr()
        classification = driver.classify(pull, [], observation(), NOW, policy_revision=POLICY)
        first = driver.episode_decision(classification, [], pull)
        second = driver.episode_decision(classification, [], pull)
        store, calls = [], []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store), number=pull["number"])
            store.append(row)
            return row

        def dispatch(request):
            calls.append(request)
            return {}

        self.assertTrue(driver.execute_episode(
            pull, classification, first, read, write, dispatch)["dispatched"])
        lost = driver.execute_episode(pull, classification, second, read, write, dispatch)
        self.assertFalse(lost["dispatched"])
        self.assertEqual(lost["reason"], "concurrent-episode")
        self.assertEqual(len(calls), 1)

    def test_scope_rejected_remediation_spends_bounded_retries(self):
        pull = pr(number=466, head=R466_HEAD, base=R466_BASE, draft=True,
                  checks=[check("Browser correctness and accessibility", "failure",
                                head=R466_HEAD, minutes_ago=30)],
                  updated=30)
        seen = observation(required=["Browser correctness and accessibility"])
        store = []

        def record(attempt):
            rows = [remediation(number=466, head=R466_HEAD, attempt=attempt,
                                maximum=3, status="escalated", cid=500 + attempt)]
            classification = driver.classify(pull, rows + store, seen, NOW,
                                             policy_revision=POLICY)
            decision = driver.episode_decision(classification, rows + store, pull)
            if decision["action"] == "create":
                store.append(comment(decision["body"], 1000 + attempt, number=466))
            return classification, decision

        classification, first = record(1)
        self.assertEqual(classification["reason"], "ci-remediation-budget-remaining")
        self.assertEqual(first["action"], "create")
        self.assertEqual(first["attempt"], 1)
        # The mechanism has not moved past the recorded attempt: no replay.
        _, unchanged = record(1)
        self.assertEqual(unchanged["action"], "no-op")
        # A rejected candidate with budget left gets exactly one more attempt.
        _, second = record(2)
        self.assertEqual((second["action"], second["attempt"]), ("create", 2))
        # The mechanism is now exhausted: classification escalates, no dispatch.
        exhausted, third = record(3)
        self.assertEqual(exhausted["class"], "escalated")
        self.assertFalse(exhausted["dispatchable"])
        self.assertIsNone(driver.dispatch_request(exhausted))
        # The escalation is recorded explicitly once, then it is a no-op.
        self.assertEqual(third["action"], "create")
        _, fourth = record(3)
        self.assertEqual(fourth["action"], "no-op")

    def test_rejected_dispatch_is_recorded_and_retries_within_cap(self):
        pull, rows, seen = rudiment_446()
        classification = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        decision = driver.episode_decision(classification, rows, pull)
        store = []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store), number=446)
            store.append(row)
            return row

        def dispatch(request):
            raise ValueError("caller rejected the inputs")

        result = driver.execute_episode(pull, classification, decision,
                                        read, write, dispatch)
        self.assertEqual(result["reason"], "dispatch-rejected")
        # The owner-visible failure record names why the dispatch failed, not
        # just the recovery classification reason.
        self.assertIn("- Failure: caller rejected the inputs", store[-1]["body"])
        # The reservation and the definite rejection are both durable: the
        # episode is not absorbed and the bounded retry may spend its next
        # attempt.
        self.assertEqual([row["outcome"] for row in driver.episode_records(store, pull)],
                         ["dispatched", "failed"])
        retry = driver.episode_decision(
            driver.classify(pull, rows + store, seen, NOW, policy_revision=POLICY),
            rows + store, pull)
        self.assertEqual((retry["action"], retry["attempt"]), ("create", 2))

    def test_ambiguous_transport_failure_is_recorded_but_not_replayed(self):
        pull, rows, seen = rudiment_446()
        classification = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        decision = driver.episode_decision(classification, rows, pull)
        store, calls = [], []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store), number=446)
            store.append(row)
            return row

        def dispatch(request):
            calls.append(request)
            raise OSError("connection lost after POST")

        result = driver.execute_episode(pull, classification, decision, read, write, dispatch)
        # A transport error is ambiguous: it is visible and counted, but the
        # sweep never blindly starts a second worker.
        self.assertFalse(result["dispatched"])
        self.assertEqual(result["reason"], "dispatch-ambiguous")
        self.assertIn("- Failure: connection lost after POST", store[-1]["body"])
        self.assertIn("- Next attempt: none until the dispatch outcome is verified",
                      store[-1]["body"])
        self.assertEqual([row["outcome"] for row in driver.episode_records(store, pull)],
                         ["dispatched", "ambiguous"])
        next_decision = driver.episode_decision(
            driver.classify(pull, rows + store, seen, NOW, policy_revision=POLICY),
            rows + store, pull)
        # The next sweep does not replay the ambiguous POST; it escalates once.
        self.assertEqual(next_decision["action"], "escalate")
        self.assertIn("Owner decision needed", next_decision["body"])
        driver.execute_episode(
            pull,
            driver.classify(pull, rows + store, seen, NOW, policy_revision=POLICY),
            next_decision, read, write,
            lambda request: self.fail("ambiguous dispatch must not be replayed"))
        self.assertEqual(len(calls), 1)
        after = driver.episode_decision(
            driver.classify(pull, rows + store, seen, NOW, policy_revision=POLICY),
            rows + store, pull)
        self.assertEqual(after["action"], "no-op")

    def test_exhausted_failed_attempts_escalate_once(self):
        pull, rows, seen = rudiment_446()
        classification = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        failed = comment(driver.episode_body(classification, ["initial"],
                                             outcome="failed", attempt=1), 1000, number=446)
        retry = driver.episode_decision(classification, rows + [failed], pull)
        self.assertEqual((retry["action"], retry["attempt"]), ("create", 2))
        capped = comment(driver.episode_body(classification, ["initial"],
                                             outcome="failed", attempt=3), 1001, number=446)
        escalated = driver.episode_decision(classification, rows + [failed, capped], pull)
        self.assertEqual(escalated["action"], "escalate")
        self.assertIn("Owner decision needed", escalated["body"])
        # Writing the escalation ends the episode: it never dispatches again.
        store = [capped]

        def write(body):
            store.append(comment(body, 1002, number=446))
            return store[-1]

        result = driver.execute_episode(
            pull, classification, escalated, lambda: list(store), write,
            lambda request: self.fail("exhausted episode must not dispatch"))
        self.assertEqual(result["reason"], "escalated-retries-exhausted")
        self.assertEqual(driver.episode_decision(
            classification, rows + store, pull)["action"], "no-op")

    def test_held_never_dispatches(self):
        pull = pr(labels=("ai-no-merge",))
        classification = driver.classify(pull, [], observation(), NOW,
                                         policy_revision=POLICY)
        self.assertEqual(driver.episode_decision(
            classification, [], pull)["action"], "skip")


    def test_interleaved_concurrent_execution_loses_the_race(self):
        pull = pr()
        classification = driver.classify(pull, [], observation(), NOW,
                                         policy_revision=POLICY)
        decision = driver.episode_decision(classification, [], pull)
        store, calls = [], []

        def read():
            return list(store)

        def write(body):
            # Another execution's record lands first between write and re-read.
            store.append(comment(body, 999, number=pull["number"]))
            mine = comment(body, 1000, number=pull["number"])
            store.append(mine)
            return mine

        result = driver.execute_episode(pull, classification, decision, read, write,
                                        lambda request: calls.append(request))
        self.assertFalse(result["dispatched"])
        self.assertEqual(result["reason"], "lost-race")
        self.assertEqual(result["winner"], 999)
        self.assertEqual(calls, [])

    def test_failed_dispatch_reason_is_bounded_and_sanitized(self):
        pull, rows, seen = rudiment_446()
        classification = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        decision = driver.episode_decision(classification, rows, pull)
        store = []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store), number=446)
            store.append(row)
            return row

        def dispatch(request):
            raise ValueError("bad <script>alert(1)</script>\n" + "x" * 500)

        driver.execute_episode(pull, classification, decision, read, write, dispatch)
        line = next(row for row in store[-1]["body"].splitlines()
                    if row.startswith("- Failure:"))
        self.assertNotIn("<", line)
        self.assertNotIn("\n", line)
        self.assertLessEqual(len(line), len("- Failure: ") + 160)

    def test_definite_dispatch_rejection_is_recorded_and_retried(self):
        pull, rows, seen = rudiment_446()
        classification = driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)
        decision = driver.episode_decision(classification, rows, pull)
        store = []

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1000 + len(store), number=446)
            store.append(row)
            return row

        def reject(request):
            raise ValueError("workflow input rejected")

        result = driver.execute_episode(pull, classification, decision, read, write, reject)
        self.assertFalse(result["dispatched"])
        self.assertEqual(result["reason"], "dispatch-rejected")
        self.assertEqual(len(store), 2)  # reservation + failed outcome
        retry = driver.episode_decision(
            driver.classify(pull, rows + store, seen, NOW, policy_revision=POLICY),
            rows + store, pull)
        self.assertEqual((retry["action"], retry["attempt"]), ("create", 2))

    def test_requests_pin_declared_workflow_inputs(self):
        root = Path(__file__).resolve().parents[1]
        declared_inputs = {
            name: workflow_inputs((root / ".github/workflows" / name).read_text())
            for name in ("central-ai-task.yml", "central-ai-review.yml")}
        requests = [
            driver.dispatch_request(self.classify(rudiment_466())),
            driver.dispatch_request(self.classify(rudiment_352(clarification=True))),
            driver.dispatch_request(self.classify(rudiment_446())),
            driver.dispatch_request(driver.classify(
                pr(), [review_claim(600), assessment(claim=600, cid=901)],
                observation(), NOW, policy_revision=POLICY)),
        ]
        for request in requests:
            self.assertIsNotNone(request)
            declared = declared_inputs[request["workflow"]]
            supplied = set(request["inputs"]) | set(request.get("deferred_inputs") or {})
            for key in supplied:
                self.assertIn(key, declared, f"{request['entrypoint']}:{key}")
            for key, spec in declared.items():
                if spec["required"]:
                    self.assertIn(key, supplied, f"{request['entrypoint']}:required:{key}")
            for key, value in request["inputs"].items():
                if declared[key]["options"]:
                    self.assertIn(value, declared[key]["options"],
                                  f"{request['entrypoint']}:{key}={value}")

    def test_dispatch_observation_runs_one_transition(self):
        pull, rows, seen = rudiment_446()
        pull = {**pull, "comments": rows}
        store, calls = [], []

        def read_comments(target):
            self.assertEqual(target["number"], 446)
            return list(store)

        def write(target, body):
            row = comment(body, 1000 + len(store), number=target["number"])
            store.append(row)
            return row

        def dispatch(request):
            calls.append(request)
            return {"ok": True}

        result = driver.dispatch_observation(
            {**seen, "pull_requests": [pull]}, read_comments, write, dispatch,
            now=NOW, policy_revision=POLICY)
        self.assertEqual(len(calls), 1)
        self.assertTrue(result[0]["dispatched"])
        again = driver.dispatch_observation(
            {**seen, "pull_requests": [{**pull, "comments": rows + store}]},
            read_comments, write, dispatch, now=NOW, policy_revision=POLICY)
        self.assertFalse(again[0]["dispatched"])
        self.assertEqual(len(calls), 1)

    def test_retry_attempt_executes_with_exactly_one_dispatch(self):
        pull = pr(number=466, head=R466_HEAD, base=R466_BASE, draft=True,
                  checks=[check("Browser correctness and accessibility", "failure",
                                head=R466_HEAD, minutes_ago=30)], updated=30)
        seen = observation(required=["Browser correctness and accessibility"])

        def remediation_row(attempt):
            return remediation(number=466, head=R466_HEAD, attempt=attempt,
                               maximum=3, status="escalated", cid=500 + attempt)

        store, calls = [], []

        def read_comments(target):
            return list(store)

        def write(target, body):
            row = comment(body, 1000 + len(store), number=target["number"])
            store.append(row)
            return row

        def dispatch(request):
            calls.append(request)
            return {"ok": True}

        first_rows = [remediation_row(1)]
        first_class = driver.classify(pull, first_rows, seen, NOW, policy_revision=POLICY)
        first = driver.episode_decision(first_class, first_rows, pull)
        driver.execute_episode(pull, first_class, first,
                               lambda: read_comments(pull), lambda body: write(pull, body),
                               dispatch)
        second_rows = first_rows + [remediation_row(2)]
        second_class = driver.classify(pull, second_rows + store, seen, NOW,
                                       policy_revision=POLICY)
        second = driver.episode_decision(second_class, second_rows + store, pull)
        self.assertEqual((second["action"], second["attempt"]), ("create", 2))
        result = driver.execute_episode(
            pull, second_class, second,
            lambda: read_comments(pull), lambda body: write(pull, body), dispatch)
        self.assertTrue(result["dispatched"])
        self.assertEqual(len(calls), 2)
class TerminalOutcomes(unittest.TestCase):
    """Handover, clean completion and genuine escalation (#481)."""

    def classify(self, pull, rows, statuses=None):
        pull = pull if statuses is None else {**pull, "statuses": statuses}
        return driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY)

    def accepted(self):
        """The assessment that validates the passing claim's handover record."""
        return assessment(claim=80, context="d" * 64, statuses=(("met", ""),),
                          verdict="pass", chain_ready=True, cid=901)

    def test_handover_arms_while_policy_pending_and_terminates_on_clean(self):
        rows = [passing_claim(), self.accepted()]
        row = self.classify(pr(draft=True), rows, statuses=[status("pending")])
        self.assertEqual(row["class"], "handover")
        terminal = driver.terminal_decision(row, rows, pr())
        self.assertEqual(terminal["outcome"], "handover")
        self.assertEqual(terminal["on_clean"], "bounded-completion")
        self.assertEqual(terminal["request"]["workflow"], "reconcile-review.yml")
        self.assertEqual(terminal["request"]["entrypoint"], "handover.py recover")
        self.assertEqual(terminal["request"]["followup"], "auto_merge.py arm")

    def test_already_clean_pr_requests_bounded_completion(self):
        rows = [passing_claim(), self.accepted(), comment(
            f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} base_ref=main "
            f"policy=pass review=pass manual=0 claim=80 -->", 950)]
        pull = pr(auto_merge={"enabled_by": "armer"})
        row = self.classify(pull, rows)
        self.assertEqual(row["class"], "clean-completion")
        terminal = driver.terminal_decision(row, rows, pull)
        self.assertEqual(terminal["outcome"], "completion")
        self.assertEqual(terminal["request"]["inputs"]["pr_number"], "42")
        self.assertEqual(terminal["request"]["entrypoint"], "auto_merge.py arm")

    def test_genuine_escalation_names_one_decision_and_records_once(self):
        rows = [review_claim(600),
                assessment(claim=600, cid=901,
                           statuses=(("owner_clarification_required",
                                      "Choose whether offline mode is in scope"),))]
        pull = pr()
        row = self.classify(pull, rows)
        self.assertEqual(row["class"], "escalated")
        terminal = driver.terminal_decision(row, rows, pull)
        self.assertEqual(terminal["outcome"], "escalated")
        self.assertIn("Choose whether offline mode is in scope", terminal["owner_decision"])
        marker = comment(terminal["body"], 1000)
        self.assertEqual(len(driver.episode_records([marker], pull)), 1)
        # The second pass reports the terminal state without a duplicate body.
        again = driver.terminal_decision(row, rows + [marker], pull)
        self.assertTrue(again["recorded"])
        self.assertIsNone(again["body"])

    def test_any_armed_hold_or_escalation_disarms_before_handover(self):
        armed = comment(f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} "
                        f"base_ref=main policy=pass review=pass manual=0 claim=80 -->", 950)
        pull = pr(auto_merge={"enabled_by": "armer"})
        escalation = [review_claim(600),
                      assessment(claim=600, cid=901,
                                 statuses=(("owner_clarification_required",
                                            "Choose the scope"),))]
        for labels, rows in ((("ai-no-merge",), []), ((), escalation)):
            row = self.classify(pr(labels=labels), rows + [armed])
            terminal = driver.terminal_decision(row, rows + [armed], pull)
            self.assertIn(terminal["outcome"], ("held", "escalated"))
            self.assertTrue(terminal["disarm_required"])
            self.assertEqual(terminal["request"]["entrypoint"], "auto_merge.py disarm")
            # Live arming counts even when the durable marker is missing.
            live = driver.terminal_decision(row, rows, pull)
            self.assertTrue(live["disarm_required"])
            self.assertEqual(live["request"]["entrypoint"], "auto_merge.py disarm")
        manual = [review_claim(600),
                  assessment(claim=600, cid=901,
                             statuses=(("manual_required", "Owner must listen"),),
                             verdict="pass")]
        held = self.classify(pull, manual + [armed])
        self.assertEqual(driver.terminal_decision(
            held, manual + [armed], pull)["request"]["entrypoint"], "auto_merge.py disarm")
        unarmed = driver.terminal_decision(held, manual, pr())
        self.assertFalse(unarmed["disarm_required"])
        self.assertIsNone(unarmed["request"])

    def test_requests_pin_real_mechanism_inputs(self):
        root = Path(__file__).resolve().parents[1]
        workflows = {name: (root / ".github/workflows" / name).read_text()
                     for name in ("central-ai-task.yml", "central-ai-review.yml",
                                  "reconcile-review.yml")}
        declared = {name: workflow_inputs(workflows[name])
                    for name in ("central-ai-task.yml", "central-ai-review.yml")}
        armed = comment(f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} "
                        f"base_ref=main policy=pass review=pass manual=0 claim=80 -->", 950)

        def fixture(value):
            pull, rows, seen = value
            return driver.classify(pull, rows, seen, NOW, policy_revision=POLICY)

        cases = {
            "ci": fixture(rudiment_466()),
            "conflict": fixture(rudiment_352(clarification=True)),
            "review": fixture(rudiment_446()),
            "revision": self.classify(pr(), [review_claim(600),
                                             assessment(claim=600, cid=901)]),
            "handover": self.classify(pr(draft=True), [passing_claim(), self.accepted()],
                                      statuses=[status("pending")]),
            "completion": self.classify(pr(auto_merge={"enabled_by": "armer"}),
                                        [passing_claim(), self.accepted(), armed]),
        }
        for name, row in cases.items():
            request = driver.dispatch_request(row)
            self.assertIsNotNone(request, name)
            self.assertTrue(request["episode_before_dispatch"], name)
            if request["workflow"] == "reconcile-review.yml":
                self.assertEqual(request["env"], ["PR_NUMBER"], name)
                self.assertIn("PR_NUMBER:", workflows["reconcile-review.yml"])
                continue
            inputs = declared[request["workflow"]]
            supplied = set(request["inputs"]) | set(request.get("deferred_inputs") or {})
            for key in supplied:
                self.assertIn(key, inputs, f"{name}:{key}")
            for key, spec in inputs.items():
                if spec["required"]:
                    self.assertIn(key, supplied, f"{name}:required:{key}")
            for key, value in request["inputs"].items():
                if inputs[key]["options"]:
                    self.assertIn(value, inputs[key]["options"], f"{name}:{key}={value}")
        reconcile = workflows["reconcile-review.yml"]
        self.assertIn("handover.py recover", reconcile)
        self.assertIn("auto_merge.py arm", reconcile)
        self.assertIn('"disarm": disarm_live',
                      (root / "scripts/adversarial-review/auto_merge.py").read_text())

    def test_terminal_observation_is_a_read_only_adapter(self):
        armed = comment(f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} "
                        f"base_ref=main policy=pass review=pass manual=0 claim=80 -->", 950)
        pull = pr(auto_merge={"enabled_by": "armer"},
                  comments=[passing_claim(), self.accepted(), armed])
        foreign = pr(number=43, comments=[],
                     user={"login": "someone", "type": "User"})
        closed = {**pr(number=44), "state": "closed"}
        rows = driver.terminal_observation(
            {**observation(), "pull_requests": [pull, foreign, closed]},
            now=NOW, policy_revision=POLICY)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["number"], 42)
        self.assertEqual(rows[0]["outcome"], "completion")

    def test_closed_pr_is_terminal_without_an_episode(self):
        row = self.classify({**pr(), "state": "closed"}, [])
        self.assertEqual(row["class"], "completed")
        terminal = driver.terminal_decision(row, [], pr())
        self.assertEqual(terminal["outcome"], "completed")
        self.assertEqual(driver.episode_decision(row, [], pr())["action"], "skip")


class SweepIntegration(unittest.TestCase):
    """The Stage 9 sweep drives the recovery driver (#482)."""

    def observation(self, pull):
        return {"repository": REPO, "owner": OWNER, "automation_author": AUTHOR,
                "approved_base": "main", "required_checks": REQUIRED,
                "policy_context": "central-ai/ai-policy", "now": at(),
                "pull_requests": [pull], "issues": [], "recent_runs": [],
                "settings": {}, "merged_pull_requests": [], "heartbeat": {}}

    def rudiment_446(self):
        pull, rows, _ = rudiment_446()
        return {**pull, "comments": rows}

    def test_duplicate_sweep_creates_no_duplicate_episode(self):
        pull, rows, _ = rudiment_352(clarification=True)
        pull = {**pull, "comments": rows}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            first = watchdog.driver_plan(self.observation(pull), NOW, POLICY)
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["class"], "conflict-remediation")
            # The episode record the first pass writes makes the next sweep a
            # no-op for the same material inputs.
            record = comment(first[0]["decision"]["body"], 1000, number=352)
            second = watchdog.driver_plan(
                self.observation({**pull, "comments": rows + [record]}), NOW, POLICY)
            self.assertEqual([item["action"] for item in second], ["skip"])
            self.assertEqual(second[0]["skip"], "no-op")

    def test_repeated_sweep_on_an_armed_passing_pr_writes_no_episode(self):
        armed = comment(f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} "
                        f"base_ref=main policy=success review=APPROVED manual=0 claim=80 -->", 950)
        accepted = assessment(claim=80, context="d" * 64, statuses=(("met", ""),),
                              verdict="pass", chain_ready=True, cid=901)
        pull = {**pr(auto_merge={"enabled_by": "armer"}),
                "comments": [passing_claim(), accepted, armed]}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            first = watchdog.driver_plan(self.observation(pull), NOW, POLICY)
            second = watchdog.driver_plan(self.observation(pull), NOW, POLICY)
        self.assertEqual([row["action"] for row in first], ["sweep"])
        self.assertEqual(first, second)
        # The sweep-owned transition is reported without consuming an episode,
        # so a repeated pass cannot dispatch the same transition again.
        self.assertEqual(driver.episode_records(pull["comments"], pull), [])

    def test_failed_dispatch_replay_is_visible_bounded_and_idempotent(self):
        # Regression replay of drum-converter #133: a revision classification
        # whose dispatch fails. The failure must be visible and bounded, an
        # ambiguous POST must never be replayed blindly, and the following
        # sweep must be a no-op once the escalation is recorded.
        pull = {**pr(number=133), "comments": [
            review_claim(600, number=133),
            assessment(claim=600, cid=901, number=133,
                       statuses=(("unmet", "Finish the criterion"),))]}
        store, calls = [], []

        def write(body):
            row = comment(body, 1000 + len(store), number=133)
            store.append(row)
            return row

        def dispatch(request):
            calls.append(request)
            raise OSError("GitHub API request failed")

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            first = watchdog.driver_plan(self.observation(pull), NOW, POLICY)
            self.assertEqual([item["action"] for item in first], ["dispatch"])
            result = driver.execute_episode(
                pull, first[0]["classification"], first[0]["decision"],
                lambda: pull["comments"] + store, write, dispatch)
            self.assertEqual(result["reason"], "dispatch-ambiguous")
            self.assertEqual(
                [row["outcome"] for row in driver.episode_records(store, pull)],
                ["dispatched", "ambiguous"])
            # An ambiguous POST is preserved and observed through its bounded
            # grace/lease window, never retried or escalated immediately.
            second = watchdog.driver_plan(
                self.observation({**pull, "comments": pull["comments"] + store}),
                NOW, POLICY)
            self.assertEqual([(item["action"], item["skip"]) for item in second],
                             [("skip", "no-op")])
            self.assertEqual(second[0]["decision"]["reason"],
                             "receiver-observation-pending")
            later = NOW + timedelta(minutes=60)
            third = watchdog.driver_plan(
                self.observation({**pull, "comments": pull["comments"] + store}),
                later, POLICY)
            self.assertEqual([item["action"] for item in third], ["escalate"])
            driver.execute_episode(
                pull, third[0]["classification"], third[0]["decision"],
                lambda: pull["comments"] + store, write,
                lambda request: self.fail("ambiguous dispatch must not be replayed"))
            fourth = watchdog.driver_plan(
                self.observation({**pull, "comments": pull["comments"] + store}),
                later, POLICY)
            self.assertEqual([(item["action"], item["skip"]) for item in fourth],
                             [("skip", "no-op")])
        self.assertEqual(len(calls), 1)

    def test_terminal_and_held_pull_requests_plan_no_transition(self):
        base = self.rudiment_446()
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            closed = watchdog.driver_plan(
                self.observation({**base, "state": "closed", "merged": True}), NOW, POLICY)
            self.assertEqual(closed, [])
            held = watchdog.driver_plan(
                self.observation({**base, "labels": [{"name": "ai-no-merge"}]}), NOW, POLICY)
        self.assertEqual([(item["action"], item["skip"]) for item in held],
                         [("skip", "held")])

    def test_every_skipped_class_is_reported_with_its_reason(self):
        cases = (
            ({**pr(runs=[{"status": "in_progress", "head_sha": HEAD,
                          "pull_requests": [{"number": 42}]}])}, "in-flight"),
            ({**pr(checks=[check(name, status="in_progress", conclusion=None)
                           for name in REQUIRED])}, "waiting"),
        )
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            for pull, expected in cases:
                with self.subTest(expected=expected):
                    plan = watchdog.driver_plan(self.observation(pull), NOW, POLICY)
                    self.assertEqual(
                        [(item["action"], item["skip"], item["class"]) for item in plan],
                        [("skip", expected, expected)])
            excluded = watchdog.driver_plan(
                self.observation(self.rudiment_446()), NOW, POLICY,
                exclude={(REPO, 446)})
        self.assertEqual([(item["action"], item["skip"]) for item in excluded],
                         [("skip", "excluded")])

    def test_dispatch_adapts_to_the_declared_caller_interface(self):
        import base64
        routes = watchdog.driver_routes()
        state = {"posted": False, "calls": []}

        def fake_gh(endpoint, *args, input_data=None):
            if endpoint.endswith("/dispatches"):
                state["posted"] = True
                state["calls"].append(args)
                return b'{"workflow_run_id":777}'
            if "/contents/" in endpoint:
                name = endpoint.split("/.github/workflows/", 1)[1].split("?", 1)[0]
                manifest = ROOT / (".github/workflows/" + name if
                                   "central-ai-workflow/contents/" in endpoint else
                                   "examples/generic-opencode-ai-task.yml")
                return json.dumps({"content": base64.b64encode(manifest.read_bytes()).decode()})
            if "/actions/variables/" in endpoint:
                return b'{"value":"[]"}'
            raise AssertionError(endpoint)

        def dispatch(request):
            state["posted"] = False
            state["calls"].clear()
            with patch.object(watchdog.review, "gh", fake_gh), \
                    patch.object(watchdog.review, "pages",
                                 side_effect=AssertionError("must not guess via a run list")):
                result = watchdog.driver_dispatch(request, routes, REPO, "main")
            return result, list(state["calls"])

        result, calls = dispatch(
            {"mechanism": "revise", "workflow": "central-ai-task.yml",
             "inputs": {"pr_number": "446",
                        "owner_evidence": "clarification:950:2026-12-17T00:00:00Z"}})
        self.assertIn("inputs[task_mode]=revision", calls[0])
        self.assertIn("return_run_details=true", calls[0])
        self.assertIn("inputs[comment_id]=950", calls[0])
        self.assertIn("inputs[dry_run]=false", calls[0])
        self.assertEqual(result["run"], 777)
        self.assertRegex(result["caller"], r"^[0-9a-f]{64}$")
        result, calls = dispatch(
            {"mechanism": "remediate", "transition": "conflict",
             "workflow": "central-ai-task.yml",
             "inputs": {"pr_number": "352", "conflict_head": HEAD,
                        "conflict_base": BASE}})
        self.assertIn("inputs[remediation_event]=checks-failed", calls[0])
        self.assertIn("inputs[conflict_head]=" + HEAD, calls[0])
        self.assertIn("inputs[conflict_base]=" + BASE, calls[0])
        self.assertEqual(result["run"], 777)
        # Every dispatched input must be declared by the real caller, and the
        # event value must be one of its declared choices.
        text = (ROOT / ".github/workflows/central-ai-task.yml").read_text()
        declared = set(re.findall(r"^      ([a-z_]+):\n", text, re.M))
        options = re.search(r"remediation_event:.*?options: \[(.*?)\]", text, re.S)[1]
        allowed = {value.strip() for value in options.split(",")}
        for mechanism in ("remediate", "revise"):
            request = {"mechanism": mechanism, "workflow": "central-ai-task.yml",
                       "inputs": {"pr_number": "42",
                                  "expected_head": HEAD, "expected_base": BASE,
                                  "owner_evidence": "clarification:950:2026-12-17T00:00:00Z"}}
            adapted = watchdog.driver_inputs(request)
            self.assertLessEqual(set(adapted), declared)
            if "remediation_event" in adapted:
                self.assertIn(adapted["remediation_event"], allowed)

    def test_sweep_owned_classes_report_without_consuming_an_episode(self):
        accepted = assessment(claim=80, context="d" * 64, statuses=(("met", ""),),
                              verdict="pass", chain_ready=True, cid=901)
        armed = comment(
            f"<!-- central-ai-auto-merge-armed head={HEAD} base={BASE} base_ref=main "
            f"policy=pass review=pass manual=0 claim=80 -->", 950)
        fixtures = (
            ({**pr(draft=True), "comments": [passing_claim(), accepted]}, "handover"),
            ({**pr(auto_merge={"enabled_by": "armer"},
                   comments=[passing_claim(), accepted, armed])}, "clean-completion"),
            ({**pr(), "comments": []}, "review"),
        )
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            for pull, expected in fixtures:
                with self.subTest(expected=expected):
                    plan = watchdog.driver_plan(self.observation(pull), NOW, POLICY)
                    self.assertEqual(len(plan), 1)
                    self.assertEqual(plan[0]["class"], expected)
                    self.assertEqual(plan[0]["action"], "sweep")
                    self.assertIsNone(plan[0]["decision"])

    def test_liveness_recovery_and_driver_share_one_write_budget(self):
        recovery = [{"obligation": f"pr:{REPO}:446", "action": "dispatch",
                     "repository": REPO, "number": 446, "result": "dispatched-verified:1"}]
        self.assertEqual(watchdog.driver_budget(recovery, 3), (2, {(REPO, 446)}))
        self.assertEqual(watchdog.driver_budget([], 3), (3, set()))
        self.assertEqual(watchdog.driver_budget(recovery * 3, 3)[0], 0)

    def test_heartbeat_rows_spend_their_reported_writes_not_one_each(self):
        # A heartbeat dispatch can write the intent, the POST and a record.
        rows = [{"component": "watchdog", "result": "dispatched-verified:1", "writes": 3},
                {"component": "reconciler", "result": "deduplicated-backoff", "writes": 0}]
        self.assertEqual(watchdog.driver_budget(rows, 3), (0, set()))
        # Counting rows would leave one write available (3 - 2 rows).
        self.assertEqual(watchdog.driver_budget(rows, 4), (1, set()))

    def test_failed_pre_dispatch_action_does_not_suppress_driver_recovery(self):
        failed = [{"obligation": f"pr:{REPO}:446", "action": "dispatch",
                   "repository": REPO, "number": 446,
                   "result": "failed: ValueError: Recovery target is outside this repository"}]
        # The failed action spends its write but did not act on the PR, so the
        # driver must still be allowed to recover it.
        self.assertEqual(watchdog.driver_budget(failed, 3), (2, set()))
        acted = [{**failed[0], "result": "dispatched-verified:1"}]
        self.assertEqual(watchdog.driver_budget(acted, 3), (2, {(REPO, 446)}))
        # An ambiguous dispatch may have started a worker: never duplicate it.
        uncertain = [{**failed[0], "result": "uncertain: subprocess timed out"}]
        self.assertEqual(watchdog.driver_budget(uncertain, 3), (2, {(REPO, 446)}))

    def test_a_dispatch_episode_costs_the_comment_and_the_dispatch(self):
        pull, rows, _ = rudiment_352(clarification=True)
        observation = self.observation({**pull, "comments": rows})
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            budget = watchdog.driver_plan(observation, NOW, POLICY, max_writes=2)
            plan = watchdog.driver_plan(observation, NOW, POLICY, max_writes=3)
        self.assertEqual([(item["action"], item["skip"]) for item in budget],
                         [("skip", "budget")])
        self.assertEqual([item["action"] for item in plan], ["dispatch"])

    def test_an_armed_held_or_escalated_pull_request_is_reported_for_disarm(self):
        clarification = [review_claim(600),
                         assessment(claim=600, cid=901, statuses=(
                             ("owner_clarification_required",
                              "Choose whether offline mode is in scope"),))]
        for pull, rows in ((pr(labels=("ai-no-merge",), auto_merge={"enabled_by": "armer"}), []),
                           (pr(auto_merge={"enabled_by": "armer"}), clarification)):
            with self.subTest(pull=pull.get("labels")), \
                    patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
                plan = watchdog.driver_plan(
                    self.observation({**pull, "comments": rows}), NOW, POLICY)
                self.assertEqual([item["action"] for item in plan], ["disarm"])

    def test_driver_skips_a_pull_request_the_liveness_recovery_acted_on(self):
        pull, rows, _ = rudiment_352(clarification=True)
        observation = self.observation({**pull, "comments": rows})
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), \
                patch.object(watchdog.recovery_driver, "execute_episode",
                             return_value={"dispatched": True}) as execute:
            watchdog.drive_live(observation, watchdog.driver_routes(), 3,
                                exclude={(REPO, 352)})
            execute.assert_not_called()
            watchdog.drive_live(observation, watchdog.driver_routes(), 3)
            execute.assert_called_once()

    def test_recovery_driver_runs_in_the_only_scheduled_sweep(self):
        scheduled = sorted(path.name for path in (ROOT / ".github/workflows").glob("*.yml")
                           if re.search(r"^  schedule:", path.read_text(), re.M))
        self.assertEqual(scheduled, ["central-ai-reconciliation.yml"])
        sweep = (ROOT / ".github/workflows/central-ai-reconciliation.yml").read_text()
        self.assertIsNone(re.search(r"(?m)^\s*drive:", sweep))
        recovery = (ROOT / ".github/workflows/delivery-watchdog-recovery.yml").read_text()
        self.assertIn("--driver-routes", recovery)
        self.assertIsNone(re.search(r"--drive\b", recovery))
        self.assertIsNone(re.search(r"(?m)^\s*DRIVE:", recovery))

    def test_recovery_pass_may_write_pull_request_records(self):
        # The recover job posts durable episode/outcome comments on pull
        # requests. A callee can only narrow the caller's grant, so both the
        # reusable workflow and its callers must allow Pull requests: write;
        # otherwise GitHub answers 403 Resource not accessible by integration.
        recovery = (ROOT / ".github/workflows/delivery-watchdog-recovery.yml").read_text()
        self.assertIn("  pull-requests: write", recovery)
        self.assertIn("pull-requests: write",
                      (ROOT / ".github/workflows/central-ai-reconciliation.yml").read_text())
        self.assertIn("pull-requests: write",
                      (ROOT / "examples/delivery-watchdog-recovery.yml").read_text())

    def test_recovery_is_not_opt_in_anywhere(self):
        paths = (list((ROOT / ".github/workflows").glob("*.yml"))
                 + list((ROOT / "examples").glob("*.yml"))
                 + list((ROOT / "docs").glob("*.md"))
                 + [ROOT / "README.md"])
        offenders = []
        for path in paths:
            text = path.read_text()
            if (re.search(r"(?m)^\s*drive:\s", text)
                    or re.search(r"(?m)^\s*DRIVE:\s", text)
                    or re.search(r"inputs\.drive\b", text)
                    or re.search(r"--drive\b", text)):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])

    def test_scheduled_consumer_example_runs_recovery_unattended(self):
        example = (ROOT / "examples/delivery-watchdog-recovery.yml").read_text()
        self.assertRegex(example, r"(?m)^  schedule:")
        self.assertNotIn("drive:", example)
        self.assertIn("delivery-watchdog-recovery.yml@", example)
        # A schedule has no inputs: the consumer filenames must be literals.
        self.assertIn("remediate=opencode-ai-task.yml", example)
        self.assertIn("revise=opencode-ai-task.yml", example)
        self.assertNotRegex(example, r"(?m)^\s*driver_routes: \$\{\{ inputs\.driver_routes \}\}$")


class DeploymentReevaluation(unittest.TestCase):
    """Acceptance regressions for #466: non-absorbing terminal states.

    A deployment changes the Central policy revision, which is part of the
    material episode key. Already-escalated and paused consumer pull requests
    must therefore re-evaluate without an owner comment, while a duplicate
    sweep on the unchanged revision stays a no-op.
    """

    def classify(self, pull, rows, policy_revision=POLICY):
        return driver.classify(pull, rows, observation(), NOW,
                               policy_revision=policy_revision)

    def recorded(self, classification, number):
        return comment(driver.episode_body(classification, ["initial"]),
                       1000, number=number)

    def test_deployment_revision_reopens_escalated_and_paused_episodes(self):
        # #352 is escalated (conflict exhausted); #446 carries a paused
        # remediation. Both are stuck without an owner comment.
        fixtures = {
            352: rudiment_352(clarification=False),
            446: rudiment_446(),
        }
        for number, (pull, rows, _) in fixtures.items():
            with self.subTest(pr=number):
                old = self.classify(pull, rows)
                stored = rows + [self.recorded(old, number)]
                unchanged = driver.episode_decision(
                    driver.classify_with_ledger(pull, stored, observation(), NOW,
                                                policy_revision=POLICY),
                    stored, pull)
                self.assertEqual(unchanged["action"], "no-op")
                deployed = driver.episode_decision(
                    driver.classify_with_ledger(pull, stored, observation(), NOW,
                                                policy_revision=OTHER_POLICY),
                    stored, pull)
                self.assertEqual(deployed["action"], "create")
                self.assertIn("policy", deployed["changed"])
                # The stored owner/clarification identities did not change:
                # re-evaluation came from the Central revision alone.
                self.assertNotIn("owner", deployed["changed"])
                self.assertNotIn("clarification", deployed["changed"])

    def test_recorded_clarification_and_newer_revision_retry_conflict_without_redemanding(self):
        pull, rows, _ = rudiment_352(clarification=True)
        first = self.classify(pull, rows)
        self.assertEqual(first["class"], "conflict-remediation")
        self.assertEqual(first["reason"], "conflict-owner-input")
        # The owner already answered: the driver must not ask again.
        self.assertEqual(first["owner_decision"], "")
        self.assertEqual(first["episode"]["material"]["clarification"].split(":")[0],
                         "clarification")
        stored = rows + [self.recorded(first, 352)]
        fresh = driver.episode_decision(
            driver.classify_with_ledger(pull, stored, observation(), NOW,
                                        policy_revision=OTHER_POLICY),
            stored, pull)
        self.assertEqual(fresh["action"], "create")
        self.assertIn("policy", fresh["changed"])
        self.assertNotIn("clarification", fresh["changed"])

    def test_stale_pending_review_dispatches_exact_head_review_then_handover(self):
        pull, rows, seen = rudiment_446()
        stale = comment("<!-- central-ai-advisory-review comment=650 -->\n"
                        "### Independent AI review: in progress",
                        650, minutes_ago=200, number=446)
        review = driver.classify(pull, rows + [stale], seen, NOW,
                                 policy_revision=POLICY)
        self.assertEqual(review["class"], "review")
        self.assertEqual(review["reason"], "review-missing")
        request = driver.dispatch_request(review)
        self.assertEqual(request["mechanism"], "review")
        self.assertEqual(request["inputs"]["expected_head"], R446_HEAD)
        self.assertEqual(request["inputs"]["expected_base"], R446_BASE)
        # A passing exact-head review and assessment move the same PR to the
        # handover transition instead of staying in review.
        accepted = assessment(head=R446_HEAD, base=R446_BASE, claim=80,
                              context="d" * 64, statuses=(("met", ""),),
                              verdict="pass", chain_ready=True, cid=902, number=446)
        passing = passing_claim(cid=80, head=R446_HEAD, base=R446_BASE, number=446)
        handover = driver.classify(pull, rows + [passing, accepted], seen, NOW,
                                   policy_revision=POLICY)
        self.assertEqual(handover["class"], "handover")
        terminal = driver.terminal_decision(handover, rows + [passing, accepted], pull)
        self.assertEqual(terminal["outcome"], "handover")
        self.assertEqual(terminal["on_clean"], "bounded-completion")


class Convergence(unittest.TestCase):
    """Round exhaustion, stale pins and replayed events converge on one episode."""

    def test_557_round_three_blocking_assessment_is_one_bounded_revision(self):
        # A valid changes_required assessment after the bounded chain's last
        # round is still dispatchable revision work: the recovery episode budget,
        # not the chain round cap, owns the terminal decision.
        rows = [review_claim(600, verdict="changes_required"),
                assessment(claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "Correct the failing criterion"),),
                           findings=(finding(),))]
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "revision")
        self.assertTrue(row["dispatchable"])
        self.assertEqual(row["reason"], "assessment-driven-revision")
        # A duplicate sweep for the same material inputs is a no-op.
        again = driver.classify(pr(), rows, observation(), NOW,
                                policy_revision=POLICY,
                                recorded={row["episode"]["key"]})
        self.assertTrue(again["episode_recorded"])
        self.assertFalse(again["dispatchable"])

    def test_pinned_review_on_an_old_head_is_superseded_not_a_revision(self):
        old_head = "f" * 40
        rows = [review_claim(650, head=old_head, verdict="changes_required"),
                assessment(head=old_head, claim=650, cid=902,
                           statuses=(("unmet", "Old finding"),))]
        pull = pr()
        row = driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY)
        self.assertNotEqual(row["class"], "revision")
        self.assertEqual(row["class"], "review")
        # A verified snapshot change is supersession, not an unknown
        # model/transport failure, and it spends no revision attempt.
        self.assertEqual(row["reason"], "review-superseded")
        self.assertEqual(row["class"], "review")
        self.assertNotIn("attempt", row)
        self.assertEqual(row["mechanism"], "review")
        # Repeating the same stale evidence keeps the identical episode.
        again = driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["episode"]["key"], again["episode"]["key"])
        # Materially new owner input is re-evaluated as a fresh episode.
        fresh = driver.classify(pull, rows + [owner_comment("Yes, keep the scope.", 950)],
                                observation(), NOW, policy_revision=POLICY)
        self.assertNotEqual(fresh["episode"]["key"], row["episode"]["key"])

    def test_duplicate_and_out_of_order_events_converge_on_one_episode(self):
        rows = [review_claim(600),
                assessment(claim=600, cid=901, verdict="incomplete",
                           statuses=(("owner_clarification_required", "Scope?"),)),
                owner_comment("Yes, keep the existing gates.", 950)]
        forward = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        for variant in (list(reversed(rows)), rows + rows):
            with self.subTest(variant=len(variant)):
                row = driver.classify(pr(), variant, observation(), NOW,
                                      policy_revision=POLICY)
                self.assertEqual(row["class"], forward["class"])
                self.assertEqual(row["reason"], forward["reason"])
                self.assertEqual(row["episode"]["key"], forward["episode"]["key"])

    def test_no_progress_chain_escalation_is_not_overridden_by_a_revision(self):
        # The chain escalated because the same blocking evidence repeated with
        # unchanged evidence. The driver must honour that terminal decision
        # instead of dispatching the revision the raw assessment would imply.
        rows = [review_claim(600, verdict="changes_required"),
                assessment(claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "Correct the failing criterion"),),
                           findings=(finding(),))]
        rows[0]["body"] += ("\n\nNo further automatic revision: the same blocking "
                            "findings or actionable criteria persisted with unchanged "
                            "evidence.")
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "escalated")
        self.assertFalse(row["dispatchable"])
        self.assertEqual(row["reason"], "review-no-progress")
        # The escalation is durable: a duplicate sweep stays a no-op.
        again = driver.classify(pr(), rows, observation(), NOW,
                                policy_revision=POLICY,
                                recorded={row["episode"]["key"]})
        self.assertEqual(again["class"], "escalated")
        self.assertFalse(again["dispatchable"])
        # Exactly one deduplicated escalation is written; a later sweep no-ops.
        decision = driver.episode_decision(row, rows, pr())
        self.assertEqual(decision["action"], "create")
        self.assertEqual(decision["body"].splitlines()[0].split("outcome=")[1].split()[0],
                         "escalated")
        stored = rows + [comment(decision["body"], 1000)]
        self.assertEqual(driver.episode_decision(
            driver.classify_with_ledger(pr(), stored, observation(), NOW,
                                        policy_revision=POLICY),
            stored, pr())["action"], "no-op")

    def test_restart_resumes_the_recorded_episode_without_redispatch(self):
        rows = [review_claim(600, verdict="changes_required"),
                assessment(claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "Correct the failing criterion"),))]
        first = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(first["class"], "revision")
        self.assertTrue(first["dispatchable"])
        # A restarted process reloads the durable episode record: same key,
        # no second dispatch, no new attempt.
        restarted = driver.classify(pr(), rows, observation(), NOW,
                                    policy_revision=POLICY,
                                    recorded={first["episode"]["key"]})
        self.assertEqual(restarted["episode"]["key"], first["episode"]["key"])
        self.assertTrue(restarted["episode_recorded"])
        self.assertFalse(restarted["dispatchable"])

    def test_review_command_while_a_revision_is_active_is_deferred(self):
        # A /ai review arriving while a branch revision is queued/active is not
        # a second dispatch: the active worker owns the PR, so the request is
        # deferred to the next correct-head review after publication.
        rows = [review_claim(650, head="f" * 40, verdict="changes_required"),
                assessment(head="f" * 40, claim=650, cid=902),
                comment("<!-- central-ai-revision comment=7 status=accepted run=11 -->", 960),
                owner_comment("/ai review", 951)]
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "in-flight")
        self.assertFalse(row["dispatchable"])
        self.assertEqual(row["disposition"], "deferred")
        # Once the revision terminates on the published head, the same command
        # converges on exactly one correct-head review; the old pinned head is
        # superseded rather than reviewed again.
        published = [review_claim(650, head="f" * 40, verdict="changes_required"),
                     assessment(head="f" * 40, claim=650, cid=902),
                     comment("<!-- central-ai-revision comment=7 status=completed run=11 -->", 960),
                     owner_comment("/ai review", 951)]
        pull = pr(head="a" * 40)
        after = driver.classify(pull, published, observation(), NOW,
                                policy_revision=POLICY)
        self.assertEqual(after["class"], "review")
        self.assertTrue(after["dispatchable"])
        self.assertEqual(after["reason"], "review-superseded")
        duplicate = driver.classify(pull, published, observation(), NOW,
                                    policy_revision=POLICY,
                                    recorded={after["episode"]["key"]})
        self.assertFalse(duplicate["dispatchable"])

    def test_owner_review_command_does_not_displace_active_ci_remediation(self):
        pull = pr(checks=[check(name, "failure") for name in REQUIRED])
        rows = [remediation(head=HEAD, attempt=1, maximum=3, status="escalated", kind="ci"),
                owner_comment("/ai review", 950)]
        row = driver.classify(pull, rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "ci-remediation")
        self.assertTrue(row["dispatchable"])

    def test_557_replay_after_two_progressing_rounds_dispatches_once(self):
        # Rounds 1-2 changed the findings; round 3 is still a valid blocking
        # assessment with CI green and no owner clarification. Exactly one
        # bounded revision is dispatched and the duplicate sweep is a no-op.
        rows = [review_claim(600, verdict="changes_required"),
                assessment(claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "First criterion"),)),
                assessment(claim=600, cid=902, verdict="changes_required",
                           statuses=(("unmet", "Second criterion"),)),
                assessment(claim=600, cid=903, verdict="changes_required",
                           statuses=(("unmet", "Third criterion"),),
                           findings=(finding(),))]
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "revision")
        self.assertTrue(row["dispatchable"])
        again = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY,
                                recorded={row["episode"]["key"]})
        self.assertFalse(again["dispatchable"])

    def test_557_replay_material_key_is_fresh_across_rounds_and_attempt_is_recorded(self):
        # A prior round's durable episode must not absorb the round-3
        # assessment. Progress onto a new head mints a fresh material key and a
        # fresh attempt that the episode ledger records.
        old_head = "1" * 40
        first_rows = [review_claim(600, head=old_head, verdict="changes_required"),
                      assessment(head=old_head, claim=600, cid=901,
                                 verdict="changes_required",
                                 statuses=(("unmet", "First criterion"),))]
        first = driver.classify(pr(head=old_head), first_rows, observation(), NOW,
                                policy_revision=POLICY)
        self.assertEqual(first["class"], "revision")
        recorded = {first["episode"]["key"]}
        head = "2" * 40
        rows = [review_claim(600, head=head, verdict="changes_required"),
                assessment(head=head, claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "First criterion"),)),
                assessment(head=head, claim=600, cid=902, verdict="changes_required",
                           statuses=(("unmet", "Second criterion"),)),
                assessment(head=head, claim=600, cid=903, verdict="changes_required",
                           statuses=(("unmet", "Third criterion"),),
                           findings=(finding(),))]
        pull = pr(head=head)
        row = driver.classify(pull, rows, observation(), NOW,
                              policy_revision=POLICY, recorded=recorded)
        self.assertNotEqual(row["episode"]["key"], first["episode"]["key"])
        self.assertTrue(row["dispatchable"])
        decision = driver.episode_decision(row, rows, pull)
        self.assertEqual(decision["action"], "create")
        self.assertEqual(decision["attempt"], 1)
        stored = rows + [comment(decision["body"], 1000)]
        self.assertEqual(driver.episode_decision(
            driver.classify_with_ledger(pull, stored, observation(), NOW,
                                        policy_revision=POLICY),
            stored, pull)["action"], "no-op")

    def test_no_change_revision_converges_to_one_exact_head_review(self):
        # A completed diagnostic revision pushed no commit. Re-dispatching the
        # same revision would be an absorbing loop; one exact-head review of the
        # unchanged snapshot converges without an artificial commit.
        rows = [review_claim(600, verdict="changes_required"),
                assessment(claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "Correct the failing criterion"),)),
                comment("<!-- central-ai-revision comment=7 status=completed run=11 -->\n"
                        "### Central AI revision completed\n\n"
                        "The agent completed its diagnostic run against the existing PR "
                        "head without producing code changes. No commit was pushed and no "
                        "new CI run was triggered.", 960)]
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "review")
        self.assertEqual(row["reason"], "review-no-change-revision")
        self.assertTrue(row["dispatchable"])
        again = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY,
                                recorded={row["episode"]["key"]})
        self.assertFalse(again["dispatchable"])
        # A later assessment consumes the no-change record: ordinary routing resumes.
        later = [review_claim(700, verdict="changes_required"),
                 assessment(claim=700, cid=970, verdict="changes_required",
                            statuses=(("unmet", "Still failing"),))]
        later_row = driver.classify(pr(), rows + later, observation(), NOW,
                                    policy_revision=POLICY)
        self.assertEqual(later_row["class"], "revision")

    def test_no_change_revision_does_not_swallow_a_newer_owner_request(self):
        # A completed no-change revision normally converges on one exact-head
        # review. A newer explicit revise is authoritative input, not part of
        # that unchanged snapshot, so it must still spend the bounded revision.
        rows = [review_claim(600, verdict="changes_required"),
                assessment(claim=600, cid=901, verdict="changes_required",
                           statuses=(("unmet", "Correct the failing criterion"),)),
                comment("<!-- central-ai-revision comment=7 status=completed run=11 -->\n"
                        "The agent completed its diagnostic run against the existing PR "
                        "head without producing code changes. No commit was pushed.", 960)]
        baseline = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(baseline["reason"], "review-no-change-revision")
        rows.append(owner_comment("/ai revise tighten the guard", 970))
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["class"], "revision")
        self.assertTrue(row["dispatchable"])

    def test_554_answer_that_merely_mentions_merge_gates_is_reassessed(self):
        # #554's clarification answer mentioned the security and merge gates.
        # "merge" is not a revision verb (the merge gate owns merging), so a
        # polite answer about preserving them must not churn the head.
        rows = [review_claim(600),
                assessment(claim=600, cid=901, verdict="incomplete",
                           statuses=(("owner_clarification_required",
                                      "Is the existing security decision acceptable?"),))]
        answer = owner_comment(
            "Please keep the existing security and merge gates; they still satisfy #529.",
            950)
        row = driver.classify(pr(), rows + [answer], observation(), NOW,
                              policy_revision=POLICY)
        self.assertEqual(row["class"], "review")
        self.assertEqual(row["reason"], "review-clarification-reassessment")
        self.assertTrue(row["dispatchable"])

    def test_lifecycle_disposition_is_one_reason_coded_outcome(self):
        cases = {
            (("review", "review-superseded")): "superseded",
            (("in-flight", "active-revision")): "deferred",
            (("escalated", "owner-clarification-required")): "terminal-owner-escalation",
            (("handover", "handover-ready")): "accepted-assessment",
            (("review", "review-failed-transport")): "retry-pending",
            (("review", "review-missing")): "active-review",
            (("revision", "assessment-driven-revision")): "revision-pending",
        }
        for (kind, reason), expected in cases.items():
            with self.subTest(kind=kind, reason=reason):
                self.assertEqual(
                    driver.disposition({"class": kind, "reason": reason}), expected)
        # The episode telemetry records the same code, not a second taxonomy.
        rows = [review_claim(650, head="f" * 40, verdict="changes_required"),
                assessment(head="f" * 40, claim=650, cid=902)]
        row = driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)
        self.assertEqual(row["disposition"], "superseded")
        self.assertIn(f"- Disposition: {row['disposition']}",
                      driver.episode_body(row, ["initial"]))


    def test_pending_review_without_a_worker_is_sweep_owned_not_owner_action(self):
        # A review claim in progress whose worker is gone (stale) is still an
        # outstanding review: the sweep reconciles it. It must not become an
        # owner decision merely because no worker is currently running.
        claim = comment("<!-- central-ai-advisory-review comment=60 -->\n"
                        f"### Independent AI review: in progress\nReviewed commit: `{HEAD}`",
                        60, minutes_ago=120)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            observation = {
                "repository": REPO, "owner": OWNER, "automation_author": AUTHOR,
                "approved_base": "main", "required_checks": REQUIRED,
                "policy_context": "central-ai/ai-policy", "now": at(),
                "pull_requests": [{**pr(), "comments": [claim]}], "issues": [],
                "recent_runs": [], "settings": {}, "merged_pull_requests": [],
                "heartbeat": {}}
            plan = watchdog.driver_plan(observation, NOW, POLICY)
        self.assertEqual([(row["class"], row["action"]) for row in plan],
                         [("review", "sweep")])
        self.assertIsNone(plan[0]["decision"])


class RequestClassification(unittest.TestCase):
    """Mixed and inflected owner feedback keeps its genuine request (#558)."""

    def test_mixed_feedback_keeps_the_request(self):
        self.assertTrue(driver.requests_change(
            "Please keep the security gate and fix the flaky retry test."))
        self.assertTrue(driver.requests_change(
            "Keep the current API and add the missing null check."))

    def test_negated_and_declarative_forms(self):
        self.assertFalse(driver.requests_change("Please don't change the security gate."))
        self.assertFalse(driver.requests_change(
            "Please keep the existing security gate; no change is needed."))
        self.assertFalse(driver.requests_change("no need to fix"))
        self.assertTrue(driver.requests_change("The null case should be handled."))


class OwnershipGate(unittest.TestCase):
    """Central never claims remediation on PRs it does not own (#677).

    Regression: watchdog.collect() reads every open PR and the driver
    dispatch-classified failed checks with no ownership check, so an
    owner-authored PR with a failing required check received a recovery
    episode (outcome=dispatched) whose silent gate denial was then a
    permanent no-op. Every case here fails against the previous code.
    """

    def failing_required_check(self, **change):
        return pr(checks=[check(name, "failure") for name in REQUIRED], **change)

    def classify(self, pull):
        return driver.classify(pull, [], observation(), NOW, policy_revision=POLICY)

    def test_owner_authored_pr_with_a_failing_required_check_is_not_claimed(self):
        row = self.classify(self.failing_required_check(
            user={"login": OWNER, "type": "User"}))
        self.assertEqual(row["class"], "not-owned")
        self.assertEqual(row["reason"], "not-central-owned")
        self.assertFalse(row["dispatchable"])
        self.assertIsNone(driver.dispatch_request(row))
        self.assertEqual(driver.episode_decision(row, [], pr()), {"action": "skip",
                                                                  "key": row["episode"]["key"],
                                                                  "reason": "not-owned"})

    def test_wrong_branch_bot_pr_is_not_claimed(self):
        pull = self.failing_required_check()
        pull["head"]["ref"] = "feature/coach-clue"
        row = self.classify(pull)
        self.assertEqual(row["class"], "not-owned")
        self.assertFalse(row["dispatchable"])

    def test_spoofed_marker_without_automation_author_is_not_claimed(self):
        # A human cannot gain ownership by pasting the generated marker.
        row = self.classify(self.failing_required_check(
            user={"login": OWNER, "type": "User"},
            body="<!-- central-ai-generated-pr -->"))
        self.assertEqual(row["class"], "not-owned")

    def test_fork_head_ai_branch_is_not_claimed(self):
        pull = self.failing_required_check()
        pull["head"]["repo"]["full_name"] = "mallory/fork"
        row = self.classify(pull)
        self.assertEqual(row["class"], "not-owned")

    def test_missing_marker_bot_ai_branch_is_not_claimed(self):
        row = self.classify(self.failing_required_check(body="A plain PR body."))
        self.assertEqual(row["class"], "not-owned")

    def test_wrong_base_is_not_claimed(self):
        pull = self.failing_required_check()
        pull["base"]["ref"] = "develop"
        row = self.classify(pull)
        self.assertEqual(row["class"], "not-owned")

    def test_dispatch_observation_writes_nothing_and_dispatches_nothing(self):
        pull = self.failing_required_check(user={"login": OWNER, "type": "User"})
        pull = {**pull, "comments": []}
        store, calls = [], []

        def read_comments(target):
            return list(store)

        def write(target, body):
            store.append(comment(body, 1000 + len(store), number=target["number"]))
            return store[-1]

        def dispatch(request):
            calls.append(request)
            return {"ok": True}

        rows = driver.dispatch_observation(
            {**observation(), "pull_requests": [pull]}, read_comments, write,
            dispatch, now=NOW, policy_revision=POLICY)
        self.assertEqual(rows[0]["class"], "not-owned")
        self.assertFalse(rows[0]["dispatched"])
        self.assertEqual(store, [])
        self.assertEqual(calls, [])

    def test_held_bot_pr_receives_no_event_path_remediation_dispatch(self):
        # An ai-no-merge hold on an owned bot PR blocks classification before
        # the CI remediation the failing check would otherwise request; the
        # event router (scripts/ci-remediation/test-router.sh, section 3b)
        # enforces the same gate on the event path.
        pull = self.failing_required_check(labels=("ai-no-merge",))
        row = self.classify(pull)
        self.assertEqual(row["class"], "held")
        self.assertFalse(row["dispatchable"])
        self.assertEqual(driver.episode_decision(row, [], pull)["action"], "skip")

    def test_owner_assigned_bot_pr_is_held(self):
        row = self.classify(self.failing_required_check(
            assignees=[{"login": OWNER}]))
        self.assertEqual(row["class"], "held")
        self.assertFalse(row["dispatchable"])

    def test_bot_authored_pr_with_owner_head_commit_stays_owned(self):
        # The ownership evidence is the PR author and provenance, never the
        # head commit's author or committer: the Rudiment #698 evidence is a
        # bot-published ai/issue-<n> PR whose head commit was authored by the
        # owner's local agent (committer and author "r0w4n"), while the PR
        # itself carries the automation author and generated marker. Such a
        # PR stays owned and dispatchable; the #677 incident PR had no
        # automation author on the PR itself.
        owner_committed = self.failing_required_check(head_committed_at=at(30))
        owner_committed["head_commit"] = {
            "sha": owner_committed["head"]["sha"],
            "commit": {"author": {"name": "Rowan", "email": "r0w4n@users.noreply.github.com",
                                  "date": at(30)},
                       "committer": {"name": "Rowan",
                                     "email": "r0w4n@users.noreply.github.com",
                                     "date": at(30)}},
            "author": {"login": OWNER, "type": "User"},
            "committer": {"login": OWNER, "type": "User"}}
        row = self.classify(owner_committed)
        self.assertEqual(row["class"], "ci-remediation")
        self.assertTrue(row["dispatchable"])
        request = driver.dispatch_request(row)
        self.assertIsNotNone(request)
        # The predicate is author/marker/branch/base provenance: commit
        # authorship is not part of it, so an owner-authored head commit on
        # an owned PR cannot flip ownership either way.
        self.assertTrue(policy.is_central_owned(owner_committed, REPO, "main", AUTHOR))

    def test_owned_pr_with_failing_check_is_still_dispatchable(self):
        row = self.classify(self.failing_required_check())
        self.assertEqual(row["class"], "ci-remediation")
        request = driver.dispatch_request(row)
        self.assertEqual(request["mechanism"], "remediate")
        self.assertEqual(request["inputs"]["pr_number"], "42")

    def test_liveness_reports_the_non_owned_pr_without_obligations(self):
        # The audit names every non-owned pull request explicitly instead of
        # silently omitting it, and projects no obligation for it (#677).
        import liveness
        pull = {**self.failing_required_check(
            user={"login": OWNER, "type": "User"}), "comments": []}
        seen = {**observation(), "pull_requests": [pull], "issues": [],
                "recent_runs": [], "settings": {}, "merged_pull_requests": [],
                "heartbeat": {"watchdog_last_success": at(5),
                              "reconciler_last_success": at(5)}}
        report = liveness.audit(seen)
        self.assertEqual(report["obligations"], [])
        self.assertIn(f"{REPO}#42", report["not_owned"])
        markdown = liveness.render_markdown(report)
        self.assertIn("Pull requests Central does not own", markdown)
        self.assertIn(f"`{REPO}#42`", markdown)


class DispatchLease(unittest.TestCase):
    """A dispatched episode is a lease, never a permanent no-op (#677)."""

    def setUp(self):
        # A clean owned PR with green checks and no mechanism records: the
        # classification is a missing exact-head review, the same transition
        # the incident PR was denied.
        self.pull = pr()
        self.rows = []
        self.seen = observation()
        self.classification = driver.classify(self.pull, self.rows, self.seen, NOW,
                                              policy_revision=POLICY)
        self.assertEqual(self.classification["class"], "review")

    def record(self, body, cid, minutes_ago=10):
        return comment(body, cid, minutes_ago=minutes_ago,
                       number=self.pull["number"])

    def dispatched_record(self, cid=1000, minutes_ago=10, attempt=1):
        body = driver.episode_body(self.classification, ["initial"],
                                   outcome="dispatched", attempt=attempt)
        return self.record(body, cid, minutes_ago=minutes_ago)

    def test_fresh_dispatched_episode_within_the_lease_is_a_no_op(self):
        rows = self.rows + [self.dispatched_record(minutes_ago=5)]
        decision = driver.episode_decision(self.classification, rows, self.pull, NOW)
        self.assertEqual(decision["action"], "no-op")

    def test_dispatched_episode_with_a_mechanism_record_is_a_no_op(self):
        # The remediation mechanism wrote its status record after the episode:
        # the dispatch was honoured, so the episode never retries underneath.
        remediation_row = remediation(number=self.pull["number"],
                                      head=self.pull["head"]["sha"],
                                      attempt=1, maximum=3, status="in_progress",
                                      cid=1010, minutes_ago=30)
        rows = self.rows + [self.dispatched_record(minutes_ago=90),
                            remediation_row]
        decision = driver.episode_decision(self.classification, rows, self.pull, NOW)
        self.assertEqual(decision["action"], "no-op")

    def test_aged_dispatched_episode_with_no_mechanism_record_retries_once(self):
        # This is the #677 incident: outcome=dispatched was recorded, the gate
        # denied silently with no callback, and the recorded key stayed a
        # permanent no-op for 6+ hours. The lease converts it into exactly one
        # more bounded attempt while the cap allows.
        rows = self.rows + [self.dispatched_record(minutes_ago=90)]
        decision = driver.episode_decision(self.classification, rows, self.pull, NOW)
        self.assertEqual(decision["action"], "create")
        self.assertEqual(decision["attempt"], 2)
        self.assertEqual(decision["retry_reason"], "dispatch-lease-expired")

    def test_aged_dispatched_episode_without_a_clock_stays_conservative(self):
        rows = self.rows + [self.dispatched_record(minutes_ago=90)]
        # No verifiable "now": the lease cannot be proven expired, so the
        # episode is not replayed blindly.
        decision = driver.episode_decision(self.classification, rows, self.pull)
        self.assertEqual(decision["action"], "no-op")

    def test_aged_dispatched_episode_at_the_cap_escalates_by_name(self):
        body = driver.episode_body(self.classification, ["initial"],
                                   outcome="dispatched", attempt=3)
        rows = self.rows + [self.record(body, 1000, minutes_ago=90)]
        decision = driver.episode_decision(self.classification, rows, self.pull, NOW)
        self.assertEqual(decision["action"], "escalate")
        self.assertEqual(decision["escalation_reason"],
                         "escalated-dispatch-lease-expired")
        self.assertIn("recorded nothing within its lease", decision["body"])
        # Writing the escalation ends the episode: a later sweep is a no-op.
        store = [self.record(body, 1000, minutes_ago=90)]

        def write(escalation_body):
            store.append(self.record(escalation_body, 1001, minutes_ago=1))
            return store[-1]

        result = driver.execute_episode(
            self.pull, self.classification, decision, lambda: list(store), write,
            lambda request: self.fail("an expired-lease cap must not dispatch"))
        self.assertEqual(result["reason"], "escalated-dispatch-lease-expired")
        after = driver.episode_decision(
            driver.classify(self.pull, self.rows + store, self.seen, NOW,
                            policy_revision=POLICY),
            self.rows + store, self.pull, NOW)
        self.assertEqual(after["action"], "no-op")

    def test_leased_retry_never_exceeds_the_attempt_cap(self):
        rows = self.rows + [self.dispatched_record(minutes_ago=90)]
        first = driver.episode_decision(self.classification, rows, self.pull, NOW)
        self.assertEqual((first["action"], first["attempt"]), ("create", 2))
        # Recording the lease retry and aging it again reaches the cap:
        # escalation, never a third or fourth attempt.
        second_body = driver.episode_body(self.classification, ["initial"],
                                          outcome="dispatched", attempt=2)
        aged = rows + [self.record(second_body, 1001, minutes_ago=90)]
        second = driver.episode_decision(self.classification, aged, self.pull, NOW)
        self.assertEqual((second["action"], second["attempt"]), ("create", 3))
        third_body = driver.episode_body(self.classification, ["initial"],
                                         outcome="dispatched", attempt=3)
        capped = aged + [self.record(third_body, 1002, minutes_ago=90)]
        third = driver.episode_decision(self.classification, capped, self.pull, NOW)
        self.assertEqual(third["action"], "escalate")
        self.assertEqual(third["escalation_reason"],
                         "escalated-dispatch-lease-expired")


class EpisodeRelease(unittest.TestCase):
    """Recorded episodes on PRs Central does not own are released once (#677)."""

    def setUp(self):
        self.pull = pr(user={"login": OWNER, "type": "User"},
                       body="An owner-authored change.")
        self.store = []

    def write_classification(self, pull=None, classification=None, outcome="dispatched"):
        """Simulate an episode recorded by the previous implementation."""
        pull = pull or pr()
        if classification is None:
            classification = driver.classify(pull, [], observation(), NOW,
                                             policy_revision=POLICY)
        self.store.append(comment(driver.episode_body(classification, ["initial"],
                                                       outcome=outcome),
                                  1000 + len(self.store), number=pull["number"]))
        return classification

    def read(self):
        return list(self.store)

    def write(self, body):
        self.store.append(comment(body, 1000 + len(self.store),
                                  number=self.pull["number"]))
        return self.store[-1]

    def test_recorded_dispatched_episode_is_released_exactly_once(self):
        recorded = self.write_classification()
        released = driver.release_episodes(self.pull, self.read, self.write)
        self.assertEqual(len(released), 1)
        self.assertTrue(released[0]["released"])
        marker = first(self.store[-1])
        self.assertIn("outcome=released", marker)
        self.assertIn(f"key={recorded['episode']['key']}", marker)
        self.assertIn("Central recorded this recovery episode before proving "
                      "it owns the pull request", self.store[-1]["body"])
        # The original stays as audit history.
        self.assertEqual(len(self.store), 2)
        self.assertIn("outcome=dispatched", first(self.store[0]))
        # Idempotent: a repeated pass writes nothing.
        again = driver.release_episodes(self.pull, self.read, self.write)
        self.assertEqual(again, [])
        self.assertEqual(len(self.store), 2)

    def test_terminal_outcomes_are_history_not_claims(self):
        classification = driver.classify(pr(), [], observation(), NOW,
                                         policy_revision=POLICY)
        for outcome in ("escalated", "completed", "ambiguous"):
            self.store.append(comment(
                driver.episode_body(classification, ["initial"], outcome=outcome),
                1000 + len(self.store), number=self.pull["number"]))
        self.assertEqual(driver.release_episodes(self.pull, self.read, self.write), [])
        self.assertEqual(len(self.store), 3)

    def test_released_episode_records_terminate_in_the_ledger(self):
        recorded = self.write_classification()
        driver.release_episodes(self.pull, self.read, self.write)
        ledger = driver.episode_ledger(self.store, self.pull)
        self.assertEqual(ledger[recorded["episode"]["key"]]["outcome"], "released")
        self.assertEqual(driver.pending_releases(self.store, self.pull), [])
        # The driver classifies the non-owned PR as not-owned and never
        # re-creates the released episode.
        row = driver.classify(self.pull, self.store, observation(), NOW,
                              policy_revision=POLICY)
        self.assertEqual(row["class"], "not-owned")
        self.assertEqual(driver.episode_decision(row, self.store, self.pull)["action"],
                         "skip")

    def test_concurrent_releases_converge_on_one_record(self):
        recorded = self.write_classification()

        def racy_write(body):
            # A concurrent pass lands its release first.
            self.store.append(comment(body, 900, number=self.pull["number"]))
            mine = comment(body, 1001, number=self.pull["number"])
            self.store.append(mine)
            return mine

        released = driver.release_episodes(self.pull, self.read, racy_write)
        self.assertEqual(len(released), 1)
        self.assertTrue(released[0]["duplicate"])
        self.assertEqual(released[0]["winner"], 900)
        keys = {row["key"] for row in driver.episode_records(self.store, self.pull)
                if row["outcome"] == "released"}
        self.assertEqual(keys, {recorded["episode"]["key"]})


class DriverReleasePass(unittest.TestCase):
    """The sweep releases claimed episodes on pull requests it does not own."""

    def test_ownership_gate_in_driver_plan_and_pass(self):
        pull = pr(user={"login": OWNER, "type": "User"},
                  body="An owner-authored change.",
                  checks=[check(name, "failure") for name in REQUIRED])
        recorded = driver.classify(pr(), [], observation(), NOW,
                                   policy_revision=POLICY)
        episode_comment = comment(
            driver.episode_body(recorded, ["initial"], outcome="dispatched"),
            1000, number=pull["number"])
        pull = {**pull, "comments": [episode_comment]}
        seen = {**observation(), "pull_requests": [pull], "issues": [],
                "recent_runs": [], "settings": {}, "merged_pull_requests": [],
                "heartbeat": {}}
        store = [episode_comment]

        def fake_gh(endpoint, *args):
            method = args[args.index("-X") + 1] if "-X" in args else "GET"
            if method == "GET":
                return json.dumps([store])
            store.append(comment(args[[i + 1 for i, a in enumerate(args)
                                       if a == "-f"][0]][5:],
                                  2000 + len(store), number=42))
            return json.dumps({"id": store[-1]["id"]})

        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), \
                patch.object(watchdog.review, "gh", fake_gh), \
                patch.object(watchdog.review, "pages",
                             lambda endpoint: [list(store)]):
            plan = watchdog.driver_plan(seen, NOW, POLICY)
            self.assertEqual([(row["class"], row["action"]) for row in plan],
                             [("not-owned", "release")])
            results = watchdog.drive_live(
                seen, {"remediate": "central-ai-task.yml",
                       "revise": "central-ai-task.yml"}, max_actions=3)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["class"], "not-owned")
        released = results[0]["released"]
        self.assertEqual(len(released), 1)
        self.assertTrue(released[0]["released"])
        self.assertIn("outcome=released", first(store[-1]))
        markdown = watchdog.render_driver_markdown(results)
        self.assertIn("Central does not own", markdown)

    def test_not_owned_pr_without_claims_is_an_explicit_skip(self):
        pull = pr(user={"login": OWNER, "type": "User"},
                  body="An owner-authored change.")
        pull = {**pull, "comments": []}
        seen = {**observation(), "pull_requests": [pull], "issues": [],
                "recent_runs": [], "settings": {}, "merged_pull_requests": [],
                "heartbeat": {}}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            plan = watchdog.driver_plan(seen, NOW, POLICY)
        self.assertEqual([(row["class"], row["action"], row["skip"]) for row in plan],
                         [("not-owned", "skip", "not-owned")])
        markdown = watchdog.render_driver_markdown(
            [{"number": 42, "class": "not-owned", "reason": "not-central-owned",
              "skip": "not-owned", "writes": 0}])
        self.assertIn("skipped (not-owned): not-central-owned", markdown)

    def test_more_pending_releases_than_the_budget_drain_over_passes(self):
        # A non-owned PR with more claimed episodes than one pass's write
        # budget must not be starved forever: each pass releases what fits,
        # and successive passes drain the backlog (#677 review finding).
        pull = pr(user={"login": OWNER, "type": "User"},
                  body="An owner-authored change.")
        store = []
        for index in range(4):
            classification = driver.classify(pr(), [], observation(), NOW,
                                             policy_revision=POLICY)
            body = driver.episode_body(classification, ["initial"],
                                       outcome="dispatched")
            # Four distinct episode keys on the same PR.
            marker = body.split("\n", 1)[0].replace(
                f"key={classification['episode']['key']}",
                f"key={index:064x}", 1)
            store.append(comment(marker + "\n" + body.split("\n", 1)[1],
                                 1000 + index, number=pull["number"]))
        self.assertEqual(len(driver.pending_releases(store, pull)), 4)
        pull = {**pull, "comments": list(store)}
        seen = {**observation(), "pull_requests": [pull], "issues": [],
                "recent_runs": [], "settings": {}, "merged_pull_requests": [],
                "heartbeat": {}}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            first_pass = watchdog.driver_plan(seen, NOW, POLICY, max_writes=3)
            self.assertEqual([(row["class"], row["action"]) for row in first_pass],
                             [("not-owned", "release")])
            planned = first_pass[0]["decision"]["pending"]
            deferred = first_pass[0]["decision"]["deferred"]
            self.assertEqual((len(planned), deferred), (3, 1))
            # The bounded subset releases three keys; one remains.

            def write_release(body):
                store.append(comment(body, 2000 + len(store), number=42))
                return store[-1]

            released = driver.release_episodes(pull, lambda: list(store),
                                               write_release, records=planned)
            self.assertEqual([row["released"] for row in released], [True] * 3)
            self.assertEqual(len(driver.pending_releases(store, pull)), 1)
            # The next pass plans the remaining key without starvation.
            second_pass = watchdog.driver_plan(
                {**seen, "pull_requests": [{**pull, "comments": list(store)}]},
                NOW, POLICY, max_writes=3)
            self.assertEqual((len(second_pass[0]["decision"]["pending"]),
                              second_pass[0]["decision"]["deferred"]), (1, 0))


class OwnershipPredicateParity(unittest.TestCase):
    """Every ownership surface agrees on one predicate (#677)."""

    def pr_variant(self, *, author=AUTHOR, head_ref="ai/issue-42",
                   head_repo=REPO, base_ref="main", body="<!-- central-ai-generated-pr -->"):
        pull = pr(user={"login": author, "type": "Bot"}, body=body)
        pull["head"]["ref"] = head_ref
        pull["head"]["repo"]["full_name"] = head_repo
        pull["base"]["ref"] = base_ref
        return pull

    def test_predicate_parity_fixture(self):
        owned = self.pr_variant()
        not_owned = {
            "wrong author": self.pr_variant(author="someone-else"),
            "wrong branch": self.pr_variant(head_ref="feature/x"),
            "fork head": self.pr_variant(head_repo="mallory/fork"),
            "wrong base": self.pr_variant(base_ref="develop"),
            "spoofed or missing marker": self.pr_variant(body="no marker"),
        }
        # The shared predicate, the liveness projection and the dispatch
        # authorisation contract all agree on every fixture.
        for name, pull in not_owned.items():
            with self.subTest(case=name):
                self.assertFalse(policy.is_central_owned(
                    pull, REPO, "main", AUTHOR))
                self.assertFalse(liveness.is_automation_pr(pull, observation()))
                self.assertFalse(policy.eligible(pull, REPO, "main", AUTHOR))
        with self.subTest(case="owned"):
            self.assertTrue(policy.is_central_owned(owned, REPO, "main", AUTHOR))
            self.assertTrue(liveness.is_automation_pr(owned, observation()))
            self.assertTrue(policy.eligible(owned, REPO, "main", AUTHOR))
        # The recovery driver consumes the same predicate: a non-owned pull
        # request never reaches a dispatchable class.
        for name, pull in not_owned.items():
            with self.subTest(driver_case=name):
                row = driver.classify(pull, [], observation(), NOW,
                                      policy_revision=POLICY)
                self.assertEqual(row["class"], "not-owned")
                self.assertFalse(row["dispatchable"])


class ReceiverObservation(unittest.TestCase):
    """#615: a dispatched request is observed, never blindly replayed."""

    def setUp(self):
        self.pull = pr()
        self.rows = [review_claim(600),
                     assessment(claim=600, cid=901, statuses=(
                         ("unmet", "Finish the criterion"),))]
        for row in self.rows:
            row["created_at"] = row["updated_at"] = at(180)
        self.obs = observation()
        self.classification = driver.classify(
            self.pull, self.rows, self.obs, NOW, policy_revision=POLICY)
        self.assertEqual(self.classification["class"], "revision")
        body = driver.episode_body(self.classification, ["initial"],
                                   outcome="dispatched", attempt=1,
                                   receiver_run=50918108249, caller="a" * 64)
        self.episode = comment(body, 1000, minutes_ago=90,
                               number=self.pull["number"])

    def obs_with(self, runs=(), unknowns=(), callers=None):
        return {**self.obs, "recent_runs": list(runs), "unknowns": list(unknowns),
                "caller_contracts": dict(
                    callers if callers is not None
                    else {"central-ai-task.yml": "a" * 64})}

    def workflow_run(self, status="completed", conclusion="failure", minutes_ago=89,
            run_id=50918108249, **change):
        # Production consumer shape: installed receivers are titled
        # ``OpenCode AI task`` with an empty pull_requests array.
        row = {"id": run_id, "status": status, "conclusion": conclusion,
               "event": "workflow_dispatch", "head_branch": "main",
               "head_sha": BASE, "path": ".github/workflows/central-ai-task.yml",
               "display_title": "OpenCode AI task", "pull_requests": [],
               "created_at": at(minutes_ago),
               "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}"}
        row.update(change)
        return row

    def decide(self, runs=(), unknowns=(), rows=None, classification=None,
               callers=None):
        return driver.episode_decision(
            classification or self.classification,
            rows if rows is not None else self.rows + [self.episode],
            self.pull, NOW, observation=self.obs_with(runs, unknowns, callers))

    def test_rejected_before_start_holds_and_content_digest_alone_is_not_correction(self):
        # Drum-converter #146: the run failed auth in seconds, no PR record.
        # The consumer receiver shape has a generic title and no PR link; the
        # persisted run id binds it to this attempt.
        decision = self.decide(runs=[self.workflow_run()])
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-rejected-awaiting-correction")
        self.assertEqual(decision["receiver"]["state"], "rejected-before-start")
        self.assertEqual(decision["receiver"]["run"], 50918108249)
        self.assertFalse(decision["receiver"]["caller_corrected"])
        # Unchanged duplicate wake stays a no-op: no terminal record, no retry.
        again = self.decide(runs=[self.workflow_run()])
        self.assertEqual((again["action"], again["reason"]),
                         (decision["action"], decision["reason"]))
        # A changed file digest alone does not prove the failure is corrected.
        fixed = self.decide(runs=[self.workflow_run()],
                            callers={"central-ai-task.yml": "b" * 64})
        self.assertEqual(fixed["reason"], "receiver-rejected-awaiting-correction")
        # Exhausting the shared attempt budget escalates once instead of
        # retrying loop after loop.
        third = comment(driver.episode_body(
            self.classification, ["initial"], outcome="dispatched", attempt=3,
            receiver_run=50918108249, caller="b" * 64),
            1001, minutes_ago=88, number=self.pull["number"])
        capped = self.decide(runs=[self.workflow_run(minutes_ago=87)],
                             rows=self.rows + [self.episode, third],
                             callers={"central-ai-task.yml": "c" * 64})
        self.assertEqual(capped["action"], "escalate")
        self.assertEqual(capped["escalation_reason"],
                         "escalated-dispatch-rejected-before-start")
        self.assertIn("50918108249", capped["body"])

    def test_no_worker_times_out_after_lease_and_never_replays(self):
        decision = self.decide(runs=[])
        self.assertEqual(decision["action"], "escalate")
        self.assertEqual(decision["escalation_reason"],
                         "escalated-dispatch-timed-out")
        self.assertEqual(decision["receiver"]["state"], "timed-out")

    def test_within_grace_is_reserved(self):
        recent = comment(driver.episode_body(
            self.classification, ["initial"], outcome="dispatched", attempt=1,
            receiver_run=50918108249, caller="a" * 64),
            1000, minutes_ago=2, number=self.pull["number"])
        decision = self.decide(runs=[], rows=self.rows + [recent])
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-reserved")
        self.assertEqual(decision["receiver"]["state"], "reserved")

    def test_accepted_then_rejected_is_failed_after_start(self):
        accepted = comment(
            "<!-- central-ai-revision comment=901 status=accepted run=50918108249 -->",
            1001, minutes_ago=88, number=self.pull["number"])
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=89)], rows=self.rows + [self.episode, accepted])
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-failed-after-start")
        self.assertEqual(decision["receiver"]["state"], "failed-after-start")

    def test_failed_worker_with_validated_checkpoint_retries_once(self):
        accepted = comment(
            "<!-- central-ai-revision comment=901 status=accepted run=50918108249 -->",
            1001, minutes_ago=88, number=self.pull["number"])
        failed = comment(
            "<!-- central-ai-revision comment=901 status=failed run=50918108249 -->\n"
            "Checkpoint validation: passed", 1002, minutes_ago=87,
            number=self.pull["number"])
        classification = {**self.classification,
                          "reason": "validated-checkpoint-resume",
                          "mechanism_attempt": 2}
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=89)],
            rows=self.rows + [self.episode, accepted, failed],
            classification=classification)
        self.assertEqual(decision["action"], "create")
        self.assertEqual(decision["attempt"], 2)
        self.assertEqual(decision["retry_reason"],
                         "receiver-failed-checkpoint-retry")

    def test_late_start_is_observed_running_not_replayed(self):
        decision = self.decide(runs=[self.workflow_run(status="in_progress",
                                              conclusion=None, minutes_ago=5)])
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-running")
        self.assertEqual(decision["receiver"]["state"], "worker-started")
        # A duplicate wake produces the same truthful no-op.
        again = self.decide(runs=[self.workflow_run(
            status="in_progress", conclusion=None, minutes_ago=5)])
        self.assertEqual((again["action"], again["reason"], again["receiver"]),
                         (decision["action"], decision["reason"], decision["receiver"]))

    def test_accepted_run_waiting_to_start(self):
        decision = self.decide(runs=[self.workflow_run(status="queued", conclusion=None,
                                              minutes_ago=89)])
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-running")
        self.assertEqual(decision["receiver"]["state"], "accepted")

    def test_green_no_op_escalates_once_not_redispatched(self):
        decision = self.decide(runs=[self.workflow_run(conclusion="success")])
        self.assertEqual(decision["action"], "escalate")
        self.assertEqual(decision["escalation_reason"],
                         "escalated-dispatch-green-no-op")
        self.assertEqual(decision["receiver"]["state"], "green-no-op")

    def test_accepted_green_run_without_effect_escalates_once(self):
        accepted = comment(
            "<!-- central-ai-revision comment=901 status=accepted run=50918108249 -->",
            1001, minutes_ago=88, number=self.pull["number"])
        decision = self.decide(
            runs=[self.workflow_run(conclusion="success", minutes_ago=89)],
            rows=self.rows + [self.episode, accepted])
        self.assertEqual(decision["action"], "escalate")
        self.assertEqual(decision["escalation_reason"],
                         "escalated-dispatch-green-no-op")
        self.assertEqual(decision["receiver"]["state"], "green-no-op")

    def test_manual_or_second_mechanism_run_is_not_this_attempt(self):
        # A manual dispatch or second mechanism on the same PR/workflow/base
        # with the same generic title must not become this attempt's receiver:
        # only the persisted run id binds.
        manual = self.workflow_run(run_id=123456789, minutes_ago=88,
                                   display_title="AI task PR #42",
                                   pull_requests=[{"number": 42}])
        decision = self.decide(runs=[self.workflow_run(), manual])
        self.assertEqual(decision["receiver"]["state"], "rejected-before-start")
        self.assertEqual(decision["receiver"]["run"], 50918108249)
        # A run without the persisted identity is never adopted by title/head.
        only_manual = self.decide(
            runs=[self.workflow_run(run_id=123456789, display_title="AI task PR #42",
                                    pull_requests=[{"number": 42}])])
        self.assertEqual(only_manual["receiver"]["state"], "timed-out")

    def test_completed_with_verifiable_effect_is_no_op(self):
        completed = comment(
            "<!-- central-ai-revision comment=901 status=completed run=50918108249 -->",
            1001, minutes_ago=80, number=self.pull["number"])
        decision = self.decide(
            runs=[self.workflow_run(conclusion="success", minutes_ago=89)],
            rows=self.rows + [self.episode, completed])
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-completed")
        self.assertEqual(decision["receiver"]["state"], "completed")

    def test_indeterminate_run_index_fails_closed_never_transfers_ownership(self):
        decision = self.decide(runs=[], unknowns=["workflow run index unavailable"])
        self.assertEqual(decision["action"], "escalate")
        self.assertEqual(decision["escalation_reason"],
                         "escalated-dispatch-observation-indeterminate")

    def test_unavailable_run_index_holds_young_attempt_then_fails_closed(self):
        # A transient observation failure at dispatch time holds through the
        # bounded read-back window; it is not an immediate terminal record.
        recent = comment(driver.episode_body(
            self.classification, ["initial"], outcome="ambiguous", attempt=1,
            caller="a" * 64), 1000, minutes_ago=1, number=self.pull["number"])
        intent = comment(driver.episode_body(
            self.classification, ["initial"], outcome="dispatched", attempt=1,
            caller="a" * 64), 999, minutes_ago=2, number=self.pull["number"])
        rows = self.rows + [intent, recent]
        held = self.decide(runs=[], unknowns=["workflow run index unavailable"],
                           rows=rows)
        self.assertEqual(held["action"], "no-op")
        self.assertEqual(held["reason"], "receiver-observation-pending")
        self.assertEqual(held["receiver"]["state"], "indeterminate")
        # Once the bounded window has passed, the outcome is terminal.
        old = comment(driver.episode_body(
            self.classification, ["initial"], outcome="ambiguous", attempt=1,
            caller="a" * 64), 1000, minutes_ago=60, number=self.pull["number"])
        escalated = self.decide(runs=[], unknowns=["workflow run index unavailable"],
                                rows=self.rows + [old])
        self.assertEqual(escalated["action"], "escalate")
        self.assertEqual(escalated["escalation_reason"],
                         "escalated-dispatch-observation-indeterminate")

    def test_run_on_wrong_head_or_branch_or_event_is_ignored(self):
        for change in ({"head_sha": HEAD}, {"head_branch": "feature"},
                       {"event": "push"},
                       {"path": ".github/workflows/other.yml"}):
            with self.subTest(change=change):
                decision = self.decide(runs=[self.workflow_run(**change)])
                self.assertEqual(decision["receiver"]["state"], "indeterminate")
                self.assertIn("scope", decision["receiver"]["reason"])

    def test_changed_head_starts_fresh_episode_for_corrected_work(self):
        moved = pr(head="d" * 40)
        classification = driver.classify(
            moved, self.rows + [self.episode], self.obs, NOW, policy_revision=POLICY)
        self.assertNotEqual(classification["episode"]["key"],
                            self.classification["episode"]["key"])
        decision = driver.episode_decision(
            classification, self.rows + [self.episode], moved, NOW,
            observation=self.obs_with([self.workflow_run()]))
        self.assertEqual(decision["action"], "create")
        self.assertEqual(decision["attempt"], 1)

    def test_truncated_repository_index_does_not_reject_visible_receiver(self):
        # Central's run index has thousands of older runs; truncation is only
        # unknown when the episode's own time window is not covered.
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=89)],
            unknowns=["workflow run index truncated to the latest 100"])
        self.assertEqual(decision["receiver"]["state"], "rejected-before-start")
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-rejected-awaiting-correction")

    def test_truncated_index_with_uncovered_window_stays_indeterminate(self):
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=5, run_id=50918108250,
                                    display_title="AI task PR #999")],
            unknowns=["workflow run index truncated to the latest 100"])
        self.assertEqual(decision["receiver"]["state"], "indeterminate")
        self.assertIn("not covered", decision["receiver"]["reason"])
        self.assertEqual(decision["action"], "escalate")

    def test_manual_dispatch_for_other_pull_request_is_not_this_receiver(self):
        decision = self.decide(runs=[self.workflow_run(
            run_id=123456789, display_title="AI task PR #999")])
        self.assertEqual(decision["receiver"]["state"], "timed-out")

    def test_unattributable_run_is_not_receiver_evidence(self):
        decision = self.decide(runs=[self.workflow_run(
            run_id=123456789, display_title="Central AI task")])
        self.assertEqual(decision["receiver"]["state"], "timed-out")

    def test_persisted_route_override_binds_observation(self):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            plan = watchdog.driver_plan(
                {**self.obs, "pull_requests": [
                    {**self.pull, "comments": self.rows}],
                 "issues": [], "recent_runs": [], "settings": {},
                 "merged_pull_requests": [], "heartbeat": {}, "unknowns": []},
                NOW, POLICY,
                routes={"revise": "consumer-task.yml",
                        "remediate": "central-ai-task.yml"})
        classification = plan[0]["classification"]
        body = plan[0]["decision"]["body"]
        self.assertIn("workflow=consumer-task.yml", body)
        record = comment(driver.episode_body(
            classification, ["initial"], outcome="dispatched", attempt=1,
            receiver_run=50918108249, caller="a" * 64),
            1000, minutes_ago=90, number=self.pull["number"])
        consumer = self.workflow_run(
            path=".github/workflows/consumer-task.yml")
        decision = self.decide(
            runs=[consumer], rows=self.rows + [record],
            callers={"consumer-task.yml": "a" * 64})
        self.assertEqual(decision["receiver"]["state"], "rejected-before-start")
        # The static central workflow is no longer accepted for this record.
        static = self.workflow_run()
        other = self.decide(runs=[static], rows=self.rows + [record],
                            callers={"consumer-task.yml": "a" * 64})
        self.assertEqual(other["receiver"]["state"], "indeterminate")
        self.assertIn("scope", other["receiver"]["reason"])

    def test_effect_marker_from_another_run_is_not_accepted(self):
        accepted = comment(
            "<!-- central-ai-revision comment=901 status=accepted run=123456789 -->",
            1001, minutes_ago=88, number=self.pull["number"])
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=89)],
            rows=self.rows + [self.episode, accepted])
        # The stale marker names a different run, so the receiver is rejected
        # before start rather than inheriting another attempt's acceptance.
        self.assertEqual(decision["receiver"]["state"], "rejected-before-start")

    def test_effect_marker_for_another_head_is_not_accepted(self):
        other_head = "d" * 40
        accepted = comment(
            "<!-- central-ai-remediation pr=42 episode=" + "a" * 40 +
            " attempt=1 max=3 status=in_progress run=50918108249 head=" +
            other_head + " kind=ci identity=" + "0" * 64 + " -->",
            1001, minutes_ago=88, number=self.pull["number"])
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=89)],
            rows=self.rows + [self.episode, accepted])
        self.assertEqual(decision["receiver"]["state"], "rejected-before-start")

    def test_ambiguous_dispatch_without_identity_holds_then_escalates(self):
        recent = comment(driver.episode_body(
            self.classification, ["initial"], outcome="dispatched", attempt=1),
            1000, minutes_ago=3, number=self.pull["number"])
        ambiguous = comment(driver.episode_body(
            self.classification, ["initial"], outcome="ambiguous", attempt=1),
            1001, minutes_ago=2, number=self.pull["number"])
        rows = self.rows + [recent, ambiguous]
        # A lost POST response has no authoritative receiver run id: even a
        # visible run with the same generic shape is never adopted by title.
        running = self.workflow_run(status="in_progress", conclusion=None,
                                    minutes_ago=2)
        decision = self.decide(runs=[running], rows=rows)
        self.assertEqual(decision["action"], "no-op")
        self.assertEqual(decision["reason"], "receiver-observation-pending")
        self.assertEqual(decision["receiver"]["state"], "indeterminate")
        # The attempt is held through the bounded read-back window, then one
        # explicit escalation asks the owner to verify it.
        old_intent = comment(driver.episode_body(
            self.classification, ["initial"], outcome="dispatched", attempt=1),
            1000, minutes_ago=60, number=self.pull["number"])
        old_ambiguous = comment(driver.episode_body(
            self.classification, ["initial"], outcome="ambiguous", attempt=1),
            1001, minutes_ago=59, number=self.pull["number"])
        escalated = self.decide(runs=[running],
                                rows=self.rows + [old_intent, old_ambiguous])
        self.assertEqual(escalated["action"], "escalate")
        self.assertEqual(escalated["escalation_reason"],
                         "escalated-dispatch-observation-indeterminate")

    def test_failed_remediation_worker_retries_when_cause_changed_or_escalates(self):
        accepted = comment(
            "<!-- central-ai-remediation pr=42 episode=" + "a" * 40 +
            " attempt=1 max=3 status=in_progress run=50918108249 head=" +
            HEAD + " kind=ci identity=" + "0" * 64 + " -->",
            1001, minutes_ago=88, number=self.pull["number"])
        classification = {**self.classification, "class": "ci-remediation",
                          "reason": "ci-remediation-budget-remaining",
                          "mechanism_attempt": 2, "attempt_budget": 2}
        body = driver.episode_body(classification, ["initial"],
                                   outcome="dispatched", attempt=1,
                                   receiver_run=50918108249, caller="a" * 64)
        episode = comment(body, 1000, minutes_ago=90,
                          number=self.pull["number"])
        decision = self.decide(
            runs=[self.workflow_run(minutes_ago=89)],
            rows=self.rows + [episode, accepted], classification=classification)
        self.assertEqual(decision["action"], "create")
        self.assertEqual(decision["attempt"], 2)
        self.assertEqual(decision["retry_reason"],
                         "receiver-failed-remediation-retry")
        # When the mechanism cannot spend another attempt, route exhausted work
        # to one truthful owner disposition instead of an absorbing no-op.
        exhausted = {**classification, "mechanism_attempt": 1}
        capped = self.decide(
            runs=[self.workflow_run(minutes_ago=89)],
            rows=self.rows + [episode, accepted], classification=exhausted)
        self.assertEqual(capped["action"], "escalate")
        self.assertEqual(capped["escalation_reason"],
                         "escalated-dispatch-receiver-failed")

    def test_driver_dispatch_preserves_transport_timeout_as_ambiguous(self):
        request = {"mechanism": "revise", "inputs": {"pr_number": "42", "comment_id": "10"}}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), \
                patch.object(watchdog.review, "gh",
                             side_effect=watchdog.review.subprocess.TimeoutExpired(
                                 ["gh"], 40)):
            with self.assertRaises(subprocess.TimeoutExpired):
                watchdog.driver_dispatch(
                    request,
                    {"revise": "central-ai-task.yml"}, REPO, "main")
        http_error = watchdog.review.subprocess.CalledProcessError(
            1, ["gh"], stderr=b"gh: HTTP 422 Unprocessable Entity")
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), \
                patch.object(watchdog.review, "gh", side_effect=http_error):
            with self.assertRaises(ValueError):
                watchdog.driver_dispatch(
                    request,
                    {"revise": "central-ai-task.yml"}, REPO, "main")

    def test_driver_plan_uses_receiver_observation(self):
        # Production path: driver_plan passes the observation's run index and
        # its installed-caller contract digest.
        observation = {**self.obs, "pull_requests": [
            {**self.pull, "comments": self.rows + [self.episode]}],
            "issues": [], "recent_runs": [self.workflow_run()], "settings": {},
            "merged_pull_requests": [], "heartbeat": {}, "unknowns": [],
            "caller_contracts": {"central-ai-task.yml": "a" * 64}}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            plan = watchdog.driver_plan(observation, NOW, POLICY)
        self.assertEqual([(item["action"], item["skip"]) for item in plan],
                         [("skip", "no-op")])
        self.assertEqual(plan[0]["decision"]["reason"],
                         "receiver-rejected-awaiting-correction")

    def test_dispatch_read_back_binds_run_and_caller_for_resume(self):
        # Production transition: dispatch returns the authoritative run id and
        # installed caller digest from read-back; execute_episode persists them
        # in the episode ledger; the next pass observes the consumer-shaped
        # receiver, holds an unchanged wake and retries once after correction.
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            obs = {**self.obs, "pull_requests": [
                {**self.pull, "comments": self.rows}], "issues": [],
                "recent_runs": [], "settings": {}, "merged_pull_requests": [],
                "heartbeat": {}, "unknowns": []}
            plan = watchdog.driver_plan(obs, NOW, POLICY)
        self.assertEqual([item["action"] for item in plan], ["dispatch"])
        store = []

        def write(body):
            row = comment(body, 1000 + len(store), minutes_ago=90,
                          number=self.pull["number"])
            store.append(row)
            return row

        result = driver.execute_episode(
            self.pull, plan[0]["classification"], plan[0]["decision"],
            lambda: self.rows + store, write,
            lambda request: {"workflow": "central-ai-task.yml", "inputs": {},
                             "run": 50918108249, "caller": "a" * 64})
        self.assertTrue(result["dispatched"])
        records = driver.episode_records(store, self.pull)
        self.assertEqual([row["outcome"] for row in records],
                         ["dispatched", "dispatched"])
        self.assertEqual(records[-1]["receiver_run"], 50918108249)
        self.assertEqual(records[-1]["caller"], "a" * 64)
        seen = {**obs,
                "read_receiver_run": lambda run_id: self.workflow_run(run_id=run_id),
                "pull_requests": [{**self.pull,
                                   "comments": self.rows + store}]}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}):
            held = watchdog.driver_plan(seen, NOW, POLICY)
            again = watchdog.driver_plan(seen, NOW, POLICY)
        self.assertEqual([(item["action"], item["skip"]) for item in held],
                         [("skip", "no-op")])
        self.assertEqual(held[0]["decision"]["reason"],
                         "receiver-rejected-awaiting-correction")
        self.assertEqual([(item["action"], item["skip"]) for item in again],
                         [("skip", "no-op")])

    def test_lost_dispatch_response_recovers_through_exact_continuation_receipt(self):
        intent = comment(driver.episode_body(self.classification, [], outcome="dispatched"),
                         1000, minutes_ago=53, number=self.pull["number"])
        ambiguous = comment(driver.episode_body(self.classification, [], outcome="ambiguous"),
                            1001, minutes_ago=52, number=self.pull["number"])
        unrelated = comment("<!-- central-ai-revision comment=950 status=accepted run=777 -->",
                            1002, minutes_ago=4, number=self.pull["number"])
        accepted = comment("<!-- central-ai-revision comment=1000 status=accepted run=50918108249 -->",
                           1003, minutes_ago=3, number=self.pull["number"])
        reads = []

        def read_run(run_id):
            reads.append(run_id)
            return self.workflow_run(status="in_progress", conclusion=None,
                                     minutes_ago=51, run_id=run_id)

        obs = {**self.obs, "unknowns": ["workflow run index unavailable"],
               "read_receiver_run": read_run}
        decision = driver.episode_decision(
            self.classification, self.rows + [intent, ambiguous, unrelated, accepted],
            self.pull, NOW, observation=obs)
        self.assertEqual(reads, [50918108249])
        self.assertEqual(decision["reason"], "receiver-running")

    def test_verified_correction_requires_defect_at_receiver_revision(self):
        import base64
        compatible = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        incompatible = compatible.replace(
            "      continuation_handoff_id: {description: Trusted recovery episode comment ID "
            "for a continuation revision, type: string}\n", "")
        manifests = {BASE: incompatible, "main": compatible}
        reads = []

        def gh(endpoint, *args):
            if "/actions/variables/" in endpoint:
                return b'{"value":"[]"}'
            name, ref = endpoint.split("/.github/workflows/", 1)[1].split("?ref=")
            if endpoint.startswith(f"repos/{REPO}/"):
                reads.append(ref)
                text = manifests[ref]
            else:
                text = (ROOT / ".github/workflows" / name).read_text()
            return json.dumps({"content": base64.b64encode(text.encode()).decode()})

        observation = {**self.obs, "read_receiver_run": lambda _: self.workflow_run(),
                       "verify_receiver_correction": lambda *args:
                       watchdog.verified_receiver_correction(REPO, "main", *args)}
        with patch.object(watchdog.review, "gh", side_effect=gh):
            fixed = driver.episode_decision(
                self.classification, self.rows + [self.episode], self.pull,
                NOW, observation=observation)
            self.assertEqual(reads, [BASE, "main"])
            self.assertEqual(fixed["retry_reason"], "receiver-rejected-caller-corrected")
            self.assertEqual(fixed["attempt"], 2)
            manifests[BASE] = compatible + "\n# Cosmetic edit only\n"
            unchanged = driver.episode_decision(
                self.classification, self.rows + [self.episode], self.pull,
                NOW, observation=observation)
        self.assertEqual(unchanged["reason"], "receiver-rejected-awaiting-correction")


class DriverDispatchPreflight(unittest.TestCase):
    """#623: validate the exact driver payload against the installed caller."""

    def make_gh(self, caller_text, dispatch_error=None, calls=None, variable=None):
        import base64
        calls = calls if calls is not None else []

        def fake(endpoint, *args, input_data=None):
            calls.append((endpoint, args))
            if "/actions/variables/" in endpoint:
                if variable is None:
                    raise subprocess.CalledProcessError(
                        1, ["gh"], stderr=b"HTTP 404: Not Found")
                return json.dumps({
                    "name": "AI_REQUIRED_CHECKS", "value": variable}).encode()
            if "/contents/" in endpoint:
                name = endpoint.split("/.github/workflows/", 1)[1].split("?", 1)[0]
                if "central-ai-workflow/contents" not in endpoint:
                    text = caller_text
                else:
                    path = ROOT / ".github/workflows" / name
                    text = path.read_text()
                return json.dumps({"content": base64.b64encode(
                    text.encode()).decode()}).encode()
            if endpoint.endswith("/dispatches"):
                if dispatch_error is not None:
                    raise dispatch_error
                return b""
            raise AssertionError(endpoint)
        return fake, calls

    def test_thin_caller_rejects_revision_payload_before_post(self):
        thin = """name: thin
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      admission_comment_id: {type: string}
      dry_run: {type: boolean}
permissions: {}
jobs:
  task:
    permissions: {contents: write, issues: write, pull-requests: write, checks: read, actions: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with:
      task_mode: ${{ inputs.task_mode }}
      issue_number: ${{ inputs.issue_number }}
      admission_comment_id: ${{ inputs.admission_comment_id }}
      dry_run: ${{ inputs.dry_run }}
"""
        fake, calls = self.make_gh(thin)
        routes = watchdog.driver_routes()
        routes["revise"] = "thin.yml"
        with patch.object(watchdog.review, "gh", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "incompatible; dispatch avoided"):
                watchdog.driver_dispatch(
                    {"mechanism": "revise", "workflow": "thin.yml",
                     "inputs": {"pr_number": "446",
                                "owner_evidence": "clarification:950:2026-12-17T00:00:00Z"}},
                    routes, REPO, "main")
        self.assertTrue(any("thin.yml?ref=main" in endpoint for endpoint, _ in calls))
        self.assertFalse(any(endpoint.endswith("/dispatches") for endpoint, _ in calls))

    def test_driver_preflight_uses_configured_required_check_inventory(self):
        route = """name: route
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      pr_number: {type: string}
      comment_id: {type: string}
      dry_run: {type: string}
permissions: {}
jobs:
  prepare:
    runs-on: ubuntu-latest
    with:
      required_checks: '["review-policy"]'
    steps:
      - run: echo ok
"""
        request = {"mechanism": "revise", "workflow": "route.yml",
                   "inputs": {"pr_number": "446",
                              "owner_evidence": "clarification:950:2026-12-17T00:00:00Z"}}
        routes = watchdog.driver_routes()
        routes["revise"] = "route.yml"
        # The configured consumer variable decodes once to a list and is
        # compared with the literal inventory in the installed route.
        fake, calls = self.make_gh(route, variable='["consumer-ci"]')
        with patch.object(watchdog.review, "gh", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "incompatible; dispatch avoided"):
                watchdog.driver_dispatch(request, routes, REPO, "main")
        self.assertTrue(any("/actions/variables/AI_REQUIRED_CHECKS" in endpoint
                            for endpoint, _ in calls))
        self.assertFalse(any(endpoint.endswith("/dispatches")
                             for endpoint, _ in calls))
        # A matching configured inventory does not block the dispatch.
        fake, calls = self.make_gh(route.replace(
            "'[\"review-policy\"]'", "'[\"consumer-ci\"]'"),
            variable='["consumer-ci"]')
        with patch.object(watchdog.review, "gh", side_effect=fake):
            watchdog.driver_dispatch(request, routes, REPO, "main")
        self.assertTrue(any(endpoint.endswith("/dispatches")
                            for endpoint, _ in calls))

    def test_transport_uncertainty_stays_ambiguous_not_rejected(self):
        import subprocess as _subprocess
        caller = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        # A timeout from the dispatch POST must not become a ValueError: the
        # episode ledger treats ValueError as a definite rejection.
        timeout = _subprocess.TimeoutExpired("gh api", 40)
        fake, calls = self.make_gh(caller, dispatch_error=timeout)
        with patch.object(watchdog.review, "gh", side_effect=fake):
            with self.assertRaises(_subprocess.TimeoutExpired):
                watchdog.driver_dispatch(
                    {"mechanism": "revise", "workflow": "central-ai-task.yml",
                     "inputs": {"pr_number": "446",
                                "owner_evidence": "clarification:950:2026-12-17T00:00:00Z"}},
                    watchdog.driver_routes(), REPO, "main")
        # A definitive HTTP 422 validation response stays a ValueError.
        rejected = _subprocess.CalledProcessError(
            1, ["gh"], stderr=b"HTTP 422: Validation Failed")
        fake, calls = self.make_gh(caller, dispatch_error=rejected)
        with patch.object(watchdog.review, "gh", side_effect=fake):
            with self.assertRaises(ValueError):
                watchdog.driver_dispatch(
                    {"mechanism": "revise", "workflow": "central-ai-task.yml",
                     "inputs": {"pr_number": "446",
                                "owner_evidence": "clarification:950:2026-12-17T00:00:00Z"}},
                    watchdog.driver_routes(), REPO, "main")


class RevisionDispatchEvidence(unittest.TestCase):
    def test_revision_dispatch_requires_trusted_evidence(self):
        with self.assertRaisesRegex(ValueError, "trusted comment_id"):
            watchdog.driver_inputs({"mechanism": "revise",
                                    "inputs": {"pr_number": "42"}})
        adapted = watchdog.driver_inputs({
            "mechanism": "revise",
            "inputs": {"pr_number": "42", "continuation_handoff_id": "950"}})
        self.assertEqual(adapted["comment_id"], "950")
        self.assertEqual(adapted["continuation_handoff_id"], "950")


if __name__ == "__main__":
    unittest.main()
