#!/usr/bin/env python3
"""Static caller/interface compatibility check for Central reusable workflows.

GitHub validates a caller's granted permissions statically for every called
workflow, even when the feature or job would be skipped. This reads the
workflow YAML as indentation-structured text (no YAML dependency), compares
each caller job with the called workflow's workflow_call inputs, secrets and
effective job permissions, and reports mismatches before rollout.

The same check follows nested reusable-workflow calls. A consumer router may
look compatible at its own boundary while one of its jobs under-grants the
workflow it calls (the Rudiment #492 failure shape), so the whole locally
resolvable chain is validated, not only the first caller.

Usage:
  python3 scripts/check-caller-compatibility.py .github/workflows/*.yml
  python3 scripts/check-caller-compatibility.py --central-root /path/to/central \\
      /path/to/consumer/.github/workflows/*.yml
"""
import argparse
import json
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
DISPATCH_FIELD = re.compile(r'f?(?:"([a-z_][a-z0-9_]*)=|inputs\[([a-z_][a-z0-9_]*)]=)')


def scalar(value):
    """Strip YAML quotes or a trailing comment from one scalar."""
    value = (value or "").strip()
    for quote in ("\"", "'"):
        if len(value) >= 2 and value.startswith(quote) and value.endswith(quote):
            return value[1:-1]
    return re.sub(r"\s+#.*$", "", value)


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
    """Parse a permissions mapping, including inline, {} and read-all/write-all."""
    inline = content(lines[index]).partition(":")[2].strip()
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
    for line in block(lines, index, level):
        if line.lstrip().startswith("#"):
            continue
        key, _, value = content(line).partition(":")
        if key.strip():
            result[key.strip()] = value.strip() or "read"
    return result


def workflow_permissions(lines):
    for i, line in enumerate(lines):
        if indent(line) == 0 and re.match(r"^permissions\s*:", content(line)):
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
        elif indent(line) == 4 and re.match(r"^permissions\s*:", content(line)):
            current["permissions"] = permissions(lines, i, 4)
        elif indent(line) == 4 and content(line).startswith("uses:"):
            current["uses"] = content(line).partition(":")[2].strip()
        elif indent(line) == 4 and content(line).startswith("with:"):
            current["section"] = "with"
            inline = content(line).partition(":")[2].strip()
            if inline.startswith("{"):
                # The flow mapping may continue on following lines.
                pending = inline[1:]
                for item in pending.split(","):
                    key = item.partition(":")[0].strip()
                    if key and key != "}":
                        current["inputs"].add(key)
                current["flow"] = inline.count("{") > inline.count("}")
            elif inline:
                current["inputs"].add(inline.partition(":")[0].strip())
        elif indent(line) == 4 and content(line) == "secrets:":
            current["section"] = "secrets"
        elif indent(line) >= 6 and current.get("section") == "with":
            if current.get("flow"):
                text_line = content(line)
                for item in text_line.split(","):
                    key = item.partition(":")[0].strip().lstrip("}")
                    if key:
                        current["inputs"].add(key)
                current["flow"] = text_line.count("{") > text_line.count("}")
            else:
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


def scheduler_dispatch_fields(central_root):
    """Request fields Central sends to a task caller, scheduler and driver.

    Read from production dispatch calls, never from a candidate workflow: both
    files are trusted default-branch code. The driver path uses the REST form
    ``inputs[name]=...``.
    """
    sources = (
        (Path(central_root) / "scripts/central-maintenance/scheduler.py",
         '"workflow", "run", task_workflow', "], None)", False),
        # The driver also sets top-level request parameters (ref); only
        # inputs[...] entries are caller input fields.
        (Path(central_root) / "scripts/adversarial-review/watchdog.py",
         'args = ["-X", "POST"', '# Record intent', True),
    )
    fields, seen = [], set()
    for path, marker, stop, inputs_only in sources:
        if not path.exists():
            continue
        text = path.read_text()
        if marker not in text:
            # A trusted dispatch source that cannot be read must be loud, not a
            # silent pass that disables the whole payload check.
            raise ValueError(f"dispatch call not found in trusted {path.name}")
        start = text.index(marker)
        end = text.index(stop, start)
        for match in DISPATCH_FIELD.finditer(text[start:end]):
            name = match[1] or match[2]
            if inputs_only and not match[2]:
                continue
            if name in seen:
                continue
            seen.add(name)
            remainder = text[start + match.end():start + end]
            value = remainder.split('"', 1)[0]
            fields.append((name, value))
    # The driver builds its request inputs in watchdog.driver_inputs from the
    # trusted transition templates. Read those literal field names from the
    # same default-branch source, never from a candidate caller workflow.
    driver = Path(central_root) / "scripts/adversarial-review/watchdog.py"
    if driver.exists():
        text = driver.read_text()
        start = text.find("def driver_inputs(request):")
        end = text.find("# Classes whose transition", start) if start >= 0 else -1
        if start >= 0 and end > start:
            region = text[start:end]
            names = []
            for values in re.findall(r"values\s*=\s*\{(.*?)\}", region, re.S):
                names += re.findall(r'"([a-z_][a-z0-9_]*)"\s*:', values)
            names += re.findall(r'values\["([a-z_][a-z0-9_]*)"\]', region)
            for name in names:
                if name not in seen:
                    seen.add(name)
                    fields.append((name, ""))
    if not fields:
        raise ValueError("no dispatch fields could be read from trusted Central sources")
    return fields


def dispatch_inputs(lines):
    """Workflow_dispatch input declarations of one caller: name -> metadata."""
    on_index = next((i for i, line in enumerate(lines)
                     if indent(line) == 0 and re.match(r"^on\s*:", content(line))), None)
    if on_index is None:
        return None
    dispatch = next((i for i in range(on_index + 1, len(lines))
                     if indent(lines[i]) == 2
                     and content(lines[i]).startswith("workflow_dispatch:")), None)
    if dispatch is None:
        return None
    inputs_index = next((i for i in range(dispatch + 1, len(lines))
                         if indent(lines[i]) <= 2 or content(lines[i]) == "inputs:"), None)
    if inputs_index is None or content(lines[inputs_index]) != "inputs:":
        return {}
    declared, current = {}, None
    for line in lines[inputs_index + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent(line) <= 4:
            break
        if indent(line) == 6 and ":" in content(line):
            name, _, inline = content(line).partition(":")
            current = name.strip()
            declared[current] = {"type": "string", "required": False,
                                 "default": None, "options": []}
            if inline.strip().startswith("{"):
                body = inline.strip().strip("{}")
                # A flow sequence may contain commas; read it before splitting.
                option_list = re.search(r"options\s*:\s*\[([^\]]*)\]", body)
                if option_list:
                    declared[current]["options"] = [
                        scalar(item) for item in option_list[1].split(",")
                        if scalar(item)]
                    body = body[:option_list.start()] + body[option_list.end():]
                for item in body.split(","):
                    key, _, value = item.partition(":")
                    key, value = key.strip(), value.strip()
                    if not key:
                        continue
                    if key == "type":
                        declared[current]["type"] = value
                    elif key == "required":
                        declared[current]["required"] = scalar(value) == "true"
                    elif key == "default":
                        declared[current]["default"] = scalar(value)
        elif indent(line) == 8 and current:
            key, _, value = content(line).partition(":")
            if key.strip() == "type":
                declared[current]["type"] = value.strip()
            elif key.strip() == "required":
                declared[current]["required"] = scalar(value) == "true"
            elif key.strip() == "default":
                declared[current]["default"] = scalar(value)
            elif key.strip() == "options" and value.strip().startswith("["):
                declared[current]["options"] = [
                    scalar(item) for item in value.strip().strip("[]").split(",")
                    if scalar(item)]
        elif indent(line) == 10 and current and content(line).startswith("- "):
            declared[current]["options"].append(scalar(content(line)[2:]))
    return declared


def check_dispatch_text(central_root, text, caller, task_workflow=None):
    """Validate trusted dispatch fields against one caller's declarations.

    ``text`` is the installed caller content (not a path): this lets the
    scheduler validate the exact installed route before a doomed dispatch and
    lets the checker validate a local checkout without treating a candidate
    workflow as authority. ``task_workflow`` is the consumer-specific route
    filename when known; the caller is still identified by what it declares,
    never by assuming it is Central's own workflow filename.
    """
    lines = text.splitlines()
    declared = dispatch_inputs(lines)
    if declared is None:
        return []  # not a dispatchable caller
    jobs_index = next((i for i, line in enumerate(lines)
                       if indent(line) == 0 and content(line) == "jobs:"), None)
    jobs = job_blocks(lines, jobs_index) if jobs_index is not None else []
    problems = []
    sent = scheduler_dispatch_fields(central_root)
    if not any(name in declared for name in
               ("task_mode", "issue_number", "admission_comment_id")):
        return []
    # A compatible thin caller may accept only the scheduler implementation
    # contract. Driver-only revision/remediation fields are required only when
    # the caller exposes that richer task route (for example pr_number).
    driver_specific = {"pr_number", "comment_id", "continuation_handoff_id",
                       "remediation_event", "conflict_head", "conflict_base"}
    if not (driver_specific & set(declared)):
        sent = [(name, value) for name, value in sent
                if name not in driver_specific]
    sent_names = [name for name, _ in sent]
    route = task_workflow or Path(caller).name
    for name, _ in sent:
        if name not in declared:
            problems.append(f"{caller}::workflow_dispatch: dispatch field {name} "
                            "is not declared (GitHub rejects the request with 422); "
                            f"proposed caller delta: declare workflow_dispatch input "
                            f"{name} (type: string) and forward {name}: "
                            f"${{{{ inputs.{name} }}}} to the task job")
    for name, meta in sorted(declared.items()):
        # An omitted input with a default is valid: GitHub applies the default.
        if meta["required"] and meta["default"] is None and name not in sent_names:
            problems.append(f"{caller}::workflow_dispatch: required input {name} "
                            "is never sent by the scheduler; proposed caller delta: "
                            f"remove required: true from {name} or supply a supported value")
    for name, value in sent:
        meta = declared.get(name)
        # Only a plainly literal value can be validated; an expression,
        # concatenation or format placeholder is resolved at run time.
        if meta is None or not value or "{" in value or "%" in value:
            continue
        if meta["type"] == "choice" and meta["options"] and value not in meta["options"]:
            problems.append(f"{caller}::workflow_dispatch: value {value!r} for {name} "
                            f"is not one of {meta['options']} (422); proposed caller "
                            f"delta: declare options {meta['options']} or forward the "
                            "supported value")
        if meta["type"] == "boolean" and value not in ("true", "false"):
            problems.append(f"{caller}::workflow_dispatch: value {value!r} for boolean "
                            f"input {name} (422)")
        if meta["type"] == "number" and not re.fullmatch(
                r"[-+]?(?:[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?|0x[0-9a-fA-F]+)",
                value):
            problems.append(f"{caller}::workflow_dispatch: value {value!r} for number "
                            f"input {name} (422)")
    # A sent field must be forwarded by at least one task job; separate
    # implementation/remediation jobs legitimately forward different fields.
    task_jobs = [job for job in jobs
                 if CENTRAL.fullmatch(job["uses"] or "")
                 and CENTRAL.fullmatch(job["uses"])[1] == "opencode-ai-task.yml"]
    forwarded = set().union(*(job["inputs"] for job in task_jobs)) if task_jobs else set()
    for job in task_jobs:
        target = Path(central_root) / ".github/workflows" / "opencode-ai-task.yml"
        if not target.exists():
            continue
        interface = call_interface(target)
        for name in sent_names:
            if (name in declared and name in interface["inputs"]
                    and name not in forwarded):
                problems.append(f"{caller}::{job['name']}: dispatch input {name} "
                                "is declared but not forwarded; proposed caller delta: "
                                f"add {name}: ${{{{ inputs.{name} }}}} to {job['name']}")
    # Required-check inventory drift: a literal required_checks list passed by
    # the caller must be a unique, non-empty JSON list of check names. A flow
    # value that is malformed or differs from the caller's own declared
    # workflow_dispatch default is reported as drift, never silently replaced.
    default_checks = declared.get("required_checks", {}).get("default")
    for match in re.finditer(r"^\s*required_checks\s*:\s*(.+?)\s*$",
                             text, re.M):
        raw = scalar(match.group(1))
        if not raw or "${{" in raw or not raw.startswith("["):
            continue
        try:
            values = json.loads(raw)
        except ValueError:
            problems.append(f"{caller}::required_checks: malformed literal "
                            "inventory (expected a JSON list of check names); "
                            "proposed caller delta: use one valid JSON list")
            continue
        if (not isinstance(values, list) or not values
                or any(not isinstance(v, str) or not v.strip() for v in values)
                or len(values) != len(set(values))):
            problems.append(f"{caller}::required_checks: required check inventory "
                            "drift (empty, duplicate or non-string entries); "
                            "proposed caller delta: use unique non-empty check names")
        elif default_checks and str(default_checks).startswith("["):
            try:
                declared_default = json.loads(str(default_checks))
            except ValueError:
                declared_default = None
            if declared_default is not None and values != declared_default:
                problems.append(f"{caller}::required_checks: required check inventory "
                                f"drift from declared default {declared_default!r} to "
                                f"{values!r}; proposed caller delta: align the "
                                "workflow_dispatch default and forwarded value")
    return problems


def check_dispatch(central_root, caller, task_workflow=None):
    """Validate the scheduler/driver dispatch payload against a caller file."""
    return check_dispatch_text(central_root, Path(caller).read_text(),
                               str(caller), task_workflow=task_workflow)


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


def check(central_root, caller, _seen=None):
    root = Path(central_root).resolve()
    caller_path = Path(caller).resolve()
    seen = set() if _seen is None else _seen
    seen.add(caller_path)
    lines = caller_path.read_text().splitlines()
    jobs_index = next((i for i, line in enumerate(lines)
                       if indent(line) == 0 and content(line) == "jobs:"), None)
    if jobs_index is None:
        return []
    base = workflow_permissions(lines)
    problems = []
    job_outputs = {}
    workflows_dir = caller_path.parent
    central_workflows = root / ".github/workflows"
    for job in job_blocks(lines, jobs_index):
        uses = job["uses"] or ""
        match = CENTRAL.fullmatch(uses)
        local = LOCAL.fullmatch(uses)
        if local:
            # A local reference resolves against the checkout that owns the
            # caller: Central for its own workflows, the consumer repository for
            # a consumer router. In a consumer checkout an absent local file is
            # left alone for backwards compatibility; an existing one is part of
            # the validated chain.
            target = workflows_dir / local[1]
            if workflows_dir != central_workflows and not target.exists():
                continue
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
        # Follow the chain: an outer caller may grant exactly what the router
        # declares while the router under-grants the workflow it calls. GitHub
        # still rejects that at startup, even though no job has run.
        if target.resolve() not in seen:
            problems.extend(check(root, target, seen))
    text = "\n".join(lines)
    for job_name, output in sorted(set(NEEDS_OUTPUT.findall(text))):
        if job_name in job_outputs and output not in job_outputs[job_name]:
            problems.append(f"{caller}::{job_name}: undeclared central output {output}")
    if _seen is None:
        # Required-check inventory drift is independent of dispatch callers.
        declared = dispatch_inputs(lines)
        default_checks = (declared or {}).get("required_checks", {}).get("default")
        if default_checks and str(default_checks).startswith("["):
            for match in re.finditer(r"^\s*required_checks\s*:\s*(.+?)\s*$",
                                     text, re.M):
                raw = scalar(match.group(1))
                if not raw or "${{" in raw or not raw.startswith("["):
                    continue
                try:
                    values = json.loads(raw)
                    expected = json.loads(str(default_checks))
                except ValueError:
                    continue
                if values != expected:
                    problems.append(f"{caller}::required_checks: required check "
                                    f"inventory drift from declared default {expected!r} "
                                    f"to {values!r}; proposed caller delta: align the "
                                    "workflow_dispatch default and forwarded value")
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("callers", nargs="+")
    parser.add_argument("--central-root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args()
    problems = [problem for caller in args.callers
                for problem in check(args.central_root, caller)
                + check_dispatch(args.central_root, caller)]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"Caller compatibility OK for {len(args.callers)} workflow file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
