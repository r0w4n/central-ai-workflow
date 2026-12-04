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


def _final_json(text_parts, message_ids):
    """Use the last assistant text message, not all intermediate assistant prose.

    OpenCode JSONL emits separate `text` events for intermediate responses and
    the final answer. Concatenating those events produces invalid JSON even
    when the final response is a valid JSON object.
    """
    if not text_parts:
        raise ValueError("Missing review result text")
    grouped = {}
    order = []
    for index, (part, identifier) in enumerate(zip(text_parts, message_ids)):
        # OpenCode part.messageID is stable across text parts for one message.
        # Without IDs, treat each text event as a separate potential message.
        key = identifier if identifier else f"missing-{index}"
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(part)

    candidates = ["".join(grouped[order[-1]])]
    # Older event streams may omit messageID even when text was split. Try
    # suffixes ending with the final event, never earlier standalone messages.
    if not any(message_ids):
        for length in range(2, min(len(text_parts), 32) + 1):
            candidates.append("".join(text_parts[-length:]))
    oversized = False
    for candidate in candidates:
        candidate = candidate.strip()
        if candidate.startswith("```") and candidate.endswith("```"):
            lines = candidate.splitlines()
            if len(lines) >= 3 and lines[0].strip().lower() in ("```", "```json") and lines[-1].strip() == "```":
                candidate = "\n".join(lines[1:-1]).strip()
        if len(candidate.encode("utf-8")) > MAX_RESULT_BYTES:
            oversized = True
            continue
        if not candidate:
            continue
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
    if oversized:
        raise ValueError("Missing or oversized review result")
    raise ValueError(
        f"Non-JSON final review response (text_events={len(text_parts)}, message_groups={len(order)})"
    )


def extract_result(events):
    text_parts = []
    message_ids = []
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
            identifier = part.get("messageID") or part.get("messageId") or event.get("messageID")
            # IDs are not logged or trusted as commands; use them only to
            # assemble consecutive/interleaved text segments of a message.
            message_ids.append(identifier if isinstance(identifier, str) else None)
            text_parts.append(value)
    if not read_completed:
        raise ValueError("Reviewer did not successfully read any local files")
    if recoverable_errors:
        print(f"Recovered from {recoverable_errors} failed read/search calls", file=sys.stderr)
    return _final_json(text_parts, message_ids)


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
                "Rejected tool event:", "Reviewer reported", "Reviewer did", "Non-JSON",
                "Missing or", "Review result", "Oversized", "Malformed", "Expected", "Too many")):
            detail = "Invalid JSON review data"
        print(detail, file=sys.stderr)
        sys.exit(1)
