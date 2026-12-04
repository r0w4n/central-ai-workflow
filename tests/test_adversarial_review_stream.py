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

    def test_failed_read_can_recover_after_successful_read(self):
        self.assertEqual(parser.extract_result(stream(
            tool("read", status="error", error="PRIVATE_PATH"),
            tool("read", status="completed"),
            {"type": "text", "part": {"text": "{}"}})), "{}")

    def test_failed_read_only_cannot_pass(self):
        with self.assertRaisesRegex(ValueError, "did not successfully read"):
            parser.extract_result(stream(
                tool("read", status="error", error="PRIVATE_PATH"),
                {"type": "text", "part": {"text": "{}"}}))

    def test_too_many_read_errors_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Too many unsuccessful"):
            parser.extract_result(stream(
                *([tool("read", status="error")] * 21),
                tool("read", status="completed"),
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


    def test_ignores_intermediate_assistant_text_with_message_ids(self):
        report = {"verdict": "incomplete", "coverage": ["file.py"], "requirements": [
            {"requirement": "Implement", "source": "issue", "status": "unverified",
             "evidence": "Needs verification", "correction": ""}],
            "findings": [], "limitations": ["Needs verification"]}
        expected = json.dumps(report)
        events = stream(
            {"type": "text", "part": {"messageID": "first", "text": "I will inspect the patch."}},
            tool("read"),
            {"type": "text", "part": {"messageID": "final", "text": expected[:70]}},
            {"type": "text", "part": {"messageID": "final", "text": expected[70:]}})
        self.assertEqual(json.loads(parser.extract_result(events)), report)

    def test_uses_last_json_when_intermediate_text_has_no_message_ids(self):
        events = stream(
            tool("read"),
            {"type": "text", "part": {"text": "Checking requirements..."}},
            {"type": "text", "part": {"text": '```json\n{"verdict":"incomplete"}\n```'}})
        self.assertEqual(json.loads(parser.extract_result(events)),
                         {"verdict": "incomplete"})

    def test_fails_closed_on_non_json_final_text_even_if_previous_json_valid(self):
        events = stream(
            tool("read"),
            {"type": "text", "part": {"messageID": "first", "text": "{}"}},
            {"type": "text", "part": {"messageID": "final", "text": "I could not complete the review."}})
        with self.assertRaisesRegex(ValueError, "Non-JSON final review response"):
            parser.extract_result(events)

    def test_final_json_object_with_prose_preamble(self):
        report = {"verdict": "incomplete", "coverage": [], "requirements": [],
                  "findings": [], "limitations": []}
        events = stream(tool("read"),
                        {"type": "text", "part": {"messageID": "last",
                            "text": "Review complete. Here is the result:\n" + json.dumps(report)}})
        self.assertEqual(json.loads(parser.extract_result(events)), report)

    def test_final_json_split_across_distinct_message_ids(self):
        report = {"verdict": "incomplete", "coverage": [], "requirements": [],
                  "findings": [], "limitations": []}
        data = json.dumps(report)
        events = stream(tool("read"),
                        {"type": "text", "part": {"messageID": "one",
                            "text": "I inspected the source."}},
                        {"type": "text", "part": {"messageID": "two", "text": data[:40]}},
                        {"type": "text", "part": {"messageID": "three", "text": data[40:]}})
        self.assertEqual(json.loads(parser.extract_result(events)), report)

    def test_final_fenced_json_with_preamble(self):
        events = stream(tool("read"),
                        {"type": "text", "part": {"text":
                            "Here is the review:\n" + "\`\`\`json\n{\"verdict\":\"incomplete\"}\n\`\`\`"}})
        self.assertEqual(json.loads(parser.extract_result(events)),
                         {"verdict": "incomplete"})

    def test_cannot_accept_earlier_json_if_final_answer_is_prose(self):
        events = stream(tool("read"),
                        {"type": "text", "part": {"messageID": "earlier", "text": "{}"}},
                        {"type": "text", "part": {"messageID": "final",
                            "text": "Unable to review source."}})
        with self.assertRaisesRegex(ValueError, "Non-JSON"):
            parser.extract_result(events)


    def test_output_size_bounded(self):
        with self.assertRaisesRegex(ValueError, "oversized"):
            parser.extract_result(stream(tool("read"), {"type": "text", "part": {
                "text": json.dumps({"data": "x" * parser.MAX_RESULT_BYTES})}}))


if __name__ == "__main__":
    unittest.main()
