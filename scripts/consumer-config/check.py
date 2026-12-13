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
import os
import re
import subprocess
import sys
from pathlib import Path

# Keys whose value must be identical in every caller that declares it.
SHARED = ("automation_pr_author", "approved_base", "required_checks",
          "remediation_max_attempts")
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


def promotion_trigger(path):
    """Detect ready_for_review in pull_request.types, not comments or jobs.

    Like calls(), this reads the conventional block-style caller YAML without
    adding a YAML dependency. Handle inline and block activity lists, quoted
    keys/items, and an inline pull_request mapping. Bare pull_request uses
    GitHub's default activities, which do not include ready_for_review.
    """
    lines = []
    for raw in Path(path).read_text().splitlines():
        line = re.split(r"\s+#", raw, maxsplit=1)[0].rstrip()
        if line.strip() and not line.lstrip().startswith("#"):
            lines.append(line)
    on = next((i for i, line in enumerate(lines)
               if indent(line) == 0 and re.match(r"""^(?:on|'on'|"on")\s*:""", line)), None)
    if on is None:
        return False

    def activity(value):
        return any(unquote(item.strip()) == "ready_for_review"
                   for item in value.strip().strip("[]").split(","))

    def inline_types(value):
        match = re.search(r"""(?:^|[{,])\s*(?:types|'types'|"types")\s*:\s*(\[[^\]]*\])""", value)
        return bool(match and activity(match[1]))

    header = lines[on].partition(":")[2].strip()
    if header:
        match = re.search(r"""(?:^|[{,])\s*(?:pull_request|'pull_request'|"pull_request")\s*:\s*(\{[^}]*\})""", header)
        return bool(match and inline_types(match[1]))
    block = []
    for line in lines[on + 1:]:
        if indent(line) == 0:
            break
        block.append(line)
    if not block:
        return False
    event_indent = min(indent(line) for line in block)
    event = next((i for i, line in enumerate(block)
                  if indent(line) == event_indent and
                  re.match(r"""^(?:pull_request|'pull_request'|"pull_request")\s*:""", line.strip())), None)
    if event is None:
        return False
    header = block[event].partition(":")[2].strip()
    if header:
        return inline_types(header)
    event_block = []
    for line in block[event + 1:]:
        if indent(line) <= event_indent:
            break
        event_block.append(line)
    if not event_block:
        return False
    key_indent = min(indent(line) for line in event_block)
    for i, line in enumerate(event_block):
        if indent(line) != key_indent or not re.match(
                r"""^(?:types|'types'|"types")\s*:""", line.strip()):
            continue
        value = line.partition(":")[2].strip()
        for item in event_block[i + 1:]:
            item_text = item.strip()
            # YAML permits an indentationless block sequence under types.
            if indent(item) < key_indent or (indent(item) == key_indent
                                               and not item_text.startswith("- ")):
                break
            if item_text.startswith("- "):
                if activity(item_text[2:]):
                    return True
            else:
                value += " " + item_text
        return activity(value)
    return False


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


def parse_checks(value):
    checks = json.loads(value)  # ValueError propagates as a clear failure
    if not isinstance(checks, list) or not checks:
        raise ValueError("required_checks must be a non-empty JSON list")
    if not all(isinstance(c, str) and c.strip() for c in checks):
        raise ValueError("required_checks entries must be non-empty strings")
    if len(set(checks)) != len(checks):
        raise ValueError("required_checks contains duplicates")
    return tuple(sorted(checks))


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
        return json.dumps(list(parse_checks(value))), None
    return value, None


def ruleset_required_checks(rulesets):
    """Union of required contexts over every supplied ruleset (one or many)."""
    if isinstance(rulesets, dict):
        rulesets = [rulesets]
    checks = set()
    for ruleset in rulesets:
        for rule in ruleset.get("rules", []):
            if rule.get("type") == "required_status_checks":
                checks.update(c.get("context", "") for c in
                              (rule.get("parameters") or {}).get("required_status_checks", []))
    checks.discard("")
    if not checks:
        raise ValueError("native policy declares no required status checks")
    return tuple(sorted(checks))


def applicable(ruleset, branch, default_branch):
    """Whether an active branch ruleset applies to refs/heads/<branch>."""
    if ruleset.get("enforcement") != "active" or ruleset.get("target") != "branch":
        return False
    ref = (ruleset.get("conditions") or {}).get("ref_name") or {}
    target = f"refs/heads/{branch}"

    def matches(pattern):
        if pattern == "~ALL":
            return True
        if pattern == "~DEFAULT_BRANCH":
            return branch == default_branch
        return pattern == target

    include = ref.get("include") or []
    exclude = ref.get("exclude") or []
    return (not include or any(matches(p) for p in include)) and \
        not any(matches(p) for p in exclude)


def gh_json(*args):
    return json.loads(subprocess.check_output(["gh", "api", *args], text=True, timeout=60))


def fetch_policy(repository, branch, default_branch):
    """Read every applicable ruleset and classic protection, or fail explicitly."""
    try:
        contexts = set()
        for entry in gh_json(f"repos/{repository}/rulesets"):
            detail = gh_json(f"repos/{repository}/rulesets/{entry['id']}")
            if applicable(detail, branch, default_branch):
                contexts.update(ruleset_required_checks([detail]))
        protection = subprocess.run(
            ["gh", "api", f"repos/{repository}/branches/{branch}/protection"],
            text=True, capture_output=True, timeout=60)
        if protection.returncode == 0:
            data = json.loads(protection.stdout)
            contexts.update((data.get("required_status_checks") or {}).get("contexts") or [])
        elif "HTTP 404" not in protection.stderr and "Branch not protected" not in protection.stderr:
            raise ValueError(f"classic branch protection unreadable: {protection.stderr.strip()}")
        if not contexts:
            raise ValueError("no required status checks found in native policy")
        return tuple(sorted(contexts))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError,
            KeyError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"could not read the native policy for {repository} ({exc}); "
            "pass --ruleset with an exported ruleset JSON or run where "
            "'administration: read' is available") from exc


def fetch_variable(repository, name):
    """Read the live repository variable; None when it provably does not exist."""
    result = subprocess.run(
        ["gh", "api", f"repos/{repository}/actions/variables/{name}"],
        text=True, capture_output=True, timeout=60)
    if result.returncode == 0:
        return json.loads(result.stdout)["value"]
    if "HTTP 404" in result.stderr:
        return None
    raise ValueError(
        f"could not read vars.{name} for {repository} ({result.stderr.strip()}); "
        f"pass --required-checks with the effective value")


def native_checks(policy):
    if policy is None:
        return None
    if isinstance(policy, dict):
        return ruleset_required_checks([policy])
    if isinstance(policy, list) and policy and isinstance(policy[0], dict):
        return ruleset_required_checks(policy)
    return tuple(policy)


def check(files, default_branch, policy=None, effective_checks=None):
    problems = []
    observed = {}
    # "" means the variable provably does not exist, so the fallback applies.
    unset = effective_checks == ""
    if unset:
        effective_checks = None
    for name in files:
        for call in calls(name):
            if not call["uses"] or not CENTRAL_CALL.match(call["uses"]):
                continue
            if (CENTRAL_CALL.match(call["uses"])[1] == "validation-eligibility.yml"
                    and promotion_trigger(name)
                    and not call["with"].get("required_checks")):
                problems.append(f"{name}::{call['job']}: promotion eligibility requires explicit required_checks")
            for key in SHARED + ("approved_base_branch",):
                if key not in call["with"]:
                    continue
                raw = call["with"][key]
                semantic = "approved_base" if key in BASE_KEYS else key
                try:
                    value, variable = normalise(key, raw, default_branch)
                except (ValueError, json.JSONDecodeError) as exc:
                    problems.append(f"{name}::{call['job']}: malformed {key}: {exc}")
                    continue
                if not value or value == "''":
                    problems.append(f"{name}::{call['job']}: empty {key}")
                    continue
                observed.setdefault(semantic, []).append(
                    (name, call["job"], value, variable, raw))
    for key, rows in observed.items():
        # Dynamic expressions are owned by their single source and cannot
        # contradict a concrete value declared elsewhere.
        concrete = [row for row in rows if row[2] != "<dynamic>"]
        values = sorted({row[2] for row in (concrete or rows)})
        if len(values) > 1:
            detail = "; ".join(f"{n}::{j}={v!r}" for n, j, v, _, _ in rows)
            problems.append(f"conflicting {key} across callers: {detail}")
    variables = sorted({row[3] for rows in observed.values() for row in rows if row[3]})
    if effective_checks is None:
        effective_checks = os.environ.get("AI_REQUIRED_CHECKS") or None
    effective = None
    if effective_checks is not None:
        try:
            effective = parse_checks(effective_checks)
        except (ValueError, json.JSONDecodeError) as exc:
            problems.append(f"malformed effective required checks: {exc}")
    elif variables and not unset:
        problems.append(
            f"cannot establish the effective value of vars.{', vars.'.join(variables)}; "
            "pass --required-checks or export AI_REQUIRED_CHECKS")
    try:
        checks = native_checks(policy)
    except ValueError as exc:
        problems.append(str(exc))
        checks = None
    if checks is not None:
        if effective is None and "required_checks" not in observed:
            problems.append("no caller declares required_checks, but native protection requires checks")
        declared = effective
        if declared is None and "required_checks" in observed:
            values = {row[2] for row in observed["required_checks"]}
            if len(values) == 1:
                declared = tuple(json.loads(next(iter(values))))
        if declared is not None and tuple(declared) != tuple(checks):
            missing = sorted(set(checks) - set(declared))
            extra = sorted(set(declared) - set(checks))
            problems.append(
                "required_checks diverges from native protection: "
                f"missing={missing} extra={extra}")
        if effective is not None and "required_checks" in observed:
            fallback = {row[2] for row in observed["required_checks"]}
            if len(fallback) == 1 and tuple(json.loads(next(iter(fallback)))) != effective:
                print("note: the live required-check value differs from the caller fallback; "
                      "the live value was validated against native protection")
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
    parser.add_argument("--branch", help="protected branch to resolve (defaults to the default branch)")
    parser.add_argument("--ruleset", help="ruleset JSON exported from the repository")
    parser.add_argument("--repository", help="fetch the native policy and variable for this repository with gh")
    parser.add_argument("--required-checks",
                        help="effective value of the AI_REQUIRED_CHECKS variable (falls back to the environment)")
    args = parser.parse_args()
    policy = None
    effective = args.required_checks
    try:
        if args.ruleset:
            policy = json.loads(Path(args.ruleset).read_text())
        elif args.repository:
            branch = args.branch or args.default_branch
            policy = fetch_policy(args.repository, branch, args.default_branch)
            if effective is None:
                variable = fetch_variable(args.repository, "AI_REQUIRED_CHECKS")
                # "" means provably unset, so the caller fallback applies.
                effective = "" if variable is None else variable
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"consumer-config: {exc}", file=sys.stderr)
        return 1
    observed, problems = check(args.callers, args.default_branch, policy, effective)
    for line in summary(observed):
        print(line)
    if policy is None:
        print("note: no native policy supplied; required checks were not compared")
    for problem in problems:
        print(f"consumer-config: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"Consumer configuration OK for {len(args.callers)} workflow file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
