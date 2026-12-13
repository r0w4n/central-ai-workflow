#!/usr/bin/env python3
"""Validate the durable hosted integration scenario catalogue.

The catalogue is a version-controlled testing asset, not a workflow input.
This check keeps its identifiers, statuses and evidence rules honest so a
status cannot be flipped to passed without a candidate and evidence.
"""
import json
import re
import sys
from pathlib import Path

SCHEMA = 1
AREAS = ("task-initiation", "implementation", "review", "continuous-integration",
         "branch-management", "resilience", "reporting", "security")
STATUSES = ("untested", "blocked", "partial", "passed", "failed")
REQUIRED = ("id", "area", "title", "purpose", "preconditions", "trigger", "inputs",
            "expected", "success", "failure", "evidence", "cleanup", "status")
OPTIONAL = ("candidate_sha", "evidence_links", "notes", "blocked_by", "issue", "pull_request")
ID = re.compile(r"INT-([A-Z]+)-([0-9]{3})")
SHA = re.compile(r"[0-9a-f]{40}")
GITHUB_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:[/?#][^\s]*)?")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def strings(value):
    return isinstance(value, list) and bool(value) and all(text(row) for row in value)


def validate(doc):
    errors = []

    def need(condition, message):
        if not condition:
            errors.append(message)

    need(isinstance(doc, dict), "catalogue must be an object")
    if not isinstance(doc, dict):
        return errors
    need(doc.get("schema") == SCHEMA, f"schema must be {SCHEMA}")
    need(text(doc.get("updated")), "updated date is required")
    need(text(doc.get("historical_evidence")) and GITHUB_URL.fullmatch(doc["historical_evidence"]),
         "historical_evidence must be a GitHub URL")
    candidate = doc.get("candidate")
    need(isinstance(candidate, dict), "candidate is required")
    if isinstance(candidate, dict):
        need(text(candidate.get("repository")), "candidate.repository is required")
        need(isinstance(candidate.get("sha"), str) and SHA.fullmatch(candidate["sha"]),
             "candidate.sha must be a full lowercase commit SHA")
        need(text(candidate.get("integration_repository")),
             "candidate.integration_repository is required")
        need(isinstance(candidate.get("pin_pull_request"), str)
             and GITHUB_URL.fullmatch(candidate["pin_pull_request"]),
             "candidate.pin_pull_request must be a GitHub URL")
        need(candidate.get("status") in ("blocked", "ready", "validated"),
             "candidate.status is invalid")
        need(text(candidate.get("note")), "candidate.note is required")
    scenarios = doc.get("scenarios")
    need(isinstance(scenarios, list) and bool(scenarios), "scenarios must be a nonempty list")
    if not isinstance(scenarios, list):
        return errors
    identifiers = set()
    for index, row in enumerate(scenarios):
        prefix = f"scenarios[{index}]"
        need(isinstance(row, dict), f"{prefix} must be an object")
        if not isinstance(row, dict):
            continue
        for key in REQUIRED:
            need(key in row, f"{prefix}: missing {key}")
        for key in row:
            need(key in REQUIRED or key in OPTIONAL, f"{prefix}: unknown field {key}")
        need(set(REQUIRED) <= set(row), f"{prefix}: incomplete scenario")
        if not set(REQUIRED) <= set(row):
            continue
        identifier = row["id"]
        need(isinstance(identifier, str) and ID.fullmatch(identifier),
             f"{prefix}: invalid id")
        need(identifier not in identifiers, f"{prefix}: duplicate id {identifier}")
        identifiers.add(identifier)
        need(row["area"] in AREAS, f"{prefix}: unknown area {row['area']!r}")
        for key in ("title", "purpose", "trigger"):
            need(text(row[key]), f"{prefix}: {key} must be nonempty text")
        for key in ("preconditions", "expected", "success", "failure", "evidence", "cleanup"):
            need(strings(row[key]), f"{prefix}: {key} must be a nonempty string list")
        need(isinstance(row["inputs"], dict), f"{prefix}: inputs must be an object")
        need(row["status"] in STATUSES, f"{prefix}: invalid status {row['status']!r}")
        if row["status"] in ("passed", "partial", "failed"):
            need(isinstance(row.get("candidate_sha"), str)
                 and SHA.fullmatch(row["candidate_sha"]),
                 f"{prefix}: {row['status']} requires the exact candidate_sha")
            links = row.get("evidence_links")
            need(isinstance(links, list) and bool(links)
                 and all(isinstance(link, str) and GITHUB_URL.fullmatch(link) for link in links),
                 f"{prefix}: {row['status']} requires GitHub evidence_links")
        if row["status"] == "blocked":
            need(text(row.get("blocked_by")), f"{prefix}: blocked requires blocked_by")
        for key in ("issue", "pull_request"):
            if key in row:
                need(isinstance(row[key], str) and GITHUB_URL.fullmatch(row[key]),
                     f"{prefix}: {key} must be a GitHub URL")
    covered = {row.get("area") for row in scenarios if isinstance(row, dict)}
    for area in AREAS:
        need(area in covered, f"no scenario covers area {area}")
    return errors


def main(argv):
    path = Path(argv[1]) if len(argv) > 1 else Path("integration/scenarios.json")
    errors = validate(json.loads(path.read_text(encoding="utf-8")))
    if errors:
        for error in errors:
            print(f"::error file={path}::{error}", file=sys.stderr)
        print(f"Integration catalogue invalid: {len(errors)} error(s)", file=sys.stderr)
        return 1
    print(f"Integration catalogue valid: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
