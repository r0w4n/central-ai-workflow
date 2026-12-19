#!/usr/bin/env python3
"""Scope event-driven discovery to the pull requests an event actually names.

The scheduled sweep is the only full scan. A ``workflow_run``,
``pull_request*``, ``issue_comment`` or ``issues`` event must not fan out over
every open pull request: the event payload identifies the affected pull
request (or the head SHA / AI issue branch that maps to it). An unattributable
event is a no-op for event-driven discovery, never a full rescan.

The payload is a wake-up hint only. Callers still re-read live state for each
target under its branch lock before acting.
"""
import json
import os
import re
from dataclasses import dataclass

AI_BRANCH = re.compile(r"ai/issue-([1-9][0-9]*)$")
# Central-owned run titles carry the pull request or issue a completion
# concerns, including dispatch runs whose head SHA is the default branch.
WAKE_TITLE = re.compile(
    r"^(?:Central AI review PR #|AI review PR #|AI task PR #|"
    r"Close AI CI remediation for PR #)([1-9][0-9]*)$")
WAKE_ISSUE = re.compile(r"^AI task issue #([1-9][0-9]*)(?: claim [1-9][0-9]*)?$")
FULL_SWEEP_EVENTS = frozenset(("schedule", "push"))


@dataclass(frozen=True)
class Scope:
    """The pull requests an event can affect.

    ``full`` is true only for the scheduled sweep, a default-branch push and an
    explicit manual sweep. Otherwise the sets narrow the scan; all three empty
    means the event names nothing and discovery is a no-op.
    """

    full: bool = False
    prs: frozenset = frozenset()
    heads: frozenset = frozenset()
    issues: frozenset = frozenset()

    def describe(self):
        if self.full:
            return "full sweep"
        return (f"targeted prs={sorted(self.prs)} heads={sorted(self.heads)} "
                f"issues={sorted(self.issues)}")


def load_event(path=None):
    """Read the event payload, returning an empty mapping when unavailable."""
    path = path or os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _positive(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return int(value)
    return None


def _head_sha(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) else None


def scope_for(event_name, event):
    """Derive the event's target scope without reading any GitHub state."""
    event = event if isinstance(event, dict) else {}
    if event_name in FULL_SWEEP_EVENTS:
        return Scope(full=True)

    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        value = inputs.get("pr_number") if isinstance(inputs, dict) else None
        if value in (None, ""):
            return Scope(full=True)  # Explicit manual sweep.
        number = _positive(value)
        return Scope(prs=frozenset((number,))) if number else Scope()

    if event_name in ("pull_request", "pull_request_target",
                      "pull_request_review", "pull_request_review_comment"):
        number = _positive((event.get("pull_request") or {}).get("number"))
        return Scope(prs=frozenset((number,))) if number else Scope()

    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        number = _positive(issue.get("number"))
        if number and "pull_request" in issue:
            return Scope(prs=frozenset((number,)))
        return Scope()

    if event_name == "issues":
        issue = event.get("issue") or {}
        number = _positive(issue.get("number"))
        # An AI delivery PR lives on ai/issue-<n>; ordinary PRs do not depend
        # on issue state. Never treat the issue number as a PR number.
        return Scope(issues=frozenset((number,))) if number else Scope()

    if event_name == "workflow_run":
        run = event.get("workflow_run")
        if not isinstance(run, dict):
            # No readable payload at all: fall back to the sweep rather than
            # stranding work. A readable payload that names nothing is a no-op.
            return Scope(full=True)
        heads = {_head_sha(run.get("head_sha"))}
        prs = set()
        issues = set()
        for row in run.get("pull_requests") or []:
            if isinstance(row, dict):
                number = _positive(row.get("number"))
                if number:
                    prs.add(number)
        title = run.get("display_title")
        if isinstance(title, str):
            title = title.strip()
            match = WAKE_TITLE.fullmatch(title)
            if match:
                prs.add(int(match[1]))
            match = WAKE_ISSUE.fullmatch(title)
            if match:
                issues.add(int(match[1]))
        return Scope(prs=frozenset(prs), heads=frozenset(h for h in heads if h),
                     issues=frozenset(issues))

    # Unknown events keep missed-event recovery working through the sweep,
    # which is the only caller that should reach here without a mapping.
    return Scope(full=True)


def matches(pull, scope):
    """Whether one open pull request row belongs to the event scope."""
    if scope.full:
        return True
    if not isinstance(pull, dict):
        return False
    number = _positive(pull.get("number"))
    if number and number in scope.prs:
        return True
    head = pull.get("head") or {}
    if _head_sha(head.get("sha")) in scope.heads:
        return True
    branch = AI_BRANCH.fullmatch(head.get("ref") or "")
    return bool(branch and int(branch[1]) in scope.issues)


def filter_pulls(rows, scope):
    """Filter a live open-PR listing to the event's targets."""
    return [row for row in rows if matches(row, scope)]
