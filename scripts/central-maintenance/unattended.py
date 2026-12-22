#!/usr/bin/env python3
"""Read-only evaluator for consecutive unattended deliveries (#624).

It does not schedule, dispatch or prove autonomy. It reads two inputs and
returns an auditable result.

``eligibility`` - the independent ledger, one row per issue::

    {"repository": "r0w4n/Rudiment", "issue": 612,
     "eligible_at": "2026-12-20T09:00:00Z",      # first eligibility
     "admitted_at": "2026-12-20T09:05:00Z",      # separately recorded, may be null
     "exclusion": null | {"reason": "drill", "declared": true}}

``deliveries`` - one row per delivery attempt; retries of one PR share the
identity ``repository#pr``::

    {"repository": "r0w4n/Rudiment", "issue": 612, "pr": 700, "run": 123,
     "sha": "…40 hex…", "merged_at": "…", "merged_by": "central-ai-publisher[bot]",
     "native_merge": true, "verified_outcome": true,
     "evidence_current": true, "actor_known": true,
     "release_required": false, "release_evidence": null,   # status string/dict
                                                           # in the completed set
     "interventions": [{"kind": "manual-rerun", "at": "…"}]}

Rules (each maps to an acceptance criterion in #624):

* The cohort is frozen from eligibility rows, ordered by first eligibility,
  then repository and issue number. Merge order never reorders it.
* Admission is recorded separately. A missing admission, a delivery before
  admission, a missing delivery, unknown attribution, an unparseable timestamp
  or conflicting records are *unresolved* gaps; they cannot be certified
  across.
* Certification requires independent current evidence, a native merge, a
  consumer-defined verified outcome and applicable release evidence, with no
  routine supervisory intervention. A product-intent note is not an
  intervention.
* Exclusions apply only to predeclared reasons (drill, protected decision,
  product hold); they are reported and their deliveries are not misread as
  unknown issues.
* A bot merge after owner action is an owner action, not autonomy.
* A resolved failure resets the count; a fresh consecutive ten can qualify.

This is deterministic fixture engineering. Live commissioning is separate.
"""
import json
import sys
from datetime import datetime, timezone

REQUIRED = 10
EXCLUSION_REASONS = ("drill", "protected-decision", "product-hold")
# Product intent and initial prioritisation are not delivery interventions.
NON_BREAKING = ("product-intent", "prioritisation")
RELEASE_OK = ("success", "succeeded", "verified", "deployed", "released", "complete", "completed")


def _time(value):
    """Parse one ISO timestamp to an aware UTC datetime, or None if invalid."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _identity(delivery):
    return f"{delivery.get('repository')}#{delivery.get('pr')}"


def _release_ok(value):
    """Only an explicit completed release status counts; unknown is pending."""
    status = value.get("status") if isinstance(value, dict) else value
    return isinstance(status, str) and status.strip().lower() in RELEASE_OK


def _resolve(records):
    """One terminal record per issue, or (None, reason) when it is ambiguous.

    Retries share an identity: an unmerged attempt followed by a merged one is
    one delivery, not a conflict. Two different identities with terminal
    records, or two conflicting terminal records for one identity, are real
    ambiguity and must never be resolved by input order.
    """
    if not records:
        return None, None
    by_identity = {}
    for row in records:
        by_identity.setdefault(_identity(row), []).append(row)
    terminal = {}
    for identity, rows in by_identity.items():
        merged = [row for row in rows if row.get("merged_at") is not None]
        distinct = {json.dumps({k: v for k, v in row.items() if k != "run"}, sort_keys=True)
                    for row in merged}
        if len(distinct) > 1:
            return None, f"conflicting duplicate records for {identity}"
        terminal[identity] = merged[0] if merged else rows[-1]
    if len(terminal) > 1:
        # Retries share one identity. A second PR for the same issue is
        # ambiguity (reopen, replacement or a discarded rescue) and is never
        # discarded by input order, merged or not.
        return None, "multiple delivery identities for one issue"
    identity = next(iter(terminal))
    return terminal[identity], None


def _intervention(delivery):
    for item in delivery.get("interventions") or []:
        kind = (item or {}).get("kind") or ""
        if kind not in NON_BREAKING:
            return kind or "unknown-intervention"
    return None


def _judge(delivery, owner, admission):
    """Return (qualified, reason, unresolved) for one resolved delivery."""
    merged = _time(delivery.get("merged_at"))
    if merged is None:
        return False, "delivery not merged or invalid timestamp", True
    if not delivery.get("actor_known", False):
        return False, "unknown attribution", True
    actor = (delivery.get("merged_by") or "").strip().lower()
    if not actor:
        return False, "unknown merge actor", True
    if actor == (owner or "").strip().lower():
        return False, "owner merge", False
    if not delivery.get("native_merge", False):
        return False, "not a native merge", False
    if not delivery.get("evidence_current", False):
        return False, "evidence is not current", False
    if not delivery.get("verified_outcome", False):
        return False, "verified outcome missing", False
    if delivery.get("release_required") and not _release_ok(delivery.get("release_evidence")):
        return False, "release evidence missing or pending", False
    kind = _intervention(delivery)
    if kind:
        return False, f"supervisory intervention: {kind}", False
    if admission is None:
        return False, "missing admission", True
    if merged < admission:
        return False, "delivered before admission", True
    return True, None, False


def _normalise_eligibility(rows):
    """Parse, validate and deduplicate eligibility rows."""
    normalised = {}
    for row in rows or []:
        if not isinstance(row, dict):
            return None, "malformed-eligibility-row"
        eligible_at = _time(row.get("eligible_at"))
        if eligible_at is None:
            return None, "incomplete-eligibility-history"
        key = (row.get("repository"), row.get("issue"))
        if not key[0] or type(key[1]) is not int:
            return None, "malformed-eligibility-row"
        admitted = row.get("admitted_at")
        if admitted is not None and _time(admitted) is None:
            return None, "malformed-admission-timestamp"
        entry = {"repository": key[0], "issue": key[1], "eligible_at": eligible_at,
                 "admitted_at": _time(admitted), "exclusion": row.get("exclusion")}
        if key in normalised:
            if normalised[key] != entry:
                return None, "conflicting-eligibility-rows"
            continue
        normalised[key] = entry
    return list(normalised.values()), None


def from_drill(record, repository, issue):
    """Map one #520 drill evidence record onto a delivery row, conservatively.

    #520 records carry a candidate SHA, a head binding and a disposition; they
    do not carry a native merge. Only fields that exist are copied, so a drill
    can never certify as an unattended delivery unless the record genuinely
    proves a merge.
    """
    record = record or {}
    return {"repository": repository, "issue": issue,
            "pr": record.get("pr") or 0, "run": record.get("run") or 0,
            "sha": record.get("candidate_sha") or record.get("head_sha"),
            "merged_at": record.get("merged_at"),
            "merged_by": record.get("merged_by"),
            "native_merge": bool(record.get("native_merge", False)),
            "verified_outcome": record.get("status") == "passed",
            "evidence_current": bool(record.get("head_bound", False)),
            "actor_known": bool(record.get("merged_by")),
            "release_required": bool(record.get("release_required", False)),
            "release_evidence": record.get("release_evidence"),
            "interventions": []}


def evaluate(eligibility, deliveries, owner="r0w4n", required=REQUIRED):
    """Return the auditable consecutive count for the frozen cohort."""
    rows, problem = _normalise_eligibility(eligibility)
    if rows is None:
        return {"state": problem, "certified": False, "consecutive": 0,
                "runs": [], "streak": [], "excluded": [], "first_disqualifier": None}
    excluded, cohort = [], []
    for row in rows:
        exclusion = row.get("exclusion")
        if exclusion is not None:
            if not isinstance(exclusion, dict):
                return {"state": "undeclared-exclusion", "certified": False,
                        "consecutive": 0, "runs": [], "streak": [], "excluded": [],
                        "first_disqualifier": None}
            reason = exclusion.get("reason")
            if reason not in EXCLUSION_REASONS or not exclusion.get("declared"):
                return {"state": "undeclared-exclusion", "certified": False,
                        "consecutive": 0, "runs": [], "streak": [], "excluded": [],
                        "first_disqualifier": None}
            excluded.append({"repository": row["repository"], "issue": row["issue"],
                             "reason": reason})
            continue
        cohort.append(row)
    cohort.sort(key=lambda row: (row["eligible_at"], row["repository"], row["issue"]))
    excluded_keys = {(item["repository"], item["issue"]) for item in excluded}
    by_issue = {}
    for delivery in deliveries or []:
        key = (delivery.get("repository"), delivery.get("issue"))
        if key in excluded_keys:
            continue
        if key not in {(row["repository"], row["issue"]) for row in cohort}:
            return {"state": "delivery-without-eligibility", "certified": False,
                    "consecutive": 0, "runs": [], "streak": [], "excluded": excluded,
                    "first_disqualifier": {"repository": key[0], "issue": key[1],
                                           "reason": "no eligibility row",
                                           "unresolved": True}}
        by_issue.setdefault(key, []).append(delivery)
    identity_issue = {}
    for key, rows in by_issue.items():
        for row in rows:
            identity = _identity(row)
            if identity in identity_issue and identity_issue[identity] != key:
                return {"state": "delivery-identity-reused", "certified": False,
                        "consecutive": 0, "runs": [], "streak": [], "excluded": excluded,
                        "first_disqualifier": {"repository": key[0], "issue": key[1],
                                               "reason": "delivery identity reused across issues",
                                               "unresolved": True}}
            identity_issue[identity] = key

    runs, disqualifiers, members = [], [], []
    for index, row in enumerate(cohort):
        key = (row["repository"], row["issue"])
        record, ambiguity = _resolve(by_issue.get(key) or [])
        if ambiguity:
            qualified, reason, unresolved = False, ambiguity, True
        elif record is None:
            qualified, reason, unresolved = False, "no delivery recorded", True
        else:
            qualified, reason, unresolved = _judge(record, owner, row["admitted_at"])
        if qualified:
            members.append({"repository": key[0], "issue": key[1],
                            "pr": record.get("pr"), "run": record.get("run"),
                            "sha": record.get("sha"),
                            "release_evidence": record.get("release_evidence")})
            continue
        if members:
            runs.append({"length": len(members), "members": members})
        members = []
        disqualifiers.append({"repository": key[0], "issue": key[1],
                              "reason": reason, "unresolved": unresolved,
                              "index": index})
    if members:
        runs.append({"length": len(members), "members": members})
    last = runs[-1] if runs else {"length": 0, "members": []}
    last_end = (cohort.index(next(row for row in cohort
                                  if row["repository"] == last["members"][0]["repository"]
                                  and row["issue"] == last["members"][0]["issue"]))
                + last["length"] - 1) if last["members"] else -1
    blocked = any(item["unresolved"] for item in disqualifiers
                  if item["index"] <= last_end)
    certified = last["length"] >= required and not blocked
    return {"state": "certified" if certified else "not-certified",
            "certified": certified, "consecutive": last["length"],
            "runs": [run["length"] for run in runs],
            "run_details": runs, "streak": last["members"],
            "excluded": excluded,
            "first_disqualifier": disqualifiers[0] if disqualifiers else None}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2:
        raise SystemExit("usage: unattended.py ELIGIBILITY.json DELIVERIES.json")
    with open(argv[0], encoding="utf-8") as handle:
        eligibility = json.load(handle)
    with open(argv[1], encoding="utf-8") as handle:
        deliveries = json.load(handle)
    result = evaluate(eligibility, deliveries)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["certified"] else 1


if __name__ == "__main__":
    sys.exit(main())
