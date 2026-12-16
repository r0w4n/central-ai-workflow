"""Regression tests for the read-only delivery diagnosis and retention."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("delivery_report",
                                              ROOT / "scripts/delivery-report/report.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)

REPO = "r0w4n/central-ai-workflow"
HEAD, BASE = "a" * 40, "b" * 40
BOT = {"login": "github-actions[bot]", "type": "Bot"}
OWNER = {"login": "r0w4n", "type": "User"}


def record(stage="implementation", run_id=100, attempt=1, status="succeeded",
           sequence=1, updated="2026-12-12T10:00:00Z", reason="", next_action="",
           model="", duration=None, job="", source="explicit"):
    return {"stage": stage, "status": status, "run_id": run_id, "attempt": attempt,
            "workflow": "OpenCode AI task", "job": job, "source": source,
            "started_at": updated,
            "completed_at": updated if status in ("succeeded", "failed", "cancelled") else None,
            "duration": duration,
            "run_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "job_url": f"https://github.com/{REPO}/actions/runs/{run_id}/job/7" if job else "",
            "model": model, "effort": "", "round": "", "reason": reason,
            "next": next_action, "updated_at": updated, "sequence": sequence}


def state(*rows):
    return {"v": 1, "pr": 120, "records": list(rows)}


def pr(**values):
    base = {"number": 120, "state": "open", "merged": False, "merged_at": None,
            "closed_at": None, "head": {"sha": HEAD, "ref": "ai/issue-242"},
            "base": {"sha": BASE, "ref": "main"}}
    base.update(values)
    return base


def comment(body, user=BOT, url="https://github.com/r0w4n/central-ai-workflow/pull/120"):
    return {"user": user, "body": body, "html_url": url,
            "created_at": "2026-12-12T10:00:00Z"}


class TargetAndRedactionTests(unittest.TestCase):
    def test_target_accepts_issue_and_pull_urls_or_explicit_number(self):
        self.assertEqual(report.parse_target("https://github.com/r0w4n/central-ai-workflow/issues/242"),
                         {"repository": REPO, "kind": "issue", "number": 242})
        self.assertEqual(report.parse_target("https://github.com/r0w4n/central-ai-workflow/pull/120"),
                         {"repository": REPO, "kind": "pr", "number": 120})
        self.assertEqual(report.parse_target(None, REPO, "pr", 120),
                         {"repository": REPO, "kind": "pr", "number": 120})
        for bad in ("", "https://example.com/r0w4n/central-ai-workflow/pull/1",
                    "https://github.com/r0w4n/central-ai-workflow/pull/0"):
            with self.assertRaises(ValueError):
                report.parse_target(bad)

    def test_redaction_removes_credentials_addresses_and_mentions(self):
        text = report.redact(
            "token=ghp_" + "a" * 30 + " sk-" + "b" * 24 + " AKIA" + "C" * 16
            + " Bearer abcdefghijkl owner@example.com @team")
        for secret in ("ghp_", "sk-", "AKIA", "abcdefghijkl", "owner@example.com", "@team"):
            self.assertNotIn(secret, text)
        self.assertIn("[at]team", text)
        self.assertIn("[redacted-email]", text)

    def test_evidence_urls_are_github_only_and_drop_queries(self):
        self.assertEqual(report.safe_evidence_url(
            "https://github.com/r0w4n/central-ai-workflow/actions/runs/1?token=x#y"),
            "https://github.com/r0w4n/central-ai-workflow/actions/runs/1")
        self.assertEqual(report.safe_evidence_url("https://example.com/secret"), "")


class ReconstructionTests(unittest.TestCase):
    def test_missing_evidence_is_unavailable_not_zero_or_success(self):
        result = report.diagnose(REPO, None, None, [], now="2026-12-12T11:00:00Z")
        self.assertEqual(result["transitions"], [])
        self.assertEqual(result["terminal_disposition"]["provenance"], "unavailable")
        self.assertEqual(result["next_action"]["provenance"], "unavailable")
        self.assertEqual(result["provenance"]["state"], "unavailable")
        self.assertEqual(result["models"]["provenance"], "unavailable")
        self.assertEqual(result["attempts"]["observed_total"], 0)
        self.assertIsNone(result["durations"]["delivery_seconds"])
        self.assertIn("state", result["completeness"]["unavailable"])

    def test_merged_pr_is_terminal_and_has_no_next_action(self):
        result = report.diagnose(
            REPO, pr(state="closed", merged=True, merged_at="2026-12-12T10:30:00Z"),
            state(record(duration=60)), now="2026-12-12T11:00:00Z")
        self.assertEqual(result["terminal_disposition"]["value"], "merged")
        self.assertIsNone(result["next_action"]["action"])
        self.assertEqual(result["durations"]["delivery_seconds"], 1800)

    def test_duplicates_and_stale_runs_are_ignored_without_false_attribution(self):
        rows = [
            record(stage="implementation", run_id=100, sequence=1),
            record(stage="implementation", run_id=100, sequence=1),
            record(stage="implementation", run_id=101, sequence=2, status="failed",
                   reason="checks failed"),
        ]
        result = report.diagnose(REPO, pr(), state(*rows), now="2026-12-12T11:00:00Z")
        self.assertEqual(result["ignored_events"]["duplicates"], 1)
        self.assertEqual(result["ignored_events"]["stale"], 1)
        self.assertEqual([t["run"] for t in result["transitions"]], [101])
        self.assertEqual(result["state"]["stages"][0]["status"], "failed")
        self.assertEqual(result["causal_failures"][0]["classification"], "observed")

    def test_cancelled_run_is_a_failure_with_inferred_or_observed_basis(self):
        result = report.diagnose(
            REPO, pr(), state(record(stage="independent-review", status="cancelled",
                                     source="reconcile", reason="github job conclusion: cancelled")),
            now="2026-12-12T11:00:00Z")
        failure = result["causal_failures"][0]
        self.assertEqual(failure["stage"], "independent-review")
        self.assertEqual(failure["classification"], "inferred")
        self.assertIsNotNone(failure["hypothesis"])
        self.assertEqual(result["provenance"]["causal_failures"], "observed")

    def test_untrusted_and_duplicate_markers_do_not_create_a_comment_storm(self):
        body = "<!-- central-ai-revision comment=8 status=accepted run=12 -->"
        comments = [comment(body), comment(body),
                    comment(body, OWNER),
                    comment("<!-- central-ai-advisory-review comment=9 -->\n"
                            "### Independent AI review: changes required\n"
                            "Reviewed commit: " + HEAD)]
        facts = report.marker_facts(comments)
        self.assertEqual(len(facts["revisions"]), 1)
        self.assertEqual(len(facts["reviews"]), 1)
        self.assertEqual(report.marker_facts([comment(body, OWNER)])["revisions"], [])

    def test_rejected_review_without_head_reports_the_215_gap(self):
        result = report.diagnose(
            REPO, pr(), state(record()),
            [comment("<!-- central-ai-advisory-review comment=9 -->\n"
                     "### Independent AI review: changes required")],
            now="2026-12-12T11:00:00Z")
        self.assertTrue(any("#215" in warning for warning in result["warnings"]))

    def test_reasons_models_and_links_are_sanitised(self):
        result = report.diagnose(
            REPO, pr(), state(record(
                model="opencode-go/subq", reason="token=ghp_" + "a" * 30
                + " owner@example.com @team", duration=5)),
            [comment("<!-- central-ai-merge-deferred head=" + HEAD + " base=" + BASE
                     + " reason=checks -->")], now="2026-12-12T11:00:00Z")
        encoded = json.dumps(result)
        for secret in ("ghp_", "owner@example.com"):
            self.assertNotIn(secret, encoded)
        self.assertIn("[at]team", encoded)
        self.assertEqual(result["models"]["observed"], ["opencode-go/subq"])

    def test_state_for_another_pull_request_is_rejected(self):
        body = report.render(state(record()))
        self.assertIsNone(report.parse_state(body, 121))
        self.assertIsNotNone(report.parse_state(body, 120))
        result = report.diagnose(REPO, pr(), {"v": 1, "pr": 121, "records": [record()]},
                                 now="2026-12-12T11:00:00Z")
        self.assertFalse(result["state"]["available"])
        self.assertEqual(result["transitions"], [])
        self.assertEqual(result["provenance"]["state"], "unavailable")

    def test_fixture_replay_is_deterministic_and_offline(self):
        fixture = {"repo": REPO, "now": "2026-12-12T11:00:00Z", "pr": pr(),
                   "state": state(record(duration=10)), "comments": []}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "fixture.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(fixture, handle)
            outputs = []
            for _ in range(2):
                stream = io.StringIO()
                with redirect_stdout(stream), redirect_stderr(io.StringIO()):
                    self.assertEqual(report.main(["diagnose", "--input", path]), 0)
                outputs.append(stream.getvalue())
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(json.loads(outputs[0])["stable_key"], f"{REPO}#120@{HEAD}")


class RetentionTests(unittest.TestCase):
    def test_retained_record_is_private_and_expires(self):
        with tempfile.TemporaryDirectory() as folder:
            result = report.diagnose(REPO, pr(), state(record()),
                                     now="2026-12-12T11:00:00Z")
            path, retention = report.retain(result, folder, "2026-12-12T11:00:00Z", 1)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(retention["expires_at"], "2026-12-13T11:00:00Z")
            stored, reason = report.read_retained(path, "2026-12-12T12:00:00Z")
            self.assertIsNone(reason)
            self.assertEqual(stored["stable_key"], result["stable_key"])
            stored, reason = report.read_retained(path, "2026-12-14T00:00:00Z")
            self.assertIsNone(stored)
            self.assertEqual(reason, "expired")

    def test_unsafe_permissions_symlinks_and_wrong_schema_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            result = report.diagnose(REPO, pr(), state(record()),
                                     now="2026-12-12T11:00:00Z")
            path, _ = report.retain(result, folder, "2026-12-12T11:00:00Z", 5)
            os.chmod(path, 0o644)
            self.assertEqual(report.read_retained(path)[1], "unsafe permissions")
            os.chmod(path, 0o600)
            link = os.path.join(folder, "link.json")
            os.symlink(path, link)
            self.assertEqual(report.read_retained(link)[1], "unsafe file type")
            bad = os.path.join(folder, "bad.json")
            with open(bad, "w", encoding="utf-8") as handle:
                json.dump({"schema": 99}, handle)
            os.chmod(bad, 0o600)
            self.assertEqual(report.read_retained(bad)[1], "unsupported schema")

    def test_retention_directory_must_not_be_group_or_world_writable(self):
        with tempfile.TemporaryDirectory() as folder:
            os.chmod(folder, 0o777)
            result = report.diagnose(REPO, pr(), state(record()),
                                     now="2026-12-12T11:00:00Z")
            with self.assertRaises(ValueError):
                report.retain(result, folder, "2026-12-12T11:00:00Z", 1)

    def test_bounded_record_sets_an_explicit_truncation_flag(self):
        result = report.diagnose(REPO, pr(), state(*[
            record(stage=f"stage-{n}", run_id=n, sequence=n) for n in range(1, 120)]),
            now="2026-12-12T11:00:00Z")
        bounded = report.bounded_diagnosis(result, 2000)
        self.assertTrue(bounded["truncated"])
        self.assertLessEqual(len(json.dumps(bounded)), 2000)


if __name__ == "__main__":
    unittest.main()
