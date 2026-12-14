"""The test-result contract is deterministic, bounded and honest about unknowns."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("test_results", ROOT / "scripts/test-results.py")
results = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(results)


def line(mark, index, name, duration="1.2s", project="desktop-chrome", path="tests/e2e/a.spec.ts"):
    return f"  {mark}  {index} [{project}] › {path}:1:1 › {name} ({duration})"


class TestResultsContract(unittest.TestCase):
    def artifact(self, root, label, lines=None, qa=None):
        base = Path(root) / label / "quality-results"
        (base / "logs").mkdir(parents=True)
        if lines is not None:
            (base / "logs/browser.log").write_text("\n".join(lines) + "\n")
        if qa is not None:
            (base / "latest.json").write_text(json.dumps(qa))
        return str(Path(root) / label)

    def test_failure_to_pass_is_distinguished_from_persistent_failure(self):
        with tempfile.TemporaryDirectory() as root:
            first = self.artifact(root, "pr-1", [
                line("✘", 1, "flaky case"), line("✓", 1, "flaky case"),
                line("✘", 2, "broken case")])
            report = results.collect([first])
        rows = {row["test"].split("::")[1]: row for row in report["tests"]}
        self.assertEqual(rows["flaky case"]["classification"], "test-retry")
        self.assertEqual(rows["flaky case"]["category"], "harness-or-flake")
        self.assertEqual(rows["flaky case"]["attempts"], 2)
        self.assertEqual(rows["broken case"]["classification"], "persistent-failure")
        self.assertEqual(report["summary"]["failure_to_pass"], 1)

    def test_comparability_metadata_separates_rerun_from_changed_revision(self):
        with tempfile.TemporaryDirectory() as root:
            failed = self.artifact(root, "pr-1", [line("✘", 1, "case")])
            passed = self.artifact(root, "pr-2", [line("✓", 1, "case")])
            same = results.collect([failed, passed], {"pr-1": {"revision": "a"},
                                                      "pr-2": {"revision": "a"}})
            different = results.collect([failed, passed], {"pr-1": {"revision": "a"},
                                                           "pr-2": {"revision": "b"}})
            unknown = results.collect([failed, passed])
            rerun = results.collect([self.artifact(root, "pr-3", [
                line("✘", 1, "other"), line("✓", 1, "other")])],
                {"pr-3": {"run_attempt": 2}})
        self.assertEqual(same["tests"][0]["classification"], "same-revision-rerun")
        self.assertEqual(different["tests"][0]["classification"], "different-revision-pass")
        self.assertEqual(unknown["tests"][0]["classification"], "unverified-failure-to-pass")
        self.assertEqual(rerun["tests"][0]["classification"], "workflow-rerun")
        self.assertEqual(different["tests"][0]["category"], "changed-revision")

    def test_identical_failure_across_labels_is_a_suspected_shared_failure(self):
        with tempfile.TemporaryDirectory() as root:
            one = self.artifact(root, "pr-1", [line("✘", 1, "shared case")])
            two = self.artifact(root, "pr-2", [line("✘", 1, "shared case")])
            report = results.collect([one, two])
        row = next(row for row in report["tests"] if row["test"].endswith("shared case"))
        self.assertEqual(row["classification"], "shared-failure")
        self.assertEqual((row["affected_prs"], row["failing_prs"]), (2, 2))
        self.assertNotIn("verified-flake", json.dumps(report))

    def test_passed_after_retry(self):
        with tempfile.TemporaryDirectory() as root:
            report = results.collect([self.artifact(root, "pr-1", [
                line("✓", 1, "eventually fine"), line("✓", 1, "eventually fine")])])
        self.assertEqual(report["tests"][0]["classification"], "passed-after-retry")
        self.assertEqual(report["tests"][0]["attempts"], 2)

    def test_absent_evidence_is_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as root:
            report = results.collect([self.artifact(root, "pr-1")])
        self.assertEqual(report["tests"], [])
        self.assertEqual(report["unknowns"][0]["reason"], "no supported evidence found")
        self.assertEqual(report["summary"]["failed_tests"], 0)

    def test_qa_report_checks_are_normalised(self):
        with tempfile.TemporaryDirectory() as root:
            qa = {"schemaVersion": 1, "results": [
                {"name": "browser", "label": "Browser", "status": "failed",
                 "mandatory": True, "durationMs": 12},
                {"name": "build", "label": "Build", "status": "passed", "mandatory": True,
                 "durationMs": 3}]}
            report = results.collect([self.artifact(root, "pr-1", [], qa)])
        self.assertEqual([row["check"] for row in report["checks"]], ["browser", "build"])
        self.assertEqual(report["summary"]["failing_checks"], 1)

    def test_malformed_and_ansi_lines_are_ignored_and_not_copied(self):
        evil = "\x1b[31m✘\x1b[0m  1 [desktop-chrome] › tests/e2e/a.spec.ts:1:1 › token\x07 name (1s)"
        with tempfile.TemporaryDirectory() as root:
            report = results.collect([self.artifact(root, "pr-1", [
                evil, "not a test line", "##[error]SECRET_TOKEN=do-not-copy"])])
        encoded = json.dumps(report)
        self.assertNotIn("SECRET_TOKEN", encoded)
        self.assertNotIn("\x07", encoded)
        self.assertEqual(report["tests"][0]["test"], "tests/e2e/a.spec.ts::token name")

    def test_records_are_bounded(self):
        rows = [line("✓", i, f"case {i}") for i in range(1, 6)]
        with tempfile.TemporaryDirectory() as root:
            artifact = self.artifact(root, "pr-1", rows)
            with patch.object(results, "MAX_RECORDS", 2):
                report = results.collect([artifact])
        self.assertTrue(report["truncated"])
        self.assertLessEqual(sum(len(rows) for rows in [report["tests"]]), 2)

    def test_rename_candidates_are_reported_but_never_merged(self):
        with tempfile.TemporaryDirectory() as root:
            one = self.artifact(root, "pr-1", [line("✓", 1, "old name")])
            two = self.artifact(root, "pr-2", [line("✓", 1, "new name")])
            report = results.collect([one, two])
        self.assertEqual(len(report["tests"]), 2)
        candidates = report["summary"]["rename_candidates"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["names"], ["new name", "old name"])

    def test_partial_label_history_is_visible_not_zero(self):
        with tempfile.TemporaryDirectory() as root:
            one = self.artifact(root, "pr-1", [line("✓", 1, "a"), line("✓", 2, "b")])
            two = self.artifact(root, "pr-2", [line("✓", 1, "a")])
            report = results.collect([one, two])
        counts = {row["label"]: row["tests"] for row in report["summary"]["labels"]}
        self.assertEqual(counts, {"pr-1": 2, "pr-2": 1})

    def test_trend_is_chronological_and_keeps_denominators(self):
        with tempfile.TemporaryDirectory() as root:
            late = self.artifact(
                root, "pr-late", [line("✘", 1, "late case")],
                {"schemaVersion": 1, "startedAt": "2026-12-02T00:00:00Z",
                 "finishedAt": "2026-12-02T01:00:00Z", "results": []})
            early = self.artifact(
                root, "pr-early", [line("✓", 1, "early case")],
                {"schemaVersion": 1, "startedAt": "2026-12-01T00:00:00Z",
                 "finishedAt": "2026-12-01T01:00:00Z", "results": []})
            unknown = self.artifact(root, "pr-unknown", [line("✓", 1, "unknown case")])
            report = results.collect([late, early, unknown])
        trend = report["summary"]["trend"]
        self.assertEqual([row["label"] for row in trend],
                         ["pr-early", "pr-late", "pr-unknown"])
        self.assertEqual([row["failure_rate"] for row in trend], [0.0, 1.0, 0.0])
        self.assertIsNone(trend[-1]["started_at"])

    def test_playwright_missing_project_or_duration_is_not_a_test(self):
        with tempfile.TemporaryDirectory() as root:
            report = results.collect([self.artifact(root, "pr-1", [
                "  ✓  1 tests/e2e/a.spec.ts:1:1 › no project (1s)",
                "  ✓  2 [desktop-chrome] › tests/e2e/a.spec.ts:1:1 › no duration"])])
        self.assertEqual(report["tests"], [])


if __name__ == "__main__":
    unittest.main()
