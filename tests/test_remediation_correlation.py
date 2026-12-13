"""Cross-PR remediation correlation stays conservative and bounded."""
import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "remediation_correlate", ROOT / "scripts/opencode-ai-task/remediation-correlate.py")
correlate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(correlate)

REPO = "r0w4n/example"
HEAD = "a" * 40
BASE = "b" * 40
SIGNATURE = "c" * 64
OTHER_SIGNATURE = "d" * 64
ISSUE = f"https://api.github.com/repos/{REPO}/issues/42"


def pull(number=42, **changes):
    row = {"number": number, "state": "open", "merged": False,
           "user": {"login": "central-ai-publisher[bot]"},
           "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
           "head": {"ref": f"ai/issue-{number}", "sha": HEAD, "repo": {"full_name": REPO}},
           "body": "<!-- central-ai-generated-pr -->"}
    row.update(changes)
    return row


def comment(body, ident=1, updated="2026-12-13T00:00:00Z"):
    return {"id": ident, "body": body,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": ISSUE, "created_at": updated, "updated_at": updated}


def marker(status="in_progress", signature="", number=42, signatures=""):
    suffix = f" signature={signature}" if signature else ""
    suffix += f" signatures={signatures}" if signatures else ""
    return (f"<!-- central-ai-remediation pr={number} episode={HEAD} attempt=1 max=3 "
            f"status={status} run=9 head={HEAD}{suffix} -->\nstatus")


class Correlation(unittest.TestCase):
    def test_no_signature_never_suppresses(self):
        self.assertEqual(correlate.correlate("", 42, [], 1000)[0], "dispatch")

    def test_active_identical_signature_elsewhere_waits(self):
        episodes = [{"pr": 43, "signature": SIGNATURE, "status": "in_progress",
                     "updated_epoch": 900}]
        decision, source, reason = correlate.correlate(SIGNATURE, 42, episodes, 1000)
        self.assertEqual((decision, source), ("wait", "43"))
        self.assertIn("actively", reason)

    def test_same_pr_stale_or_terminal_episodes_do_not_wait(self):
        cases = [[{"pr": 42, "signature": SIGNATURE, "status": "in_progress", "updated_epoch": 900}],
                 [{"pr": 43, "signature": SIGNATURE, "status": "in_progress", "updated_epoch": 0}],
                 [{"pr": 43, "signature": SIGNATURE, "status": "escalated", "updated_epoch": 900}],
                 [{"pr": 43, "signature": OTHER_SIGNATURE, "status": "in_progress", "updated_epoch": 900}]]
        for episodes in cases:
            with self.subTest(episodes=episodes):
                self.assertEqual(correlate.correlate(SIGNATURE, 42, episodes, 7201)[0],
                                 "dispatch")

    def test_latest_ci_marker_is_parsed_and_conflict_is_ignored(self):
        rows = [comment(marker(signature=SIGNATURE), 5),
                comment(marker(status="escalated", signature=OTHER_SIGNATURE), 7),
                comment(marker(signature=OTHER_SIGNATURE).replace(
                    " -->", " kind=conflict identity=" + "e" * 64 + " -->"), 9)]
        latest = correlate.latest_ci_episode(pull(), rows)
        self.assertEqual((latest["status"], latest["signature"]), ("escalated", OTHER_SIGNATURE))
        legacy = correlate.latest_ci_episode(pull(), [comment(marker(), 3)])
        self.assertEqual(legacy["signature"], "")

    def test_mixed_shared_and_unique_failures_wait_on_the_shared_part(self):
        episodes = [{"pr": 43, "signatures": [SIGNATURE], "status": "in_progress",
                     "updated_epoch": 900}]
        decision, source, reason = correlate.correlate(
            f"{SIGNATURE},{OTHER_SIGNATURE}", 42, episodes, 1000)
        self.assertEqual((decision, source), ("wait", "43"))
        self.assertIn("1 shared", reason)
        self.assertEqual(correlate.correlate(OTHER_SIGNATURE, 42, episodes, 1000)[0],
                         "dispatch")

    def test_marker_signature_is_optional_and_backward_compatible(self):
        legacy = correlate.REMEDIATION.fullmatch(
            f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 "
            f"status=in_progress run=9 head={HEAD} -->")
        current = correlate.REMEDIATION.fullmatch(
            f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 "
            f"status=in_progress run=9 head={HEAD} signature={SIGNATURE} -->")
        rows = correlate.REMEDIATION.fullmatch(
            f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 "
            f"status=in_progress run=9 head={HEAD} signature={SIGNATURE} "
            f"signatures={SIGNATURE},{OTHER_SIGNATURE} -->")
        self.assertIsNone(legacy[10])
        self.assertEqual(current[10], SIGNATURE)
        self.assertEqual(rows[11], f"{SIGNATURE},{OTHER_SIGNATURE}")

    def test_scan_reads_pages_and_reports_wait(self):
        other = pull(43)
        def fake(args, **_):
            endpoint = args[-1]
            if "/pulls?" in endpoint:
                return json.dumps([[pull(), other]])
            if "/issues/42/comments" in endpoint:
                return json.dumps([[]])
            if "/issues/43/comments" in endpoint:
                row = comment(marker(signature=SIGNATURE, number=43), 5)
                row["issue_url"] = f"https://api.github.com/repos/{REPO}/issues/43"
                return json.dumps([[row]])
            raise AssertionError(endpoint)
        env = {"REPOSITORY": REPO, "PR_NUMBER": "42", "APPROVED_BASE": "main",
               "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
               "SIGNATURE": SIGNATURE, "NOW": "1000"}
        with patch.dict(correlate.os.environ, env), \
                patch.object(correlate.subprocess, "check_output", side_effect=fake):
            result = correlate.scan()
        self.assertEqual((result["decision"], result["source_pr"]), ("wait", "43"))

    def test_scan_api_failure_dispatches_instead_of_suppressing(self):
        env = {"REPOSITORY": REPO, "PR_NUMBER": "42", "APPROVED_BASE": "main",
               "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
               "SIGNATURE": SIGNATURE, "NOW": "1000"}
        with patch.dict(correlate.os.environ, env), \
                patch.object(correlate.subprocess, "check_output",
                             side_effect=subprocess.CalledProcessError(1, "gh")):
            result = correlate.scan()
        self.assertEqual(result["decision"], "dispatch")
        self.assertIn("unavailable", result["reason"])


if __name__ == "__main__":
    unittest.main()
