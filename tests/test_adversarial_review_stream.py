import importlib.util
import json
import unittest
from pathlib import Path

file = Path(__file__).resolve().parents[1] / "scripts/adversarial-review/parse_events.py"
spec = importlib.util.spec_from_file_location("parse_review_events", file)
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)


def tool(name, status="completed", **extra):
    return {"type": "tool_use", "part": {"tool": name, "state": {"status": status, **extra}}}


def stream(*events):
    return "\n".join(json.dumps(e) for e in events)


class ReviewEventTests(unittest.TestCase):
    def test_accepts_only_completed_read_only_tools(self):
        result = {"verdict": "incomplete", "coverage": [], "requirements": [],
                  "findings": [], "limitations": ["pending"]}
        raw = json.dumps(result)
        events = stream(tool("read"), tool("grep"), tool("glob"), tool("list"),
                        {"type": "text", "part": {"text": raw}})
        self.assertEqual(parser.extract_result(events), raw)

    def test_rejects_unauthorised_tools_without_leaking_inputs(self):
        for name in ("bash", "edit", "write", "patch", "task", "webfetch", "execute", "unknown"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Rejected tool event") as caught:
                parser.extract_result(stream(
                    tool("read"),
                    tool(name, input={"command": "PRIVATE_VALUE"}),
                    {"type": "text", "part": {"text": "{}"}}))
            self.assertNotIn("PRIVATE_VALUE", str(caught.exception))

    def test_failed_read_is_distinct_from_unauthorised_tool(self):
        with self.assertRaisesRegex(ValueError, "tool=read, status=error"):
            parser.extract_result(stream(
                tool("read", status="error", error="Permission denied for SECRET_PATH"),
                {"type": "text", "part": {"text": "{}"}}))

    def test_rejects_no_reads_or_missing_result(self):
        for raw in (stream({"type": "text", "part": {"text": "{}"}}),
                    stream(tool("grep"), {"type": "text", "part": {"text": "{}"}}),
                    stream(tool("read"))):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parser.extract_result(raw)

    def test_rejects_error_events_and_malformed_json(self):
        for raw in (stream(tool("read"), {"type": "error", "message": "SECRET"}),
                    "{not json",
                    stream(tool("read"), {"type": "text", "part": {"text": "not JSON"}})):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parser.extract_result(raw)

    def test_output_size_bounded(self):
        with self.assertRaisesRegex(ValueError, "oversized"):
            parser.extract_result(stream(tool("read"), {"type": "text", "part": {
                "text": json.dumps({"data": "x" * parser.MAX_RESULT_BYTES})}}))


if __name__ == "__main__":
    unittest.main()
