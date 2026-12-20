#!/usr/bin/env python3
"""Extract one structured assessment from an OpenCode JSON event stream.

The agent is untrusted: this parser enforces the tool allowlist that matches
the configured capabilities, refuses tool/runtime errors instead of treating
them as a finding, and accepts only a final JSON object. It never logs model
text, tool input or tool output.
"""
import json
import re
import sys
from pathlib import Path

BASE_TOOLS = frozenset({"read", "grep", "glob", "list"})
CAPABILITY_TOOLS = {
    "shell": frozenset({"bash"}),
    "browser": frozenset({"bash"}),
}
MAX_EVENTS_BYTES = 20_000_000
MAX_RESULT_BYTES = 24_000


def allowed_tools(capabilities):
    """The exact tool set the sandbox permission config may enable."""
    tools = set(BASE_TOOLS)
    for capability in capabilities:
        tools |= CAPABILITY_TOOLS.get(capability, frozenset())
    return frozenset(tools)


def safe_label(value):
    """Tool names and statuses are untrusted; reduce them to a safe token."""
    return value if isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", value) else "unknown"


def _candidate_object(candidate):
    """Extract the final JSON object, tolerating a preamble or code fence."""
    decoder = json.JSONDecoder()
    for start in reversed([i for i, char in enumerate(candidate) if char == "{"]):
        try:
            obj, end = decoder.raw_decode(candidate, start)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        trailing = candidate[end:].strip()
        if trailing not in ("", "```"):
            continue
        encoded = json.dumps(obj, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            raise ValueError("Missing or oversized assessment result")
        return obj
    return None


def _final_json(text_parts, message_ids):
    if not text_parts:
        raise ValueError("Missing assessment result text")
    grouped = {}
    order = []
    for index, (part, identifier) in enumerate(zip(text_parts, message_ids)):
        key = identifier if identifier else f"missing-{index}"
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(part)
    candidates = ["".join(grouped[order[-1]])]
    for length in range(2, min(len(text_parts), 32) + 1):
        candidates.append("".join(text_parts[-length:]))
        candidates.append("\n".join(text_parts[-length:]))
    for candidate in candidates:
        result = _candidate_object(candidate)
        if result is not None:
            return result
    raise ValueError(
        f"Non-JSON final assessment response (text_events={len(text_parts)}, "
        f"message_groups={len(order)}, final_length={len(text_parts[-1])}, "
        f"final_has_brace={'yes' if '{' in text_parts[-1] else 'no'})")


def extract_assessment(events, capabilities):
    """Parse the event stream and return the final assessment object."""
    permitted = allowed_tools(capabilities)
    text_parts = []
    message_ids = []
    read_completed = False
    recoverable_errors = 0
    for line in events.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Malformed agent event")
        kind = event.get("type")
        if kind in ("error", "tool"):
            raise ValueError("Agent reported a tool/runtime error")
        if kind == "tool_use":
            part = event.get("part") or {}
            if not isinstance(part, dict):
                raise ValueError("Malformed tool event")
            tool = part.get("tool")
            state = part.get("state") or {}
            status = state.get("status") if isinstance(state, dict) else None
            if tool not in permitted:
                raise ValueError(
                    f"Rejected tool event: tool={safe_label(tool)}, "
                    f"status={safe_label(status)}")
            if status == "error":
                recoverable_errors += 1
                if recoverable_errors > 20:
                    raise ValueError("Too many unsuccessful tool attempts")
                continue
            if status != "completed":
                raise ValueError(
                    f"Rejected tool event: tool={safe_label(tool)}, "
                    f"status={safe_label(status)}")
            read_completed |= tool == "read"
        if kind == "text":
            part = event.get("part") or {}
            value = part.get("text") if isinstance(part, dict) else None
            if not isinstance(value, str):
                raise ValueError("Malformed agent text event")
            identifier = (part.get("messageID") or part.get("messageId") or
                          event.get("messageID"))
            message_ids.append(identifier if isinstance(identifier, str) else None)
            text_parts.append(value)
    if not read_completed:
        raise ValueError("Agent did not successfully read any local files")
    if recoverable_errors:
        print(f"Recovered from {recoverable_errors} failed tool calls",
              file=sys.stderr)
    return _final_json(text_parts, message_ids)


def main(argv):
    if len(argv) != 4:
        raise ValueError(
            "Expected event stream, capability JSON and output file paths")
    path = Path(argv[1])
    if path.stat().st_size > MAX_EVENTS_BYTES:
        raise ValueError("Oversized agent event log")
    capabilities = json.loads(argv[2])
    result = extract_assessment(path.read_text(encoding="utf-8"), capabilities)
    Path(argv[3]).write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        exc = sys.exc_info()[1]
        detail = str(exc) if isinstance(exc, ValueError) else "I/O failure"
        if isinstance(exc, ValueError) and not detail.startswith((
                "Rejected tool event:", "Agent reported", "Agent did", "Non-JSON",
                "Missing or", "Assessment result", "Oversized", "Malformed",
                "Expected", "Too many")):
            detail = "Invalid JSON agent data"
        print(detail, file=sys.stderr)
        sys.exit(1)
