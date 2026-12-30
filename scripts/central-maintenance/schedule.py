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
3. At most ``max_dispatch`` items are selected and at most
   ``max_concurrent_admissions`` admitted items may be active at once. An item
   that is already active (see :func:`wip_active`) occupies a slot until it
   merges, closes or is parked awaiting the owner. Everything else is reported
   with its state and reason so blocked work is never silently dropped.

The document is data, not authority: admission and the task workflow still
revalidate the live issue, the claim and the exact snapshot.
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone

PRIORITY_TITLE = re.compile(r"\[P([0-3])\]", re.I)
PRIORITY_LABEL = re.compile(r"^(?:priority:\s*)?p([0-3])$", re.I)
DEPENDENCY_NUMBER = re.compile(r"#([1-9][0-9]*)")
DEFAULT_PRIORITY = 2
SEVERITY = ("P0", "P1", "P2", "P3")
# Work-in-progress limit for admitted items. One at a time by default; the
# caller may raise it up to MAX_CONCURRENT. There is no daily admission cap:
# once an item leaves the active set the next admission may happen the same day.
DEFAULT_MAX_CONCURRENT = 1
MAX_CONCURRENT = 5
# An admitted item with no observable activity for this long is presumed parked
# awaiting the owner and stops occupying a WIP slot. The lease guarantees that a
# stalled or escalated draft can never deadlock all later admissions.
WIP_IDLE = timedelta(hours=6)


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


def marker_authorised(issue, owner=None):
    """Whether title markers may affect this issue.

    Priority and dependency markers in a title are an owner-authoring
    convention. A public-authored issue gains no priority or dependency
    behaviour from them, even when the owner later applies ``ai-task``. The
    caller may supply an explicit ``marker_authorised`` decision; otherwise an
    issue whose author and owner are both known is compared directly. Legacy
    documents without author information keep their historical title priority.
    """
    explicit = issue.get("marker_authorised")
    if explicit is not None:
        return explicit is True
    author = issue.get("author")
    if owner is not None and author is not None:
        return str(author).lower() == str(owner).lower()
    return True


def priority_marker_authorised(issue, owner=None):
    """Whether a title priority marker may order this issue.

    This is separate from dependency authorisation so trusted evidence-backed
    work can keep its P0-P1 ordering without gaining owner-only dependency
    semantics.
    """
    explicit = issue.get("priority_marker_authorised")
    if explicit is not None:
        return explicit is True
    return marker_authorised(issue, owner)


def dependency_marker(issue):
    """Parse the optional ``[#<issue>]`` marker after a priority marker.

    Returns ``None`` when the title has no dependency attempt, ``{"number",
    "marker"}`` for a valid owner-authorable marker, or ``{"marker", "error"}``
    when the second bracket looks like a dependency but is unusable. Only the
    bracket immediately after the priority marker is considered, so descriptive
    brackets later in a title are ordinary text.
    """
    title = issue.get("title") or ""
    priority_match = PRIORITY_TITLE.search(title)
    if not priority_match:
        return None
    rest = title[priority_match.end():]
    if not rest.startswith("["):
        separated = re.match(r"\s*\[([^\]]*)\]", rest)
        if separated and ("#" in separated[1]
                          or separated[1].lower().startswith("http")):
            return {"marker": separated[0].strip(),
                    "error": "dependency marker must immediately follow "
                             "the priority marker"}
        return None
    second = re.match(r"\[([^\]]*)\]", rest)
    if not second:
        return ({"marker": rest.strip(),
                 "error": "dependency marker is not closed"} if "#" in rest else None)
    content, marker = second[1], second[0]
    if "#" not in content:
        # A URL is unambiguously an attempt to name a dependency elsewhere;
        # other bracket text (for example ``[Bug]``) stays descriptive.
        if content.lower().startswith("http"):
            return {"marker": marker,
                    "error": "cross-repository dependencies are not allowed; "
                             "name an issue in this repository"}
        return None
    tail = rest[second.end():]
    extra = re.match(r"\s*\[([^\]]*)\]", tail)
    if extra and "#" in extra[1]:
        return {"marker": marker + extra[0],
                "error": "exactly one dependency is allowed"}
    if "," in content or content.count("#") > 1:
        return {"marker": marker, "error": "exactly one dependency is allowed"}
    if "/" in content or content.lower().startswith("http"):
        return {"marker": marker,
                "error": "cross-repository dependencies are not allowed; "
                         "name an issue in this repository"}
    number = DEPENDENCY_NUMBER.fullmatch(content.strip())
    if not number:
        return {"marker": marker, "error": "expected exactly [#<issue>]"}
    dependency = int(number[1])
    if issue.get("number") is not None and dependency == issue["number"]:
        return {"marker": marker,
                "error": f"issue cannot depend on itself (#{dependency})"}
    return {"marker": marker, "number": dependency}


def dependency_reason(record):
    """Return the visible hold reason for a resolved dependency record, if any."""
    if not record:
        return None
    marker = record.get("marker") or "dependency marker"
    if record.get("error"):
        return f"title dependency {marker} invalid: {record['error']}"
    cycle = record.get("cycle")
    if cycle:
        return ("title dependency cycle "
                + " -> ".join(f"#{number}" for number in cycle)
                + "; no member is admitted")
    number = record.get("number")
    state = (record.get("state") or "").lower()
    # A malformed marker deeper in an open dependency chain is a distinct
    # failure from the direct dependency being open: name it so the owner can
    # correct the offending issue instead of guessing why admission is held.
    chain = record.get("chain_error")
    chain_reason = f"; dependency chain invalid: {chain}" if chain else ""
    if state == "open":
        return f"title dependency #{number} is open{chain_reason}"
    if state == "closed":
        outcome = (record.get("state_reason") or "unknown").lower()
        if outcome == "completed":
            if chain:
                return ("title dependency chain invalid even though "
                        f"#{number} is completed: {chain}")
            return None
        return (f"title dependency #{number} closed as {outcome}; "
                f"only a completed dependency unblocks{chain_reason}")
    return f"title dependency #{number} state is unknown{chain_reason}"


def priority(issue, owner=None):
    match = (PRIORITY_TITLE.search(issue.get("title") or "")
             if priority_marker_authorised(issue, owner) else None)
    if match:
        return int(match[1])
    for label in labels(issue):
        match = PRIORITY_LABEL.match(label)
        if match:
            return int(match[1])
    return DEFAULT_PRIORITY


def has_priority(issue, owner=None):
    """True when the issue carries an explicit P0-P3 marker."""
    return bool((PRIORITY_TITLE.search(issue.get("title") or "")
                 if priority_marker_authorised(issue, owner) else None) or
                any(PRIORITY_LABEL.match(label) for label in labels(issue)))


DISPOSITION = re.compile(
    r"<!-- central-ai-slot-disposition issue=([1-9][0-9]*) key=([0-9a-f]{64}) "
    r"head=([0-9a-f]{40}) branch=ai/issue-([1-9][0-9]*) "
    r"snapshot=([0-9a-f]{64}) blockers=([0-9a-f]{64}) -->")
WIP_STATES = ("held", "active", "pending-retry", "stalled", "none")


def resume_blockers(issue):
    """Unresolved inputs that block admission of preserved work."""
    rows = []
    dependency = dependency_reason(issue.get("title_dependency"))
    if dependency:
        rows.append("dependency:" + dependency)
    requirements = issue.get("requirements")
    if requirements is not None and requirements.get("state") != "effective":
        rows.append("requirements:" + str(requirements.get("reason_code") or "unknown"))
    blockers = sorted(blocker["number"] for blocker in issue.get("blocked_by") or []
                      if (blocker.get("state") or "").lower() == "open")
    if blockers:
        rows.append("blocked_by:" + ",".join(f"#{number}" for number in blockers))
    return rows


def blockers_digest(issue):
    return hashlib.sha256("\n".join(resume_blockers(issue)).encode()).hexdigest()


def disposition_key(issue, reason):
    """Stable identity for one safe slot disposition on one evidence snapshot.

    A later corrected contract, recovered dependency or new commit changes the
    head/progress identity and therefore permits exactly one fresh disposition.
    """
    identity = "|".join([str(issue.get("number")),
                         issue.get("pr_head") or issue.get("open_pr_head") or "",
                         issue.get("slot_progress_at") or "", reason or ""])
    return hashlib.sha256(identity.encode()).hexdigest()


def slot_status(issue, now, idle=WIP_IDLE):
    """Live slot ownership and the next safe disposition for one admitted item.

    Returns ``active`` (occupies a slot), ``state`` (``held``, ``active``,
    ``pending-retry``, ``stalled`` or ``none``), ``reason`` and ``progress_at``.
    Explicit holds and live claims always own their slot. With complete live PR
    evidence, only actual content progress, an advancing required check, a
    current review or an actively converging native merge refreshes the lease;
    a bot status edit, repeated failure or unchanged dispatch receipt does not.
    Incomplete evidence fails closed (stays active) so a read failure never
    releases a live worker's slot.
    """
    worker_unknown = (issue.get("open_pr") is not None
                      and issue.get("pr_worker_evidence_complete") is False)
    if issue.get("held") or "ai-no-merge" in labels(issue) or issue.get("assignees"):
        # A hold prevents new admission/merge, but a live claim or worker still
        # owns its existing slot; a hold must not free a slot under a worker.
        live = bool(issue.get("active_claim") or issue.get("pr_live_worker")
                    or worker_unknown)
        return {"active": live, "state": "held",
                "reason": "explicit owner hold", "progress_at": None}
    if issue.get("branch_exists") and not issue.get("open_pr"):
        if issue.get("dead_claim"):
            return {"active": False, "state": "stalled",
                    "reason": "dead admission left an AI branch without a PR",
                    "progress_at": issue.get("last_claim_at")}
        if issue.get("active_claim") or issue.get("pr_live_worker") or worker_unknown:
            claim = issue.get("last_claim_at")
            try:
                latest = parse_time(claim) if claim else None
            except ValueError:
                latest = None
            fresh = latest is not None and now - latest < idle
            return {"active": True,
                    "state": "pending-retry",
                    "reason": ("bounded attempt in flight" if fresh
                               else "live claim or worker keeps the preserved branch"),
                    "progress_at": claim}
        claim = issue.get("last_claim_at")
        try:
            latest = parse_time(claim) if claim else None
        except ValueError:
            latest = None
        if latest is None:
            return {"active": True, "state": "pending-retry",
                    "reason": "branch exists but progress evidence is unavailable; failing closed",
                    "progress_at": claim}
        fresh = now - latest < idle
        return {"active": fresh,
                "state": "pending-retry" if fresh else "stalled",
                "reason": "bounded attempt in flight" if fresh
                else "AI branch without a PR past the idle lease",
                "progress_at": issue.get("last_claim_at")}
    if issue.get("active_claim") or issue.get("pr_live_worker") or worker_unknown:
        return {"active": True, "state": "active",
                "reason": ("PR worker evidence unavailable; failing closed" if worker_unknown
                           and not issue.get("pr_live_worker") else
                           "live admission claim or worker"),
                "progress_at": issue.get("pr_progress_at")}
    complete = issue.get("pr_evidence_complete") is True
    if issue.get("open_pr"):
        if complete:
            raw = issue.get("pr_progress_at")
            try:
                stamp = parse_time(raw) if raw else None
            except ValueError:
                stamp = None
            if stamp is None and issue.get("open_pr_draft") and issue.get("pr_empty_draft"):
                # A terminal empty draft has no content events. Its verified
                # PR creation time anchors the lease so it can age out instead
                # of holding the only slot forever.
                try:
                    stamp = parse_time(issue.get("pr_created_at") or "")
                    raw = issue.get("pr_created_at")
                except ValueError:
                    stamp = None
            if stamp is None:
                return {"active": True, "state": "active",
                        "reason": "PR progress evidence unavailable; failing closed",
                        "progress_at": None}
            fresh = now - stamp < idle
            if fresh:
                return {"active": True, "state": "active",
                        "reason": issue.get("pr_progress_reason") or "fresh PR progress",
                        "progress_at": issue.get("pr_progress_at")}
            if issue.get("open_pr_draft") and issue.get("pr_empty_draft"):
                reason = "empty draft has no commits and no progress"
            elif issue.get("open_pr_draft"):
                reason = "non-progressing draft past the idle lease"
            else:
                reason = "non-progressing ready PR past the idle lease"
            return {"active": False, "state": "stalled", "reason": reason,
                    "progress_at": issue.get("pr_progress_at")}
        # Incomplete/legacy PR evidence fails closed for every PR state: a read
        # failure or missing field never releases a slot or triggers a disposition.
        return {"active": True, "state": "active",
                "reason": "incomplete PR progress evidence; failing closed",
                "progress_at": None}
    return {"active": False, "state": "none", "reason": "not admitted",
            "progress_at": None}


def wip_active(issue, now, idle=WIP_IDLE):
    """Whether an admitted item still occupies a concurrent admission slot."""
    return slot_status(issue, now, idle)["active"]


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
    for key in ("marker_authorised", "priority_marker_authorised"):
        if key in issue:
            require(type(issue[key]) is bool,
                    f"#{issue['number']}: invalid {key}")
    if "wip_active" in issue:
        require(type(issue["wip_active"]) is bool,
                f"#{issue['number']}: invalid wip_active")
    if "requirements" in issue:
        record = issue["requirements"]
        require(isinstance(record, dict) and
                record.get("state") in ("effective", "blocked") and
                isinstance(record.get("reason"), str) and
                isinstance(record.get("reason_code"), str) and
                isinstance(record.get("source_digest"), str) and
                re.fullmatch(r"[0-9a-f]{64}", record["source_digest"]),
                f"#{issue['number']}: invalid requirements record")
    record = issue.get("title_dependency")
    if record is not None:
        require(isinstance(record, dict) and
                isinstance(record.get("marker"), str) and record["marker"],
                f"#{issue['number']}: invalid title dependency record")
        if record.get("error") is not None:
            require(isinstance(record["error"], str) and record["error"],
                    f"#{issue['number']}: invalid title dependency error")
        else:
            require(type(record.get("number")) is int and record["number"] > 0,
                    f"#{issue['number']}: invalid title dependency number")
            require((record.get("state") or "").lower() in ("open", "closed"),
                    f"#{issue['number']}: invalid title dependency state")
            require(record.get("cycle") is None or
                    (isinstance(record["cycle"], list) and
                     all(type(number) is int and number > 0
                         for number in record["cycle"])),
                    f"#{issue['number']}: invalid title dependency cycle")
            if record.get("chain_error") is not None:
                require(isinstance(record["chain_error"], str)
                        and record["chain_error"],
                        f"#{issue['number']}: invalid title dependency chain error")


def assess(issue, max_attempts):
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
    assignees = issue.get("assignees") or []
    if assignees:
        return "assigned", "assigned to " + ", ".join(assignees)
    if issue["active_claim"] or issue.get("pr_live_worker"):
        return "in-progress", "active admission claim or live PR worker"
    # A verified correction or recovered dependency makes preserved work
    # dispatchable again under a fresh admission. It still must satisfy the
    # bounded attempt budget and every live dependency/requirements hold.
    preserved = bool(issue["open_pr"] or issue["branch_exists"])
    if preserved and issue.get("resume_ready") is True:
        if issue["attempts"] >= max_attempts:
            return "exhausted", f"{issue['attempts']} admission attempts without progress"
        dependency_hold = dependency_reason(issue.get("title_dependency"))
        if dependency_hold:
            return "blocked", dependency_hold
        requirements = issue.get("requirements")
        if requirements is not None and requirements["state"] != "effective":
            return "blocked", (f"owner decision required "
                               f"({requirements.get('reason_code') or 'unknown'}): "
                               f"{requirements['reason']}")
        if open_blockers:
            return "blocked", "blocked by " + ", ".join(f"#{n}" for n in open_blockers)
        return "eligible", "resume preserved work under fresh authority"
    if issue["open_pr"]:
        return "in-progress", f"open AI pull request #{issue['open_pr']}"
    if issue["branch_exists"]:
        if issue.get("dead_claim"):
            return "exhausted", "dead admission left an AI branch without a PR; owner attention required"
        return "in-progress", "AI branch already exists"
    if issue["attempts"] >= max_attempts:
        return "exhausted", f"{issue['attempts']} admission attempts without progress"
    # A title dependency is an owner-authored hold in addition to the native
    # blockedBy edge. It applies even when ai-task was applied manually, so the
    # label can never jump the queue past an unsatisfied dependency.
    dependency_hold = dependency_reason(issue.get("title_dependency"))
    if dependency_hold:
        return "blocked", dependency_hold
    # A requirement record is produced by the trusted reconciliation before
    # selection. A blocked record (unanswered or contradictory owner decision,
    # untrusted or unreadable evidence) never consumes an admission slot: it is
    # reported once and unrelated eligible work continues.
    requirements = issue.get("requirements")
    if requirements is not None and requirements["state"] != "effective":
        return "blocked", (f"owner decision required "
                           f"({requirements.get('reason_code') or 'unknown'}): "
                           f"{requirements['reason']}")
    if open_blockers:
        return "blocked", "blocked by " + ", ".join(f"#{n}" for n in open_blockers)
    return "eligible", "eligible"


def decide(backlog):
    require(isinstance(backlog, dict), "Backlog must be an object")
    repository = backlog.get("repository")
    require(isinstance(repository, str) and re.fullmatch(r"[\w.-]+/[\w.-]+", repository),
            "Invalid repository")
    now = parse_time(backlog.get("now"))
    owner = backlog.get("owner")
    require(owner is None or (isinstance(owner, str) and owner),
            "Invalid owner")
    limits = backlog.get("limits") or {}
    max_dispatch = limits.get("max_dispatch", 1)
    max_attempts = limits.get("max_attempts", 3)
    max_concurrent = limits.get("max_concurrent_admissions",
                               DEFAULT_MAX_CONCURRENT)
    max_concurrent_source = limits.get("max_concurrent_source")
    require(type(max_dispatch) is int and 1 <= max_dispatch <= 5,
            "max_dispatch must be between 1 and 5")
    require(type(max_attempts) is int and 1 <= max_attempts <= 10,
            "max_attempts must be between 1 and 10")
    require(type(max_concurrent) is int and 1 <= max_concurrent <= MAX_CONCURRENT,
            f"max_concurrent_admissions must be between 1 and {MAX_CONCURRENT}")
    require(max_concurrent_source is None
            or max_concurrent_source in ("argument", "environment",
                                         "repository-variable",
                                         "repository-variable-unreadable",
                                         "default"),
            "max_concurrent_source must be argument, environment, "
            "repository-variable, repository-variable-unreadable or default")

    items, seen, active_admissions = [], set(), 0
    for issue in backlog.get("issues") or []:
        if not marker_authorised(issue, owner):
            # Public-authored title markers confer nothing, including an
            # invalid dependency attempt; the ordinary label policy still
            # decides whether the issue may be admitted.
            issue = {**issue, "title_dependency": None}
        validate(issue)
        require(issue["number"] not in seen,
                f"Duplicate issue #{issue['number']}")
        seen.add(issue["number"])
        if issue.get("wip_active") is True:
            active_admissions += 1
        slot = issue.get("slot_state") or ("held" if issue.get("held") else "none")
        state, reason = assess(issue, max_attempts)
        rank = priority(issue, owner)
        items.append({
            "number": issue["number"],
            "title": issue["title"],
            "priority": SEVERITY[rank],
            "bug": "bug" in labels(issue),
            "created_at": issue["createdAt"],
            "waiting_seconds": max(0, int((now - parse_time(issue["createdAt"])).total_seconds())),
            "state": state,
            "reason": reason,
            "slot_state": slot,
            "slot_reason": issue.get("slot_reason") or "",
            "_rank": rank,
        })
        if issue.get("requirements") is not None:
            items[-1].update({
                "requirements_state": issue["requirements"]["state"],
                "requirements_reason_code": issue["requirements"]["reason_code"],
                "requirements_digest": issue["requirements"].get("digest"),
            })

    eligible = sorted(
        (item for item in items if item["state"] == "eligible"),
        key=lambda item: (item["_rank"], not item["bug"],
                          item["created_at"], item["number"]))
    slots = max(0, max_concurrent - active_admissions)
    selected = eligible[:min(max_dispatch, slots)]
    for item in selected:
        item["state"] = "selected"
        item["reason"] = "selected by priority"
    if len(selected) >= slots:
        for item in eligible[len(selected):]:
            item["state"] = "wip"
            item["reason"] = (f"concurrent admission limit reached "
                              f"({active_admissions}/{max_concurrent} active)")
    for item in items:
        item.pop("_rank")
    decision = {
        "schema": 1,
        "repository": repository,
        "generated_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "active_admissions": active_admissions,
        "max_concurrent_admissions": max_concurrent,
        "selected": [item["number"] for item in selected],
        "items": sorted(items, key=lambda item: item["number"]),
    }
    if max_concurrent_source is not None:
        decision["max_concurrent_source"] = max_concurrent_source
    return decision


def markdown(decision):
    lines = [f"## Central maintenance backlog: {decision['repository']}", ""]
    selected = [item for item in decision["items"] if item["state"] == "selected"]
    lines.append("Selected: " + (", ".join(
        f"#{item['number']} [{item['priority']}] {item['title']}"
        for item in selected) if selected else "nothing eligible"))
    lines.append(f"Work in progress: {decision['active_admissions']}/"
                 f"{decision['max_concurrent_admissions']} active admission(s)"
                 + (f" (limit source: {decision['max_concurrent_source']})"
                    if decision.get("max_concurrent_source") else ""))
    failures = decision.get("admission_errors") or []
    if failures:
        lines.append("Admission failures: " + "; ".join(
            f"#{entry['number']} ({entry['error']})" for entry in failures))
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
