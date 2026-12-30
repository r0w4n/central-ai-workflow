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
import hashlib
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
CENTRAL_REPO = "r0w4n/central-ai-workflow"
TASK_WORKFLOW_NAME = "opencode-ai-task.yml"
EXPR_BLOCK = re.compile(r"\$\{\{(.*?)\}\}", re.S)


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


class Symbol:
    """An expression result that is exactly one forwarding inputs.<name>."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name


class _Unknown:
    pass


UNKNOWN = _Unknown()


def _truthy(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        return value != ""
    if isinstance(value, (int, float)):
        return value != 0
    return True


def _tokenize_expression(text):
    tokens, index, length = [], 0, len(text)
    while index < length:
        char = text[index]
        if char.isspace():
            index += 1
            continue
        two = text[index:index + 2]
        if two in ("&&", "||", "==", "!="):
            tokens.append((two, two))
            index += 2
            continue
        if char in "!(),":
            tokens.append((char, char))
            index += 1
            continue
        if char == "'":
            cursor, value = index + 1, []
            while cursor < length:
                if text[cursor] == "'":
                    if cursor + 1 < length and text[cursor + 1] == "'":
                        value.append("'")
                        cursor += 2
                        continue
                    break
                value.append(text[cursor])
                cursor += 1
            if cursor >= length:
                return None
            tokens.append(("str", "".join(value)))
            index = cursor + 1
            continue
        match = re.match(r"[A-Za-z_][A-Za-z0-9_.-]*", text[index:])
        if match:
            tokens.append(("id", match.group(0)))
            index += len(match.group(0))
            continue
        return None
    return tokens


def _parse_expression(text):
    """Parse the supported expression subset, or None when unsupported."""
    tokens = _tokenize_expression(text)
    if tokens is None:
        return None
    position = [0]

    def peek():
        return tokens[position[0]] if position[0] < len(tokens) else (None, None)

    def take(kind=None):
        kind_now, value = peek()
        if kind_now is None or (kind is not None and kind_now != kind):
            raise ValueError("unexpected expression token")
        position[0] += 1
        return kind_now, value

    def parse_or():
        node = parse_and()
        while peek()[0] == "||":
            take("||")
            node = ("or", node, parse_and())
        return node

    def parse_and():
        node = parse_comparison()
        while peek()[0] == "&&":
            take("&&")
            node = ("and", node, parse_comparison())
        return node

    def parse_comparison():
        node = parse_unary()
        if peek()[0] in ("==", "!="):
            operator = take()[0]
            node = ("cmp", operator, node, parse_unary())
        return node

    def parse_unary():
        if peek()[0] == "!":
            take("!")
            return ("not", parse_unary())
        return parse_primary()

    def parse_primary():
        kind, value = peek()
        if kind == "(":
            take("(")
            node = parse_or()
            take(")")
            return node
        if kind == "str":
            take("str")
            return ("lit", value)
        if kind == "id":
            take("id")
            if peek()[0] == "(":
                take("(")
                arguments = []
                if peek()[0] != ")":
                    arguments.append(parse_or())
                    while peek()[0] == ",":
                        take(",")
                        arguments.append(parse_or())
                take(")")
                return ("call", value, arguments)
            if value == "true":
                return ("lit", True)
            if value == "false":
                return ("lit", False)
            if value == "null":
                return ("lit", None)
            return ("ref", value)
        raise ValueError("unexpected expression token")

    try:
        tree = parse_or()
        if position[0] != len(tokens):
            return None
    except ValueError:
        return None
    return tree


def _equal(left, right):
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    if isinstance(left, str) and isinstance(right, str):
        return left.lower() == right.lower()
    return left == right


def _eval_node(node, focus, known, event):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "ref":
        name = node[1]
        if name == "github.event_name":
            return event
        for prefix in ("inputs.", "github.event.inputs."):
            if name.startswith(prefix):
                key = name[len(prefix):]
                if key == focus:
                    return Symbol(key)
                if key in known:
                    return known[key]
                return Symbol(key)
        return UNKNOWN
    if kind == "not":
        value = _eval_node(node[1], focus, known, event)
        if isinstance(value, Symbol):
            return not _truthy(value.name) if value.name == focus else UNKNOWN
        if value is UNKNOWN:
            return UNKNOWN
        return not _truthy(value)
    if kind == "call":
        function, arguments = node[1], node[2]
        if function.lower() == "format" and len(arguments) >= 2:
            template = _eval_node(arguments[0], focus, known, event)
            values = [_eval_node(arg, focus, known, event) for arg in arguments[1:]]
            if isinstance(template, str):
                if template == "{0}" and len(values) == 1:
                    return values[0]
                if any(value is UNKNOWN or isinstance(value, Symbol)
                       for value in values):
                    return UNKNOWN
                try:
                    return template.format(*values)
                except (IndexError, KeyError, ValueError):
                    return UNKNOWN
        return UNKNOWN
    if kind == "and":
        left = _eval_node(node[1], focus, known, event)
        if isinstance(left, Symbol):
            if left.name != focus:
                return UNKNOWN
            left = Symbol(focus)
            return _eval_node(node[2], focus, known, event)
        if left is UNKNOWN:
            return UNKNOWN
        if not _truthy(left):
            return left
        return _eval_node(node[2], focus, known, event)
    if kind == "or":
        left = _eval_node(node[1], focus, known, event)
        if isinstance(left, Symbol):
            return left
        if left is UNKNOWN:
            return UNKNOWN
        if _truthy(left):
            return left
        return _eval_node(node[2], focus, known, event)
    if kind == "cmp":
        operator = node[1]
        left = _eval_node(node[2], focus, known, event)
        right = _eval_node(node[3], focus, known, event)
        if (left is UNKNOWN or right is UNKNOWN
                or isinstance(left, Symbol) or isinstance(right, Symbol)):
            return UNKNOWN
        equal = _equal(left, right)
        return equal if operator == "==" else not equal
    return UNKNOWN


def evaluate_expression(expression, focus=None, mode=None,
                        event="workflow_dispatch"):
    tree = _parse_expression(expression)
    if tree is None:
        return UNKNOWN
    known = {"task_mode": mode} if mode else {}
    try:
        return _eval_node(tree, focus, known, event)
    except (RecursionError, TypeError, ValueError):
        return UNKNOWN


def forwarding_status(raw, name, expected, mode):
    """Classify whether one with-value forwards inputs.<name> for a dispatch.

    Returns ``forwarded``, ``dropped`` or ``unknown``. Only unconditional
    forwarding forms are accepted for the actual workflow_dispatch event and
    task mode; a condition that resolves to a fallback under workflow_dispatch
    drops the value, and any unsupported expression is unknown, never verified.
    """
    raw = (raw or "").strip()
    if not raw:
        return "dropped"
    blocks = list(EXPR_BLOCK.finditer(raw))
    if not blocks:
        if expected and scalar(raw) == expected:
            return "forwarded"
        return "dropped"
    if (len(blocks) != 1 or raw[:blocks[0].start()].strip()
            or raw[blocks[0].end():].strip()):
        return "unknown"
    value = evaluate_expression(blocks[0].group(1), focus=name, mode=mode)
    if value is UNKNOWN:
        return "unknown"
    if isinstance(value, Symbol):
        return "forwarded" if value.name == name else "dropped"
    if (expected and not isinstance(value, bool)
            and str(value).lower() == str(expected).lower()):
        return "forwarded"
    return "dropped"


def job_runs_for_dispatch(job, mode):
    """Whether a job's if condition can run for workflow_dispatch, or None."""
    expression = (job.get("if") or "").strip()
    if not expression:
        return True
    expression = re.sub(r"^\$\{\{(.*)\}\}$", r"\1", expression, flags=re.S).strip()
    value = evaluate_expression(expression, mode=mode)
    if value is UNKNOWN or isinstance(value, Symbol):
        return None
    return _truthy(value)


def default_resolver(central_root, caller_dir=None):
    """Resolve reusable calls from the Central checkout and a local checkout."""
    root = Path(central_root).resolve()
    central_dir = root / ".github/workflows"
    local_dir = Path(caller_dir).resolve() if caller_dir is not None else central_dir

    def resolve(uses, repo, ref):
        uses = uses or ""
        local = LOCAL.fullmatch(uses)
        match = CENTRAL.fullmatch(uses)
        if local:
            target_repo = repo or CENTRAL_REPO
            directory = central_dir if target_repo == CENTRAL_REPO else local_dir
            target = directory / local[1]
            target_ref = ref or ""
        elif match:
            target_repo = CENTRAL_REPO
            target = central_dir / match[1]
            target_ref = match[2]
        else:
            return None
        if not target.exists():
            return None
        text = target.read_text()
        interface = call_interface_text(text)
        return {"task": target_repo == CENTRAL_REPO
                and target.name == TASK_WORKFLOW_NAME,
                "name": target.name, "repo": target_repo, "ref": target_ref,
                "text": text, "interface": interface,
                "label": f"{target.name}@{target_ref}" if target_ref else target.name}

    return resolve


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
                        required_checks=None, resolver=None, repo=None, ref=None):
    """Validate one production transition's payload against a caller.

    Each transition is checked with its own fields, never the union of
    unrelated transitions: the scheduler sends the implementation payload and
    the driver sends its exact revision or remediation payload. A ``payload``
    mapping validates the values actually dispatched by the driver. ``text``
    is the installed caller content, never a candidate workflow. When
    ``transition`` is omitted, implementation is always checked and richer
    transitions are checked only when the caller exposes them.

    A repository-local reusable call (a consumer router or Central's own local
    task call) is followed through ``resolver`` so the selected path is
    validated against the installed workflow text, not only the first hop.
    """
    lines = text.splitlines()
    declared = dispatch_inputs(lines)
    if declared is None:
        return []  # not a dispatchable caller
    if (transition is None and payload is None
            and not any(name in declared for name in
                        ("task_mode", "issue_number", "admission_comment_id"))):
        return []
    if resolver is None:
        resolver = default_resolver(central_root)
        repo = repo or CENTRAL_REPO
        ref = ref or ""
        if task_interface is None:
            target = Path(central_root) / ".github/workflows" / TASK_WORKFLOW_NAME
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
            central_root, caller, text, declared, task_interface, mode,
            mode_sent, checked, resolver, repo or "", ref or ""))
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


def _workflow_jobs(text):
    lines = text.splitlines()
    jobs_index = next((i for i, line in enumerate(lines)
                       if indent(line) == 0 and content(line) == "jobs:"), None)
    return job_blocks(lines, jobs_index) if jobs_index is not None else []


def _target_reaches_task(target, resolve, memo):
    key = (target["repo"], target["name"], target["ref"])
    if key in memo:
        return memo[key]
    memo[key] = False
    result = False
    for job in _workflow_jobs(target["text"]):
        child = resolve(job["uses"] or "", target["repo"], target["ref"])
        if child is None:
            continue
        if child["task"] or _target_reaches_task(child, resolve, memo):
            result = True
            break
    memo[key] = result
    return result


def _validate_dispatch_chain(caller, prefix, text, repo, ref, mode, sent,
                             declared_top, task_interface, resolve, problems,
                             memo, path):
    reachable = []
    for job in _workflow_jobs(text):
        target = resolve(job["uses"] or "", repo, ref)
        if target is None:
            continue
        if target["task"] or _target_reaches_task(target, resolve, memo):
            reachable.append((job, target))
    selected = transition_jobs([job for job, _ in reachable], mode)
    if reachable and not selected:
        message = (f"{caller}: no reusable task job handles the {mode} "
                   "transition; proposed caller delta: add a task job for that mode")
        if message not in problems:
            problems.append(message)
        return
    for job, target in reachable:
        if job not in selected:
            continue
        job_name = f"{prefix}::{job['name']}" if prefix else job["name"]
        runs = job_runs_for_dispatch(job, mode)
        if runs is False:
            message = (f"{caller}::{job_name}: task job does not run for a "
                       f"workflow_dispatch {mode} request; proposed caller delta: "
                       "let the task job run for workflow_dispatch")
            if message not in problems:
                problems.append(message)
            continue
        accepted = target["interface"] if target["task"] else task_interface
        if accepted is None:
            continue
        for name, expected in sent:
            if name not in declared_top or name not in accepted["inputs"]:
                continue
            raw = job["with_values"].get(name)
            if raw is None:
                message = (f"{caller}::{job_name}: dispatch input {name} "
                           "is declared but not forwarded; proposed caller delta: "
                           f"add {name}: ${{{{ inputs.{name} }}}} to {job['name']}")
                if message not in problems:
                    problems.append(message)
                continue
            status = forwarding_status(raw, name, expected, mode)
            if status == "forwarded":
                continue
            if status == "unknown":
                message = (f"{caller}::{job_name}: dispatch input {name} "
                           "forwarding cannot be verified for a workflow_dispatch "
                           f"request from {raw!r}; proposed caller delta: set "
                           f"{name}: ${{{{ inputs.{name} }}}}")
            else:
                message = (f"{caller}::{job_name}: dispatch input {name} is "
                           f"declared but its value {raw!r} does not forward "
                           f"inputs.{name} for a workflow_dispatch {mode} request; "
                           f"proposed caller delta: set {name}: "
                           f"${{{{ inputs.{name} }}}}")
            if message not in problems:
                problems.append(message)
        if target["task"]:
            continue
        key = (target["repo"], target["name"], target["ref"])
        if key in path:
            continue
        next_prefix = f"{prefix}::{target['label']}" if prefix else target["label"]
        _validate_dispatch_chain(
            caller, next_prefix, target["text"], target["repo"], target["ref"],
            mode, sent, declared_top, task_interface, resolve, problems,
            memo, path | {key})


def dispatch_problems(central_root, caller, text, declared, task_interface,
                      mode, sent, checked, resolve, repo, ref):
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
    _validate_dispatch_chain(
        caller, "", text, repo, ref, mode, sent, declared, task_interface,
        resolve, problems, {}, set())
    return problems


def check_dispatch(central_root, caller, task_workflow=None, transition=None,
                   required_checks=None):
    """Validate the scheduler/driver dispatch payload against a caller file."""
    path = Path(caller)
    return check_dispatch_text(central_root, path.read_text(), str(caller),
                               task_workflow=task_workflow,
                               transition=transition,
                               required_checks=required_checks,
                               resolver=default_resolver(central_root, path.parent),
                               repo="consumer", ref="")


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
                         transition=None, payload=None, required_checks=None,
                         repository=None, delivery_ref=None, evidence=None):
    """Validate an installed caller against the exact reusable revisions.

    ``fetch(repository, workflow_name, ref)`` returns the reusable workflow
    text at the exact repository and ref (or raises LookupError/OSError when it
    cannot be read). Repository-local calls are resolved against the installed
    caller's own repository and ref, including Central's own local task call,
    so a consumer or intermediate router cannot hide an unreadable, dropped or
    under-granted nested route. Permission ceilings, required/extra inputs,
    secrets and nested reusable calls are walked against the installed
    revision, never the running checkout. The dispatch payload is then
    validated against the same installed task interface, per transition, along
    the selected nested chain. ``evidence`` optionally collects the hash of
    every installed workflow read, so a correction behind a moving ref is
    detectable.
    """
    problems = []
    state = {"task_interface": None}
    cache = {}
    caller_repository = repository or ""
    caller_ref = delivery_ref if delivery_ref is not None else "main"

    def fetch_cached(repo, name, ref):
        key = (repo, name, ref)
        if key not in cache:
            target_text = fetch(repo, name, ref)
            if target_text is None:
                raise LookupError(
                    f"reusable workflow {name}@{ref} unavailable")
            cache[key] = target_text
            if evidence is not None:
                evidence.append(
                    f"{repo}:{name}@{ref}:"
                    + hashlib.sha256(target_text.encode("utf-8")).hexdigest())
        return cache[key]

    def resolve(uses, repo, ref):
        uses = uses or ""
        match = CENTRAL.fullmatch(uses)
        local = LOCAL.fullmatch(uses)
        if local:
            target_repo, target_name, target_ref = repo, local[1], ref
            if not target_repo:
                raise LookupError(
                    "installed caller repository is unknown for local reusable")
        elif match:
            target_repo = CENTRAL_REPO
            target_name = match[1]
            target_ref = match[2]
        else:
            return None
        target_text = fetch_cached(target_repo, target_name, target_ref)
        interface = call_interface_text(target_text)
        is_task = target_repo == CENTRAL_REPO and target_name == TASK_WORKFLOW_NAME
        if is_task and state["task_interface"] is None:
            state["task_interface"] = interface
        return {"task": is_task, "name": target_name, "repo": target_repo,
                "ref": target_ref, "text": target_text, "interface": interface,
                "label": f"{target_name}@{target_ref}"}

    def walk(label, caller_text, repo, ref, visited):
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
                target_repo, name, target_ref = repo, local[1], ref
                if not target_repo:
                    raise LookupError(
                        "installed caller repository is unknown for local reusable")
            elif match:
                target_repo = CENTRAL_REPO
                name, target_ref = match[1], match[2]
                if target_ref != "main" and not SHA.fullmatch(target_ref):
                    problems.append(
                        f"{label}::{job['name']}: central ref must be protected "
                        f"main or a full commit SHA, got {target_ref}")
            else:
                continue
            target_text = fetch_cached(target_repo, name, target_ref)
            interface = call_interface_text(target_text)
            is_task = target_repo == CENTRAL_REPO and name == TASK_WORKFLOW_NAME
            if is_task and state["task_interface"] is None:
                state["task_interface"] = interface
            for input_name, required in sorted(interface["inputs"].items()):
                if required and input_name not in job["inputs"]:
                    problems.append(f"{label}::{job['name']}: missing required input {input_name}")
            for input_name in sorted(job["inputs"]):
                if input_name not in interface["inputs"]:
                    problems.append(
                        f"{label}::{job['name']}: input {input_name} is not "
                        f"declared by {name}@{target_ref}; proposed caller delta: remove "
                        "it or align the caller with the installed revision")
            if not job["inherit"]:
                for secret_name, required in sorted(interface["secrets"].items()):
                    if required and secret_name not in job["secrets"]:
                        problems.append(f"{label}::{job['name']}: missing required secret {secret_name}")
            granted = job["permissions"] if job["permissions"] is not None else base
            for gap in satisfied(granted, interface["permissions"]):
                problems.append(f"{label}::{job['name']}: permission {gap}")
            key = (target_repo, name, target_ref)
            if key not in visited:
                visited.add(key)
                walk(f"{name}@{target_ref}", target_text, target_repo,
                     target_ref, visited)

    walk(caller, text, caller_repository, caller_ref, set())
    problems.extend(check_dispatch_text(
        central_root, text, caller, task_workflow=task_workflow,
        transition=transition, payload=payload,
        task_interface=state["task_interface"],
        required_checks=required_checks, resolver=resolve,
        repo=caller_repository, ref=caller_ref))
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
