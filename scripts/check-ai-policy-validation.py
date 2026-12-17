#!/usr/bin/env python3
"""Validate the #406 hosted operational-validation record.

The record lives in ``docs/native-auto-merge-stage-5.md`` as one embedded JSON
document. This is evidence bookkeeping, not a workflow input: it keeps the
required hosted scenarios present and prevents a scenario, the source-pinning
proof or the #362 capability from being reported as complete without the exact
run, head and base evidence the acceptance criteria require.

Nothing here proves a hosted result. It only rejects an unsupported claim.
"""
import json
import re
import sys
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs/native-auto-merge-stage-5.md"
START = "<!-- native-auto-merge-stage-5-validation:start -->"
END = "<!-- native-auto-merge-stage-5-validation:end -->"
SCHEMA = 1
ISSUE = 406
PARENT = 362
STATUSES = ("passed", "partial", "blocked", "not-run", "failed", "accepted-limitation")
REQUIRED_SCENARIOS = (
    "POLICY-OWNER-MANUAL",
    "POLICY-BOT",
    "POLICY-FORK",
    "POLICY-ORDINARY",
    "POLICY-SOURCE-RESTRICTION",
    "POLICY-VALID-AI",
    "SHADOW-PARITY",
    "ARM-WHEN-GREEN",
    "ARM-WHILE-PENDING",
)
ARM_SCENARIOS = ("ARM-WHEN-GREEN", "ARM-WHILE-PENDING", "S5-ARM-01", "S5-ARM-02")
ARM_NO_MERGE_SCENARIOS = ("S5-ARM-03", "S5-ARM-04")
ARM_MERGE_FIELDS = ("merge_sha", "merge_count", "branch_deleted", "issue_closed_once")
# Every row of the Stage 5 catalogue in the document, plus the rollback drill.
CATALOGUE_SCENARIOS = (
    "S5-CLS-01", "S5-CLS-02", "S5-CLS-03", "S5-CLS-04",
    "S5-CLS-05", "S5-CLS-06", "S5-CLS-07", "S5-CLS-08",
    "S5-ARM-01", "S5-ARM-02", "S5-ARM-03", "S5-ARM-04",
    "S5-INV-01", "S5-INV-02", "S5-INV-03", "S5-INV-04", "S5-INV-05",
    "S5-DRAFT-01", "S5-DRAFT-02", "S5-DRAFT-03", "S5-DRAFT-04",
    "S5-HB-01", "S5-HB-02", "S5-HB-03", "S5-HB-04",
    "S5-SET-01", "S5-SET-02", "S5-SET-03", "S5-SET-04", "S5-SET-05",
    "S5-RB-01",
)
REQUIRED_SCENARIOS = REQUIRED_SCENARIOS + CATALOGUE_SCENARIOS
POLICY_SCENARIOS = tuple(s for s in REQUIRED_SCENARIOS
                         if s.startswith(("POLICY-", "S5-CLS")))
SCENARIO_FIELDS = {
    "id", "title", "status", "required_evidence", "local_evidence", "evidence",
    "limitations", "next_action",
}
EVIDENCE_FIELDS = {
    "url", "run_id", "head", "base", "conclusion", "publisher_app", "workflow",
    "merge_sha", "merge_count", "branch_deleted", "issue_closed_once", "note",
}
SHA = re.compile(r"^[0-9a-f]{40}$")
GITHUB_URL = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:[/?#]\S*)?$")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def sha(value):
    return isinstance(value, str) and bool(SHA.fullmatch(value))


def strings(value, allow_empty=False):
    return (isinstance(value, list) and (allow_empty or bool(value))
            and all(text(row) for row in value))


def run_id(value):
    if type(value) is int:
        return value > 0
    return isinstance(value, str) and value.isdigit() and int(value) > 0


def record(document=None):
    """Extract the single embedded JSON record, or raise ValueError."""
    document = DOC.read_text() if document is None else document
    if document.count(START) != 1 or document.count(END) != 1:
        raise ValueError("the validation record markers must appear exactly once")
    block = document.split(START, 1)[1].split(END, 1)[0].strip()
    match = re.fullmatch(r"```json\n(.*)\n```", block, re.S)
    if not match:
        raise ValueError("the validation record must be one json code block")
    return json.loads(match.group(1))


def evidence_errors(row, where):
    if not isinstance(row, dict):
        return [f"{where}: evidence must be an object"]
    errors = []
    extra = set(row) - EVIDENCE_FIELDS
    if extra:
        errors.append(f"{where}: unknown evidence fields {sorted(extra)}")
    if not (isinstance(row.get("url"), str) and GITHUB_URL.fullmatch(row["url"])):
        errors.append(f"{where}: a hosted GitHub URL is required")
    if not run_id(row.get("run_id")):
        errors.append(f"{where}: a positive hosted run id is required")
    if not sha(row.get("head")):
        errors.append(f"{where}: the exact 40-hex head is required")
    if not sha(row.get("base")):
        errors.append(f"{where}: the exact 40-hex base is required")
    if row.get("conclusion") != "success":
        errors.append(f"{where}: only a successful hosted conclusion is evidence")
    return errors


def scenario_errors(row, record, seen):
    if not isinstance(row, dict):
        return ["scenario must be an object"]
    errors = []
    identifier = row.get("id")
    where = f"scenario {identifier!r}"
    if not text(identifier):
        return ["scenario id is required"]
    if identifier in seen:
        errors.append(f"{where}: duplicate id")
    seen.add(identifier)
    missing = SCENARIO_FIELDS - set(row)
    if missing:
        errors.append(f"{where}: missing fields {sorted(missing)}")
    if not text(row.get("title")):
        errors.append(f"{where}: title is required")
    status = row.get("status")
    if status not in STATUSES:
        errors.append(f"{where}: unknown status {status!r}")
    if not strings(row.get("required_evidence")):
        errors.append(f"{where}: required_evidence must be a nonempty list of strings")
    if not strings(row.get("local_evidence"), allow_empty=True):
        errors.append(f"{where}: local_evidence must be a list of strings")
    rows = row.get("evidence")
    if not isinstance(rows, list):
        errors.append(f"{where}: evidence must be a list")
        rows = []
    if not text(row.get("limitations")):
        errors.append(f"{where}: limitations are required")
    if not text(row.get("next_action")):
        errors.append(f"{where}: next_action is required")
    if status == "accepted-limitation" and not text(row.get("limitations")):
        errors.append(f"{where}: an accepted limitation needs a reason")
    if status != "passed":
        return errors
    if not rows:
        errors.append(f"{where}: passed requires hosted evidence")
    for index, evidence in enumerate(rows):
        errors.extend(evidence_errors(evidence, f"{where} evidence {index}"))
    candidate = record.get("candidate") or {}
    if not (sha(candidate.get("central_sha")) and sha(candidate.get("consumer_sha"))):
        errors.append(f"{where}: passed requires a pinned Central and consumer SHA")
    if identifier in POLICY_SCENARIOS:
        for index, evidence in enumerate(rows):
            if isinstance(evidence, dict):
                if not text(evidence.get("publisher_app")):
                    errors.append(f"{where} evidence {index}: publisher app is required")
                if not text(evidence.get("workflow")):
                    errors.append(f"{where} evidence {index}: publishing workflow is required")
    if identifier in ARM_SCENARIOS:
        objects = [e for e in rows if isinstance(e, dict)]
        merge_rows = [e for e in objects if e.get("merge_sha") is not None
                      or e.get("merge_count") is not None]
        total_merges = sum(e.get("merge_count") for e in objects
                           if type(e.get("merge_count")) is int)
        merge_shas = {e.get("merge_sha") for e in merge_rows
                      if sha(e.get("merge_sha"))}
        if (len(merge_rows) != 1
                or merge_rows[0].get("merge_count") != 1
                or total_merges != 1
                or len(merge_shas) != 1
                or merge_rows[0].get("branch_deleted") is not True
                or merge_rows[0].get("issue_closed_once") is not True):
            errors.append(f"{where}: passed requires exactly one merge evidence row, "
                          "total merge_count 1, one distinct merge sha, branch "
                          "deletion and exactly-once issue closure")
    if identifier in ARM_NO_MERGE_SCENARIOS:
        contaminated = [index for index, evidence in enumerate(rows)
                        if isinstance(evidence, dict)
                        and any(field in evidence for field in ARM_MERGE_FIELDS)]
        if contaminated:
            errors.append(f"{where}: a passed no-merge scenario must not record "
                          f"merge evidence (rows {contaminated})")
    return errors


def validate(record):
    """Return a list of record errors; an incomplete but honest record is valid."""
    if not isinstance(record, dict):
        return ["record must be an object"]
    errors = []
    if record.get("schema") != SCHEMA:
        errors.append(f"schema must be {SCHEMA}")
    if record.get("issue") != ISSUE:
        errors.append(f"issue must be {ISSUE}")
    if record.get("implementation_parent") != PARENT:
        errors.append(f"implementation_parent must be {PARENT}")
    merge = record.get("implementation_merge")
    if not (isinstance(merge, dict) and type(merge.get("pull_request")) is int
            and merge["pull_request"] > 0 and sha(merge.get("commit"))):
        errors.append("implementation_merge needs a pull request and exact commit")
    if not text(record.get("canary")):
        errors.append("canary is required")
    candidate = record.get("candidate")
    if not isinstance(candidate, dict):
        errors.append("candidate must be an object")
        candidate = {}
    for key in ("central_sha", "consumer_sha"):
        if candidate.get(key) is not None and not sha(candidate.get(key)):
            errors.append(f"candidate.{key} must be null or 40-hex")
    for key in ("ruleset", "window"):
        if candidate.get(key) is not None and not text(candidate.get(key)):
            errors.append(f"candidate.{key} must be null or a nonempty string")
    if not isinstance(record.get("capability_complete"), bool):
        errors.append("capability_complete must be a boolean")
    if not text(record.get("outcome")):
        errors.append("outcome is required")

    pinning = record.get("source_pinning")
    if not isinstance(pinning, dict):
        errors.append("source_pinning must be an object")
        pinning = {}
    if pinning.get("status") not in STATUSES:
        errors.append(f"source_pinning: unknown status {pinning.get('status')!r}")
    if pinning.get("candidate_can_satisfy_own_check") is not None and \
            not isinstance(pinning.get("candidate_can_satisfy_own_check"), bool):
        errors.append("source_pinning.candidate_can_satisfy_own_check must be null or boolean")
    pinning_rows = pinning.get("evidence")
    if not isinstance(pinning_rows, list):
        errors.append("source_pinning.evidence must be a list")
        pinning_rows = []
    for index, evidence in enumerate(pinning_rows):
        errors.extend(evidence_errors(evidence, f"source_pinning evidence {index}"))
    if pinning.get("status") == "passed":
        if not pinning_rows:
            errors.append("source_pinning: passed requires hosted evidence")
        if not text(pinning.get("publisher_app")):
            errors.append("source_pinning: passed requires the publisher app")
        if not text(pinning.get("workflow")):
            errors.append("source_pinning: passed requires the publishing workflow")
        if pinning.get("candidate_can_satisfy_own_check") is not False:
            errors.append("source_pinning: passed requires proof the candidate "
                          "cannot satisfy its own check")

    parity = record.get("shadow_parity")
    if not isinstance(parity, dict):
        errors.append("shadow_parity must be an object")
        parity = {}
    if parity.get("status") not in STATUSES:
        errors.append(f"shadow_parity: unknown status {parity.get('status')!r}")
    disagreements = parity.get("disagreements")
    if not isinstance(disagreements, list):
        errors.append("shadow_parity.disagreements must be a list")
        disagreements = []
    for index, row in enumerate(disagreements):
        where = f"shadow_parity disagreement {index}"
        if not isinstance(row, dict):
            errors.append(f"{where}: must be an object")
            continue
        if not (type(row.get("pr")) is int and row["pr"] > 0):
            errors.append(f"{where}: pr is required")
        if not sha(row.get("head")):
            errors.append(f"{where}: exact head is required")
        if not sha(row.get("base")):
            errors.append(f"{where}: exact base is required")
        if not isinstance(row.get("explained"), bool):
            errors.append(f"{where}: explained must be a boolean")
        elif row["explained"] and not text(row.get("explanation")):
            errors.append(f"{where}: an explained disagreement needs an explanation")
    if parity.get("status") == "passed":
        if not run_id(parity.get("run_id")):
            errors.append("shadow_parity: passed requires a hosted run id")
        if not (isinstance(parity.get("url"), str) and GITHUB_URL.fullmatch(parity["url"])):
            errors.append("shadow_parity: passed requires a hosted GitHub URL")
        if any(not (isinstance(row, dict) and row.get("explained") is True
                    and text(row.get("explanation"))) for row in disagreements):
            errors.append("shadow_parity: passed requires every disagreement explained")

    scenarios = record.get("scenarios")
    if not isinstance(scenarios, list):
        return errors + ["scenarios must be a list"]
    seen = set()
    for row in scenarios:
        errors.extend(scenario_errors(row, record, seen))
    missing = set(REQUIRED_SCENARIOS) - seen
    if missing:
        errors.append(f"missing required scenarios {sorted(missing)}")

    any_passed = any(isinstance(row, dict) and row.get("status") == "passed"
                     for row in scenarios)
    if (any_passed or pinning.get("status") == "passed"
            or parity.get("status") == "passed"
            or record.get("capability_complete") is True):
        for key in ("ruleset", "window"):
            if not text(candidate.get(key)):
                errors.append(f"candidate.{key} is required once a scenario, "
                              "source pinning or parity is passed")

    if record.get("capability_complete") is True:
        incomplete = [row.get("id") for row in scenarios
                      if not isinstance(row, dict)
                      or row.get("status") not in ("passed", "accepted-limitation")]
        if incomplete:
            errors.append("capability_complete requires every scenario passed or "
                          f"accepted as a limitation; incomplete: {incomplete}")
        if pinning.get("status") != "passed":
            errors.append("capability_complete requires source pinning proof")
        if pinning.get("candidate_can_satisfy_own_check") is not False:
            errors.append("capability_complete requires proof the candidate cannot "
                          "satisfy its own check")
        if parity.get("status") != "passed":
            errors.append("capability_complete requires a hosted shadow-parity record")
    return errors


def main():
    try:
        document = record()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("AI-policy validation record is unreadable:", exc, file=sys.stderr)
        return 1
    errors = validate(document)
    if errors:
        for error in errors:
            print("AI-policy validation record:", error, file=sys.stderr)
        return 1
    print("AI-policy validation record is consistent "
          f"(capability_complete={str(document['capability_complete']).lower()})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
