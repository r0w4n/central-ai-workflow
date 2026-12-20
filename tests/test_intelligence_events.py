"""The agent event stream is untrusted; the parser enforces the allowlist."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/central-maintenance"))
import intelligence_events  # noqa: E402


def event(kind, **fields):
    return json.dumps({"type": kind, **fields})


def tool(name, status="completed"):
    return event("tool_use", part={"tool": name,
                                   "state": {"status": status}})


def text(value, message="m1"):
    return event("text", part={"text": value, "messageID": message})


def stream(*lines):
    return "\n".join(lines) + "\n"


class EventParserContract(unittest.TestCase):
    def test_final_json_is_extracted_after_read(self):
        result = stream(
            tool("read"),
            text('A preamble {"not":"final"}'),
            text(json.dumps({"schema": 1, "proposals": []})),
        )
        value = intelligence_events.extract_assessment(result, ["shell"])
        self.assertEqual(value, {"schema": 1, "proposals": []})

    def test_code_fence_and_split_message_are_tolerated(self):
        result = stream(
            tool("read"),
            text('```json\n{"schema": 1,'),
            text('"proposals": []}\n```'),
        )
        self.assertEqual(
            intelligence_events.extract_assessment(result, []),
            {"schema": 1, "proposals": []})

    def test_shell_tool_requires_the_shell_capability(self):
        result = stream(tool("read"), tool("bash"),
                        text('{"schema": 1}'))
        self.assertEqual(
            intelligence_events.extract_assessment(result, ["shell"]),
            {"schema": 1})
        with self.assertRaisesRegex(ValueError, "Rejected tool event"):
            intelligence_events.extract_assessment(result, [])

    def test_unknown_tool_and_runtime_error_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Rejected tool event"):
            intelligence_events.extract_assessment(
                stream(tool("write"), text('{"schema": 1}')), ["shell"])
        with self.assertRaisesRegex(ValueError, "tool/runtime error"):
            intelligence_events.extract_assessment(
                stream(event("error"), text('{"schema": 1}')), ["shell"])

    def test_a_run_without_a_successful_read_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "read"):
            intelligence_events.extract_assessment(
                stream(tool("bash"), text('{"schema": 1}')), ["shell"])

    def test_non_json_final_text_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-JSON"):
            intelligence_events.extract_assessment(
                stream(tool("read"), text("I found nothing.")), [])

    def test_trailing_text_after_the_object_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-JSON"):
            intelligence_events.extract_assessment(
                stream(tool("read"), text('{"schema": 1} and then more')),
                [])


if __name__ == "__main__":
    unittest.main()
