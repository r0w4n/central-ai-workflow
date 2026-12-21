"""Regression tests for the bounded, trusted reviewer/reviser handoff."""
import copy
import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

review = load("chain_review", "scripts/adversarial-review/review.py")
gate = load("handoff_gate", "scripts/opencode-ai-task/verify-review-handoff.py")
HEAD, BASE = "a" * 40, "b" * 40
CTX, POLICY, TREE = "e" * 64, "c" * 40, "d" * 40
ISSUE_URL = "https://api.github.com/repos/r0w4n/example/issues/42"
FINDING = {"severity": "high", "path": "a.py", "line": 1, "evidence": "bad",
           "impact": "failure", "correction": "fix"}
CRITERION = {"requirement": "feature", "source": "issue #3", "status": "met",
             "evidence": "test", "correction": ""}
RESULT = {"verdict": "pass", "coverage": ["a.py"], "requirements": [CRITERION],
          "findings": [], "limitations": []}

class ChainTests(unittest.TestCase):
    def test_blocking_priorities_require_revision_with_bounded_budget(self):
        for severity, priority in (("critical", "P0"), ("high", "P1")):
            obj = {**RESULT, "findings": [{**FINDING, "severity": severity}]}
            accepted = review.result(json.dumps(obj), ["a.py"])
            self.assertEqual(accepted["verdict"], "changes_required")
            for round_number in (1, 2):
                decision, work = review.chain_decision(accepted, ["a.py"], round_number)
                self.assertEqual(decision, "revise")
                self.assertEqual([f["priority"] for f in work["findings"]], [priority])
            # A spent round budget with valid blockers continues under the
            # shared bound; only an exhausted continuation budget escalates.
            decision, work = review.chain_decision(accepted, ["a.py"], 3)
            self.assertEqual(decision, "revise")
            self.assertEqual([f["priority"] for f in work["findings"]], [priority])
            self.assertEqual(review.chain_decision(accepted, ["a.py"], 3, generation=6)[0],
                             "escalate")
        mixed = {**RESULT, "findings": [{**FINDING, "severity": severity} for severity in
                ("low", "high", "medium", "critical")]}
        decision, work = review.chain_decision(review.result(json.dumps(mixed), ["a.py"]), ["a.py"], 1)
        self.assertEqual(decision, "revise")
        self.assertEqual([f["priority"] for f in work["findings"]], ["P0", "P1"])
        self.assertEqual(review.chain_decision(RESULT, ["a.py"], 1), ("ready", {}))

    def test_review_and_recovery_share_one_actionable_budget_decision(self):
        # #574: the review chain and the recovery driver must not reach
        # different conclusions about the same assessment snapshot. The shared
        # contract feeds chain_decision and the bounded continuation decision.
        import recovery_policy
        obj = {**RESULT, "findings": [{**FINDING, "severity": "high"},
                                      {**FINDING, "severity": "medium"}],
               "requirements": [{**CRITERION, "status": "unmet",
                                 "correction": "implement it"}]}
        accepted = review.result(json.dumps(obj), ["a.py"])
        contract = recovery_policy.actionable_contract(accepted, ["a.py"])
        decision, work = review.chain_decision(accepted, ["a.py"], 1)
        self.assertEqual(decision, "revise")
        self.assertEqual(work["findings"], contract["findings"])
        self.assertEqual(work["requirements"], contract["requirements"])
        # One bounded authority: continue, then narrow, then owner.
        self.assertEqual(recovery_policy.continuation_action(contract, 0)["action"],
                         "continue")
        self.assertEqual(recovery_policy.continuation_action(contract, 3)["action"],
                         "split")
        self.assertEqual(recovery_policy.continuation_action(contract, 6)["action"],
                         "owner")
        # The same snapshot reaches the same decision through both authorities.
        for generation, expected in ((0, "revise"), (3, "revise"), (6, "escalate")):
            chain, chain_work = review.chain_decision(accepted, ["a.py"], 3,
                                                      generation=generation)
            action = recovery_policy.continuation_action(contract, generation)
            self.assertEqual(chain, "escalate" if action["action"] == "owner" else "revise")
            if chain == "revise":
                self.assertEqual(chain_work["split"], action["action"] == "split")
        # No actionable contract (owner/product decision) never continues.
        owner_only = {**RESULT, "verdict": "incomplete",
                      "requirements": [{**CRITERION, "status": "owner_clarification_required",
                                        "correction": "choose a scope"}]}
        self.assertEqual(recovery_policy.continuation_action(
            recovery_policy.actionable_contract(owner_only, ["a.py"]), 0)["action"],
            "owner")

    def test_no_progress_guard_keeps_shared_continuation_decision(self):
        # #574: a stalled snapshot must not let the published review path
        # escalate while the recovery driver still calls it dispatchable. The
        # no-progress guard consults the same bounded continuation authority.
        import recovery_policy
        obj = {**RESULT, "verdict": "changes_required",
               "findings": [{**FINDING, "severity": "high"}],
               "requirements": [{**CRITERION, "status": "unmet",
                                 "correction": "implement it"}]}
        accepted = review.result(json.dumps(obj), ["a.py"])
        previous = {
            "context": CTX, "policy": POLICY,
            "criteria": [{"id": review.assessments.criterion_id(c),
                          "status": c["status"], "correction": c["correction"]}
                         for c in accepted["requirements"]],
            "findings": [{"id": review.assessments.finding_id(f),
                          "severity": f["severity"]}
                         for f in accepted["findings"]]}
        contract = recovery_policy.actionable_contract(accepted, ["a.py"])
        for generation in range(0, recovery_policy.MAX_CONTINUATIONS * 2 + 1):
            decision, work = review.chain_decision_with_progress(
                accepted, ["a.py"], 3, generation=generation, contract=contract,
                previous=previous, context=CTX, policy=POLICY)
            action = recovery_policy.continuation_action(contract, generation)
            self.assertEqual(decision,
                             "escalate" if action["action"] == "owner" else "revise",
                             f"disagreement at generation {generation}")
            if decision == "revise":
                self.assertTrue(work.get("no_progress"))
                self.assertEqual(work["split"], action["action"] == "split")

    def test_production_generation_inputs_agree_across_authorities(self):
        # #574: the generation must be counted from the same contract identity
        # in review and recovery. An unrelated earlier continuation record must
        # not push the review chain to "owner" while the driver still continues.
        import recovery_driver
        import recovery_policy
        obj = {**RESULT, "verdict": "changes_required",
               "findings": [{**FINDING, "severity": "high"}],
               "requirements": [{**CRITERION, "status": "unmet",
                                 "correction": "implement it"}]}
        accepted = review.result(json.dumps(obj), ["a.py"])
        contract = recovery_policy.actionable_contract(accepted, ["a.py"])
        identity = recovery_policy.contract_identity(contract)
        p = {"number": 42,
             "base": {"repo": {"full_name": "r0w4n/example"}}}

        def episode(contract_id, continuation, cid):
            body = (
                "<!-- central-ai-recovery-episode pr=42 "
                f"key={'0' * 64} class=revision outcome=failed policy=none "
                f"head={HEAD} base={BASE} blocker={'1' * 64} "
                f"owner={'2' * 16} clarification={'3' * 16} "
                f"claim={'4' * 16} work={'5' * 16} "
                f"repo=r0w4n/example contract={contract_id} "
                f"continuation={continuation} attempt=1 -->")
            return {"id": cid, "body": body,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "issue_url": ISSUE_URL, "created_at": "2026-12-21T00:00:00Z",
                    "updated_at": "2026-12-21T00:00:00Z"}

        comments = [episode(identity, 2, 901), episode("f" * 64, 6, 902)]
        generation = recovery_driver.continuation_generation(comments, p, contract)
        self.assertEqual(generation, 2)
        action = recovery_policy.continuation_action(contract, generation)
        decision, work = review.chain_decision(accepted, ["a.py"], 3,
                                               generation=generation, contract=contract)
        self.assertEqual(action["action"], "continue")
        self.assertEqual(decision, "revise")
        self.assertEqual(work.get("split"), False)
        # The next generation is decided from the same durable count.
        comments.append(episode(identity, 3, 903))
        generation = recovery_driver.continuation_generation(comments, p, contract)
        self.assertEqual(recovery_policy.continuation_action(
            contract, generation)["action"], "split")
        self.assertEqual(review.chain_decision(
            accepted, ["a.py"], 3, generation=generation, contract=contract)[0],
            "revise")

    def test_central_release_policy_blocks_p2_but_keeps_p3_advisory(self):
        central = review.assessments.CENTRAL_RELEASE_POLICY
        consumer = review.assessments.CONSUMER_POLICY
        mixed = {**RESULT, "findings": [{**FINDING, "severity": severity} for severity in
                 ("low", "medium", "high", "critical")]}
        accepted = review.result(json.dumps(mixed), ["a.py"], mode=central)
        self.assertEqual(accepted["verdict"], "changes_required")
        for round_number in (1, 2):
            decision, work = review.chain_decision(accepted, ["a.py"], round_number, central)
            self.assertEqual(decision, "revise")
            self.assertEqual([f["priority"] for f in work["findings"]], ["P0", "P1", "P2"])
        self.assertEqual(review.chain_decision(accepted, ["a.py"], 3, central)[0], "revise")
        self.assertEqual(review.chain_decision(accepted, ["a.py"], 3, central,
                                               generation=6)[0], "escalate")
        # A Central candidate with a blocking P2 can never be handed over.
        p2_only = {**RESULT, "findings": [{**FINDING, "severity": "medium"}]}
        self.assertEqual(review.result(json.dumps(p2_only), ["a.py"], mode=central)["verdict"],
                         "changes_required")
        # P3 is assessed and recorded but remains advisory.
        p3_only = {**RESULT, "findings": [{**FINDING, "severity": "low"}]}
        self.assertEqual(review.chain_decision(
            review.result(json.dumps(p3_only), ["a.py"], mode=central), ["a.py"], 1, central),
            ("ready", {}))
        for severity in ("medium", "low"):
            obj = {**RESULT, "findings": [{**FINDING, "severity": severity}]}
            accepted = review.result(json.dumps(obj), ["a.py"], mode=consumer)
            self.assertEqual(accepted, obj)
            for round_number in (1, 2, 3):
                self.assertEqual(review.chain_decision(accepted, ["a.py"], round_number, consumer),
                                 ("ready", {}))

    def test_essential_criteria_are_not_bypassed_by_policy_mode(self):
        essential = {**CRITERION, "status": "unmet", "correction": "implement the requirement"}
        for mode in (review.assessments.CONSUMER_POLICY, review.assessments.CENTRAL_RELEASE_POLICY):
            obj = review.result(json.dumps({**RESULT, "requirements": [essential]}), ["a.py"],
                                mode=mode)
            decision, work = review.chain_decision(obj, ["a.py"], 1, mode)
            self.assertEqual(decision, "revise")
            self.assertEqual(work["requirements"][0]["priority"], "P1")
            # Incomplete evidence stays terminal in both modes.
            self.assertEqual(review.chain_decision(
                {**RESULT, "coverage": []}, ["a.py"], 1, mode), ("escalate", {}))

    def test_candidate_cannot_substitute_the_release_policy(self):
        # Only the trusted repository identity selects a policy. An arbitrary
        # environment value, including one a candidate might try to set, has
        # no effect in either direction.
        for repository, expected in (
                ("r0w4n/example", review.assessments.CONSUMER_POLICY),
                ("r0w4n/central-ai-workflow", review.assessments.CENTRAL_RELEASE_POLICY)):
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": repository,
                                         "CENTRAL_REVIEW_POLICY": "forged"}):
                self.assertEqual(review.assessments.review_policy(), expected)
                # Pure policy helpers never read the environment themselves.
                self.assertEqual(review.assessments.blocking_severities(),
                                 ("critical", "high"))
                self.assertEqual(review.assessments.blocking_severities(expected),
                                 ("critical", "high", "medium")
                                 if expected == review.assessments.CENTRAL_RELEASE_POLICY
                                 else ("critical", "high"))

    def test_advisory_findings_and_diagnostic_gaps_do_not_trigger_revision(self):
        for severity in ("medium", "low"):
            obj = {**RESULT, "findings": [{**FINDING, "severity": severity}],
                   "requirements": [CRITERION, {**CRITERION, "requirement": "publish extra diagnostic logs",
                                                "status": "advisory", "evidence": "functional CI passed; logs unavailable"}]}
            accepted = review.result(json.dumps(obj), ["a.py"])
            self.assertEqual(accepted, obj)
            for round_number in (1, 2, 3):
                self.assertEqual(review.chain_decision(accepted, ["a.py"], round_number), ("ready", {}))
            for change in ({"coverage": []},
                           {"limitations": ["essential evidence unavailable"]}):
                rejected = review.result(json.dumps({**obj, **change}), ["a.py"])
                self.assertEqual(review.chain_decision(rejected, ["a.py"], 1), ("escalate", {}))
            # A complete read with only non-actionable criterion evidence is
            # routed to hosted verification, never to the owner or a revision.
            rejected = review.result(json.dumps({**obj, "requirements": [
                {**CRITERION, "status": "unverified"}]}), ["a.py"])
            self.assertEqual(review.chain_decision(rejected, ["a.py"], 1)[0], "verify")
            unmet = {**CRITERION, "status": "unmet", "correction": "implement functional behavior"}
            blocked = review.result(json.dumps({**obj, "requirements": [unmet]}), ["a.py"])
            self.assertEqual(review.chain_decision(blocked, ["a.py"], 1),
                             ("revise", {"findings": [], "requirements": [{**unmet, "priority": "P1",
                                  "criterion_id": review.criterion_id(unmet)}]}))

    def test_unmet_criteria_and_incomplete_evidence(self):
        obj = {**RESULT, "verdict": "changes_required",
               "requirements": [{**CRITERION, "status": "unmet", "correction": "implement"}]}
        decision, work = review.chain_decision(obj, ["a.py"], 1)
        self.assertEqual(decision, "revise")
        self.assertEqual(work["requirements"][0]["priority"], "P1")
        for change in ({"verdict": "incomplete"}, {"coverage": []},
                       {"limitations": ["unknown"]}):
            self.assertEqual(review.chain_decision({**RESULT, **change}, ["a.py"], 1), ("escalate", {}))
        decision, work = review.chain_decision(
            {**RESULT, "requirements": [{**CRITERION, "status": "unverified"}]}, ["a.py"], 1)
        self.assertEqual(decision, "verify")
        self.assertNotIn("findings", work)

    def test_explicit_manual_acceptance_is_not_missing_engineering_evidence(self):
        text = "Listen to the preview and approve the tom sound."
        issue = {"body": "- [ ] [manual] " + text + "\n- [ ] Engineering checks pass"}
        manual = review.manual_acceptance_criteria(issue)
        self.assertEqual(manual, {text})
        criterion = {**CRITERION, "requirement": text, "status": "manual_required",
                     "evidence": "CI verifies delivery; owner must audition."}
        obj = {**RESULT, "requirements": [CRITERION, criterion]}
        accepted = review.result(json.dumps(obj), ["a.py"], manual)
        self.assertEqual(review.chain_decision(accepted, ["a.py"], 1), ("ready", {}))
        with self.assertRaises(ValueError):
            review.result(json.dumps(obj), ["a.py"], set())
        with self.assertRaises(ValueError):
            review.result(json.dumps({**obj, "requirements": [CRITERION,
                {**criterion, "requirement": "another criterion"}]}), ["a.py"], manual)
        for change in ({"requirements": [CRITERION]},
                       {"requirements": [CRITERION, {**criterion, "status": "met"}]},
                       {"coverage": []}, {"limitations": ["essential engineering gap"]},
                       {"requirements": [criterion, {**CRITERION, "status": "unverified"}]}):
            result = review.result(json.dumps({**obj, **change}), ["a.py"], manual)
            self.assertEqual(review.chain_decision(result, ["a.py"], 1), ("escalate", {}))
        blocked = review.result(json.dumps({**obj, "findings": [FINDING]}), ["a.py"], manual)
        self.assertEqual(review.chain_decision(blocked, ["a.py"], 1)[0], "revise")
        self.assertEqual(review.manual_acceptance_criteria({"body": "- [ ] ordinary requirement"}), set())

    def test_ambiguous_criterion_has_a_valid_terminal_outcome(self):
        text = "Tom 2 sounds like a plausible middle rack tom"
        question = "Should Tom 2 be higher or lower in pitch, or is its current timbre acceptable?"
        criterion = {**CRITERION, "requirement": text,
                     "status": review.CLARIFICATION_STATUS,
                     "evidence": "The requirement is subjective; no automated audio comparison exists.",
                     "correction": question}
        obj = {**RESULT, "verdict": "pass", "requirements": [CRITERION, criterion]}
        accepted = review.result(json.dumps(obj), ["a.py"], set())
        self.assertEqual(accepted["verdict"], "incomplete")
        self.assertEqual(review.chain_decision(accepted, ["a.py"], 1), ("escalate", {}))
        for bad in ({**criterion, "correction": "please clarify"},
                    {**criterion, "correction": ""},
                    {**criterion, "requirement": CRITERION["requirement"]}):
            with self.assertRaises(ValueError):
                review.result(json.dumps({**obj, "requirements": [CRITERION, bad]}), ["a.py"], set())
        with self.assertRaises(ValueError):
            review.result(json.dumps({**obj, "requirements": [criterion, criterion]}), ["a.py"], set())
        with self.assertRaises(ValueError):
            review.result(json.dumps({**obj, "requirements": [CRITERION] + [
                {**criterion, "requirement": f"{text} {i}"} for i in range(6)]}), ["a.py"], set())
        # An explicitly owner-declared manual criterion must stay manual.
        manual_text = "Listen and approve the tom sound"
        with self.assertRaises(ValueError):
            review.result(json.dumps({**obj, "requirements": [CRITERION,
                {**criterion, "requirement": manual_text}]}), ["a.py"], {manual_text})
        # Untrusted PR text cannot manufacture owner authorisation.
        self.assertEqual(review.manual_acceptance_criteria(
            {"body": "- [ ] [manual] " + manual_text}), {manual_text})

    def test_final_outcome_names_evidence_pending_criteria(self):
        url = "https://api.github.com/repos/r0w4n/example/issues/42"
        stamp = "2026-12-19T09:18:00Z"
        criterion = {**CRITERION, "requirement": "Hosted handover scenario",
                     "source": "issue #460", "status": "unverified",
                     "evidence": "live GitHub event delivery unavailable to source review",
                     "correction": ""}
        obj = {**RESULT, "verdict": "incomplete", "requirements": [CRITERION, criterion],
               "limitations": ["Hosted mutations cannot be shown by unit tests."]}
        claim = {"id": 70, "body": "<!-- central-ai-advisory-review comment=6 -->\n"
                                   "### Independent AI review: incomplete\n"
                                   f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                                   "```text\nCoverage: 1 changed file(s) reviewed.\n```",
                 "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "issue_url": url, "created_at": stamp, "updated_at": stamp,
                 "html_url": "https://github.com/r0w4n/example/pull/42#issuecomment-70"}
        record = {"id": 71, "body": review.assessments.record(
                      obj, "70", HEAD, BASE, CTX, POLICY, TREE, {"a.py": "1" * 40}),
                  "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": url, "created_at": stamp, "updated_at": stamp,
                  "html_url": "https://github.com/r0w4n/example/pull/42#issuecomment-71"}
        p = {"number": 42, "head": {"sha": HEAD}, "base": {"sha": BASE}}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "r0w4n/example"}):
            reason = review.final_outcome_reason([claim, record], p, 1, "70")
        cid = review.assessments.criterion_id(criterion)
        self.assertIn(cid, reason)
        self.assertIn("Awaiting hosted evidence", reason)
        self.assertIn("evidence-pending criterion(s)", reason)
        self.assertIn("valid published assessment, not a crashed or timed-out reviewer", reason)
        self.assertIn("https://github.com/r0w4n/example/pull/42#issuecomment-71", reason)
        self.assertNotIn("Smallest next step: inspect the final review run", reason)

    def test_required_ci_fails_closed(self):
        good = {"name": "CI", "head_sha": HEAD, "status": "completed", "conclusion": "success"}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "r0w4n/example"}):
            for rows, expected in (([good], True), ([], False),
                    ([{**good, "head_sha": BASE}], False),
                    ([{**good, "conclusion": "skipped"}], False),
                    # GitHub keeps one check run per job attempt, so a deferred
                    # draft can leave a skipped row beside an earlier success.
                    ([good, {**good, "conclusion": "skipped"}], False),
                    ([good, {**good, "status": "in_progress"}], False)):
                with patch.object(review, "pages", return_value=[{"check_runs": rows}]):
                    self.assertEqual(review.required_checks_green(HEAD, ["CI"]), expected)
            with self.assertRaises(ValueError):
                review.required_checks_green(HEAD, [])

    def test_handoff_exact_provenance_and_scope(self):
        env = {"PR_NUMBER": "42", "COMMENT_ID": "5", "AUTO_REVIEW_ROUND": "1",
               "REPOSITORY": "r0w4n/example", "APPROVED_BASE_BRANCH": "main",
               "EXPECTED_PR_AUTHOR": "central-ai-publisher[bot]", "REQUIRED_AUTHOR": "r0w4n",
               "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "pull_request_target"}
        p = {"number": 42, "state": "open", "merged": False,
             "base": {"ref": "main", "sha": BASE},
             "head": {"ref": "ai/issue-3", "repo": {"full_name": env["REPOSITORY"]}, "sha": HEAD},
             "user": {"login": env["EXPECTED_PR_AUTHOR"]}}
        event = {"action": "opened", "number": 42, "pull_request": {"user": p["user"]}}
        marker = f"<!-- central-ai-chain-handoff run=10 attempt=1 round=1 head={HEAD} base={BASE} -->"
        work = {"findings": [{**FINDING, "priority": "P1"}], "requirements": []}
        c = {"id": 5, "user": {"login": "github-actions[bot]", "type": "Bot"},
             "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
             "created_at": "a", "updated_at": "a", "body": marker + "\n" + json.dumps(work)}
        gate.verify(p, c, event, env)
        actionable = {"requirement": "Exercise the missing boundary", "source": "issue #3",
                      "status": "unverified", "evidence": "No browser boundary assertion",
                      "correction": "Add a focused browser assertion", "priority": "P1"}
        actionable.update(criterion_id=review.criterion_id(actionable),
                          evidence_gap=actionable["evidence"],
                          proposed_correction=actionable["correction"])
        scoped = {"findings": [], "requirements": [actionable]}
        gate.verify(p, {**c, "body": marker + "\n" + json.dumps(scoped)}, event, env)
        with self.assertRaises(ValueError):
            gate.verify(p, {**c, "body": marker + "\n" + json.dumps(
                {"findings": [], "requirements": [{**actionable, "status": "manual_required"}]})}, event, env)
        for changed in ({"AUTO_REVIEW_ROUND": "3"}, {"AUTO_REVIEW_ROUND": "2"},
                        {"GITHUB_RUN_ID": "11"}, {"GITHUB_RUN_ATTEMPT": "2"}, {"COMMENT_ID": "6"}):
            with self.assertRaises(ValueError):
                gate.verify(p, c, event, {**env, **changed})
        for changed in ({"user": {"login": "r0w4n", "type": "User"}}, {"updated_at": "b"},
                        {"issue_url": c["issue_url"] + "0"},
                        {"body": marker + "\n" + json.dumps({"findings": [{**FINDING, "severity": "medium", "priority": "P1"}], "requirements": []})}):
            with self.assertRaises(ValueError):
                gate.verify(p, {**c, **changed}, event, env)
        stale = copy.deepcopy(p)
        stale["head"]["sha"] = "c" * 40
        with self.assertRaises(ValueError):
            gate.verify(stale, c, event, env)
        advanced = {**p, "base": {**p["base"], "sha": "c" * 40}}
        with patch.object(gate.review, "base_contains", return_value=True):
            gate.verify(advanced, c, event, env)
        with patch.object(gate.review, "base_contains", return_value=False):
            with self.assertRaises(ValueError):
                gate.verify(advanced, c, event, env)
        owner = {"login": "r0w4n", "type": "User"}
        origin = {"id": 99, "user": owner, "body": "/ai review", "issue_url": c["issue_url"],
                  "created_at": "a", "updated_at": "a"}
        command_event = {"action": "created", "issue": {"number": 42, "pull_request": {"url": "pr"}},
                         "sender": owner, "comment": origin}
        command_env = {**env, "GITHUB_EVENT_NAME": "issue_comment"}
        gate.verify(p, c, command_event, command_env, origin)
        for severity, priority in (("critical", "P0"), ("medium", "P2"), ("low", "P3")):
            scoped = {"findings": [{**FINDING, "severity": severity, "priority": priority}], "requirements": []}
            gate.verify(p, {**c, "body": marker + "\n" + json.dumps(scoped)}, event, env)
        with self.assertRaises(ValueError):
            gate.verify(p, c, command_event, command_env, {**origin, "body": "cancel", "updated_at": "b"})

    def test_handoff_history_is_canonical_and_bound_to_actionable_requirements(self):
        statuses = ("met", "unmet", "unverified", "advisory", "manual_required",
                    review.CLARIFICATION_STATUS)
        prior_rows = [{**CRITERION, "requirement": f"criterion {status}", "status": status,
                       "correction": "address it" if status in ("unmet", "manual_required") else ""}
                      for status in statuses]
        prior_obj = {"verdict": "changes_required", "coverage": ["a.py"],
                     "requirements": prior_rows, "findings": [], "limitations": []}
        body = review.assessments.record(prior_obj, "7", HEAD, BASE, CTX, POLICY, TREE, {})
        previous = review.assessments.parse(
            {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
             "issue_url": ISSUE_URL, "created_at": "a", "updated_at": "a"}, ISSUE_URL)
        self.assertIsNotNone(previous)
        current_rows = []
        for row in prior_rows:
            status = "unverified" if row["status"] == "unverified" else "unmet"
            evidence = (f"Assessment changed: {row['status']} is now {status}."
                        if status != row["status"] else row["evidence"])
            current_rows.append({**row, "status": status, "evidence": evidence,
                                 "correction": "implement the requirement"})
        current_rows.append({**CRITERION, "requirement": "new requirement", "status": "unmet",
                             "correction": "implement the new requirement",
                             "evidence": "not implemented"})
        current = review.result(json.dumps(
            {"verdict": "pass", "coverage": ["a.py"], "requirements": current_rows,
             "findings": [], "limitations": []}), ["a.py"])
        review.assessments.transition(previous, current, CTX, POLICY)
        decision, work = review.chain_decision(current, ["a.py"], 1)
        self.assertEqual(decision, "revise")
        work["prior_attempts"] = review.handoff_history(previous, work)
        history = work["prior_attempts"][0]["criteria"]
        self.assertEqual({row["status"] for row in history}, set(statuses))
        historical = {row["criterion_id"] for row in history}
        fresh = next(r for r in work["requirements"] if r["criterion_id"] not in historical)
        self.assertEqual({r["status"] for r in work["requirements"]}, {"unmet", "unverified"})

        env = {"PR_NUMBER": "42", "COMMENT_ID": "5", "AUTO_REVIEW_ROUND": "1",
               "REPOSITORY": "r0w4n/example", "APPROVED_BASE_BRANCH": "main",
               "EXPECTED_PR_AUTHOR": "central-ai-publisher[bot]", "REQUIRED_AUTHOR": "r0w4n",
               "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "pull_request_target"}
        p = {"number": 42, "state": "open", "merged": False,
             "base": {"ref": "main", "sha": BASE},
             "head": {"ref": "ai/issue-3", "repo": {"full_name": env["REPOSITORY"]}, "sha": HEAD},
             "user": {"login": env["EXPECTED_PR_AUTHOR"]}}
        event = {"action": "opened", "number": 42, "pull_request": {"user": p["user"]}}
        marker = f"<!-- central-ai-chain-handoff run=10 attempt=1 round=1 head={HEAD} base={BASE} -->"
        c = {"id": 5, "user": {"login": "github-actions[bot]", "type": "Bot"},
             "issue_url": ISSUE_URL, "created_at": "a", "updated_at": "a", "body": ""}

        def verify(payload, **changed):
            gate.verify(p, {**c, "body": marker + "\n" + json.dumps(payload), **changed}, event, env)

        verify(work)
        verify({"findings": [], "requirements": [fresh]})
        verify({"findings": [{**FINDING, "priority": "P1"}], "requirements": []})
        for payload in (
                {**work, "prior_attempts": [{**work["prior_attempts"][0],
                    "criteria": [{**history[0], "criterion_id": "AC-" + "0" * 12}]}]},
                {**work, "prior_attempts": [{**work["prior_attempts"][0],
                    "criteria": [{**history[0], "status": "resolved"}]}]},
                {"findings": [{**FINDING, "priority": "P1"}], "requirements": [],
                 "prior_attempts": work["prior_attempts"]},
                {**work, "requirements": [{**work["requirements"][0], "status": "manual_required"}],
                 "prior_attempts": [{**work["prior_attempts"][0],
                     "criteria": [{**history[0], "criterion_id": work["requirements"][0]["criterion_id"]}]}]},
                {**work, "requirements": [{**work["requirements"][0], "status": "unverified",
                    "correction": "", "evidence_gap": work["requirements"][0]["evidence"],
                    "proposed_correction": ""}],
                 "prior_attempts": [{**work["prior_attempts"][0],
                     "criteria": [{**history[0], "criterion_id": work["requirements"][0]["criterion_id"]}]}]}):
            with self.assertRaises(ValueError):
                verify(payload)
        stale = copy.deepcopy(p)
        stale["head"]["sha"] = "c" * 40
        with self.assertRaises(ValueError):
            gate.verify(stale, {**c, "body": marker + "\n" + json.dumps(work)}, event, env)
        for changed in ({"updated_at": "b"}, {"user": {"login": "r0w4n", "type": "User"}}):
            with self.assertRaises(ValueError):
                verify(work, **changed)

    def test_workflow_has_fixed_dag_and_separate_merge_gate(self):
        workflow = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        self.assertEqual(workflow.count("uses: ./.github/workflows/adversarial-review.yml"), 3)
        self.assertEqual(workflow.count("uses: ./.github/workflows/opencode-ai-task.yml"), 2)
        self.assertNotIn("revise3:", workflow)
        self.assertNotIn("gh pr merge", workflow)
        self.assertNotIn("merge_pull_request", workflow)
        self.assertIn("auto_merge:", workflow)
        self.assertIn("needs.final.outputs.merge_candidate", workflow)
        self.assertEqual(workflow.count("scripts/adversarial-review/merge.py"), 2)
        self.assertIn("merge.py closure-gate", workflow)
        self.assertIn("if: steps.closure-gate.outputs.mint == 'true'", workflow)
        self.assertIn("CLOSURE_TOKEN_MINT: ${{ steps.closure-token.outcome }}", workflow)
        self.assertIn("needs.revise2.outputs.revision_head", workflow)
        self.assertIn("needs.review3.outputs.decision", workflow)

    def test_no_cutover_variable_reaches_the_trusted_merge(self):
        # #484: there is no arming opt-in and no executor switch.
        workflow = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        for name in ("NATIVE_AUTO_MERGE_ENABLED", "DIRECT_MERGE_EXECUTOR_DISABLED"):
            self.assertNotIn(name, workflow)


    def test_armer_reads_the_policy_context_from_the_trusted_merge(self):
        # Without this the armer fails closed as "unconfigured" and can never
        # arm, no matter how many reviews pass.
        workflow = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        self.assertGreaterEqual(workflow.count("AI_POLICY_CHECK_CONTEXT: central-ai/ai-policy"), 3)


if __name__ == "__main__":
    unittest.main()
