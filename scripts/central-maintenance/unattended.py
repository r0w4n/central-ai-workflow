#!/usr/bin/env python3
"""Read-only evaluator for consecutive unattended deliveries (#624).

It does not schedule, dispatch or prove autonomy. It reads two inputs and
returns an auditable count:

``eligibility`` - the independent ledger, one row per issue::

    {"repository": "r0w4n/Rudiment", "issue": 612,
     "eligible_at": "2026-12-20T09:00:00Z",      # first eligibility
     "admitted_at": "2026-12-20T09:05:00Z",      # separately recorded, may be null
     "exclusion": null | {"reason": "drill", "declared": true}}

``deliveries`` - one row per delivery attempt (retries share an identity)::

    {"repository": "r0w4n/Rudiment", "issue": 612, "pr": 700, "run": 123,
     "sha": "…40 hex…", "merged_at": "…", "merged_by": "central-ai-publisher[bot]",
     "native_merge": true, "verified_outcome": true,
     "evidence_current": true, "actor_known": true,
     "release_required": false, "release_evidence": null,
     "interventions": [{"kind": "manual-rerun", "at": "…"}]}

Rules (each maps to an acceptance criterion in #624):

* The cohort is frozen from eligibility rows, ordered by first eligibility,
  then repository and issue number. Merge order never reorders it.
* Admission is recorded separately. A missing admission, a delivery before
  admission, a missing delivery, unknown attribution or conflicting duplicate
  records are *unresolved* gaps; they cannot be certified across.
* Certification requires independent current evidence, a native merge, a
  consumer-defined verified outcome and applicable release evidence, with no
  routine supervisory intervention. A product-intent note is not an
  intervention.
* Exclusions apply only to predeclared reasons (drill, protected decision,
  product hold) and are reported; they are not silently skipped.
* A bot merge after owner action is an owner action, not autonomy.
* A resolved failure resets the count; a fresh consecutive ten can qualify.
"""
import json
import sys

REQUIRED = 10
EXCLUSION_REASONS = ("drill", "protected-decision", "product-hold")
# Interventions that break the streak because they rescued the delivery.
# Product intent and initial prioritisation are deliberately not interventions.
NON_BREAKING = ("product-intent", "prioritisation")


def _identity(delivery):
    return f"{delivery.get('repository')}#{delivery.get('pr')}"


def _duplicate(deliveries):
    """Deduplicate retries by delivery identity, refusing conflicting copies."""
    chosen, conflicts = {}, []
    for row in deliveries:
        key = _identity(row)
        if key not in chosen:
            chosen[key] = row
        elif {k: v for k, v in chosen[key].items() if k != "run"} != \
                {k: v for k, v in row.items() if k != "run"}:
            conflicts.append(key)
    return chosen, sorted(set(conflicts))


def _intervention(delivery):
    for item in delivery.get("interventions") or []:
        kind = (item or {}).get("kind") or ""
        if kind not in NON_BREAKING:
            return kind or "unknown-intervention"
    return None


def _judge(delivery, owner, admission):
    """Return (qualified, reason, unresolved) for one delivery."""
    if delivery.get("merged_at") is None:
        return False, "delivery not merged", True
    if not delivery.get("actor_known", False):
        return False, "unknown attribution", True
    if (delivery.get("merged_by") or "").lower() == (owner or "").lower():
        return False, "owner merge", False
    if not delivery.get("merged_by"):
        return False, "unknown merge actor", True
    if not delivery.get("native_merge", False):
        return False, "not a native merge", False
    if not delivery.get("evidence_current", False):
        return False, "evidence is not current", False
    if not delivery.get("verified_outcome", False):
        return False, "verified outcome missing", False
    if delivery.get("release_required") and not delivery.get("release_evidence"):
        return False, "release evidence missing", False
    kind = _intervention(delivery)
    if kind:
        return False, f"supervisory intervention: {kind}", False
    if admission is None:
        return False, "missing admission", True
    if delivery.get("merged_at") < admission:
        return False, "delivered before admission", True
    return True, None, False


def evaluate(eligibility, deliveries, owner="r0w4n", required=REQUIRED):
    """Return the auditable consecutive count for the frozen cohort."""
    rows = [row for row in eligibility or [] if isinstance(row, dict)]
    if any(not row.get("eligible_at") for row in rows):
        return {"state": "incomplete-eligibility-history", "certified": False,
                "consecutive": 0, "runs": [], "excluded": [],
                "first_disqualifier": None}
    excluded = []
    cohort = []
    for row in rows:
        exclusion = row.get("exclusion")
        if exclusion:
            reason = exclusion.get("reason")
            if reason not in EXCLUSION_REASONS or not exclusion.get("declared"):
                return {"state": "undeclared-exclusion", "certified": False,
                        "consecutive": 0, "runs": [], "excluded": [],
                        "first_disqualifier": None}
            excluded.append({"repository": row.get("repository"),
                             "issue": row.get("issue"), "reason": reason})
            continue
        cohort.append(row)
    cohort.sort(key=lambda row: (row["eligible_at"], row.get("repository") or "",
                                 row.get("issue") or 0))
    eligible_keys = {(row.get("repository"), row.get("issue")) for row in cohort}
    by_issue = {}
    for delivery in deliveries or []:
        key = (delivery.get("repository"), delivery.get("issue"))
        if key not in eligible_keys:
            return {"state": "delivery-without-eligibility", "certified": False,
                    "consecutive": 0, "runs": [], "excluded": excluded,
                    "first_disqualifier": {"repository": key[0], "issue": key[1],
                                           "reason": "no eligibility row",
                                           "unresolved": True}}
        by_issue.setdefault(key, []).append(delivery)
    _, conflicts = _duplicate([d for rows_ in by_issue.values() for d in rows_])

    runs, disqualifiers, current = [], [], 0
    for row in cohort:
        key = (row.get("repository"), row.get("issue"))
        candidates = by_issue.get(key) or []
        if any(_identity(c) in conflicts for c in candidates):
            qualified, reason, unresolved = False, "conflicting duplicate records", True
        elif not candidates:
            qualified, reason, unresolved = False, "no delivery recorded", True
        else:
            chosen, _ = _duplicate(candidates)
            delivery = chosen[_identity(candidates[0])]
            qualified, reason, unresolved = _judge(delivery, owner, row.get("admitted_at"))
        if qualified:
            current += 1
            continue
        if current:
            runs.append(current)
        current = 0
        disqualifiers.append({"repository": key[0], "issue": key[1],
                              "reason": reason, "unresolved": unresolved})
    if current:
        runs.append(current)
    last = runs[-1] if runs else 0
    blocked = any(item["unresolved"] for item in disqualifiers)
    certified = last >= required and not blocked
    return {"state": "certified" if certified else "not-certified",
            "certified": certified, "consecutive": last, "runs": runs,
            "excluded": excluded,
            "first_disqualifier": disqualifiers[0] if disqualifiers else None}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2:
        raise SystemExit("usage: unattended.py ELIGIBILITY.json DELIVERIES.json")
    eligibility = json.loads(open(argv[0], encoding="utf-8").read())
    deliveries = json.loads(open(argv[1], encoding="utf-8").read())
    result = evaluate(eligibility, deliveries)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["certified"] else 1


if __name__ == "__main__":
    sys.exit(main())
