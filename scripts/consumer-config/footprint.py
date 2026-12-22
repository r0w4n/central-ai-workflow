#!/usr/bin/env python3
"""Read-only inventory of a consumer repository's Central workflow footprint.

The goal is thin callers: event triggers, required-check publication and
repository-specific configuration stay in the consumer, while routing,
permission unions, retries, recovery and state transitions live in Central.
This reports what is actually resident in a consumer checkout so a reduction
is based on evidence rather than a guess.

It never writes, dispatches or calls the network. Point it at a checkout:

  python3 scripts/consumer-config/footprint.py /path/to/consumer/.github/workflows

Use --json for a machine-readable snapshot and --fail-on-movable to make a
CI job reject newly added consumer-resident routing.
"""
import argparse
import json
import re
import sys
from pathlib import Path

CENTRAL_CALL = re.compile(
    r"^r0w4n/central-ai-workflow/\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)@(\S+)$")
LOCAL_CALL = re.compile(r"^\./\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)$")
SHA = re.compile(r"^[0-9a-f]{40}$")
LEVEL = {"none": 0, "read": 1, "write": 2, "admin": 3}


def indent(line):
    return len(line) - len(line.lstrip(" "))


def text(line):
    return line.strip()


def permissions(lines, index, level):
    inline = text(lines[index]).partition(":")[2].strip()
    if inline.startswith("{") and inline.endswith("}"):
        result = {}
        for item in inline[1:-1].split(","):
            key, _, value = item.partition(":")
            if key.strip():
                result[key.strip()] = value.strip() or "read"
        return result
    if inline in ("read-all", "write-all"):
        return {"*": inline.split("-")[0]}
    result = {}
    for line in lines[index + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent(line) <= level:
            break
        key, _, value = text(line).partition(":")
        if key.strip():
            result[key.strip()] = value.strip() or "read"
    return result


def merge(left, right):
    result = dict(left)
    for key, value in right.items():
        if LEVEL.get(value, 0) > LEVEL.get(result.get(key, "none"), 0):
            result[key] = value
    return result


def events(lines):
    """Top-level event names, without treating comments as triggers."""
    on = next((i for i, line in enumerate(lines)
               if indent(line) == 0 and re.match(r"""^(?:on|'on'|"on")\s*:""", line)), None)
    if on is None:
        return []
    header = text(lines[on]).partition(":")[2].strip()
    if header:
        return sorted(set(re.findall(r"[A-Za-z0-9_]+", header)) - {"types"})
    found = []
    for line in lines[on + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent(line) == 0:
            break
        if indent(line) == 2:
            match = re.match(r"""^([A-Za-z0-9_]+)\s*:""", text(line))
            if match:
                found.append(match[1])
    return sorted(set(found))


def jobs(lines):
    """Minimal job inventory: uses, permissions, steps and runs-on presence."""
    start = next((i for i, line in enumerate(lines)
                  if indent(line) == 0 and text(line) == "jobs:"), None)
    if start is None:
        return []
    result, current = [], None
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent(line) == 0:
            break
        if indent(line) == 2 and text(line).endswith(":"):
            current = {"name": text(line)[:-1], "uses": None, "permissions": None,
                       "steps": False, "runs_on": False}
            result.append(current)
        elif current is None:
            continue
        elif indent(line) == 4:
            value = text(line)
            if value.startswith("uses:"):
                current["uses"] = value.partition(":")[2].strip()
            elif value.startswith("permissions:"):
                current["permissions"] = permissions(lines, i, 4)
            elif value.startswith("runs-on:"):
                current["runs_on"] = True
            elif value == "steps:":
                current["steps"] = True
    return result


def local_target_calls_central(path, workflow):
    """Whether a local reusable target is Central routing, not consumer CI.

    A consumer application workflow that happens to call another local workflow
    is not movable to Central; only a local router that itself delegates to
    Central is. An unreadable target is reported as not movable rather than
    guessing.
    """
    target = Path(path).parent / workflow
    try:
        return "r0w4n/central-ai-workflow/.github/workflows/" in target.read_text()
    except OSError:
        return False


def inventory(path):
    path = Path(path)
    lines = path.read_text().splitlines()
    job_rows = jobs(lines)
    base = next((permissions(lines, i, 0) for i, line in enumerate(lines)
                 if indent(line) == 0 and re.match(r"^permissions\s*:", text(line))), {})
    granted = {}
    central, local = [], []
    for job in job_rows:
        granted = merge(granted, job["permissions"] if job["permissions"] is not None else base)
        uses = job["uses"] or ""
        match = CENTRAL_CALL.match(uses)
        if match:
            central.append({"job": job["name"], "workflow": match[1], "ref": match[2]})
        elif LOCAL_CALL.match(uses):
            target = LOCAL_CALL.match(uses)[1]
            local.append({"job": job["name"], "workflow": target,
                          "calls_central": local_target_calls_central(path, target)})
    with_steps = [job["name"] for job in job_rows if job["steps"] or job["runs_on"]]
    if central and with_steps:
        kind = "mixed: caller plus consumer CI"
    elif central and local:
        kind = "caller with local routing"
    elif central:
        kind = "thin caller"
    elif local and with_steps:
        kind = "mixed: local routing plus consumer CI"
    elif local:
        kind = "local router"
    elif with_steps:
        kind = "consumer-owned CI"
    else:
        kind = "other"
    findings = []
    refs = sorted({call["ref"] for call in central})
    if len(refs) > 1:
        findings.append("version drift: Central references mix " + ", ".join(refs))
    for ref in refs:
        if ref != "main" and not SHA.fullmatch(ref):
            findings.append(f"invalid Central reference {ref}")
    movable = [call for call in local if call["calls_central"]]
    if movable:
        findings.append("movable: local reusable routing (" +
                        ", ".join(call["workflow"] for call in movable) +
                        "); fold into Central and validate the nested chain")
    if len(movable) != len(local):
        findings.append("unavoidable: local reusable call that does not route to Central")
    if with_steps and central:
        findings.append("unavoidable: consumer-owned application/CI jobs")
    return {"path": str(path), "lines": len(lines), "events": events(lines),
            "jobs": len(job_rows), "job_names": [job["name"] for job in job_rows],
            "central_calls": central, "local_calls": local,
            "permissions": dict(sorted(granted.items())), "classification": kind,
            "findings": findings}


def cross_findings(rows):
    """Findings that only exist across files, such as mixed Central releases."""
    findings = []
    refs = sorted({call["ref"] for row in rows for call in row["central_calls"]})
    if len(refs) > 1:
        findings.append("version drift across workflows: Central references mix " +
                        ", ".join(refs))
    return findings


def render(rows):
    out = []
    for row in rows:
        out.append(f"### {row['path']}")
        out.append("")
        out.append(f"- lines: {row['lines']}; jobs: {row['jobs']} "
                   f"({', '.join(row['job_names'])}); "
                   f"classification: {row['classification']}")
        out.append(f"- events: {', '.join(row['events']) or 'none'}")
        out.append("- Central calls: " + (", ".join(
            f"{call['job']} -> {call['workflow']}@{call['ref']}"
            for call in row["central_calls"]) or "none"))
        out.append("- local calls: " + (", ".join(
            f"{call['job']} -> {call['workflow']}"
            + ("" if call["calls_central"] else " (consumer-owned)")
            for call in row["local_calls"]) or "none"))
        out.append("- permissions: " + (", ".join(
            f"{key}: {value}" for key, value in row["permissions"].items()) or "none"))
        for finding in row["findings"]:
            out.append(f"- {finding}")
        out.append("")
    for finding in cross_findings(rows):
        out.append(f"- {finding}")
    if cross_findings(rows):
        out.append("")
    files = len(rows)
    lines = sum(row["lines"] for row in rows)
    central = sum(len(row["central_calls"]) for row in rows)
    local = sum(len(row["local_calls"]) for row in rows)
    movable = sum(1 for row in rows for finding in row["findings"]
                  if finding.startswith("movable:"))
    out.append(f"Totals: {files} workflow(s), {lines} lines, {central} Central call(s), "
               f"{local} local call(s), {movable} movable finding(s).")
    return "\n".join(out)


def expand(paths):
    result = []
    for path in paths:
        candidate = Path(path)
        if candidate.is_dir():
            result.extend(sorted(candidate.glob("*.yml")) + sorted(candidate.glob("*.yaml")))
        else:
            result.append(candidate)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="+", help="workflow files or a workflows directory")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--central-only", action="store_true",
                        help="only files that call at least one Central reusable workflow")
    parser.add_argument("--fail-on-movable", action="store_true",
                        help="exit 1 when consumer-resident routing is found")
    args = parser.parse_args()
    rows = [inventory(path) for path in expand(args.paths)]
    if args.central_only:
        rows = [row for row in rows if row["central_calls"]]
    if args.json:
        print(json.dumps(rows, indent=2, sort_keys=True))
    else:
        print(render(rows))
    movable = any(finding.startswith("movable:")
                  for row in rows for finding in row["findings"])
    return 1 if args.fail_on_movable and movable else 0


if __name__ == "__main__":
    sys.exit(main())
