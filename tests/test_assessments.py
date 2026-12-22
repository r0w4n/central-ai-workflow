"""Consumer-independent acceptance-history and safe revalidation regressions."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import os
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import review

HEAD, BASE, POLICY, TREE = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
CTX = "e" * 64
FILE = "tests/e2e/flow.spec.ts"
FINGERPRINTS = {FILE: "f" * 40}
ISSUE_URL = "https://api.github.com/repos/example/project/issues/42"


def criterion(name, status="met", correction="", evidence=None):
    return {"requirement": name, "source": "issue #3", "status": status,
            "evidence": evidence or f"{FILE}:12 exercises {name}", "correction": correction}


def result(*rows):
    return {"verdict": "pass", "coverage": [FILE], "requirements": list(rows),
            "findings": [], "limitations": []}


def prior(*rows, ctx=CTX, policy=POLICY, tree=TREE, head=HEAD):
    body = assessments.record(result(*rows), "7", head, BASE, ctx, policy, tree, FINGERPRINTS,
                              chain_ready=True)
    comment = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": ISSUE_URL, "created_at": "2026-01-01T00:00:00Z",
               "updated_at": "2026-01-01T00:00:00Z"}
    parsed = assessments.parse(comment, ISSUE_URL)
    assert parsed
    return parsed, comment


def finding(severity="medium", impact="A boundary case can regress", line=12):
    return {"severity": severity, "path": FILE, "line": line,
            "evidence": "missing case", "impact": impact, "correction": "Add the case"}


def prior_with_findings(*findings, rows=()):
    obj = {**result(*(rows or (criterion("Advance"),))), "findings": list(findings)}
    body = assessments.record(obj, "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
    comment = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
               "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}
    parsed = assessments.parse(comment, ISSUE_URL)
    assert parsed
    return parsed


def v1_record(rows, findings=()):
    stored = [{"id": assessments.criterion_id(row), "requirement": row["requirement"],
               "source": row["source"], "status": row["status"], "evidence": row["evidence"],
               "correction": row["correction"], "files": {}, "head_bound": True}
              for row in rows]
    payload = {"criteria": stored, "tree": TREE, "verdict": "pass", "coverage": [FILE],
               "findings": list(findings),
               "finding_ids": [assessments.finding_id(f) for f in findings],
               "limitations": [], "changed_files": FINGERPRINTS, "chain_ready": True,
               "impact": None, "telemetry": {"review_mode": "full"}}
    return (f"<!-- central-ai-assessments v=1 claim=7 head={HEAD} base={BASE} "
            f"context={CTX} policy={POLICY} -->\n" + json.dumps(payload, separators=(",", ":")))


class Assessments(unittest.TestCase):
    def test_identical_evidence_retains_ids_and_verdict(self):
        a = criterion("Each repeated attempt scores every note")
        old, _ = prior(a)
        self.assertEqual(old["criteria"][0]["id"], assessments.criterion_id(a))
        self.assertEqual(assessments.transition(old, result(a), CTX, POLICY),
                         {"retained": 1, "reassessed": 0, "invalidated": 0})

    def test_erroneous_prior_can_be_corrected_without_source_change(self):
        old, _ = prior(criterion("Coverage for skipped bars", "advisory"))
        corrected = criterion("Coverage for skipped bars", "unverified", "Add a focused browser case",
                              "Assessment changed: the issue explicitly requires skipped-bar coverage; the prior advisory classification was wrong.")
        self.assertEqual(assessments.transition(old, result(corrected), CTX, POLICY)["reassessed"], 1)
        with self.assertRaisesRegex(ValueError, "explicit evidence-based reason"):
            assessments.transition(old, result({**corrected, "evidence": "No coverage"}), CTX, POLICY)

    def test_omission_and_changed_requirements_fail_closed(self):
        a, b = criterion("Repeat"), criterion("Advance")
        old, _ = prior(a, b)
        with self.assertRaisesRegex(ValueError, "omitted"):
            assessments.transition(old, result(a), CTX, POLICY)
        self.assertEqual(assessments.transition(old, result(a), "0" * 64, POLICY)["invalidated"], 2)
        self.assertEqual(assessments.transition(old, result(a), CTX, "0" * 40)["invalidated"], 2)

    def test_prior_finding_needs_explicit_resolution(self):
        finding = {"severity": "medium", "path": FILE, "line": 12,
                   "evidence": "missing case", "impact": "A boundary case can regress",
                   "correction": "Add the case"}
        prior_obj = {**result(criterion("Advance")), "findings": [finding]}
        body = assessments.record(prior_obj, "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        comment = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}
        old = assessments.parse(comment, ISSUE_URL)
        with self.assertRaisesRegex(ValueError, "Prior finding omitted"):
            assessments.transition(old, result(criterion("Advance")), CTX, POLICY)
        explained = criterion("Advance", evidence=f"Finding resolved: {assessments.finding_id(finding)}. The new case exercises the boundary.")
        self.assertEqual(assessments.transition(old, result(explained), CTX, POLICY)["retained"], 1)

    def test_actionable_unverified_routes_to_existing_revision(self):
        gap = criterion("Nonadjacent bar advancement", "unverified", "Add a browser case with nonadjacent bars")
        obj = review.result(__import__("json").dumps(result(gap)), [FILE])
        self.assertEqual(obj["verdict"], "incomplete")
        decision, handoff = review.chain_decision(obj, [FILE], 1)
        self.assertEqual(decision, "revise")
        self.assertEqual(handoff["requirements"][0]["criterion_id"], assessments.criterion_id(gap))
        self.assertEqual(handoff["requirements"][0]["proposed_correction"], gap["correction"])
        self.assertEqual(review.chain_decision(obj, [FILE], 3), ("recovery", {}))
        manual = criterion("Listen and approve", "manual_required")
        self.assertEqual(review.chain_decision(result(manual), [FILE], 1), ("ready", {}))
        infrastructure = criterion("CI metadata available", "unverified")
        self.assertEqual(review.chain_decision(result(infrastructure), [FILE], 1)[0], "verify")

    def test_no_progress_and_relevant_source_change(self):
        gap = criterion("Early MIDI coverage", "unverified", "Add early MIDI case")
        old, _ = prior(gap)
        # A source change alone is not progress when the same actionable
        # criterion and correction persist.
        self.assertTrue(assessments.no_actionable_progress(old, result(gap), CTX, POLICY))
        fixed = criterion("Early MIDI coverage", "met", "", "added early MIDI case")
        self.assertFalse(assessments.no_actionable_progress(old, result(fixed), CTX, POLICY))

    def test_base_only_revalidation_is_conservative(self):
        row = criterion("Advance")
        old, _ = prior(row)
        self.assertTrue(assessments.base_only_revalidation(old, CTX, POLICY, FINGERPRINTS,
                                                           ["docs/other.md"]))
        for files, base_files in ((FINGERPRINTS, [FILE]), ({FILE: "1" * 40}, ["docs/other.md"]),
                                  (FINGERPRINTS, None)):
            self.assertFalse(assessments.base_only_revalidation(old, CTX, POLICY, files, base_files))
        self.assertFalse(assessments.base_only_revalidation(old, "0" * 64, POLICY, FINGERPRINTS, []))
        self.assertFalse(assessments.base_only_revalidation(old, CTX, "0" * 40, FINGERPRINTS, []))
        head_bound, _ = prior({**row, "evidence": "inspected manually"})
        self.assertFalse(assessments.base_only_revalidation(head_bound, CTX, POLICY, FINGERPRINTS, []))
        self.assertFalse(assessments.base_only_revalidation(
            {**old, "findings": [{"severity": "low"}]}, CTX, POLICY, FINGERPRINTS, []))

    def test_base_only_ancestry_needs_both_commits(self):
        with patch.object(review, "repo", return_value="repos/r0w4n/example"), \
             patch.object(review, "api", side_effect=[{"status": "ahead"}, {"status": "ahead"}]):
            self.assertTrue(review.base_only_ancestry(HEAD, "9" * 40, "8" * 40))
        for rows in ([{"status": "diverged"}, {"status": "ahead"}],
                     [{"status": "ahead"}, {"status": "behind"}]):
            with patch.object(review, "repo", return_value="repos/r0w4n/example"), \
                 patch.object(review, "api", side_effect=rows):
                self.assertFalse(review.base_only_ancestry(HEAD, "9" * 40, "8" * 40))
        with patch.object(review, "repo", return_value="repos/r0w4n/example"), \
             patch.object(review, "api", side_effect=ValueError("unavailable")):
            self.assertFalse(review.base_only_ancestry(HEAD, "9" * 40, "8" * 40))


    def test_exact_tree_revalidation_and_uncertain_impact(self):
        old, _ = prior(criterion("Advance"))
        self.assertTrue(assessments.exact_tree_revalidation(old, CTX, POLICY, TREE, FINGERPRINTS))
        self.assertFalse(assessments.exact_tree_revalidation(old, CTX, POLICY, "9" * 40, FINGERPRINTS))
        self.assertFalse(assessments.exact_tree_revalidation(old, CTX, POLICY, TREE,
                         {FILE: "1" * 40}))
        self.assertEqual(assessments.impact(old, CTX, POLICY, FINGERPRINTS, "9" * 40), "incremental")
        self.assertEqual(assessments.impact(old, CTX, POLICY, {FILE: "1" * 40}, "9" * 40), "full")
        unchanged = assessments.impact_report(old, CTX, POLICY, "9" * 40, "8" * 40,
                                              TREE, FINGERPRINTS, ["docs/unrelated.md"])
        self.assertEqual(unchanged["mode"], "incremental")
        self.assertEqual(unchanged["retained_candidates"], [assessments.criterion_id(criterion("Advance"))])
        changed = assessments.impact_report(old, CTX, POLICY, "9" * 40, "8" * 40,
                                            "0" * 40, FINGERPRINTS, None)
        self.assertEqual(changed["mode"], "full")
        self.assertEqual(changed["reason"], "uncertain_dependency_impact")

    def test_repeated_blocking_findings_are_no_progress(self):
        finding = {"severity": "high", "path": FILE, "line": 12, "evidence": "same evidence",
                   "impact": "same impact", "correction": "fix it"}
        obj = {**result(criterion("Advance")), "findings": [finding], "verdict": "changes_required"}
        body = assessments.record(obj, "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        comment = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": ISSUE_URL, "created_at": "2026-01-01T00:00:00Z",
                   "updated_at": "2026-01-01T00:00:00Z"}
        old = assessments.parse(comment, ISSUE_URL)
        # A changed source tree alone does not make the same blocking finding new.
        self.assertTrue(assessments.no_actionable_progress(old, obj, CTX, POLICY))
        self.assertFalse(assessments.no_actionable_progress(old, {**obj, "findings": []}, CTX, POLICY))
        self.assertFalse(assessments.no_actionable_progress(old, {**obj, "findings": [
            {**finding, "impact": "a different impact"}]}, CTX, POLICY))

    def test_repeated_central_p2_finding_is_no_progress(self):
        p2 = {**finding("medium"), "path": FILE}
        obj = {**result(criterion("Advance")), "findings": [p2], "verdict": "changes_required"}
        old = prior_with_findings(p2)
        # P2 is advisory for a consumer, so it is not an actionable stall there.
        self.assertFalse(assessments.no_actionable_progress(old, obj, CTX, POLICY))
        # Central release policy blocks P2: an unchanged repeat escalates
        # instead of spending another revision.
        self.assertTrue(assessments.no_actionable_progress(
            old, obj, CTX, POLICY, assessments.CENTRAL_RELEASE_POLICY))
        self.assertFalse(assessments.no_actionable_progress(
            old, {**obj, "findings": [{**p2, "impact": "a different impact"}]},
            CTX, POLICY, assessments.CENTRAL_RELEASE_POLICY))

    def test_staged_reviewer_selects_the_same_release_policy(self):
        root = Path(__file__).resolve().parents[1]
        source = root / "scripts/adversarial-review"
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / "review-input"
            staged.mkdir()
            for name in ("parse_events.py", "review.py", "recovery_policy.py",
                         "assessments.py", "issue_contract.py"):
                shutil.copyfile(source / name, staged / name)
            manifest = staged / "manifest.json"
            manifest.write_text(json.dumps({"changed_paths": [FILE], "head": HEAD}))
            candidate = staged / "result.json"
            candidate.write_text(json.dumps({**result(criterion("Advance")),
                                             "findings": [finding("medium")]}))
            script = textwrap.dedent(f"""
                import sys
                sys.path.insert(0, {str(staged)!r})
                import assessments, review
                seen = {{}}
                original = review.result
                def spy(*args, **kwargs):
                    seen["mode"] = kwargs.get("mode")
                    return original(*args, **kwargs)
                review.result = spy
                sys.argv = ["review.py", "validate-local", {str(manifest)!r}, {str(candidate)!r}]
                review.validate_local()
                print(assessments.review_policy())
                print(seen["mode"])
                print(original(open({str(candidate)!r}).read(), [{FILE!r}], mode=seen["mode"])["verdict"])
            """)
            env = {key: value for key, value in os.environ.items()
                   if key not in ("PRIOR_ASSESSMENTS", "REVIEW_CONTEXT_DIGEST", "CENTRAL_SHA")}
            env["GITHUB_REPOSITORY"] = "r0w4n/central-ai-workflow"

            def run():
                return subprocess.check_output(
                    [sys.executable, "-I", "-c", script], text=True, env=env).split()

            # A .py-only staging cannot identify Central, so it must not claim
            # the stricter release policy by accident.
            self.assertEqual(run(), [assessments.CONSUMER_POLICY, assessments.CONSUMER_POLICY, "pass"])
            # authorise stages the trusted policy with the scripts; the same
            # isolated validate-local then applies the Central policy.
            shutil.copyfile(root / "config/release-policy.conf", staged / "release-policy.conf")
            self.assertEqual(run(), [assessments.CENTRAL_RELEASE_POLICY,
                                     assessments.CENTRAL_RELEASE_POLICY, "changes_required"])

    def test_final_escalation_reason_is_specific(self):
        finding = {"severity": "high", "path": FILE, "line": 12, "evidence": "same evidence",
                   "impact": "same impact", "correction": "fix it"}
        obj = {**result(criterion("Advance")), "findings": [finding], "verdict": "changes_required"}
        body = assessments.record(obj, "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        claim = {"id": 7, "body": "<!-- central-ai-advisory-review comment=5 -->\n"
                                 "### Independent AI review: changes_required",
                 "user": {"login": "github-actions[bot]", "type": "Bot"}, "issue_url": ISSUE_URL}
        record = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": ISSUE_URL, "html_url": "https://github.com/example/project/pull/42#issuecomment-8",
                  "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/project"}):
            text = review.final_outcome_reason([claim, record], {"number": 42}, "3", "7",
                                               recovery=True)
        self.assertIn("1 blocking finding", text)
        self.assertIn("HIGH " + FILE + ":12", text)
        self.assertIn("Evidence: https://github.com/example/project/pull/42#issuecomment-8", text)
        self.assertIn("Smallest next step", text)
        # Round 3 is the end of the bounded chain, but the recovery driver may
        # still own revision budget: never send the owner to /ai review while a
        # safe automatic revision remains possible.
        self.assertIn("bounded automatic recovery", text)
        self.assertNotIn("post /ai review", text)
        self.assertNotIn("unresolved blockers, incomplete/stale evidence", text)

    def test_round_three_no_progress_escalation_does_not_promise_recovery(self):
        # The chain can turn a round-3 recovery decision into a local
        # no-progress escalation. The published text must then describe that
        # terminal outcome, never tell the owner both "escalated" and "no owner
        # command is required".
        finding = {"severity": "high", "path": FILE, "line": 12, "evidence": "same evidence",
                   "impact": "same impact", "correction": "fix it"}
        obj = {**result(criterion("Advance")), "findings": [finding], "verdict": "changes_required"}
        body = assessments.record(obj, "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        claim = {"id": 7, "body": "<!-- central-ai-advisory-review comment=5 -->\n"
                                 "### Independent AI review: changes_required\n\n"
                                 "No further automatic revision: the same blocking findings "
                                 "or actionable criteria persisted with unchanged evidence.",
                 "user": {"login": "github-actions[bot]", "type": "Bot"}, "issue_url": ISSUE_URL}
        record = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": ISSUE_URL, "html_url": "https://github.com/example/project/pull/42#issuecomment-8",
                  "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/project"}):
            text = review.final_outcome_reason([claim, record], {"number": 42}, "3", "7")
        self.assertIn("No meaningful progress", text)
        self.assertNotIn("bounded automatic recovery", text)
        self.assertNotIn("no owner command is required", text)
        self.assertIn("post /ai review", text)

    def test_owner_clarification_is_terminal_and_specific(self):
        row = criterion("Tom 2 sounds like a plausible middle rack tom",
                        "owner_clarification_required",
                        "Should Tom 2 be higher or lower in pitch, or is its timbre acceptable?",
                        "The criterion is subjective; no automated audio comparison exists.")
        obj = {**result(row), "verdict": "incomplete"}
        body = assessments.record(obj, "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        claim = {"id": 7, "body": "<!-- central-ai-advisory-review comment=5 -->\n"
                                 "### Independent AI review: incomplete",
                 "user": {"login": "github-actions[bot]", "type": "Bot"}, "issue_url": ISSUE_URL}
        record = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "issue_url": ISSUE_URL, "html_url": "https://github.com/example/project/pull/42#issuecomment-8",
                  "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}
        old = assessments.parse(record, ISSUE_URL)
        self.assertIsNotNone(old)
        self.assertFalse(assessments.exact_tree_revalidation(old, CTX, POLICY, TREE, FINGERPRINTS))
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/project"}):
            text = review.final_outcome_reason([claim, record], {"number": 42}, "1", "7")
        self.assertIn("Owner clarification required", text)
        self.assertIn("Tom 2 sounds like a plausible middle rack tom", text)
        self.assertIn("Should Tom 2 be higher or lower", text)
        self.assertIn("Smallest next step: answer each question", text)

    def test_malformed_or_untrusted_history_is_ignored(self):
        old, comment = prior(criterion("Advance"))
        self.assertIsNone(assessments.parse({**comment, "updated_at": "edited"}, ISSUE_URL))
        self.assertIsNone(assessments.parse({**comment, "user": {"login": "attacker", "type": "User"}}, ISSUE_URL))
        self.assertIsNone(assessments.parse({**comment, "body": comment["body"][:-1]}, ISSUE_URL))
        claim = {**comment, "id": 7, "body": "<!-- central-ai-advisory-review comment=5 -->\n### Independent AI review: pass"}
        self.assertEqual(assessments.latest([comment, claim], ISSUE_URL)["id"], old["id"])
        self.assertIsNone(assessments.latest([comment], ISSUE_URL))

    def test_base_only_claim_rejects_overlapping_base_change(self):
        old, _ = prior(criterion("Advance"))
        next_head, new_base = "9" * 40, "8" * 40
        p = {"number": 42, "state": "open", "head": {"sha": next_head}, "base": {"sha": new_base}}
        old_claim = {"body": f"<!-- central-ai-advisory-review comment=5 -->\n"
                     f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n"
                     f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={CTX} merge=1 -->",
                     "user": {"login": "github-actions[bot]", "type": "Bot"}, "issue_url": ISSUE_URL}
        env = {"GITHUB_REPOSITORY": "example/project", "PR_NUMBER": "42", "COMMENT_ID": "5",
               "REVIEW_CONTEXT_DIGEST": CTX, "PREVIOUS_ASSESSMENT_ID": "8", "CENTRAL_SHA": POLICY,
               "REQUIRED_CHECKS": '["CI"]', "AUTO_ROUND": "1", "REUSE_MODE": "base-only"}

        def api(endpoint):
            if "/issues/comments/" in endpoint:
                return old_claim
            if "/compare/" in endpoint:
                return {"files": [{"filename": FILE}]}
            raise AssertionError(endpoint)

        with patch.dict(os.environ, env), patch.object(review, "check_pr", return_value={"body": "issue"}), \
             patch.object(review, "assert_comment"), patch.object(review, "review_context", return_value={}), \
             patch.object(review, "context_digest", return_value=CTX), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(assessments, "latest", return_value=old), \
             patch.object(review, "api", side_effect=api), \
             patch.object(review, "reviewed_file_fingerprints", return_value=FINGERPRINTS), \
             patch.object(review, "commit_tree", return_value=TREE), \
             patch.object(review, "gh") as write, patch.object(review, "finish") as finish:
            with self.assertRaisesRegex(ValueError, "Full review required"):
                review.publish_revalidated(p, "5", "7", next_head, new_base)
            write.assert_not_called()
            finish.assert_not_called()

    def test_incremental_claim_requires_mandatory_current_head_ci(self):
        old, _ = prior(criterion("Advance"))
        next_head = "9" * 40
        p = {"number": 42, "state": "open", "head": {"sha": next_head}, "base": {"sha": BASE}}
        old_claim = {"body": f"<!-- central-ai-advisory-review comment=5 -->\n"
                     f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n"
                     f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={CTX} merge=1 -->",
                     "user": {"login": "github-actions[bot]", "type": "Bot"}, "issue_url": ISSUE_URL}
        env = {"GITHUB_REPOSITORY": "example/project", "PR_NUMBER": "42", "COMMENT_ID": "5",
               "REVIEW_CONTEXT_DIGEST": CTX, "PREVIOUS_ASSESSMENT_ID": "8", "CENTRAL_SHA": POLICY,
               "REQUIRED_CHECKS": '["CI"]', "AUTO_ROUND": "1"}
        with patch.dict(os.environ, env), patch.object(review, "check_pr", return_value={"body": "issue"}), \
             patch.object(review, "assert_comment"), patch.object(review, "review_context", return_value={}), \
             patch.object(review, "context_digest", return_value=CTX), \
             patch.object(review, "pages", return_value=[[]]), \
             patch.object(assessments, "latest", return_value=old), \
             patch.object(review, "api", return_value=old_claim), \
             patch.object(review, "reviewed_file_fingerprints", return_value=FINGERPRINTS), \
             patch.object(review, "commit_tree", return_value=TREE), \
             patch.object(review, "required_checks_green", return_value=False), \
             patch.object(review, "gh") as write, patch.object(review, "finish") as finish:
            with self.assertRaisesRegex(ValueError, "Mandatory exact-head CI"):
                review.publish_revalidated(p, "5", "7", next_head, BASE)
            write.assert_not_called()
            finish.assert_not_called()


    def test_reworded_criterion_keeps_stable_identity(self):
        old, _ = prior(criterion("Repeated attempts score every note"))
        stable = old["criteria"][0]["id"]
        reworded = {**criterion("Each repeated attempt must score all notes",
                                evidence="Criterion updated: same requirement, clearer wording."),
                    "prior_id": stable}
        counts = assessments.transition(old, result(reworded), CTX, POLICY)
        self.assertEqual(counts["reassessed"], 1)
        self.assertEqual(counts["retained"], 0)
        body = assessments.record(result(reworded), "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        comment = {"id": 9, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}
        parsed = assessments.parse(comment, ISSUE_URL)
        self.assertEqual(parsed["criteria"][0]["id"], stable)
        self.assertNotEqual(parsed["criteria"][0]["derived_id"], stable)

    def test_second_round_split_and_retained_finding_keep_identity(self):
        retained_finding = finding("high")
        old = prior_with_findings(retained_finding,
                                  rows=(criterion("Advance covers every boundary"),))
        stable = old["criteria"][0]["id"]
        finding_ident = old["finding_ids"][0]
        split = [{**criterion("Advance covers every boundary and early event order",
                              evidence="Criterion updated: split across boundary and event-order checks."),
                  "prior_id": stable},
                 criterion("Early events are ordered correctly")]
        payload = {"verdict": "changes_required", "coverage": [FILE], "requirements": split,
                   "findings": [{**retained_finding, "impact": "A refined but related impact",
                                 "prior_id": finding_ident}],
                   "limitations": []}
        current = review.result(json.dumps(payload), [FILE], previous=old)
        self.assertEqual(current["requirements"][0]["prior_id"], stable)
        self.assertEqual(current["findings"][0]["prior_id"], finding_ident)
        counts = assessments.transition(old, current, CTX, POLICY)
        self.assertEqual(counts["reassessed"], 2)
        # Merging two prior criteria into one row drops an identity: fail closed.
        two = prior(criterion("Repeat"), criterion("Advance"))[0]
        merged = result({**criterion("Repeat and advance together",
                                     evidence="Criterion updated: merged two related checks."),
                         "prior_id": two["criteria"][0]["id"]})
        with self.assertRaisesRegex(ValueError, "omitted or reclassified"):
            assessments.transition(two, merged, CTX, POLICY)

    def test_unexplained_criterion_rewrite_is_rejected_with_its_id(self):
        old, _ = prior(criterion("Repeated attempts score every note"))
        stable = old["criteria"][0]["id"]
        with self.assertRaisesRegex(ValueError, re.escape(stable)):
            assessments.transition(old, result({**criterion("A different requirement"),
                                                "prior_id": stable}), CTX, POLICY)

    def test_omitted_criterion_diagnostic_names_the_id(self):
        old, _ = prior(criterion("Repeat"), criterion("Advance"))
        omitted = old["criteria"][1]["id"]
        with self.assertRaisesRegex(ValueError, "omitted or reclassified: .*" + omitted):
            assessments.transition(old, result(criterion("Repeat")), CTX, POLICY)

    def test_prior_id_must_be_unique_and_refer_to_history(self):
        old, _ = prior(criterion("Advance"))
        stable = old["criteria"][0]["id"]
        with self.assertRaisesRegex(ValueError, "does not match a prior acceptance criterion"):
            assessments.transition(old, result({**criterion("Other"),
                                                "prior_id": "AC-" + "0" * 12}), CTX, POLICY)
        with self.assertRaisesRegex(ValueError, "Duplicate acceptance criterion identity"):
            assessments.transition(old, result(
                criterion("Advance"),
                {**criterion("Other"), "prior_id": stable}), CTX, POLICY)

    def test_finding_retained_despite_line_and_impact_change(self):
        old = prior_with_findings(finding())
        stable = old["finding_ids"][0]
        changed = {**finding(line=99, impact="The same boundary case still regresses"),
                   "prior_id": stable}
        counts = assessments.transition(old, {**result(criterion("Advance")),
                                              "findings": [changed]}, CTX, POLICY)
        self.assertEqual(counts["retained"], 1)
        body = assessments.record({**result(criterion("Advance")), "findings": [changed]},
                                  "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS)
        comment = {"id": 9, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}
        self.assertEqual(assessments.parse(comment, ISSUE_URL)["finding_ids"], [stable])

    def test_resolved_finding_requires_explicit_evidence_with_id(self):
        old = prior_with_findings(finding())
        stable = old["finding_ids"][0]
        with self.assertRaisesRegex(ValueError, "Prior finding omitted .*" + stable):
            assessments.transition(old, result(criterion("Advance")), CTX, POLICY)
        resolved = criterion("Advance", evidence=f"Finding resolved: {stable}. The boundary case is now covered.")
        self.assertEqual(assessments.transition(old, result(resolved), CTX, POLICY)["retained"], 1)

    def test_finding_severity_change_needs_explicit_reason(self):
        old = prior_with_findings(finding("high"))
        stable = old["finding_ids"][0]
        downgraded = {**finding("low"), "prior_id": stable, "evidence": "the case is narrow"}
        with self.assertRaisesRegex(ValueError, "severity changed .*" + stable):
            assessments.transition(old, {**result(criterion("Advance")),
                                         "findings": [downgraded]}, CTX, POLICY)
        explained = {**downgraded, "evidence": "Assessment changed: the original severity overstated the impact."}
        assessments.transition(old, {**result(criterion("Advance")),
                                     "findings": [explained]}, CTX, POLICY)

    def test_v1_history_remains_readable_and_normalised(self):
        row, old_finding = criterion("Advance"), finding()
        body = v1_record([row], [old_finding])
        comment = {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}
        parsed = assessments.parse(comment, ISSUE_URL)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["criteria"][0]["derived_id"], parsed["criteria"][0]["id"])
        self.assertEqual(parsed["findings"][0]["id"], assessments.finding_id(old_finding))
        resolved = criterion("Advance", evidence=f"Finding resolved: {assessments.finding_id(old_finding)}. Covered now.")
        self.assertEqual(assessments.transition(parsed, result(resolved), CTX, POLICY)["retained"], 1)

    def test_base_synchronisation_retains_stable_ids(self):
        old, _ = prior(criterion("Advance"))
        counts = assessments.transition(old, result(criterion("Advance")), CTX, POLICY,
                                        FINGERPRINTS, "9" * 40)
        self.assertEqual(counts["retained"], 1)
        head_bound = prior({**criterion("Advance"), "evidence": "inspected manually"})[0]
        self.assertEqual(assessments.transition(head_bound, result(criterion("Advance")), CTX,
                                                POLICY, FINGERPRINTS, "9" * 40)["invalidated"], 1)

    def test_local_validation_previews_prior_history_for_repair(self):
        old, _ = prior(criterion("Repeated attempts score every note"))
        stable = old["criteria"][0]["id"]
        with tempfile.TemporaryDirectory() as root:
            manifest = Path(root, "manifest.json")
            manifest.write_text(json.dumps({"changed_paths": [FILE], "head": HEAD}))
            candidate = Path(root, "result.json")
            prior_file = Path(root, "prior.json")
            prior_file.write_text(json.dumps(old))
            env = {"PRIOR_ASSESSMENTS": str(prior_file), "REVIEW_CONTEXT_DIGEST": CTX,
                   "CENTRAL_SHA": POLICY}
            candidate.write_text(json.dumps(result(criterion("Something else"))))
            argv = ["review.py", "validate-local", str(manifest), str(candidate)]
            with patch.object(sys, "argv", argv), patch.dict(os.environ, env):
                with self.assertRaisesRegex(ValueError, "omitted or reclassified"):
                    review.validate_local()
            rejected = Path(root, "rejected.json")
            rejected.write_text(candidate.read_text())
            repaired = result({**criterion(
                "Something else",
                evidence=f"{FILE}:12 exercises Something else Criterion updated: "
                         "this is the same requirement, clarified."),
                "prior_id": stable})
            candidate.write_text(json.dumps(repaired))
            argv_repair = ["review.py", "validate-local", str(manifest), str(candidate), str(rejected)]
            with patch.object(sys, "argv", argv_repair), patch.dict(os.environ, env):
                review.validate_local()

    def test_release_policy_is_selected_from_trusted_repository_identity(self):
        self.assertEqual(assessments.review_policy(
            {"GITHUB_REPOSITORY": "r0w4n/central-ai-workflow"},
            central="r0w4n/central-ai-workflow"), assessments.CENTRAL_RELEASE_POLICY)
        self.assertEqual(assessments.review_policy(
            {"GITHUB_REPOSITORY": "r0w4n/consumer"},
            central="r0w4n/central-ai-workflow"), assessments.CONSUMER_POLICY)
        self.assertEqual(assessments.review_policy({}, central=""), assessments.CONSUMER_POLICY)
        # A candidate-supplied variable is not a policy input.
        self.assertEqual(assessments.review_policy(
            {"GITHUB_REPOSITORY": "r0w4n/consumer", "CENTRAL_REVIEW_POLICY": "central-release"},
            central="r0w4n/central-ai-workflow"), assessments.CONSUMER_POLICY)
        self.assertEqual(assessments.central_repository(),
                         "r0w4n/central-ai-workflow")

    def test_central_release_policy_reapplies_severity_to_passing_history(self):
        def record_for(*findings):
            body = assessments.record(
                {**result(criterion("Advance")), "findings": list(findings)},
                "7", HEAD, BASE, CTX, POLICY, TREE, FINGERPRINTS, chain_ready=True)
            parsed = assessments.parse(
                {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "issue_url": ISSUE_URL, "created_at": "same", "updated_at": "same"}, ISSUE_URL)
            self.assertIsNotNone(parsed)
            return parsed, {"claim": parsed["claim"], "head": HEAD, "base": BASE, "digest": CTX}

        clean, clean_record = record_for()
        self.assertEqual(assessments.passing_state(clean, clean_record, POLICY,
                                                  assessments.CONSUMER_POLICY), "current")
        self.assertEqual(assessments.passing_state(clean, clean_record, POLICY,
                                                  assessments.CENTRAL_RELEASE_POLICY), "current")

        p2, p2_record = record_for(finding("medium"))
        self.assertEqual(assessments.passing_state(p2, p2_record, POLICY,
                                                  assessments.CONSUMER_POLICY), "current")
        self.assertEqual(assessments.passing_state(p2, p2_record, POLICY,
                                                  assessments.CENTRAL_RELEASE_POLICY), "invalid")

        p3, p3_record = record_for(finding("low"))
        self.assertEqual(assessments.passing_state(p3, p3_record, POLICY,
                                                  assessments.CENTRAL_RELEASE_POLICY), "current")
        undisposed, undisposed_record = record_for({**finding("low"), "correction": ""})
        self.assertEqual(assessments.passing_state(undisposed, undisposed_record, POLICY,
                                                  assessments.CENTRAL_RELEASE_POLICY), "invalid")
        # A stale snapshot is rejected before any policy conclusion.
        self.assertEqual(assessments.passing_state(clean, {**clean_record, "head": "9" * 40},
                                                  POLICY, assessments.CENTRAL_RELEASE_POLICY), "invalid")
        self.assertEqual(assessments.passing_state(clean, clean_record, "9" * 40,
                                                  assessments.CENTRAL_RELEASE_POLICY), "stale-policy")




if __name__ == "__main__":
    unittest.main()
