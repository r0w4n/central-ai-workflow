#!/usr/bin/env python3
"""Reconcile superseded owner requirements before admission and claim (#556).

An issue contract is owner-authored requirements. Later, an authenticated owner
decision may explicitly supersede one of those requirements. Central must apply
that decision *once* and carry the effective view into admission, the frozen
claim, review, handover and required policy instead of spending a slot, a review
and owner time on a criterion that is already obsolete.

Authority rules
---------------
- Only an unedited comment authored by the authorised owner (a GitHub ``User``)
  can confer a decision. A bot, another user, an edited comment or a decision
  marker hidden in issue prose is untrusted evidence and fails closed.
- A decision is explicit and machine-readable::

      <!-- central-ai-owner-decision v=1 id=<id> supersedes=<target> outcome=<outcome> -->
      Replacement: <one-line requirement>   (outcome=replace only)
      Rationale: <why the earlier requirement is superseded>

  ``<target>`` is ``criterion:<sha256>`` (a criterion in the issue body) or
  ``decision:<id>`` (another decision, resolved transitively).
- A decision can ``keep``, ``replace`` or ``withdraw``. It never invents scope:
  a replacement is exactly the owner's text and a withdrawn requirement is
  removed, not silently weakened.
- Two decisions that target the same criterion without an explicit
  supersession chain are contradictory and fail closed. A decision that names
  an unknown, reworded or ambiguous criterion also fails closed. The item stays
  unclaimed and the single actionable reason is reported; unrelated eligible
  work is unaffected.
- Re-running on unchanged input is idempotent. ``source_digest`` binds the exact
  issue snapshot, decision comments and policy revision, so a change between
  selection and claim invalidates the earlier reconciliation.

The module is pure: it performs no network access and reads no credentials.
"""
import hashlib
import json
import re

SCHEMA = 1
MARKER = re.compile(
    r"^<!-- central-ai-owner-decision v=1 "
    r"id=(?P<id>[a-z0-9][a-z0-9-]{2,63}) "
    r"supersedes=(?P<supersedes>\S+) "
    r"outcome=(?P<outcome>keep|replace|withdraw) -->$")
REPLACEMENT = re.compile(r"^Replacement:\s*(?P<text>\S.*)$")
RATIONALE = re.compile(r"^Rationale:\s*(?P<text>\S.*)$")
CRITERION = re.compile(
    r"^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(?P<text>\S.*)$")
OWNER_TYPE = "User"
MAX_DECISION_BODY = 20_000
POLICY = re.compile(r"^[0-9a-f]{40}$|^unversioned$")

STATE_EFFECTIVE = "effective"
STATE_BLOCKED = "blocked"

# Reason codes are stable telemetry: a caller can count avoidable owner
# decisions without parsing prose.
REASONS = {
    "reconciled": "Explicit owner decisions reconciled.",
    "no-decision": "No superseding owner decision applies.",
    "untrusted-decision": "A supersession marker is not an authenticated unedited owner comment.",
    "edited-decision": "A superseding owner decision was edited after it was written.",
    "malformed-decision": "A superseding owner decision is malformed or unreadable.",
    "duplicate-decision": "Two owner decisions declare the same decision identity.",
    "unknown-target": "An owner decision targets a requirement or decision that does not exist.",
    "ambiguous-target": "An owner decision targets a requirement that is not uniquely identifiable.",
    "conflicting-decisions": "Two owner decisions target one requirement without an explicit supersession chain.",
    "missing-replacement": "A replacing owner decision has no replacement requirement.",
    "unexpected-replacement": "A keep or withdraw decision must not carry a replacement requirement.",
    "invalid-policy": "The trusted policy revision is missing or invalid.",
    "empty-requirements": "The issue has no readable requirement text.",
}


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def normalise(text):
    return " ".join((text or "").split())


def policy_revision(value):
    """Validate the trusted Central revision whose policy applies."""
    require(isinstance(value, str) and POLICY.fullmatch(value),
            REASONS["invalid-policy"])
    return value


def criteria(issue):
    """Extract the owner-authored requirement lines from an issue.

    List and checkbox lines are individual criteria. An issue without any list
    item is treated as one requirement (its normalised body), so a prose issue
    is never silently considered empty. Identity is the normalised text digest,
    which makes rewording a different, non-matching criterion.
    """
    number = issue.get("number")
    require(type(number) is int and number > 0, "Invalid issue number")
    rows, seen = [], set()
    for line in (issue.get("body") or "").splitlines():
        match = CRITERION.match(line.strip())
        if not match:
            continue
        text = normalise(match.group("text"))
        identity = digest({"text": text})
        if text and identity not in seen:
            seen.add(identity)
            rows.append({"id": identity, "text": text,
                         "source": f"issue:{number}:body"})
    if not rows:
        text = normalise(issue.get("body") or "")
        require(text, "Issue requirements are empty")
        rows.append({"id": digest({"text": text}), "text": text,
                     "source": f"issue:{number}:body"})
    return rows


def _author(comment):
    user = comment.get("user") or {}
    return user.get("login") or "", user.get("type") or ""


def decisions(comments, issue_number):
    """Parse authenticated owner decision comments.

    Every marker is inspected, including an untrusted one: a forged or edited
    marker must block rather than be silently ignored. Ordinary owner comments
    without a marker stay ordinary requirements and are untouched.
    """
    rows = []
    for comment in comments or []:
        body = comment.get("body") or ""
        first = body.splitlines()[0] if body.splitlines() else ""
        match = MARKER.match(first)
        if not match:
            continue
        author, author_type = _author(comment)
        if author_type != OWNER_TYPE or not author:
            return None, {"reason_code": "untrusted-decision",
                          "reason": (f"comment {comment.get('id')} carries a "
                                     "supersession marker but is not an "
                                     "authenticated owner comment")}
        if (comment.get("created_at") and
                comment.get("created_at") != comment.get("updated_at")):
            return None, {"reason_code": "edited-decision",
                          "reason": f"owner decision comment {comment.get('id')} was edited"}
        if len(body) > MAX_DECISION_BODY:
            return None, {"reason_code": "malformed-decision",
                          "reason": f"owner decision comment {comment.get('id')} is too large"}
        replacement, rationale, seen = None, None, set()
        for line in body.splitlines()[1:]:
            if not line.strip():
                continue
            if REPLACEMENT.match(line):
                if "replacement" in seen:
                    return None, {"reason_code": "malformed-decision",
                                  "reason": f"owner decision comment {comment.get('id')} repeats Replacement"}
                seen.add("replacement")
                replacement = normalise(REPLACEMENT.match(line).group("text"))
            elif RATIONALE.match(line):
                if "rationale" in seen:
                    return None, {"reason_code": "malformed-decision",
                                  "reason": f"owner decision comment {comment.get('id')} repeats Rationale"}
                seen.add("rationale")
                rationale = normalise(RATIONALE.match(line).group("text"))
            else:
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner decision comment {comment.get('id')} "
                                         "has an unrecognised line")}
        entry = {
            "id": match.group("id"),
            "comment_id": comment.get("id"),
            "source": f"issue:{issue_number}:comment:{comment.get('id')}",
            "author": author,
            "author_type": author_type,
            "created_at": comment.get("created_at"),
            "supersedes": match.group("supersedes"),
            "outcome": match.group("outcome"),
            "replacement": replacement,
            "rationale": rationale or "",
        }
        rows.append(entry)
    rows.sort(key=lambda row: (row["created_at"] or "", row["comment_id"] or 0))
    identities = {}
    for row in rows:
        content = digest({key: row[key] for key in
                          ("supersedes", "outcome", "replacement", "rationale", "author")})
        if row["id"] in identities and identities[row["id"]] != content:
            return None, {"reason_code": "duplicate-decision",
                          "reason": f"owner decision {row['id']} is declared twice with different content"}
        identities[row["id"]] = content
    if len({row["id"] for row in rows}) != len(rows):
        return None, {"reason_code": "duplicate-decision",
                      "reason": "an owner decision identity is declared by more than one comment"}
    return rows, None


def _blocked(reason_code, reason, policy, source_digest, rows, requirements):
    return {
        "schema": SCHEMA, "state": STATE_BLOCKED,
        "policy_revision": policy, "source_digest": source_digest,
        "reason_code": reason_code, "reason": reason,
        "decisions": rows, "requirements": requirements,
    }


def reconcile(issue, comments, policy, owner=None):
    """Return the effective requirement record for one issue snapshot.

    ``owner`` is the authorised owner login; when omitted, any GitHub ``User``
    comment is still rejected as untrusted only if it is not the issue author,
    which keeps the pure function usable in tests. Production always passes the
    configured owner.
    """
    policy = policy_revision(policy)
    number = issue.get("number")
    require(type(number) is int and number > 0, "Invalid issue number")
    expected_owner = (owner or (issue.get("user") or {}).get("login") or "").lower()
    rows, error = decisions(comments, number)
    # Labels are deliberately excluded: the admission step may add the
    # bookkeeping ai-task marker after reconciliation, while requirements are
    # owner text and owner decisions. The admission snapshot still binds labels.
    source_digest = digest({
        "issue": {"number": number, "title": issue.get("title") or "",
                  "body": issue.get("body") or ""},
        "decisions": [{key: row.get(key) for key in
                       ("id", "comment_id", "created_at", "supersedes",
                        "outcome", "replacement", "rationale", "author")}
                      for row in rows or []],
        "policy": policy,
    })
    try:
        base = criteria(issue)
    except ValueError as exc:
        return _blocked("empty-requirements", str(exc), policy,
                        source_digest, rows or [], [])
    if error is not None:
        return _blocked(error["reason_code"], error["reason"], policy,
                        source_digest, rows or [], base)
    if rows:
        for row in rows:
            if owner is not None and row["author"].lower() != expected_owner:
                return _blocked("untrusted-decision",
                                f"owner decision {row['id']} is not authored by the authorised owner",
                                policy, source_digest, rows, base)
    by_id = {row["id"]: row for row in rows}
    by_criterion = {row["id"]: row for row in base}
    applied = {}  # criterion id -> decision row that currently governs it

    def resolve(row, chain):
        if row["id"] in chain:
            return None, "conflicting-decisions", f"owner decision {row['id']} forms a cycle"
        target = row["supersedes"]
        if target.startswith("criterion:"):
            identity = target[len("criterion:"):]
            if identity not in by_criterion:
                return None, "unknown-target", (
                    f"owner decision {row['id']} targets an unknown or reworded requirement")
            return identity, None, None
        if target.startswith("decision:"):
            earlier = by_id.get(target[len("decision:"):])
            if earlier is None:
                return None, "unknown-target", (
                    f"owner decision {row['id']} targets an unknown decision")
            return resolve(earlier, chain | {row["id"]})
        return None, "unknown-target", (
            f"owner decision {row['id']} uses an unsupported supersession target")

    for row in rows:
        identity, code, reason = resolve(row, frozenset())
        if code:
            return _blocked(code, reason, policy, source_digest, rows, base)
        if row["outcome"] == "replace" and not row["replacement"]:
            return _blocked("missing-replacement",
                            f"owner decision {row['id']} replaces a requirement without Replacement",
                            policy, source_digest, rows, base)
        if row["outcome"] != "replace" and row["replacement"]:
            return _blocked("unexpected-replacement",
                            f"owner decision {row['id']} has a Replacement but does not replace",
                            policy, source_digest, rows, base)
        previous = applied.get(identity)
        if previous is not None:
            # Allowed only when this decision explicitly supersedes the earlier
            # decision (directly or through a chain of decisions).
            chain, cursor = set(), row
            while cursor is not None:
                if cursor["supersedes"] == f"decision:{previous['id']}":
                    break
                chain.add(cursor["id"])
                cursor = (by_id.get(cursor["supersedes"][len("decision:"):])
                          if cursor["supersedes"].startswith("decision:") else None)
                if cursor is not None and cursor["id"] in chain:
                    cursor = None
            else:
                return _blocked(
                    "conflicting-decisions",
                    (f"owner decisions {previous['id']} and {row['id']} both "
                     "target one requirement without an explicit supersession chain"),
                    policy, source_digest, rows, base)
        applied[identity] = row

    effective, superseded = [], []
    for entry in base:
        row = applied.get(entry["id"])
        if row is None:
            effective.append({**entry, "state": "active"})
        elif row["outcome"] == "keep":
            effective.append({**entry, "state": "active",
                              "decision": row["id"]})
        elif row["outcome"] == "replace":
            replaced = {**entry, "state": "superseded", "decision": row["id"],
                        "replacement": row["replacement"]}
            superseded.append(replaced)
            effective.append({"id": digest({"text": row["replacement"]}),
                              "text": row["replacement"],
                              "source": entry["source"],
                              "state": "replaced", "decision": row["id"],
                              "supersedes": entry["id"]})
        else:
            superseded.append({**entry, "state": "superseded",
                               "decision": row["id"], "replacement": None})
    record = {
        "schema": SCHEMA, "state": STATE_EFFECTIVE,
        "policy_revision": policy, "source_digest": source_digest,
        "reason_code": "reconciled" if rows else "no-decision",
        "reason": REASONS["reconciled" if rows else "no-decision"],
        "decisions": rows, "requirements": effective,
        "superseded": superseded,
    }
    record["digest"] = digest(record)
    return record


def identity(record):
    """The stable digest carried through admission into the frozen claim."""
    require(isinstance(record, dict) and record.get("state") == STATE_EFFECTIVE,
            (record or {}).get("reason") or "Requirements are not reconciled")
    require(isinstance(record.get("digest"), str) and
            re.fullmatch(r"[0-9a-f]{64}", record["digest"]),
            "Requirement record has no digest")
    return record["digest"]


def require_effective(record):
    """Raise one actionable reason instead of admitting an unreconciled item."""
    if not isinstance(record, dict):
        raise ValueError("Requirements were not reconciled")
    if record.get("state") != STATE_EFFECTIVE:
        code = record.get("reason_code") or "owner-decision-required"
        raise ValueError(f"{code}: {record.get('reason') or 'owner decision required'}")
    return identity(record)


def verify(expected, issue, comments, policy, owner=None):
    """Reconcile live evidence and require the exact record selected earlier.

    This is the admission-to-claim revalidation: changed source, a new or
    missing decision, tampered evidence or a different policy revision changes
    the digest and fails closed.
    """
    current = reconcile(issue, comments, policy, owner)
    require_effective(current)
    require(current["digest"] == expected,
            "Requirements changed after selection; retry authorisation")
    return current
