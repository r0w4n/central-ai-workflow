#!/usr/bin/env python3
"""Validate a read-only OpenCode JSON event stream without logging untrusted content."""
import json
import re
import sys
from pathlib import Path

ALLOWED_TOOLS = frozenset({"read", "grep", "glob", "list"})
MAX_EVENTS_BYTES = 20_000_000
MAX_RESULT_BYTES = 24_000


def safe_label(value):
    # Tool names and statuses are untrusted; never log inputs, file paths,
    # outputs, full events or provider error messages (which can include secrets).
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) else "unknown"


def extract_result(events):
    text_parts = []
    read_completed = False
    recoverable_errors = 0
    for line in events.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Malformed review event")
        kind = event.get("type")
        if kind in ("error", "tool"):
            raise ValueError("Reviewer reported a tool/runtime error")
        if kind == "tool_use":
            part = event.get("part") or {}
            if not isinstance(part, dict):
                raise ValueError("Malformed tool event")
            tool = part.get("tool")
            state = part.get("state") or {}
            status = state.get("status") if isinstance(state, dict) else None
            if tool not in ALLOWED_TOOLS:
                raise ValueError(
                    f"Rejected tool event: tool={safe_label(tool)}, status={safe_label(status)}"
                )
            if status == "error":
                # Read/search tools may return errors for a missing path or
                # unavailable resource. OpenCode can correct the path and retry.
                # These are not evidence of an attempted forbidden operation.
                recoverable_errors += 1
                if recoverable_errors > 20:
                    raise ValueError("Too many unsuccessful read/search attempts")
                continue
            if status != "completed":
                raise ValueError(
                    f"Rejected tool event: tool={safe_label(tool)}, status={safe_label(status)}"
                )
            read_completed |= tool == "read"
        if kind == "text":
            part = event.get("part") or {}
            value = part.get("text") if isinstance(part, dict) else None
            if not isinstance(value, str):
                raise ValueError("Malformed reviewer text event")
            text_parts.append(value)
    if not read_completed:
        raise ValueError("Reviewer did not successfully read any local files")
    # Disclose only a count: raw tool inputs, paths and errors are untrusted.
    if recoverable_errors:
        print(f"Recovered from {recoverable_errors} failed read/search calls", file=sys.stderr)
    output = "".join(text_parts).strip()
    if not output or len(output.encode("utf-8")) > MAX_RESULT_BYTES:
        raise ValueError("Missing or oversized review result")
    value = json.loads(output)
    if not isinstance(value, dict):
        raise ValueError("Review result must be a JSON object")
    return output


def main(argv):
    if len(argv) != 3:
        raise ValueError("Expected event stream and output file paths")
    path = Path(argv[1])
    if path.stat().st_size > MAX_EVENTS_BYTES:
        raise ValueError("Oversized review event log")
    result = extract_result(path.read_text(encoding="utf-8"))
    Path(argv[2]).write_text(result, encoding="utf-8")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except (OSError, ValueError, TypeError, KeyError):
        # Expose diagnostics only for deliberately sanitized labels.
        exc = sys.exc_info()[1]
        detail = str(exc) if isinstance(exc, ValueError) else "I/O failure"
        if isinstance(exc, ValueError) and not detail.startswith((
                "Rejected tool event:", "Reviewer reported", "Reviewer did",
                "Missing or", "Review result", "Oversized", "Malformed", "Expected", "Too many")):
            detail = "Invalid JSON review data"
        print(detail, file=sys.stderr)
        sys.exit(1)
