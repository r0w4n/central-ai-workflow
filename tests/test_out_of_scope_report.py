"""Agent-reported out-of-scope findings are validated and never trusted raw."""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "out_of_scope_report", ROOT / "scripts/opencode-ai-task/out-of-scope-report.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)

ROW = {"title": "Unrelated cache never expires", "severity": "high",
       "repository": "r0w4n/example", "paths": ["src/cache.py"],
       "evidence": "src/cache.py:10 stores entries without a TTL",
       "impact": "Memory grows without bound",
       "scope_rationale": "Outside the authorised task",
       "suggested_action": "Add eviction and a regression test"}


def block(rows):
    return "summary\n<!-- central-ai-agent-out-of-scope\n" + json.dumps(rows) + "\n-->\n"


class AgentOutOfScope(unittest.TestCase):
    def write(self, root, summary, changed):
        summary_file = Path(root, "summary.md")
        summary_file.write_text(summary)
        changed_file = Path(root, "changed.txt")
        changed_file.write_text("\n".join(changed))
        return str(summary_file), str(changed_file)

    def run_main(self, summary, changed, gh=None):
        with tempfile.TemporaryDirectory() as root:
            summary_file, changed_file = self.write(root, summary, changed)
            output = io.StringIO()
            with patch.object(report.subprocess, "check_output",
                              side_effect=gh) as call, contextlib.redirect_stdout(output):
                code = report.main(["x", summary_file, "r0w4n/example", "42", changed_file])
            return code, output.getvalue(), call

    def test_no_block_is_a_noop(self):
        code, _, call = self.run_main("plain summary", [])
        self.assertEqual(code, 0)
        call.assert_not_called()

    def test_valid_block_posts_one_record_and_then_deduplicates(self):
        code, _, call = self.run_main(block([ROW]), ["src/app.py"], gh=[json.dumps([[]]), ""])
        self.assertEqual(code, 0)
        self.assertEqual(call.call_count, 2)
        posted = " ".join(str(arg) for arg in call.call_args_list[1].args)
        self.assertIn("central-ai-agent-out-of-scope", posted)
        self.assertNotIn("ai-task", posted)
        ident = report.review.out_of_scope_fingerprint(ROW)
        existing = json.dumps([[{"user": {"login": "github-actions[bot]", "type": "Bot"},
                                 "body": f"<!-- central-ai-agent-out-of-scope v=1 fingerprints={ident} -->"}]])
        code, _, call = self.run_main(block([ROW]), ["src/app.py"], gh=[existing])
        self.assertEqual(code, 0)
        self.assertEqual(call.call_count, 1)

    def test_legacy_fingerprint_record_is_recognised_by_its_path_rows(self):
        existing = json.dumps([[{"user": {"login": "github-actions[bot]", "type": "Bot"},
                                 "body": f"<!-- central-ai-agent-out-of-scope v=1 fingerprints={'f' * 64} -->\n"
                                         "- **HIGH** Unrelated cache never expires\n"
                                         "  - Paths: `src/cache.py`\n"}]])
        code, _, call = self.run_main(block([ROW]), ["src/app.py"], gh=[existing])
        self.assertEqual(code, 0)
        self.assertEqual(call.call_count, 1)

    def test_invalid_reports_are_rejected_without_authorising_anything(self):
        cases = [
            (block([{**ROW, "severity": "low"}]), ["src/app.py"], "rejected"),
            (block([{**ROW, "paths": ["src/app.py"]}]), ["src/app.py"], "rejected"),
            (block([{**ROW, "repository": "other/example"}]), ["src/app.py"], "rejected"),
            ("<!-- central-ai-agent-out-of-scope\nnot json\n-->", [], "rejected"),
            (block([ROW]) + block([ROW]), [], "rejected"),
            ("<!-- central-ai-agent-out-of-scope\n" + " " * 20_001 + "\n-->", [], "rejected"),
        ]
        for summary, changed, message in cases:
            with self.subTest(summary=summary[:40]):
                code, output, call = self.run_main(summary, changed)
                self.assertEqual(code, 0)
                self.assertIn(message, output)
                call.assert_not_called()

    def test_api_failure_is_a_warning_not_a_delivery_failure(self):
        code, output, _ = self.run_main(
            block([ROW]), ["src/app.py"],
            gh=subprocess.CalledProcessError(1, "gh"))
        self.assertEqual(code, 0)
        self.assertIn("rejected", output)


if __name__ == "__main__":
    unittest.main()
