#!/usr/bin/env python3
"""Deterministic backlog selection for Central self-maintenance (#237).

The scheduler runs from protected Central ``main`` and must choose work
predictably, exactly once and without inventing tasks. This module is pure:
the caller (a bounded GitHub API collector or a test) supplies a backlog
document and receives a decision document.

Selection policy, in order:

1. An issue is eligible only when it is open, carries ``ai-task``, has no AI
   branch or open AI pull request, has no active admission claim, has not
   exhausted its bounded attempts for the current snapshot and has no open
   native dependency.
2. Eligible work is ordered by severity (P0 highest, default P2), then by
   ``bug`` before other work, then oldest first and finally by issue number.
   Strict severity ordering is intentional: delivery outages and reliability
   defects take precedence over optional optimisation. FIFO inside a class
   prevents starvation among equal work.
3. At most ``max_dispatch`` items are selected. Everything else is reported
   with its state and reason so blocked work is never silently dropped.

The document is data, not authority: admission and the task workflow still
revalidate the live issue, the claim and the exact snapshot.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone

PRIORITY_TITLE = re.compile(r"\[P([0-3])\]", re.I)
PRIORITY_LABEL = re.compile(r"^(?:priority:\s*)?p([0-3])$", re.I)
DEFAULT_PRIORITY = 2
SEVERITY = ("P0", "P1", "P2", "P3")
DEPLOYMENT_HOLD_LABEL = "ai-deployment-incident"
FIX_FORWARD_MARKER = re.compile(r"<!-- central-ai-fix-forward incident=(\S+) -->")


def require(value, message):
    if not value:
        raise ValueError(message)


def parse_time(value):
    require(isinstance(value, str) and value, "Invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid timestamp") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def labels(issue):
    return sorted(label if isinstance(label, str) else (label.get("name") or "")
                  for label in issue.get("labels") or [])


def priority(issue):
    match = PRIORITY_TITLE.search(issue.get("title") or "")
    if match:
        return int(match[1])
    for label in labels(issue):
        match = PRIORITY_LABEL.match(label)
        if match:
            return int(match[1])
    return DEFAULT_PRIORITY


def has_priority(issue):
    """True when the issue carries an explicit P0-P3 marker."""
    return bool(PRIORITY_TITLE.search(issue.get("title") or "") or
                any(PRIORITY_LABEL.match(label) for label in labels(issue)))


def authorised(issue):
    """Explicit admission policy result, or the legacy ai-task marker."""
    explicit = issue.get("policy_authorised")
    if explicit is not None:
        return explicit is True
    return "ai-task" in labels(issue)


def validate(issue):
    require(type(issue.get("number")) is int and issue["number"] > 0,
            "Invalid issue number")
    require(isinstance(issue.get("title"), str), f"#{issue['number']}: missing title")
    require(issue.get("state") in ("OPEN", "CLOSED") or
            issue.get("state") in ("open", "closed"),
            f"#{issue['number']}: invalid state")
    parse_time(issue.get("createdAt"))
    for key in ("branch_exists", "open_pr", "active_claim", "attempts"):
        require(key in issue, f"#{issue['number']}: missing {key}")
    require(type(issue["open_pr"]) is int and issue["open_pr"] >= 0,
            f"#{issue['number']}: invalid open_pr")
    require(type(issue["attempts"]) is int and issue["attempts"] >= 0,
            f"#{issue['number']}: invalid attempts")
    for blocker in issue.get("blocked_by") or []:
        require(type(blocker.get("number")) is int and
                blocker.get("state") in ("OPEN", "CLOSED", "open", "closed"),
                f"#{issue['number']}: invalid dependency")
    if "policy_authorised" in issue:
        require(issue["policy_authorised"] in (True, False),
                f"#{issue['number']}: invalid policy_authorised")


def remediation(issue):
    """The one fix-forward task that may proceed during an incident."""
    return bool(FIX_FORWARD_MARKER.search(issue.get("body") or ""))


def assess(issue, max_attempts, deployment_incident=False):
    """Return (state, reason) for one issue."""
    number = issue["number"]
    state = (issue.get("state") or "").lower()
    open_blockers = sorted(
        blocker["number"] for blocker in issue.get("blocked_by") or []
        if (blocker.get("state") or "").lower() == "open")
    if state != "open":
        return "closed", "issue is closed"
    if not authorised(issue):
        return "not-authorised", "no trusted authorisation"
    if DEPLOYMENT_HOLD_LABEL in labels(issue) or (
            deployment_incident and not remediation(issue)):
        return "held", "deployment incident hold; only incident remediation may proceed"
    assignees = issue.get("assignees") or []
    if assignees:
        return "assigned", "assigned to " + ", ".join(assignees)
    if issue["open_pr"]:
        return "in-progress", f"open AI pull request #{issue['open_pr']}"
    if issue["branch_exists"]:
        return "in-progress", "AI branch already exists"
    if issue["active_claim"]:
        return "in-progress", "active admission claim"
    if issue["attempts"] >= max_attempts:
        return "exhausted", f"{issue['attempts']} admission attempts without progress"
    if open_blockers:
        return "blocked", "blocked by " + ", ".join(f"#{n}" for n in open_blockers)
    return "eligible", "eligible"


def decide(backlog):
    require(isinstance(backlog, dict), "Backlog must be an object")
    repository = backlog.get("repository")
    require(isinstance(repository, str) and re.fullmatch(r"[\w.-]+/[\w.-]+", repository),
            "Invalid repository")
    now = parse_time(backlog.get("now"))
    limits = backlog.get("limits") or {}
    max_dispatch = limits.get("max_dispatch", 1)
    max_attempts = limits.get("max_attempts", 3)
    max_admissions = limits.get("max_admissions_per_day")
    recent_admissions = backlog.get("recent_admissions", 0)
    require(type(max_dispatch) is int and 1 <= max_dispatch <= 5,
            "max_dispatch must be between 1 and 5")
    require(type(max_attempts) is int and 1 <= max_attempts <= 10,
            "max_attempts must be between 1 and 10")
    require(type(recent_admissions) is int and recent_admissions >= 0,
            "recent_admissions must be a non-negative integer")
    if max_admissions is not None:
        require(type(max_admissions) is int and 1 <= max_admissions <= 20,
                "max_admissions_per_day must be between 1 and 20")
    budget_exhausted = (max_admissions is not None and
                        recent_admissions >= max_admissions)
    deployment_incident = backlog.get("deployment_incident", False)
    require(deployment_incident in (True, False),
            "deployment_incident must be a boolean")

    items, seen = [], set()
    for issue in backlog.get("issues") or []:
        validate(issue)
        require(issue["number"] not in seen,
                f"Duplicate issue #{issue['number']}")
        seen.add(issue["number"])
        state, reason = assess(issue, max_attempts, deployment_incident)
        if state == "eligible" and budget_exhausted:
            state = "budget"
            reason = (f"daily admission budget exhausted "
                      f"({recent_admissions}/{max_admissions})")
        rank = priority(issue)
        items.append({
            "number": issue["number"],
            "title": issue["title"],
            "priority": SEVERITY[rank],
            "bug": "bug" in labels(issue),
            "created_at": issue["createdAt"],
            "waiting_seconds": max(0, int((now - parse_time(issue["createdAt"])).total_seconds())),
            "state": state,
            "reason": reason,
            "_rank": rank,
        })

    eligible = sorted(
        (item for item in items if item["state"] == "eligible"),
        key=lambda item: (item["_rank"], not item["bug"],
                          item["created_at"], item["number"]))
    selected = eligible[:max_dispatch]
    for item in selected:
        item["state"] = "selected"
        item["reason"] = "selected by priority"
    for item in items:
        item.pop("_rank")
    return {
        "schema": 1,
        "repository": repository,
        "generated_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "admissions_last_day": recent_admissions,
        "max_admissions_per_day": max_admissions,
        "deployment_incident": deployment_incident,
        "selected": [item["number"] for item in selected],
        "items": sorted(items, key=lambda item: item["number"]),
    }


def markdown(decision):
    lines = [f"## Central maintenance backlog: {decision['repository']}", ""]
    selected = [item for item in decision["items"] if item["state"] == "selected"]
    lines.append("Selected: " + (", ".join(
        f"#{item['number']} [{item['priority']}] {item['title']}"
        for item in selected) if selected else "nothing eligible"))
    lines += ["", "| Issue | Priority | State | Reason |", "| --- | --- | --- | --- |"]
    for item in decision["items"]:
        lines.append(f"| #{item['number']} | {item['priority']} | "
                     f"{item['state']} | {item['reason']} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("decide")
    command.add_argument("--backlog", required=True)
    command.add_argument("--markdown", action="store_true")
    args = parser.parse_args(argv)
    try:
        with open(args.backlog, encoding="utf-8") as handle:
            decision = decide(json.load(handle))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    sys.stdout.write(markdown(decision) if args.markdown
                     else json.dumps(decision, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
