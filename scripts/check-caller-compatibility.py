#!/usr/bin/env python3
"""Static caller/interface compatibility check for Central reusable workflows.

GitHub validates a caller's granted permissions statically for every called
workflow, even when the feature or job would be skipped. This reads the
workflow YAML as indentation-structured text (no YAML dependency), compares
each caller job with the called workflow's workflow_call inputs, secrets and
effective job permissions, and reports mismatches before rollout.

Usage:
  python3 scripts/check-caller-compatibility.py .github/workflows/*.yml
  python3 scripts/check-caller-compatibility.py --consumer /path/to/repo/.github/workflows/*.yml
"""
import argparse
import re
import sys
from pathlib import Path

CENTRAL = re.compile(
    r"^r0w4n/central-ai-workflow/\.github/workflows/([A-Za-z0-9_.-]+\.yml)@(\S+)$")
# A reusable workflow in the same repository is referenced as a local path.
LOCAL = re.compile(r"^\./\.github/workflows/([A-Za-z0-9_.-]+\.yml)$")
LEVEL = {"none": 0, "read": 1, "write": 2}
SHA = re.compile(r"[0-9a-f]{40}")
NEEDS_OUTPUT = re.compile(r"needs\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")


def indent(line):
    return len(line) - len(line.lstrip(" "))


def content(line):
    return line.strip()


def block(lines, index, level):
    """Lines strictly deeper than `level` until the next peer key."""
    for line in lines[index + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            yield line
            continue
        if indent(line) <= level:
            return
        yield line


def permissions(lines, index, level):
    """Parse a permissions mapping, including {} and read-all/write-all."""
    inline = content(lines[index]).partition(":")[2].strip()
    if inline == "{}":
        return {}
    if inline in ("read-all", "write-all"):
        return {"*": inline.split("-")[0]}
    result = {}
    for line in block(lines, index, level):
        if line.lstrip().startswith("#"):
            continue
        key, _, value = content(line).partition(":")
        if key.strip():
            result[key.strip()] = value.strip() or "read"
    return result


def workflow_permissions(lines):
    for i, line in enumerate(lines):
        if indent(line) == 0 and content(line) == "permissions:":
            return permissions(lines, i, 0)
    return {}


def effective_permissions(lines):
    """Union of each job's effective permissions (job overrides workflow)."""
    base = workflow_permissions(lines)
    union = {}
    jobs = next((i for i, line in enumerate(lines)
                 if indent(line) == 0 and content(line) == "jobs:"), None)
    if jobs is None:
        return union
    for job in job_blocks(lines, jobs):
        union = merge(union, job["permissions"] if job["permissions"] is not None else base)
    return union


def merge(left, right):
    result = dict(left)
    for key, value in right.items():
        current = result.get(key)
        if current is None or LEVEL.get(value, 0) > LEVEL.get(current, 0):
            result[key] = value
    return result


def job_blocks(lines, jobs_index):
    jobs, current = [], None
    for i in range(jobs_index + 1, len(lines)):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent(line) == 0:
            break
        if indent(line) == 2 and content(line).endswith(":"):
            current = {"name": content(line)[:-1], "uses": None, "inputs": set(),
                       "secrets": set(), "inherit": False, "permissions": None}
            jobs.append(current)
        elif current is None:
            continue
        elif indent(line) == 4 and content(line) == "permissions:":
            current["permissions"] = permissions(lines, i, 4)
        elif indent(line) == 4 and content(line).startswith("uses:"):
            current["uses"] = content(line).partition(":")[2].strip()
        elif indent(line) == 4 and content(line) in ("with:", "secrets:"):
            current["section"] = content(line)[:-1]
        elif indent(line) >= 6 and current.get("section") == "with":
            current["inputs"].add(content(line).partition(":")[0])
        elif indent(line) >= 6 and current.get("section") == "secrets":
            text = content(line)
            if text.startswith("inherit:"):
                current["inherit"] = text.endswith("true")
            else:
                current["secrets"].add(text.partition(":")[0])
        elif indent(line) == 4:
            current["section"] = None
    return jobs


def call_interface(path):
    lines = path.read_text().splitlines()
    inputs, secrets, outputs = {}, {}, set()
    section, name = None, None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        if indent(line) == 0 and content(line) == "on:":
            continue
        if indent(line) == 2 and content(line).startswith("workflow_call:"):
            section = "call"
            continue
        if section is None:
            continue
        if indent(line) == 0 and content(line):
            break
        if indent(line) == 4 and content(line) in ("inputs:", "secrets:", "outputs:"):
            section = content(line)[:-1]
            name = None
            continue
        if indent(line) == 6 and section in ("inputs", "secrets") and content(line).endswith(":"):
            name = content(line)[:-1]
            (inputs if section == "inputs" else secrets)[name] = False
        elif indent(line) == 6 and section == "outputs" and content(line).endswith(":"):
            outputs.add(content(line)[:-1])
        elif indent(line) >= 8 and name and content(line).startswith("required:"):
            required = content(line).partition(":")[2].strip() == "true"
            (inputs if section == "inputs" else secrets)[name] = required
    return {"inputs": inputs, "secrets": secrets, "outputs": outputs,
            "permissions": effective_permissions(lines)}


def satisfied(granted, required):
    wildcard = granted.get("*")
    missing = []
    for key, level in sorted(required.items()):
        if key == "*":
            continue
        have = wildcard or granted.get(key, "none")
        if LEVEL.get(have, 0) < LEVEL.get(level, 0):
            missing.append(f"{key}: {have} < {level}")
    return missing


def check(central_root, caller):
    root = Path(central_root)
    lines = Path(caller).read_text().splitlines()
    jobs_index = next((i for i, line in enumerate(lines)
                       if indent(line) == 0 and content(line) == "jobs:"), None)
    if jobs_index is None:
        return []
    base = workflow_permissions(lines)
    problems = []
    job_outputs = {}
    for job in job_blocks(lines, jobs_index):
        uses = job["uses"] or ""
        match = CENTRAL.fullmatch(uses)
        local = LOCAL.fullmatch(uses)
        if local:
            # Local references only mean Central's own reusable workflow when
            # the caller itself is a Central workflow. In a consumer checkout
            # the same path would resolve to the consumer's file, so ignore it.
            if Path(caller).resolve().parent != (root / ".github/workflows").resolve():
                continue
            target = root / ".github/workflows" / local[1]
        elif match:
            reference = match[2]
            if reference != "main" and not SHA.fullmatch(reference):
                problems.append(f"{caller}::{job['name']}: central ref must be protected main or a full commit SHA, got {reference}")
            target = root / ".github/workflows" / match[1]
        else:
            continue
        if not target.exists():
            problems.append(f"{caller}::{job['name']}: unknown reusable workflow {target.name}")
            continue
        interface = call_interface(target)
        job_outputs[job["name"]] = interface["outputs"]
        for name, required in sorted(interface["inputs"].items()):
            if required and name not in job["inputs"]:
                problems.append(f"{caller}::{job['name']}: missing required input {name}")
        if not job["inherit"]:
            for name, required in sorted(interface["secrets"].items()):
                if required and name not in job["secrets"]:
                    problems.append(f"{caller}::{job['name']}: missing required secret {name}")
        granted = job["permissions"] if job["permissions"] is not None else base
        for gap in satisfied(granted, interface["permissions"]):
            problems.append(f"{caller}::{job['name']}: permission {gap}")
    text = "\n".join(lines)
    for job_name, output in sorted(set(NEEDS_OUTPUT.findall(text))):
        if job_name in job_outputs and output not in job_outputs[job_name]:
            problems.append(f"{caller}::{job_name}: undeclared central output {output}")
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("callers", nargs="+")
    parser.add_argument("--central-root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args()
    problems = [problem for caller in args.callers
                for problem in check(args.central_root, caller)]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"Caller compatibility OK for {len(args.callers)} workflow file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
