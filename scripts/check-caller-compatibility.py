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
import os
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


def flow_items(value):
    """Split a YAML flow mapping on commas outside expressions."""
    items, depth, start = [], 0, 0
    for index, char in enumerate(value):
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
        elif char == "," and depth == 0:
            items.append(value[start:index])
            start = index + 1
    items.append(value[start:])
    return items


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
                       "with_values": {}, "secrets": set(), "inherit": False,
                       "permissions": None, "if": ""}
            jobs.append(current)
        elif current is None:
            continue
        elif indent(line) == 4 and re.match(r"^permissions\s*:", content(line)):
            current["permissions"] = permissions(lines, i, 4)
        elif indent(line) == 4 and content(line).startswith("uses:"):
            current["section"] = None
            current["uses"] = content(line).partition(":")[2].strip()
        elif indent(line) == 4 and content(line).startswith("if:"):
            current["section"] = "if"
            inline = content(line).partition(":")[2].strip()
            if inline not in (">-", ">", "|-", "|"):
                current["if"] = inline
        elif indent(line) == 4 and content(line).startswith("with:"):
            current["section"] = "with"
            current["flow"] = False
            inline = content(line).partition(":")[2].strip()
            if inline.startswith("{"):
                body = inline.strip()[1:]
                if body.endswith("}"):
                    body = body[:-1]
                for item in flow_items(body):
                    key, _, raw = item.partition(":")
                    key = key.strip()
                    if key and key != "}":
                        current["inputs"].add(key)
                        current["with_values"][key] = raw.strip()
            elif inline:
                key, _, raw = inline.partition(":")
                current["inputs"].add(key.strip())
                current["with_values"][key.strip()] = raw.strip()
        elif indent(line) == 4 and content(line) == "secrets:":
            current["section"] = "secrets"
        elif indent(line) >= 6 and current.get("section") == "if":
            current["if"] = (current.get("if") + " " + content(line)).strip()
        elif indent(line) >= 6 and current.get("section") == "with":
            text_line = content(line)
            if current.get("flow"):
                for item in flow_items(text_line.lstrip("}")):
                    key, _, raw = item.partition(":")
                    key = key.strip().lstrip("}")
                    if key:
                        current["inputs"].add(key)
                        current["with_values"][key] = raw.strip()
                current["flow"] = text_line.count("{") > text_line.count("}")
            else:
                key, _, raw = text_line.partition(":")
                key = key.strip()
                if key:
                    current["inputs"].add(key)
                    current["with_values"][key] = raw.strip()
        elif indent(line) >= 6 and current.get("section") == "secrets":
            text = content(line)
            if text.startswith("inherit:"):
                current["inherit"] = text.endswith("true")
            else:
                current["secrets"].add(text.partition(":")[0])
        elif indent(line) == 4:
            current["section"] = None
    return jobs


def call_interface_text(text):
    lines = text.splitlines()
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


def call_interface(path):
    return call_interface_text(path.read_text())


def scheduler_dispatch_fields(central_root):
    """Implementation request fields the scheduler sends to a task caller.

    Read from production dispatch calls, never from a candidate workflow: the
    scheduler is trusted default-branch code. Each transition is validated
    with its own payload, never the union of unrelated driver fields.
    """
    path = Path(central_root) / "scripts/central-maintenance/scheduler.py"
    fields, seen = [], set()
    if path.exists():
        text = path.read_text()
        marker = '"workflow", "run", task_workflow'
        if marker not in text:
            # A trusted dispatch source that cannot be read must be loud, not a
            # silent pass that disables the whole payload check.
            raise ValueError(f"dispatch call not found in trusted {path.name}")
        start = text.index(marker)
        end = text.index("], None)", start)
        for match in DISPATCH_FIELD.finditer(text[start:end]):
            name = match[1] or match[2]
            if name in seen:
                continue
            seen.add(name)
            remainder = text[start + match.end():start + end]
            fields.append((name, remainder.split('"', 1)[0]))
    if not fields:
        raise ValueError("no dispatch fields could be read from trusted Central sources")
    return fields


def driver_dispatch_fields(central_root):
    """Revision and remediation fields the driver can send to one caller.

    Parsed from watchdog.driver_inputs in trusted default-branch code. The
    implementation payload is intentionally not merged into these sets: a
    route that accepts `pr_number` for another purpose must not be blocked for
    an implementation dispatch.
    """
    path = Path(central_root) / "scripts/adversarial-review/watchdog.py"
    if not path.exists():
        return {}
    text = path.read_text()
    start = text.find("def driver_inputs(request):")
    end = text.find("# Classes whose transition", start) if start >= 0 else -1
    if start < 0 or end <= start:
        return {}
    region = text[start:end]
    branches = {}
    for mode, marker, stop in (
            ("revision", 'elif mechanism == "revise":', 'else:'),
            ("remediation", 'if mechanism == "remediate":',
             'elif mechanism == "revise":')):
        begin = region.find(marker)
        finish = region.find(stop, begin) if begin >= 0 else -1
        if begin < 0 or finish <= begin:
            continue
        chunk = region[begin:finish]
        names = []
        for values in re.findall(r"values\s*=\s*\{(.*?)\}", chunk, re.S):
            names += re.findall(r'"([a-z_][a-z0-9_]*)"\s*:', values)
        names += re.findall(r'values\["([a-z_][a-z0-9_]*)"\]', chunk)
        fields, seen = [], set()
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            literal = re.search(r'"%s"\s*:\s*"([^"]*)"' % re.escape(name), chunk)
            fields.append((name, literal[1] if literal else ""))
        branches[mode] = fields
    return branches


def dispatch_fields_for(central_root, transition):
    """The exact field list for one production transition."""
    if transition == "implementation":
        return scheduler_dispatch_fields(central_root)
    return driver_dispatch_fields(central_root).get(transition, [])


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


def job_transition_modes(job):
    """Task modes a job explicitly handles through its if condition."""
    expression = job.get("if") or ""
    return set(re.findall(r"task_mode\s*==\s*'([a-z]+)'", expression)) | set(
        re.findall(r"'([a-z]+)'\s*==\s*inputs\.task_mode", expression))


def transition_jobs(task_jobs, mode):
    """Task jobs that handle one transition, including mode-specific jobs."""
    specific = [(job, job_transition_modes(job)) for job in task_jobs]
    specific = [(job, modes) for job, modes in specific if modes]
    if specific:
        return [job for job, modes in specific if mode in modes]
    return list(task_jobs)


def check_dispatch_text(central_root, text, caller, task_workflow=None,
                        transition=None, payload=None, task_interface=None,
                        required_checks=None):
    """Validate one production transition's payload against a caller.

    Each transition is checked with its own fields, never the union of
    unrelated transitions: the scheduler sends the implementation payload and
    the driver sends its exact revision or remediation payload. A ``payload``
    mapping validates the values actually dispatched by the driver. ``text``
    is the installed caller content, never a candidate workflow. When
    ``transition`` is omitted, implementation is always checked and richer
    transitions are checked only when the caller exposes them.
    """
    lines = text.splitlines()
    declared = dispatch_inputs(lines)
    if declared is None:
        return []  # not a dispatchable caller
    if (transition is None and payload is None
            and not any(name in declared for name in
                        ("task_mode", "issue_number", "admission_comment_id"))):
        return []
    jobs_index = next((i for i, line in enumerate(lines)
                       if indent(line) == 0 and content(line) == "jobs:"), None)
    jobs = job_blocks(lines, jobs_index) if jobs_index is not None else []
    task_jobs = [job for job in jobs
                 if CENTRAL.fullmatch(job["uses"] or "")
                 and CENTRAL.fullmatch(job["uses"])[1] == "opencode-ai-task.yml"]
    if task_interface is None:
        target = Path(central_root) / ".github/workflows" / "opencode-ai-task.yml"
        task_interface = call_interface(target) if target.exists() else None
    problems = []
    if payload is not None:
        sent = [(name, "" if value is None else str(value))
                for name, value in payload.items()]
        modes = [payload.get("task_mode") or transition]
        modes = [mode for mode in modes if mode]
    elif transition is not None:
        sent = dispatch_fields_for(central_root, transition)
        modes = [transition]
    else:
        options = declared.get("task_mode", {}).get("options") or []
        modes = ["implementation"]
        rich = "pr_number" in declared
        if rich and ("revision" in options or any(
                name in declared for name in ("comment_id", "continuation_handoff_id"))):
            modes.append("revision")
        if rich and ("remediation" in options or any(
                name in declared for name in ("remediation_event", "conflict_head",
                                              "conflict_base"))):
            modes.append("remediation")
        sent = []
    checked = []
    for mode in modes:
        mode_sent = sent if sent else dispatch_fields_for(central_root, mode)
        problems.extend(dispatch_problems(
            central_root, caller, declared, task_jobs, task_interface,
            mode, mode_sent, checked))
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
        elif required_checks is not None:
            expected = list(required_checks)
            if values != expected:
                problems.append(f"{caller}::required_checks: required check inventory "
                                f"drift from configured policy {expected!r} to "
                                f"{values!r}; proposed caller delta: align the "
                                "forwarded required_checks value with the policy")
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


def dispatch_problems(central_root, caller, declared, task_jobs,
                      task_interface, mode, sent, checked):
    """Problems for one transition payload, deduplicated across modes."""
    problems = []
    sent_names = [name for name, _ in sent]
    for name, _ in sent:
        if name not in declared and name not in checked:
            checked.append(name)
            problems.append(f"{caller}::workflow_dispatch: dispatch field {name} "
                            "is not declared (GitHub rejects the request with 422); "
                            f"proposed caller delta: declare workflow_dispatch input "
                            f"{name} (type: string) and forward {name}: "
                            f"${{{{ inputs.{name} }}}} to the task job")
    for name, meta in sorted(declared.items()):
        # An omitted input with a default is valid: GitHub applies the default.
        if meta["required"] and meta["default"] is None and name not in sent_names:
            message = (f"{caller}::workflow_dispatch: required input {name} "
                       "is never sent by the scheduler; proposed caller delta: "
                       f"remove required: true from {name} or supply a supported value")
            if message not in problems:
                problems.append(message)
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
    selected = transition_jobs(task_jobs, mode)
    if task_jobs and not selected:
        problems.append(f"{caller}: no reusable task job handles the {mode} "
                        "transition; proposed caller delta: add a task job for that mode")
    for job in selected:
        if task_interface is None:
            continue
        for name, expected in sent:
            if name not in declared or name not in task_interface["inputs"]:
                continue
            raw = job["with_values"].get(name)
            if raw is None:
                message = (f"{caller}::{job['name']}: dispatch input {name} "
                           "is declared but not forwarded; proposed caller delta: "
                           f"add {name}: ${{{{ inputs.{name} }}}} to {job['name']}")
                if message not in problems:
                    problems.append(message)
                continue
            reference = re.search(r"(?<![A-Za-z0-9_])inputs\.%s\b" % re.escape(name), raw)
            if reference:
                continue
            if expected and scalar(raw) == expected:
                continue
            message = (f"{caller}::{job['name']}: dispatch input {name} is declared "
                       f"but its value {raw!r} does not forward inputs.{name}; "
                       f"proposed caller delta: set {name}: ${{{{ inputs.{name} }}}}")
            if message not in problems:
                problems.append(message)
    return problems


def check_dispatch(central_root, caller, task_workflow=None, transition=None,
                   required_checks=None):
    """Validate the scheduler/driver dispatch payload against a caller file."""
    return check_dispatch_text(central_root, Path(caller).read_text(),
                               str(caller), task_workflow=task_workflow,
                               transition=transition,
                               required_checks=required_checks)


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


def live_caller_problems(central_root, text, caller, fetch, task_workflow=None,
                         transition=None, payload=None, required_checks=None):
    """Validate an installed caller against the exact reusable revisions.

    ``fetch(workflow_name, ref)`` returns the Central reusable workflow text at
    the ref the installed caller names (or raises LookupError/OSError when it
    cannot be read). Permission ceilings, required/extra inputs, secrets and
    nested reusable calls are walked against that installed revision, never
    the running checkout. The dispatch payload is then validated against the
    same installed task interface, per transition.
    """
    problems = []
    task_interface = None

    def walk(label, caller_text, location, current_ref, visited):
        nonlocal task_interface
        lines = caller_text.splitlines()
        jobs_index = next((i for i, line in enumerate(lines)
                           if indent(line) == 0 and content(line) == "jobs:"), None)
        if jobs_index is None:
            return
        base = workflow_permissions(lines)
        for job in job_blocks(lines, jobs_index):
            uses = job["uses"] or ""
            match = CENTRAL.fullmatch(uses)
            local = LOCAL.fullmatch(uses)
            if local:
                if location != "central":
                    continue
                name, ref = local[1], current_ref
            elif match:
                name, ref = match[1], match[2]
                if ref != "main" and not SHA.fullmatch(ref):
                    problems.append(
                        f"{label}::{job['name']}: central ref must be protected "
                        f"main or a full commit SHA, got {ref}")
            else:
                continue
            target_text = fetch(name, ref)
            if target_text is None:
                raise LookupError(f"reusable workflow {name}@{ref} unavailable")
            interface = call_interface_text(target_text)
            if name == "opencode-ai-task.yml" and task_interface is None:
                task_interface = interface
            for input_name, required in sorted(interface["inputs"].items()):
                if required and input_name not in job["inputs"]:
                    problems.append(f"{label}::{job['name']}: missing required input {input_name}")
            for input_name in sorted(job["inputs"]):
                if input_name not in interface["inputs"]:
                    problems.append(
                        f"{label}::{job['name']}: input {input_name} is not "
                        f"declared by {name}@{ref}; proposed caller delta: remove "
                        "it or align the caller with the installed revision")
            if not job["inherit"]:
                for secret_name, required in sorted(interface["secrets"].items()):
                    if required and secret_name not in job["secrets"]:
                        problems.append(f"{label}::{job['name']}: missing required secret {secret_name}")
            granted = job["permissions"] if job["permissions"] is not None else base
            for gap in satisfied(granted, interface["permissions"]):
                problems.append(f"{label}::{job['name']}: permission {gap}")
            key = (name, ref)
            if key not in visited:
                visited.add(key)
                walk(f"{name}@{ref}", target_text, "central", ref, visited)

    walk(caller, text, "consumer", None, set())
    problems.extend(check_dispatch_text(
        central_root, text, caller, task_workflow=task_workflow,
        transition=transition, payload=payload,
        task_interface=task_interface, required_checks=required_checks))
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("callers", nargs="+")
    parser.add_argument("--central-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--required-checks",
                        help="JSON list of configured required check names")
    args = parser.parse_args()
    required = None
    raw_checks = (args.required_checks
                  or os.environ.get("REQUIRED_CHECKS")
                  or os.environ.get("AI_REQUIRED_CHECKS"))
    if raw_checks:
        try:
            value = json.loads(raw_checks)
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                required = value
        except ValueError:
            pass
    problems = [problem for caller in args.callers
                for problem in check(args.central_root, caller)
                + check_dispatch(args.central_root, caller,
                                 required_checks=required)]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"Caller compatibility OK for {len(args.callers)} workflow file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
