"""Pure aggregation tests for the read-only reliability baseline."""
import base64
import importlib.util
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("reliability_baseline",
                                              ROOT / "scripts/reliability-baseline.py")
baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(baseline)

HEAD, BASE = "a" * 40, "b" * 40
BOT = {"login": "github-actions[bot]", "type": "Bot"}
OWNER = {"login": "r0w4n", "type": "User"}


def row(body, user=BOT, at=None):
    value = {"user": user, "body": body}
    if at is not None:
        value["created_at"] = at
    return value


def claim_comment(body, number=7, repo="r0w4n/example", edited=False, comment_id=5):
    value = {"issue": number, "repository": repo, "title": "Task", "body": body,
             "author": "r0w4n", "comments": [], "labels": [{"name": "ai-task"}]}
    checksum = baseline.issue_contract.digest(value)
    payload = base64.b64encode(
        zlib.compress(baseline.issue_contract.canonical(value), 9)).decode()
    created = "2026-12-01T00:00:00Z"
    return {"user": BOT, "id": comment_id,
            "issue_url": f"https://api.github.com/repos/{repo}/issues/{number}",
            "created_at": created,
            "updated_at": "2026-12-02T00:00:00Z" if edited else created,
            "body": (f"<!-- central-ai-issue-claim v=1 issue={number} sha256={checksum} -->\n"
                     f"<!-- payload={payload} -->\nnotice")}


class BaselineTests(unittest.TestCase):
    def test_pr_facts_reads_trusted_markers_only(self):
        comments = [
            row(f"<!-- central-ai-advisory-review comment=5 -->\n"
                "### Independent AI review: pass\nReviewed commit"),
            row(f"<!-- central-ai-advisory-review comment=6 -->\n"
                "### Independent AI review: incomplete\nReview validation failed"),
            row(f"<!-- central-ai-advisory-review comment=7 -->\n"
                "### Independent AI review: timed out\nReviewed commit"),
            row("<!-- central-ai-revision comment=8 status=accepted run=12 -->"),
            row(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 "
                f"status=in_progress run=13 head={HEAD} -->"),
            row(f"<!-- central-ai-merge-declined head={HEAD} base={BASE} reason=owner-hold -->"),
            row(f"<!-- central-ai-merge-deferred head={HEAD} base={BASE} reason=checks -->"),
            row(f"<!-- central-ai-chain-status run=14 -->\n### Bounded AI review: escalated to human\n"),
            row(f"<!-- central-ai-chain-recovery-escalated head={HEAD} base={BASE} "
                f"signature={'c' * 64} scope={'d' * 64} reason=signature -->"),
            row(f"<!-- central-ai-owner-clarification head={HEAD} base={BASE} -->"),
            row("<!-- central-ai-human-acceptance-required -->"),
            row("/ai review", OWNER),
            row("/ai revise please add a test", OWNER),
            row("ordinary owner comment", OWNER),
            row("<!-- central-ai-advisory-review comment=9 -->\n### Independent AI review: pass",
                {"login": "untrusted", "type": "User"}),
        ]
        facts = baseline.pr_facts(comments, [{"name": "ai-no-merge"}])
        self.assertEqual(facts["claims"], 3)
        self.assertEqual(facts["review_outcomes"],
                         {"pass": 1, "changes_required": 0, "incomplete": 1, "timed out": 1, "stale": 0})
        self.assertEqual(facts["revision_attempts"], 1)
        self.assertEqual(facts["remediation_attempts"], 1)
        self.assertEqual(facts["merge_declined_reasons"], ["owner-hold"])
        self.assertEqual(facts["merge_deferred_reasons"], ["checks"])
        self.assertTrue(facts["recovery_escalated"])
        self.assertTrue(facts["owner_hold"])
        self.assertTrue(facts["manual_acceptance"])
        self.assertTrue(facts["owner_clarification"])
        self.assertEqual((facts["owner_comments"], facts["owner_commands"],
                          facts["owner_review_commands"], facts["owner_revise_commands"]), (3, 2, 1, 1))
        self.assertTrue(facts["owner_recovery_command_observed"])
        self.assertFalse(baseline.pr_facts([row("/ai review", BOT), row("/ai reviewer", OWNER)], [])["owner_recovery_command_observed"])

    def test_untrusted_comments_cannot_fabricate_lifecycle_markers(self):
        user = {"login": "someone", "type": "User"}
        comments = [
            row(f"<!-- central-ai-merge-attempt head={HEAD} base={BASE} claim=1 -->", user),
            row(f"<!-- central-ai-merge-deferred head={HEAD} base={BASE} reason=base -->", user),
            row(f"<!-- central-ai-merge-declined head={HEAD} base={BASE} reason=owner-hold -->", user),
            row("<!-- central-ai-chain-status run=4 -->\n### Bounded AI review: escalated to human", user),
            row(f"<!-- central-ai-chain-recovery-escalated head={HEAD} base={BASE} -->", user),
            row(f"<!-- central-ai-owner-clarification head={HEAD} base={BASE} -->", user),
            row("<!-- central-ai-human-acceptance-required -->", user),
        ]
        facts = baseline.pr_facts(comments, [])
        self.assertEqual((facts["merge_attempts"], facts["merge_attempt_records"]), (0, []))
        self.assertEqual((facts["merge_deferred_reasons"], facts["merge_declined_reasons"]), ([], []))
        self.assertEqual(facts["chain_statuses"], [])
        self.assertFalse(facts["recovery_escalated"])
        self.assertFalse(facts["owner_clarification"])
        self.assertFalse(facts["manual_acceptance"])

    def test_merge_attempts_are_deduplicated_with_snapshot_provenance(self):
        other = "c" * 40
        comments = [
            row(f"<!-- central-ai-merge-attempt head={HEAD} base={BASE} claim=1 -->",
                at="2026-12-01T01:00:00Z"),
            row(f"<!-- central-ai-merge-attempt head={HEAD} base={BASE} claim=1 -->",
                at="2026-12-01T00:00:00Z"),
            row(f"<!-- central-ai-merge-attempt head={other} base={BASE} claim=2 -->",
                at="2026-12-01T02:00:00Z"),
            row(f"<!-- central-ai-merge-deferred head={other} base={BASE} reason=checks -->"),
            row(f"<!-- central-ai-merge-deferred head={other} base={BASE} reason=checks -->"),
        ]
        facts = baseline.pr_facts(comments, [])
        self.assertEqual((facts["merge_attempts"], facts["merge_attempt_snapshots"]), (2, 2))
        self.assertEqual([r["claim"] for r in facts["merge_attempt_records"]], [1, 2])
        self.assertEqual([r["head"] for r in facts["merge_attempt_records"]], [HEAD, other])
        self.assertEqual(facts["merge_deferred_reasons"], ["checks"])
        self.assertEqual(baseline.first_attempt_to_merge_hours(
            facts, "2026-12-01T04:30:00Z"), 4.5)
        self.assertIsNone(baseline.first_attempt_to_merge_hours(
            baseline.pr_facts([], []), "2026-12-01T04:30:00Z"))

    def test_merge_friction_separates_attempts_and_missing_time(self):
        def facts(attempts=0, snapshots=0, deferred=(), declined=()):
            return {"claims": 0, "revision_attempts": 0, "remediation_attempts": 0,
                    "review_outcomes": {}, "owner_comments": 0, "owner_commands": 0,
                    "owner_review_commands": 0, "owner_revise_commands": 0,
                    "owner_recovery_command_observed": False,
                    "merge_attempts": attempts, "merge_attempt_snapshots": snapshots,
                    "merge_deferred_reasons": list(deferred),
                    "merge_declined_reasons": list(declined)}
        records = [
            {"issue": 1, "pr": 1, "terminal_reason": "merged", "hours_to_merge": 10.0,
             "hours_first_merge_attempt_to_merge": 4.0, "facts": facts(1, 1)},
            {"issue": 2, "pr": 2, "terminal_reason": "pending", "hours_to_merge": None,
             "hours_first_merge_attempt_to_merge": 6.0,
             "facts": facts(2, 2, ["base"], ["owner-hold"])},
            {"issue": 3, "pr": 3, "terminal_reason": "merged", "hours_to_merge": None,
             "hours_first_merge_attempt_to_merge": None, "facts": facts()},
        ]
        merged = [r for r in records if r["terminal_reason"] == "merged"]
        result = baseline.merge_friction(records, merged)
        self.assertEqual(result["merge_attempts"], 3)
        self.assertEqual(result["prs_with_merge_attempt"], 2)
        self.assertEqual(result["prs_with_multiple_merge_attempts"], 1)
        self.assertEqual(result["prs_with_multiple_merge_snapshots"], 1)
        self.assertEqual(result["first_merge_attempt_to_merge_hours"],
                         {"count": 1, "missing": 1, "median": 4.0, "p95": 4.0})
        self.assertEqual(result["deferred_reasons"], {"base": 1})
        self.assertEqual(result["declined_reasons"], {"owner-hold": 1})
        self.assertIn("Merge friction", baseline.markdown(baseline.summarise(
            records, [], baseline.AI_WORKFLOW, "2026-12-01", "2026-12-02", "r0w4n/example")))

    def test_terminal_reason_separates_hold_pending_and_failure(self):
        facts = baseline.pr_facts([], [])
        self.assertEqual(baseline.terminal_reason(None, facts), "no-pr")
        self.assertEqual(baseline.terminal_reason({"merged_at": "2026-12-01T00:00:00Z"}, facts), "merged")
        self.assertEqual(baseline.terminal_reason({"state": "closed"}, facts), "closed-unmerged")
        self.assertEqual(baseline.terminal_reason({"state": "open"}, facts), "pending")
        for change, expected in (
                ({"owner_clarification": True}, "owner-clarification"),
                ({"manual_acceptance": True}, "manual-acceptance"),
                ({"owner_hold": True}, "owner-hold"),
                ({"recovery_escalated": True}, "review-escalated"),
                ({"merge_declined_reasons": ["human-veto"]}, "merge-declined:human-veto"),
                ({"merge_deferred_reasons": ["base"]}, "merge-deferred:base")):
            self.assertEqual(baseline.terminal_reason({"state": "open"}, {**facts, **change}), expected)

    def test_runner_minutes_are_wall_clock_estimates(self):
        runs = [{"name": "OpenCode AI task", "status": "completed",
                 "run_started_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T01:00:00Z"},
                {"name": "Quality assurance", "status": "completed",
                 "run_started_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T03:00:00Z"},
                {"name": "OpenCode AI task", "status": "in_progress",
                 "run_started_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T09:00:00Z"}]
        totals = baseline.workflow_minutes(runs, baseline.AI_WORKFLOW)
        self.assertEqual((totals["total_runner_minutes"], totals["ai_system_runner_minutes"]), (240.0, 60.0))
        self.assertEqual(totals["control_plane_share"], 0.25)

    def test_summary_keeps_denominators_and_unknowns(self):
        merged = {"issue": 1, "pr": 10, "terminal_reason": "merged", "hours_to_merge": 2.0,
                  "facts": {"claims": 3, "revision_attempts": 2, "remediation_attempts": 0,
                            "review_outcomes": {"pass": 2, "changes_required": 1, "incomplete": 1,
                                                "timed out": 0, "stale": 0},
                            "owner_comments": 2, "owner_commands": 1, "owner_review_commands": 1,
                            "owner_revise_commands": 0, "owner_recovery_command_observed": True}}
        open_pr = {"issue": 2, "pr": 11, "terminal_reason": "pending", "hours_to_merge": None,
                   "facts": {"claims": 1, "revision_attempts": 0, "remediation_attempts": 0,
                             "review_outcomes": {"pass": 0, "changes_required": 0, "incomplete": 1,
                                                 "timed out": 0, "stale": 0},
                             "owner_comments": 0, "owner_commands": 0, "owner_review_commands": 0,
                             "owner_revise_commands": 0}}
        no_pr = {"issue": 3, "pr": None, "terminal_reason": "no-pr", "hours_to_merge": None,
                 "facts": {"claims": 0, "revision_attempts": 0, "remediation_attempts": 0,
                           "review_outcomes": {"pass": 0, "changes_required": 0, "incomplete": 0,
                                               "timed out": 0, "stale": 0},
                           "owner_comments": 0, "owner_commands": 0, "owner_review_commands": 0,
                           "owner_revise_commands": 0}}
        report = baseline.summarise([merged, open_pr, no_pr], [], baseline.AI_WORKFLOW,
                                    "2026-12-01", "2026-12-12", "r0w4n/example")
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["tool"], "reliability-baseline")
        self.assertIn("retention", report["coverage"])
        self.assertEqual(report["cohort"], {"eligible_issues": 3, "with_pr": 2, "without_pr": 1})
        self.assertEqual(report["outcomes"]["terminal_denominator"], 2)
        self.assertEqual(report["outcomes"]["merge_rate_of_terminal"], 0.5)
        self.assertEqual(report["time_to_merge_hours"],
                         {"count": 1, "missing": 0, "median": 2.0, "p95": 2.0})
        self.assertEqual(report["review"]["incomplete_rate"], 0.4)
        self.assertEqual(report["review"]["claims_observed"], 5)
        self.assertIsNone(report["review"]["valid_rate_by_model"])
        self.assertIsNone(report["unknown"]["escaped_defect_rate"])
        self.assertEqual(report["cycles"]["reviews_per_pr"]["max"], 3)
        self.assertEqual(report["cohorts"]["merged"], 1)
        self.assertEqual(report["cohorts"]["in_flight"], 1)
        self.assertEqual(report["cohorts"]["closed_unmerged"], 0)
        self.assertEqual(report["cohorts"]["no_pull_request"], 1)
        self.assertEqual(report["cohorts"]["window"],
                         {"since": "2026-12-01", "until": "2026-12-12"})
        self.assertIn("Reliability baseline", baseline.markdown(report))
        self.assertIn("Complexity cohorts", baseline.markdown(report))
        self.assertEqual(list(report["complexity"]["bands"]), ["unclassified"])
        self.assertEqual(report["complexity"]["bands"]["unclassified"]["retrospective_classifications"], 3)
        self.assertEqual(report["manual_intervention"]["merged_with_owner_recovery_command"], 1)
        self.assertEqual(report["manual_intervention"]["merged_without_observed_owner_recovery_command"], 0)

    def test_test_evidence_is_optional_and_ranked(self):
        report = baseline.summarise([], [], baseline.AI_WORKFLOW,
                                    "2026-12-01", "2026-12-02", "r0w4n/example")
        self.assertNotIn("Test-level evidence", baseline.markdown(report))
        report["test_evidence"] = {
            "inputs": [{"path": "x", "kind": "playwright-list", "bytes": 1, "records": 2}],
            "tests": [
                {"test": "tests/e2e/a.spec.ts::shared", "project": "desktop-chrome",
                 "failing_prs": 4, "affected_prs": 4,
                 "classification": "shared-failure", "final": "failed"},
                {"test": "tests/e2e/b.spec.ts::ok", "project": "desktop-chrome",
                 "failing_prs": 0, "affected_prs": 1,
                 "classification": "passed-first-attempt", "final": "passed"},
            ],
            "summary": {"tests": 2, "failing_checks": 1, "failure_to_pass": 0},
            "unknowns": [], "truncated": False,
        }
        text = baseline.markdown(report)
        self.assertIn("Test-level evidence", text)
        self.assertIn("tests/e2e/a.spec.ts::shared", text)
        self.assertNotIn("tests/e2e/b.spec.ts::ok", text)
        self.assertIn("suspicion", text)

    def test_test_evidence_attribution_is_explicit_and_bounded(self):
        evidence = {"tests": [{"test": "a::b", "project": "p", "labels": ["pr-1", "pr-2"],
                               "final": "failed", "classification": "shared-failure"}]}
        records = [{"pr": 101, "issue": 7, "facts": {"remediation_attempts": 2}},
                   {"pr": 102, "issue": 8, "facts": {"remediation_attempts": 1}}]
        runs = [
            {"status": "completed", "name": "OpenCode AI task", "head_branch": "ai/issue-7",
             "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T01:00:00Z"},
            {"status": "completed", "name": "OpenCode AI task", "head_branch": "ai/issue-8",
             "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T02:00:00Z"},
            {"status": "completed", "name": "OpenCode AI task", "head_branch": "main",
             "display_title": "AI task PR #101",
             "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:30:00Z"},
            {"status": "completed", "name": "Other", "head_branch": "ai/issue-7",
             "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T03:00:00Z"},
        ]
        result = baseline.attribute_test_evidence(
            evidence, records, runs, baseline.AI_WORKFLOW,
            {"pr-1": "101", "pr-2": "102"})
        self.assertEqual(result["per_test"][0]["ai_runner_minutes"], 210.0)
        self.assertEqual(result["per_test"][0]["remediation_attempts"], 3)
        self.assertEqual(result["attributed_ai_runner_minutes"], 210.0)
        self.assertEqual(result["unattributed_ai_runner_minutes"], 0.0)
        partial = baseline.attribute_test_evidence(
            evidence, records, runs, baseline.AI_WORKFLOW, {"pr-1": "101"})
        self.assertEqual(partial["per_test"][0]["unmapped_labels"], ["pr-2"])
        self.assertEqual(partial["attributed_ai_runner_minutes"], 90.0)
        self.assertEqual(partial["unattributed_ai_runner_minutes"], 120.0)

    def test_agent_metrics_are_bounded_and_never_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = Path(tmp, "one.log")
            one.write_text(
                'CENTRAL_AGENT_METRICS {"stream_seconds": 12.5, "observed_tokens": '
                '{"input": 10, "output": 5, "total": null}, "reported_cost_usd": 0.25}\n'
                'CENTRAL_AGENT_METRICS {"stream_seconds": 7.5, "observed_tokens": '
                '{"input": 2, "output": 3, "total": null}, "reported_cost_usd": null}\n'
                "not a metric line\n")
            result = baseline.load_agent_metrics([f"101={one}"])
            missing = baseline.load_agent_metrics([f"102={Path(tmp, 'missing.log')}"])
        row = result["by_pr"][0]
        self.assertEqual((row["pr"], row["attempts"]), (101, 2))
        self.assertEqual(row["agent_seconds"], 20.0)
        self.assertEqual(row["observed_tokens"]["input"], 12)
        self.assertTrue(row["tokens_unknown"])
        self.assertIsNone(row["reported_cost_usd"])
        self.assertTrue(row["cost_unknown"])
        self.assertEqual(missing["by_pr"], [])
        self.assertEqual(missing["errors"][0]["pr"], 102)
        with self.assertRaises(ValueError):
            baseline.load_agent_metrics(["101=a", "101=b"])
        with self.assertRaises(ValueError):
            baseline.load_agent_metrics(["not-a-mapping"])

    def test_complexity_parser_is_strict_and_never_guesses(self):
        self.assertEqual(baseline.parse_complexity("<!-- ai-task-config\ncomplexity: simple\n-->"),
                         ("simple", None))
        for body, reason in (
                ("no metadata", "no ai-task-config block"),
                ("<!-- ai-task-config\ncomplexity: medium\n-->\n"
                 "<!-- ai-task-config\ncomplexity: simple\n-->",
                 "duplicate ai-task-config blocks"),
                ("<!-- ai-task-config\ncomplexity: medium", "unclosed ai-task-config block"),
                ("<!-- ai-task-config\ncomplexity: medium\nmodel: x\n-->",
                 "invalid ai-task-config line"),
                ("<!-- ai-task-config\ncomplexity: medium\ncomplexity: simple\n-->",
                 "complexity is specified more than once"),
                ("<!-- ai-task-config\n-->", "no complexity field"),
                ("<!-- ai-task-config\ncomplexity: huge\n-->", "unsupported complexity")):
            self.assertEqual(baseline.parse_complexity(body), (None, reason))

    def test_complexity_rationale_summarises_the_contract_not_the_source(self):
        body = ("# Add retries to the publisher\n\n"
                "Depends on #12. Risk: duplicate publication.\n\n"
                "## Acceptance criteria\n- [ ] retry once\n- [x] log the reason\n\n"
                "Validate with tests.\n"
                "<!-- ai-task-config\ncomplexity: medium\n-->")
        record = baseline.complexity_record(body)
        self.assertEqual(record["band"], "medium")
        rationale = record["rationale"]
        self.assertIn("declared medium", rationale)
        self.assertIn("Add retries to the publisher", rationale)
        self.assertIn("2 acceptance criteria", rationale)
        for signal in ("dependencies described", "risk described", "validation described"):
            self.assertIn(signal, rationale)
        self.assertNotEqual(rationale, "declared in the issue contract")
        unknown = baseline.complexity_record("")
        self.assertTrue(unknown["rationale"].startswith("unknown: no ai-task-config block"))

    def test_overlapping_runs_are_deduplicated_for_wall_clock(self):
        runs = [
            {"name": "OpenCode AI task", "status": "completed",
             "run_started_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T01:00:00Z"},
            {"name": "OpenCode AI task", "status": "completed",
             "run_started_at": "2026-12-01T00:30:00Z", "updated_at": "2026-12-01T01:30:00Z"},
            {"name": "Quality assurance", "status": "completed",
             "run_started_at": "2026-12-01T00:45:00Z", "updated_at": "2026-12-01T02:00:00Z"},
        ]
        totals = baseline.workflow_minutes(runs, baseline.AI_WORKFLOW)
        self.assertEqual(totals["total_runner_minutes"], 195.0)
        self.assertEqual(totals["ai_system_runner_minutes"], 120.0)
        self.assertEqual(totals["total_wall_clock_minutes"], 120.0)
        self.assertEqual(totals["ai_system_wall_clock_minutes"], 90.0)
        self.assertTrue(totals["complete"])

    def test_missing_or_expired_run_evidence_is_unknown_not_zero(self):
        runs = [
            {"name": "OpenCode AI task", "status": "in_progress",
             "run_started_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T09:00:00Z"},
            {"name": "OpenCode AI task", "status": "completed",
             "run_started_at": "2026-12-01T00:00:00Z"},
        ]
        totals = baseline.workflow_minutes(runs, baseline.AI_WORKFLOW)
        self.assertIsNone(totals["total_runner_minutes"])
        self.assertIsNone(totals["ai_system_runner_minutes"])
        self.assertIsNone(totals["total_wall_clock_minutes"])
        self.assertEqual((totals["runs_observed"], totals["runs_counted"],
                          totals["runs_unknown"]), (2, 0, 2))
        self.assertFalse(totals["complete"])
        empty = baseline.workflow_minutes([], baseline.AI_WORKFLOW)
        self.assertIsNone(empty["total_runner_minutes"])
        self.assertFalse(empty["complete"])
        attribution = baseline.attribute_test_evidence(
            {"tests": [{"test": "a::b", "project": "p", "labels": [], "final": "failed",
                        "classification": "shared-failure"}]},
            [], [], baseline.AI_WORKFLOW, {})
        self.assertIsNone(attribution["unattributed_ai_runner_minutes"])

    def test_missing_merge_timestamps_stay_unknown(self):
        record = {"issue": 1, "pr": 10, "terminal_reason": "merged", "hours_to_merge": None,
                  "facts": {"claims": 0, "revision_attempts": 0, "remediation_attempts": 0,
                            "review_outcomes": {}, "owner_comments": 0, "owner_commands": 0,
                            "owner_review_commands": 0, "owner_revise_commands": 0,
                            "owner_recovery_command_observed": False}}
        report = baseline.summarise([record], [], baseline.AI_WORKFLOW,
                                    "2026-12-01", "2026-12-02", "r0w4n/example")
        self.assertEqual(report["time_to_merge_hours"],
                         {"count": 0, "missing": 1, "median": None, "p95": None})
        self.assertIsNone(baseline.hours(None, "2026-12-01T00:00:00Z"))
        self.assertIsNone(baseline.hours("2026-12-01T00:00:00Z", None))

    def test_complexity_uses_the_frozen_claim_and_flags_contract_changes(self):
        repo, number = "r0w4n/example", 7
        comments = [claim_comment("<!-- ai-task-config\ncomplexity: medium\n-->")]
        claim, revision, error = baseline.claimed_contract(comments, repo, number)
        self.assertIsNone(error)
        self.assertRegex(revision, r"^[0-9a-f]{64}$")
        record = baseline.complexity_record(
            "<!-- ai-task-config\ncomplexity: simple\n-->", claim, revision, error)
        self.assertEqual((record["band"], record["ordinal"], record["source"]),
                         ("medium", 2, "issue-claim"))
        self.assertEqual(record["revision"], revision)
        self.assertFalse(record["retrospective"])
        self.assertEqual(record["confidence"], "high")
        self.assertEqual(record["current_contract_band"], "simple")
        self.assertTrue(record["current_contract_changed"])

    def test_complexity_selects_the_claim_recorded_by_the_pull_request(self):
        repo, number = "r0w4n/example", 7
        historical = claim_comment("<!-- ai-task-config\ncomplexity: simple\n-->",
                                   comment_id=4)
        current = claim_comment("<!-- ai-task-config\ncomplexity: medium\n-->",
                                comment_id=5)
        checksum = current["body"].split("sha256=", 1)[1].split(" ", 1)[0]
        pr = {"body": f"<!-- central-ai-issue-claim id=5 sha256={checksum} -->"}
        claim, revision, error = baseline.claimed_contract(
            [historical, current], repo, number, pr)
        self.assertIsNone(error)
        self.assertRegex(revision, r"^[0-9a-f]{64}$")
        self.assertEqual(claim["body"], "<!-- ai-task-config\ncomplexity: medium\n-->")

    def test_complexity_claim_errors_do_not_fall_back_to_the_current_body(self):
        repo, number = "r0w4n/example", 7
        claim, revision, error = baseline.claimed_contract(
            [claim_comment("<!-- ai-task-config\ncomplexity: medium\n-->", edited=True)],
            repo, number)
        self.assertIsNone(claim)
        self.assertIsNone(revision)
        self.assertEqual(error, "issue claim is not a trusted unedited contract")
        record = baseline.complexity_record(
            "<!-- ai-task-config\ncomplexity: simple\n-->", claim, revision, error)
        self.assertEqual((record["band"], record["source"], record["confidence"]),
                         ("unclassified", "issue-claim-invalid", "unknown"))
        self.assertEqual(record["current_contract_band"], "simple")

    def test_complexity_without_a_claim_is_retrospective_and_unknown_stays_unknown(self):
        record = baseline.complexity_record("<!-- ai-task-config\ncomplexity: simple\n-->")
        self.assertEqual((record["band"], record["retrospective"], record["confidence"]),
                         ("simple", True, "medium"))
        missing = baseline.complexity_record("")
        self.assertEqual((missing["band"], missing["source"], missing["confidence"]),
                         ("unclassified", "unknown", "unknown"))

    def test_complexity_cohorts_keep_bands_separate(self):
        def record(band, merged, hours_value):
            return {"pr": 1, "terminal_reason": "merged" if merged else "pending",
                    "hours_to_merge": hours_value,
                    "facts": {"claims": 2, "revision_attempts": 1, "owner_commands": 0},
                    "complexity": {"band": band, "retrospective": band == "unclassified"}}
        rows = [record("simple", True, 1.0), record("simple", True, 3.0),
                record("medium", True, 10.0), record("medium", False, None),
                record("unclassified", False, None)]
        cohorts = baseline.complexity_cohorts(rows)
        self.assertEqual(sorted(cohorts["bands"]), ["medium", "simple", "unclassified"])
        self.assertEqual(cohorts["bands"]["simple"]["time_to_merge_hours"],
                         {"count": 2, "missing": 0, "median": 2.0, "p95": 2.9})
        self.assertEqual(cohorts["bands"]["medium"]["merge_rate_of_terminal"], 1.0)
        self.assertEqual(cohorts["bands"]["unclassified"]["merge_rate_of_terminal"], None)
        self.assertEqual(cohorts["bands"]["unclassified"]["time_to_merge_hours"]["p95"], None)
        self.assertEqual(cohorts["bands"]["unclassified"]["retrospective_classifications"], 1)

    def test_reconstruction_pairs_reviews_with_exact_snapshots(self):
        untrusted = {"login": "untrusted", "type": "User"}
        comments = [
            row("<!-- central-ai-advisory-review comment=5 -->", at="2026-12-01T01:01:00Z"),
            row(f"<!-- central-ai-assessments v=2 claim=50 head={HEAD} base={BASE} -->",
                at="2026-12-01T01:02:00Z"),
            row("<!-- central-ai-advisory-review comment=6 -->", at="2026-12-01T02:01:00Z"),
            row(f"<!-- central-ai-assessments v=2 claim=60 head={HEAD} base={BASE} -->",
                at="2026-12-01T02:02:00Z"),
            row("<!-- central-ai-advisory-review comment=7 -->", at="2026-12-01T03:01:00Z"),
            row("<!-- central-ai-advisory-review comment=8 -->", at="2026-12-01T04:01:00Z"),
            row(f"<!-- central-ai-assessments v=2 claim=80 head={'c' * 40} base={BASE} -->",
                untrusted, at="2026-12-01T04:02:00Z"),
        ]
        snapshots = baseline.review_snapshots(comments)
        self.assertEqual((snapshots["reviews"], snapshots["paired"],
                          snapshots["unpaired"]), (4, 2, 2))
        self.assertEqual(snapshots["distinct_snapshots"], 1)
        self.assertEqual(snapshots["repeated_snapshots"], {f"{HEAD[:8]}..{BASE[:8]}": 2})
        self.assertEqual((snapshots["first_at"], snapshots["last_at"]),
                         ("2026-12-01T01:01:00Z", "2026-12-01T04:01:00Z"))

    def test_reconstruction_reports_hold_and_owner_merge_override(self):
        pr = {"number": 9, "html_url": "https://example/9",
              "created_at": "2026-12-01T00:00:00Z", "merged_at": "2026-12-02T00:00:00Z",
              "state": "closed", "merged_by": {"login": "r0w4n"},
              "labels": [{"name": "ai-no-merge"}]}
        events = [
            {"event": "ready_for_review", "created_at": "2026-12-01T01:00:00Z"},
            {"event": "convert_to_draft", "created_at": "2026-12-01T02:00:00Z"},
            {"event": "labeled", "created_at": "2026-12-01T06:00:00Z",
             "label": {"name": "ai-no-merge"}},
        ]
        record = baseline.reconstruct_pr(pr, [], [], events)
        self.assertTrue(record["owner"]["merged"])
        self.assertEqual(record["holds"]["hold_hours"], 18.0)
        self.assertEqual(record["holds"]["periods"][0]["release"], "merged while labelled")
        self.assertEqual(record["window"]["hours"], 24.0)
        self.assertEqual((record["readiness"]["ready_transitions"],
                          record["readiness"]["draft_transitions"]), (1, 1))
        still_open = baseline.reconstruct_pr(
            {"number": 10, "labels": [{"name": "ai-no-merge"}]}, [], [],
            [{"event": "labeled", "created_at": "2026-12-01T06:00:00Z",
              "label": {"name": "ai-no-merge"}}])
        self.assertIsNone(still_open["holds"]["hold_hours"])
        self.assertEqual(still_open["holds"]["periods"][0]["release"], "still held")

    def test_reconstruction_counts_base_syncs_separately(self):
        commits = [
            {"commit": {"message": "feat: implement", "author": {"date": "2026-12-01T00:00:00Z"}}},
            {"commit": {"message": "Merge branch 'main' into ai/issue-1",
                        "author": {"date": "2026-12-01T01:00:00Z"}}},
            {"commit": {"message": "Merge branch 'main' into ai/issue-1",
                        "author": {"date": "2026-12-01T02:00:00Z"}}},
        ]
        record = baseline.reconstruct_pr({"number": 1}, [], commits)
        self.assertEqual((record["commits"]["total"], record["commits"]["base_syncs"],
                          record["commits"]["other"]), (3, 2, 1))
        self.assertEqual(record["attribution"]["legitimate"]["base_sync_updates"], 2)
        self.assertEqual(record["attribution"]["measured_productive"]["implementation_commits"], 1)

    def test_reconstruction_keeps_missing_evidence_unknown(self):
        record = baseline.reconstruct_pr({"number": 2})
        self.assertIsNone(record["window"]["hours"])
        self.assertIsNone(record["merged_by"])
        self.assertIsNone(record["merge"]["first_attempt_to_merge_hours"])
        self.assertEqual(record["holds"]["hold_hours"], 0.0)
        self.assertEqual(record["attribution"]["candidate_avoidable"]
                         ["reviews_on_repeated_exact_snapshot"], 0)
        self.assertIsNone(record["attribution"]["unknown"]["avoidable_hours"])
        self.assertIn("unknown", record["coverage"]["logs"])
        self.assertEqual(record["commits"]["total"], 0)

    def test_percentile_is_bounded(self):
        self.assertIsNone(baseline.percentile([], 0.5))
        self.assertEqual(baseline.percentile([4], 0.95), 4)
        self.assertEqual(baseline.percentile([1, 2, 3, 4], 0.5), 2.5)


if __name__ == "__main__":
    unittest.main()
