#!/usr/bin/env python3
"""Validate the consumer delivery-configuration contract.

Central reusable workflows interpret generic delivery inputs; each consumer
declares its project-specific choices in its caller workflows. Those choices
must agree everywhere they appear and, where the native ruleset is readable,
must match the checks GitHub actually requires.

Usage:
  python3 scripts/consumer-config/check.py .github/workflows/*.yml
  python3 scripts/consumer-config/check.py --default-branch main \
      --ruleset ruleset.json .github/workflows/*.yml
  python3 scripts/consumer-config/check.py --repository owner/repo \
      .github/workflows/*.yml        # fetch the ruleset with gh (fails safely)

Exit status is non-zero for a conflicting, malformed, empty or missing
mandatory value. An inaccessible ruleset is an explicit error only when
requested; otherwise the check reports that native protection was not compared.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# Keys whose value must be identical in every caller that declares it.
SHARED = ("automation_pr_author", "approved_base", "approved_base_branch",
          "required_checks", "remediation_max_attempts")
BASE_KEYS = ("approved_base", "approved_base_branch")
VARIABLE = re.compile(r"^\$\{\{\s*vars\.([A-Za-z_][A-Za-z0-9_]*)\s*(?:\|\|\s*'(.*)')?\s*\}\}$")
DEFAULT_BRANCH = re.compile(r"^\$\{\{\s*github\.event\.repository\.default_branch\s*\}\}$")
CENTRAL_CALL = re.compile(
    r"^r0w4n/central-ai-workflow/\.github/workflows/([A-Za-z0-9_.-]+\.yml)@\S+$")


def indent(line):
    return len(line) - len(line.lstrip(" "))


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def calls(path):
    """Yield (job, called workflow, {with key: raw value}) for Central calls."""
    lines = Path(path).read_text().splitlines()
    jobs = next((i for i, line in enumerate(lines)
                 if indent(line) == 0 and line.strip() == "jobs:"), None)
    if jobs is None:
        return
    current = None
    section = None
    for line in lines[jobs + 1:]:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if indent(line) == 0:
            break
        if indent(line) == 2 and text.endswith(":"):
            if current:
                yield current
            current = {"job": text[:-1], "uses": None, "with": {}}
            section = None
        elif current is None:
            continue
        elif indent(line) == 4 and text.startswith("uses:"):
            current["uses"] = unquote(text.partition(":")[2])
        elif indent(line) == 4 and text in ("with:", "secrets:", "permissions:"):
            section = text[:-1]
        elif indent(line) >= 6 and section == "with":
            key, _, value = text.partition(":")
            current["with"][key.strip()] = unquote(value)
    if current:
        yield current


def normalise(key, value, default_branch):
    """Return a comparable form plus an optional repository variable name."""
    match = VARIABLE.match(value)
    if match:
        variable, fallback = match[1], match[2]
        if fallback is None:
            return f"<vars.{variable}>", variable
        return normalise(key, fallback, default_branch)[0], variable
    if value.startswith("${{") and value.endswith("}}"):
        # A dynamic expression (event metadata, workflow input, ...) is owned
        # by its single source; it cannot conflict with another caller.
        if key in BASE_KEYS and DEFAULT_BRANCH.match(value):
            return "<default-branch>", None
        return "<dynamic>", None
    if key in BASE_KEYS and value == default_branch:
        return "<default-branch>", None
    if key == "required_checks":
        checks = json.loads(value)  # ValueError propagates as a clear failure
        if not isinstance(checks, list) or not checks:
            raise ValueError("required_checks must be a non-empty JSON list")
        if not all(isinstance(c, str) and c.strip() for c in checks):
            raise ValueError("required_checks entries must be non-empty strings")
        if len(set(checks)) != len(checks):
            raise ValueError("required_checks contains duplicates")
        return json.dumps(sorted(checks)), None
    return value, None


def ruleset_required_checks(ruleset):
    checks = []
    for rule in ruleset.get("rules", []):
        if rule.get("type") == "required_status_checks":
            checks.extend(c.get("context", "")
                          for c in (rule.get("parameters") or {}).get("required_status_checks", []))
    if not checks:
        raise ValueError("ruleset declares no required status checks")
    return tuple(sorted(checks))


def fetch_ruleset(repository):
    try:
        listing = json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{repository}/rulesets"], text=True, timeout=60))
        branch_rules = [r for r in listing if r.get("target") == "branch"]
        if not branch_rules:
            raise ValueError("no branch ruleset")
        return json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{repository}/rulesets/{branch_rules[0]['id']}"],
            text=True, timeout=60))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise ValueError(
            f"could not read the native ruleset for {repository} ({exc}); "
            "pass --ruleset with an exported ruleset JSON or run where "
            "'administration: read' is available") from exc


def check(files, default_branch, ruleset=None):
    problems = []
    observed = {}
    for name in files:
        for call in calls(name):
            if not call["uses"] or not CENTRAL_CALL.match(call["uses"]):
                continue
            for key in SHARED:
                if key not in call["with"]:
                    continue
                raw = call["with"][key]
                try:
                    value, variable = normalise(key, raw, default_branch)
                except (ValueError, json.JSONDecodeError) as exc:
                    problems.append(f"{name}::{call['job']}: malformed {key}: {exc}")
                    continue
                if not value or value == "''":
                    problems.append(f"{name}::{call['job']}: empty {key}")
                    continue
                observed.setdefault(key, []).append((name, call["job"], value, variable, raw))
    for key, rows in observed.items():
        # Dynamic expressions are owned by their single source and cannot
        # contradict a concrete value declared elsewhere.
        concrete = [row for row in rows if row[2] != "<dynamic>"]
        values = sorted({row[2] for row in (concrete or rows)})
        if len(values) > 1:
            detail = "; ".join(f"{n}::{j}={v!r}" for n, j, v, _, _ in rows)
            problems.append(f"conflicting {key} across callers: {detail}")
    if ruleset is not None:
        if "required_checks" not in observed:
            problems.append("no caller declares required_checks, but the ruleset requires checks")
        else:
            declared = {row[2] for row in observed["required_checks"]}
            if len(declared) == 1:
                try:
                    actual = ruleset_required_checks(ruleset)
                except ValueError as exc:
                    problems.append(str(exc))
                else:
                    declared_checks = json.loads(next(iter(declared)))
                    if tuple(declared_checks) != actual:
                        missing = sorted(set(actual) - set(declared_checks))
                        extra = sorted(set(declared_checks) - set(actual))
                        problems.append(
                            "required_checks diverges from native protection: "
                            f"missing={missing} extra={extra}")
    return observed, problems


def summary(observed):
    lines = []
    for key in SHARED:
        rows = observed.get(key, [])
        if not rows:
            continue
        concrete = sorted({r[2] for r in rows if r[2] != "<dynamic>"})
        value = (concrete[0] if len(concrete) == 1
                 else "<CONFLICT>" if len(concrete) > 1 else rows[0][2])
        variables = sorted({r[3] for r in rows if r[3]})
        origin = f" (via vars.{', vars.'.join(variables)})" if variables else " (literal)"
        lines.append(f"{key}: {value}{origin}")
    return lines


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("callers", nargs="+")
    parser.add_argument("--default-branch", default="main")
    parser.add_argument("--ruleset", help="ruleset JSON exported from the repository")
    parser.add_argument("--repository", help="fetch the ruleset for this repository with gh")
    args = parser.parse_args()
    try:
        ruleset = None
        if args.ruleset:
            ruleset = json.loads(Path(args.ruleset).read_text())
        elif args.repository:
            ruleset = fetch_ruleset(args.repository)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"consumer-config: {exc}", file=sys.stderr)
        return 1
    observed, problems = check(args.callers, args.default_branch, ruleset)
    for line in summary(observed):
        print(line)
    if ruleset is None:
        print("note: no ruleset supplied; native required checks were not compared")
    for problem in problems:
        print(f"consumer-config: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"Consumer configuration OK for {len(args.callers)} workflow file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
