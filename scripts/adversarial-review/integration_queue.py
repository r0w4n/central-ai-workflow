#!/usr/bin/env python3
"""Deterministic integration-slot reservation for Central delivery.

One reservation exists per repository/default branch. The durable state is an
append-only sequence of trusted pull-request comments, so a lost event, a
restart or two competing recovery paths reconstruct the same owner. This module
is pure policy: it performs no network access and executes no pull-request code.

The reservation orders *final integration* only. Implementation, initial
validation, branch maintenance and independent review of other pull requests
continue in parallel; a held pull request keeps that work but cannot take or
block the slot.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone

SHA = r"[0-9a-f]{40}"
NUM = r"[1-9][0-9]*"
PRIORITIES = ("P0", "P1", "P2", "P3")
DEFAULT_PRIORITY = "P2"
# A reservation that published no event and showed no live worker for this
# window is treated as an interrupted attempt, not as permanent ownership. The
# window is measured from the latest reservation event, so renewing at a
# confirmed integration transition extends it, and a caller-reported live owner
# is never expired. This keeps a healthy long integration from losing its slot.
RESERVATION_TTL = timedelta(hours=1)
# How long a live owner may run without a renewal event before one is due.
RENEWAL_INTERVAL = RESERVATION_TTL / 2
# Waiting age promotes one priority level per window. A lower-priority PR is
# never starved, but a fresh P0 is not overtaken immediately.
STARVATION_WINDOW = timedelta(hours=6)
REASONS = re.compile(r"[a-z][a-z-]*")
MARKER = re.compile(
    rf"<!-- central-ai-integration-reservation pr=({NUM}) head=({SHA}) base=({SHA}) "
    rf"priority=(P[0-3]) epoch=({NUM}) state=(reserved|released)(?: reason=({REASONS.pattern}))? -->")
PRIORITY_LABEL = re.compile(r"^(?:priority:\s*)?(p[0-3])$", re.I)


def parse_priority(labels):
    """Highest P0-P3 marker from ordinary GitHub labels, default P2."""
    names = [label.get("name") if isinstance(label, dict) else label for label in labels or []]
    found = [match[1].upper() for name in names if isinstance(name, str)
             and (match := PRIORITY_LABEL.fullmatch(name.strip()))]
    return min(found, key=PRIORITIES.index) if found else DEFAULT_PRIORITY


def parse_marker(body):
    """Parse one durable reservation event, or None for an ordinary comment."""
    match = MARKER.fullmatch((body or "").split("\n", 1)[0])
    if not match:
        return None
    return {"pr": int(match[1]), "head": match[2], "base": match[3],
            "priority": match[4], "epoch": int(match[5]), "state": match[6],
            "reason": match[7]}


def marker(pr, head, base, priority, epoch, state="reserved", reason=None):
    """The exact durable comment line; callers must post it as a trusted bot."""
    if not (isinstance(pr, int) and re.fullmatch(NUM, str(pr))
            and re.fullmatch(SHA, head or "") and re.fullmatch(SHA, base or "")
            and priority in PRIORITIES and isinstance(epoch, int) and epoch > 0
            and state in ("reserved", "released")
            and (reason is None or REASONS.fullmatch(reason))):
        raise ValueError("Invalid integration reservation marker")
    return (f"<!-- central-ai-integration-reservation pr={pr} head={head} base={base} "
            f"priority={priority} epoch={epoch} state={state}"
            + (f" reason={reason}" if reason else "") + " -->")


def events(comments):
    """Trusted reservation events in durable publication order.

    ``comments`` must already be filtered to the automation App/bot identity by
    the caller (the same trusted-comment boundary as other Central markers).
    """
    rows = []
    for comment in comments or []:
        parsed = parse_marker(comment.get("body"))
        if parsed is None:
            continue
        rows.append({**parsed, "id": comment.get("id") or 0,
                     "created_at": comment.get("created_at")})
    return rows


def event_key(row):
    return int(row["epoch"]), int(row.get("id") or 0)


def current_reservation(rows):
    """Latest effective reservation; releases only close their own episode."""
    owner = None
    for row in sorted(rows, key=event_key):
        if row["state"] == "reserved":
            if owner is None or event_key(row) > event_key(owner):
                owner = row
        elif owner and row["pr"] == owner["pr"] and row["epoch"] >= owner["epoch"]:
            owner = None
    return owner


def stamp(value, default=None):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return default


def waiting_since(candidate):
    return stamp(candidate.get("waiting_since") or candidate.get("created_at")
                 or candidate.get("updated_at"))


def effective_rank(priority, waited):
    """Age promotes one level per window; P0 stays P0."""
    rank = PRIORITIES.index(priority if priority in PRIORITIES else DEFAULT_PRIORITY)
    promoted = max(0, int(waited.total_seconds() // STARVATION_WINDOW.total_seconds()))
    return max(0, rank - promoted)


def order_key(candidate, now):
    since = waiting_since(candidate)
    waited = now - since if since else timedelta(0)
    priority = candidate.get("priority") or DEFAULT_PRIORITY
    # Missing timestamps sort last rather than inventing an age.
    return (effective_rank(priority, waited) if since else len(PRIORITIES),
            since or datetime.max.replace(tzinfo=timezone.utc),
            int(candidate["number"]))


def ineligible_reason(candidate, base=None):
    """Why a pull request cannot take the slot; None when it may."""
    if candidate.get("state") != "open" or candidate.get("merged") is True:
        return "merged-or-closed"
    if candidate.get("draft") is True:
        return "draft"
    if base is not None and candidate.get("base_ref") not in (None, base):
        return "wrong-base"
    if candidate.get("held") is True:
        return "owner-hold"
    if candidate.get("human_veto") is True:
        return "human-veto"
    if candidate.get("blocked") is True:
        return "blocked"
    if candidate.get("mergeable") is False and candidate.get("mergeable_state") == "dirty":
        return "conflict"
    return None


def owner_last_seen(owner, rows=()):
    """Latest durable event time for the owning episode.

    A renewal republishes the same reserved marker with the same epoch, so its
    newer comment timestamp extends the reservation instead of being ignored.
    """
    seen = [stamp(row.get("created_at")) for row in rows
            if row.get("pr") == owner["pr"] and row.get("epoch") == owner["epoch"]
            and row.get("state") == "reserved"]
    fallback = stamp(owner.get("created_at"))
    if fallback:
        seen.append(fallback)
    seen = [value for value in seen if value]
    return max(seen) if seen else None


def renewal(owner):
    """Same-epoch marker to republish at a confirmed integration transition."""
    return marker(owner["pr"], owner["head"], owner["base"], owner["priority"],
                  owner["epoch"])


def owner_release_reason(owner, candidate, now, rows=()):
    """Release/advance reasons for an existing reservation, or None to keep."""
    last_seen = owner_last_seen(owner, rows)
    live = bool(candidate and candidate.get("integration_live"))
    if not live and last_seen and now - last_seen > RESERVATION_TTL:
        return "expired"
    if candidate is None:
        return "missing"
    if (candidate.get("head") != owner["head"]
            or candidate.get("base") != owner["base"]
            or (candidate.get("base_tip") is not None
                and candidate["base_tip"] != owner["base"])):
        return "changed-snapshot"
    return ineligible_reason(candidate)


def decide(candidates, comments, now=None, base=None):
    """Return the one deterministic integration decision.

    ``reserve`` carries the marker to publish; ``release`` closes a stale
    episode first. ``keep`` reuses the existing owner. ``wait`` means no
    eligible pull request exists and nothing should hold a runner.
    """
    now = stamp(now, datetime.now(timezone.utc))
    rows = comments if comments and isinstance(comments[0], dict) and "epoch" in comments[0] \
        else events(comments)
    by_number = {int(c["number"]): c for c in candidates or []}
    owner = current_reservation(rows)
    release = None
    if owner:
        candidate = by_number.get(owner["pr"])
        reason = owner_release_reason(owner, candidate, now, rows)
        if reason is None:
            seen = owner_last_seen(owner, rows)
            renew = None
            if (candidate and candidate.get("integration_live")
                    and seen and now - seen >= RENEWAL_INTERVAL):
                renew = renewal(owner)
            return {"action": "keep", "owner": owner["pr"], "epoch": owner["epoch"],
                    "priority": owner["priority"], "marker": None, "release": None,
                    "renew": renew, "reason": "owner-current"}
        release = marker(owner["pr"], owner["head"], owner["base"], owner["priority"],
                         owner["epoch"], "released", reason)
        owner = None

    ranked = sorted((c for c in candidates or []
                     if ineligible_reason(c, base) is None and not c.get("active_writer")),
                    key=lambda c: order_key(c, now))
    if not ranked:
        return {"action": "wait", "owner": None, "epoch": None, "priority": None,
                "marker": None, "release": release, "renew": None,
                "reason": "no-eligible-pr"}
    selected = ranked[0]
    epoch = max((int(r["epoch"]) for r in rows), default=0) + 1
    priority = selected.get("priority") or DEFAULT_PRIORITY
    return {"action": "reserve", "owner": int(selected["number"]), "epoch": epoch,
            "priority": priority,
            "marker": marker(int(selected["number"]), selected["head"], selected["base"],
                             priority, epoch),
            "release": release, "renew": None, "reason": "selected"}


def cli(stdin, stdout):
    """Read one JSON document and emit one decision; no GitHub access."""
    document = json.load(stdin)
    result = decide(document.get("candidates") or [], document.get("comments") or [],
                    now=document.get("now"), base=document.get("base"))
    json.dump(result, stdout, sort_keys=True)
    stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.stdin, sys.stdout))
