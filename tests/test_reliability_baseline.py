"""Pure aggregation tests for the read-only reliability baseline."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("reliability_baseline",
                                              ROOT / "scripts/reliability-baseline.py")
baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(baseline)

HEAD, BASE = "a" * 40, "b" * 40
BOT = {"login": "github-actions[bot]", "type": "Bot"}
OWNER = {"login": "r0w4n", "type": "User"}


def row(body, user=BOT):
    return {"user": user, "body": body}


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
        self.assertEqual(report["time_to_merge_hours"], {"count": 1, "median": 2.0, "p95": 2.0})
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

    def test_percentile_is_bounded(self):
        self.assertIsNone(baseline.percentile([], 0.5))
        self.assertEqual(baseline.percentile([4], 0.95), 4)
        self.assertEqual(baseline.percentile([1, 2, 3, 4], 0.5), 2.5)


if __name__ == "__main__":
    unittest.main()
