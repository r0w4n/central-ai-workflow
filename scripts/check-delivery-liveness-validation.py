#!/usr/bin/env python3
"""Validate the hosted operational-validation record for delivery liveness.

The record lives in ``docs/delivery-liveness-validation.md`` as one embedded
JSON document. It is evidence bookkeeping, not a workflow input: this check
keeps the six required hosted scenarios present and prevents a scenario (or the
#239 capability) from being reported as complete without the exact run, head,
base and obligation state that the acceptance criteria require.

Nothing here proves a hosted result. It only rejects an unsupported claim.
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

SCHEMA = 1
ISSUE = 341
PARENT = 239
STATUSES = ("passed", "partial", "blocked", "not-run", "failed")
REQUIRED_SCENARIOS = (
    "stranded-admitted-issue",
    "lost-dispatch",
    "restart-interruption",
    "event-driven-wakeup",
    "five-minute-cadence",
    "independent-observation",
)
SCENARIO_FIELDS = {
    "id", "title", "status", "required_evidence", "before", "after", "evidence",
    "blocked_by", "limitations", "next_action", "reported_outcome",
}
EVIDENCE_FIELDS = {
    "url", "run_id", "head", "base", "role", "event", "conclusion", "note",
    "source_run_id", "source_completed_at", "started_at", "wakeup_delay_seconds",
}
# A wake-up delay is only meaningful with the source run, its completion time
# and the wake-up start. All four are recorded together or not at all.
WAKEUP_FIELDS = ("source_run_id", "source_completed_at", "started_at",
                 "wakeup_delay_seconds")
ROLES = ("recovery", "observer", "alert", "schedule", "wakeup")
# Outcome vocabulary documented in docs/delivery-liveness-validation.md. A
# detail suffix (``name:detail``) is allowed, for example ``durable:issue-341``.
OUTCOMES = ("dispatched-verified", "dispatched-unverified", "terminal", "durable")
SHA = re.compile(r"^[0-9a-f]{40}$")
GITHUB_URL = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:[/?#][^\s]*)?$")
START = "<!-- delivery-liveness-validation:start -->"
END = "<!-- delivery-liveness-validation:end -->"


def text(value):
    return isinstance(value, str) and bool(value.strip())


def strings(value, allow_empty=False):
    return (isinstance(value, list) and (allow_empty or bool(value))
            and all(text(row) for row in value))


def sha(value):
    return isinstance(value, str) and bool(SHA.fullmatch(value))


def timestamp(value):
    """Parse the exact UTC form recorded in the document, or return None."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def outcome(value):
    if not text(value):
        return False
    name, separator, detail = value.partition(":")
    return name in OUTCOMES and (not separator or bool(detail.strip()))


def extract(document):
    """Return the embedded JSON record, rejecting a malformed wrapper."""
    if START not in document or END not in document:
        raise ValueError("validation record markers are missing")
    block = document.split(START, 1)[1].split(END, 1)[0]
    match = re.search(r"```json\s*\n(.*?)\n```", block, re.DOTALL)
    if not match:
        raise ValueError("validation record must contain one fenced json block")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ValueError(f"validation record is not valid JSON: {exc}") from exc


def load(path):
    return extract(Path(path).read_text(encoding="utf-8"))


def validate_evidence(prefix, row, errors):
    def need(condition, message):
        if not condition:
            errors.append(message)

    need(isinstance(row, dict), f"{prefix}: evidence row must be an object")
    if not isinstance(row, dict):
        return False
    for key in row:
        need(key in EVIDENCE_FIELDS, f"{prefix}: unknown evidence field {key}")
    need(isinstance(row.get("url"), str) and GITHUB_URL.fullmatch(row["url"]),
         f"{prefix}: evidence url must be a GitHub URL")
    if "run_id" in row:
        need(type(row["run_id"]) is int and row["run_id"] > 0,
             f"{prefix}: run_id must be a positive integer")
    if "head" in row:
        need(sha(row["head"]),
             f"{prefix}: head must be a full lowercase 40-character commit SHA")
    if "base" in row:
        need(sha(row["base"]),
             f"{prefix}: base must be a full lowercase 40-character commit SHA")
    if "role" in row:
        need(row["role"] in ROLES,
             f"{prefix}: role must be one of " + ", ".join(ROLES))
    for key in ("event", "conclusion", "note"):
        if key in row:
            need(text(row[key]), f"{prefix}: {key} must be nonempty text")
    present = [key for key in WAKEUP_FIELDS if key in row]
    if present:
        need(len(present) == len(WAKEUP_FIELDS),
             f"{prefix}: wake-up timing requires " + ", ".join(WAKEUP_FIELDS))
        need(type(row.get("source_run_id")) is int and row["source_run_id"] > 0,
             f"{prefix}: source_run_id must be a positive integer")
        source = timestamp(row.get("source_completed_at"))
        started = timestamp(row.get("started_at"))
        need(source is not None,
             f"{prefix}: source_completed_at must be a UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)")
        need(started is not None,
             f"{prefix}: started_at must be a UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)")
        delay = row.get("wakeup_delay_seconds")
        need(type(delay) is int and delay >= 0,
             f"{prefix}: wakeup_delay_seconds must be a non-negative integer")
        if source is not None and started is not None and type(delay) is int:
            need(int((started - source).total_seconds()) == delay,
                 f"{prefix}: wakeup_delay_seconds must equal started_at minus source_completed_at")
    if row.get("role") == "recovery":
        need(type(row.get("run_id")) is int and row["run_id"] > 0,
             f"{prefix}: recovery evidence requires a run_id")
        need(sha(row.get("head")),
             f"{prefix}: recovery evidence requires a full head SHA")
        need(sha(row.get("base")),
             f"{prefix}: recovery evidence requires a full base SHA")
    return True


def validate(doc):
    errors = []

    def need(condition, message):
        if not condition:
            errors.append(message)

    need(isinstance(doc, dict), "record must be an object")
    if not isinstance(doc, dict):
        return errors
    need(doc.get("schema") == SCHEMA, f"schema must be {SCHEMA}")
    need(doc.get("issue") == ISSUE, f"issue must be {ISSUE}")
    need(doc.get("parent") == PARENT, f"parent must be {PARENT}")
    need(text(doc.get("updated")), "updated date is required")
    candidate = doc.get("candidate")
    need(isinstance(candidate, dict), "candidate is required")
    if isinstance(candidate, dict):
        need(text(candidate.get("repository")), "candidate.repository is required")
        need(isinstance(candidate.get("sha"), str) and SHA.fullmatch(candidate["sha"]),
             "candidate.sha must be a full lowercase commit SHA")
    need(strings(doc.get("platform_limitations")),
         "platform_limitations must be a nonempty string list")
    scenarios = doc.get("scenarios")
    need(isinstance(scenarios, list) and bool(scenarios),
         "scenarios must be a nonempty list")
    if not isinstance(scenarios, list):
        return errors

    statuses, identifiers = {}, set()
    for index, row in enumerate(scenarios):
        urls = set()
        prefix = f"scenarios[{index}]"
        need(isinstance(row, dict), f"{prefix} must be an object")
        if not isinstance(row, dict):
            continue
        for key in row:
            need(key in SCENARIO_FIELDS, f"{prefix}: unknown field {key}")
        for key in ("id", "title", "status", "required_evidence", "evidence",
                    "limitations", "next_action"):
            need(key in row, f"{prefix}: missing {key}")
        if not {"id", "title", "status", "required_evidence", "evidence",
                "limitations", "next_action"} <= set(row):
            continue
        identifier = row["id"]
        need(identifier in REQUIRED_SCENARIOS, f"{prefix}: unknown scenario id {identifier!r}")
        need(identifier not in identifiers, f"{prefix}: duplicate scenario id {identifier}")
        identifiers.add(identifier)
        need(text(row["title"]), f"{prefix}: title must be nonempty text")
        need(row["status"] in STATUSES, f"{prefix}: invalid status {row['status']!r}")
        statuses[identifier] = row["status"]
        need(strings(row["required_evidence"]),
             f"{prefix}: required_evidence must be a nonempty string list")
        need(strings(row["limitations"], allow_empty=True),
             f"{prefix}: limitations must be a string list")
        need(text(row["next_action"]), f"{prefix}: next_action must be nonempty text")
        for key in ("before", "after", "blocked_by", "reported_outcome"):
            if key in row:
                need(text(row[key]), f"{prefix}: {key} must be nonempty text")
        evidence = row["evidence"]
        need(isinstance(evidence, list), f"{prefix}: evidence must be a list")
        evidence = evidence if isinstance(evidence, list) else []
        for position, item in enumerate(evidence):
            if validate_evidence(f"{prefix}.evidence[{position}]", item, errors):
                url = item.get("url")
                need(url not in urls, f"{prefix}: duplicate evidence url {url}")
                urls.add(url)
        # A recovery row is durable evidence that a mechanism ran. It is only
        # meaningful with the obligation state it changed and the outcome the
        # watchdog reported, whatever the scenario's overall status.
        recovery = [item for item in evidence
                    if isinstance(item, dict) and item.get("role") == "recovery"]
        if recovery:
            need(text(row.get("before")),
                 f"{prefix}: recovery evidence requires the before state")
            need(text(row.get("after")),
                 f"{prefix}: recovery evidence requires the after state")
            need(outcome(row.get("reported_outcome")),
                 f"{prefix}: recovery evidence requires a reported outcome "
                 f"({', '.join(OUTCOMES)})")
        status = row["status"]
        if status == "blocked":
            need(text(row.get("blocked_by")), f"{prefix}: blocked requires blocked_by")
        if status in ("partial", "failed"):
            need(bool(evidence), f"{prefix}: {status} requires at least one evidence row")
        if status == "passed":
            need(text(row.get("before")), f"{prefix}: passed requires the before state")
            need(text(row.get("after")), f"{prefix}: passed requires the after state")
            backed = [item for item in evidence
                      if isinstance(item, dict) and type(item.get("run_id")) is int
                      and sha(item.get("head")) and sha(item.get("base"))]
            need(bool(backed),
                 f"{prefix}: passed requires a run_id with exact head/base in evidence")
            if identifier == "event-driven-wakeup":
                # "Immediate" is the measured delay, not a claim: a passed
                # wake-up scenario needs at least one row carrying the whole
                # timing quartet (validate_evidence recomputes the delay).
                timed = [item for item in evidence
                         if isinstance(item, dict)
                         and all(key in item for key in WAKEUP_FIELDS)]
                need(bool(timed),
                     f"{prefix}: passed requires a wake-up row with "
                     + ", ".join(WAKEUP_FIELDS))
            if identifier == "independent-observation":
                need(outcome(row.get("reported_outcome")),
                     f"{prefix}: passed requires a reported recovery outcome "
                     f"({', '.join(OUTCOMES)}), not only an alert")
                recovery = [item for item in evidence
                            if isinstance(item, dict)
                            and item.get("role") == "recovery"
                            and type(item.get("run_id")) is int
                            and sha(item.get("head")) and sha(item.get("base"))]
                need(bool(recovery),
                     f"{prefix}: passed requires recovery evidence (role=recovery) "
                     "with run_id, head and base, not only an alert")

    missing = [identifier for identifier in REQUIRED_SCENARIOS if identifier not in identifiers]
    need(not missing, "missing required scenario(s): " + ", ".join(missing))

    outcome_record = doc.get("outcome")
    need(isinstance(outcome_record, dict), "outcome is required")
    if isinstance(outcome_record, dict):
        complete = outcome_record.get("architecture_complete")
        need(isinstance(complete, bool), "outcome.architecture_complete must be a boolean")
        need(text(outcome_record.get("summary")), "outcome.summary must be nonempty text")
        if complete is True:
            unproven = [identifier for identifier, status in statuses.items()
                        if status != "passed"]
            need(not unproven,
                 "architecture_complete cannot be true while these are not passed: "
                 + ", ".join(sorted(unproven)))
    return errors


def main(argv):
    path = Path(argv[1]) if len(argv) > 1 else Path("docs/delivery-liveness-validation.md")
    try:
        doc = load(path)
    except ValueError as exc:
        print(f"::error file={path}::{exc}", file=sys.stderr)
        return 1
    errors = validate(doc)
    if errors:
        for error in errors:
            print(f"::error file={path}::{error}", file=sys.stderr)
        print(f"Delivery liveness validation record invalid: {len(errors)} error(s)",
              file=sys.stderr)
        return 1
    print(f"Delivery liveness validation record valid: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
