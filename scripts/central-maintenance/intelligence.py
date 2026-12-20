#!/usr/bin/env python3
"""Generic project-intelligence backlog input for Central (#251).

Project intelligence is an *input* to the existing Central backlog, never a
second scheduler. A consumer declares a version-controlled prompt, the events
it cares about, the capabilities it requests and explicit budgets. Central runs
the bounded assessment in the ordinary hosted agent sandbox and this module
performs the deterministic, trusted-side work:

- validate the consumer configuration (capabilities are a closed allowlist and
  a prompt or repository file can never expand them),
- derive a stable event key and suppress self-triggered or replayed events,
- reserve and finish durable run records so an interrupted invocation resumes
  inside its bounded attempt and daily budgets,
- bind a run to a pinned revision and the exact prompt digest, and describe the
  ephemeral sandbox the hosted caller may provide,
- validate the structured assessment and its issue proposals,
- deduplicate proposals against open issues and within one assessment,
- refuse refinements of claimed, assigned, frozen or in-progress issues,
- enforce run, proposal and retry budgets,
- render an issue body with machine-readable provenance.

The module is deliberately pure. It reads no credentials, performs no network
access and writes nothing. A separate trusted publication step (documented in
``docs/project-intelligence.md``) applies an accepted plan with the existing
admission authority. Agent output, issue text and repository data are untrusted
data here, never authority.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from pathlib import Path

SCHEMA = 1
PROVENANCE_LABEL = "project-intelligence"
PROVENANCE_MARKER = re.compile(
    r"^<!-- central-project-intelligence v=1 project=(\S+) event=([0-9a-f]{64}) "
    r"proposal=([0-9a-f]{64}) -->$")
REPOSITORY = re.compile(r"[\w.-]+/[\w.-]+")
PROJECT = re.compile(r"[a-z0-9][a-z0-9-]{1,38}[a-z0-9]")
PROMPT_PATH = re.compile(r"\.central-ai/intelligence/[A-Za-z0-9._/-]+\.md")
PROMPT_DIRECTORY = ".central-ai/intelligence"
CONFIG_DIRECTORY = ".central-ai/intelligence"
MAX_CONFIGS = 5
STATE_MARKER = re.compile(
    r"^<!-- central-project-intelligence-state v=1 project=(\S+) -->$")
STATE_RETENTION_DAYS = 30
STATE_MAX_RUNS = 100
MAX_STATE_BODY = 60_000

# Central owns the capability vocabulary. A project may request a subset; it
# cannot invent one, and a prompt is never consulted for permissions.
ALLOWED_CAPABILITIES = ("shell", "browser", "research", "network")
ALLOWED_EVENTS = (
    "issues.opened",
    "issues.closed",
    "issues.labeled",
    "pull_request.closed",
    "deployment.status",
    "workflow_run.completed",
    "diagnostic.completed",
    "schedule.reconcile",
)
KINDS = ("new-issue", "refine-issue")
PRIORITIES = ("P0", "P1", "P2", "P3")
OUTCOMES = ("published", "no-op", "duplicate", "denied", "budget", "failed")
# The trusted next action is a function of the classified outcome. It is never
# copied from the untrusted assessment.
NEXT_ACTIONS = {
    "published": "trusted publication",
    "no-op": "none",
    "duplicate": "none",
    "denied": "none",
    "budget": "none",
    "failed": "none",
}
MAX_RUNTIME_MINUTES = 45
MAX_PROPOSALS = 5
MAX_RUNS_PER_DAY = 20
MAX_ATTEMPTS = 3
MAX_TITLE = 120
MAX_BODY = 60_000
# Operations the hosted sandbox must deny. The list is Central-owned policy and
# is never taken from a prompt or a project configuration.
DENIED_OPERATIONS = (
    "push-source",
    "create-pull-request",
    "apply-ai-task",
    "dispatch-worker",
    "edit-claimed-issue",
    "merge",
    "change-permissions",
    "write-production",
)
STATE_FIELDS = {"schema", "runs"}

# Fields an agent proposal may contain. Anything else is a denied attempt to
# change labels, permissions, state or another issue's frozen contract.
PROPOSAL_FIELDS = {
    "kind", "target", "title", "priority", "rationale", "evidence",
    "acceptance_criteria", "dependencies", "confidence",
}
CONFIG_FIELDS = {
    "schema", "project", "prompt", "events", "capabilities", "network_domains",
    "budgets", "publication",
}
BUDGET_FIELDS = {"max_runtime_minutes", "max_proposals", "max_runs_per_day"}
PUBLICATION_FIELDS = {"labels", "max_new_issues_per_day"}


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def parse_time(value):
    require(isinstance(value, str) and value, "Invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid timestamp") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def format_time(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bounded_int(value, low, high, name):
    require(type(value) is int and low <= value <= high,
            f"{name} must be an integer between {low} and {high}")


def validate_config(config):
    """Validate a consumer-owned project-intelligence declaration.

    Returns a normalised copy. Unknown fields, events or capabilities fail
    closed; the requested capability set is always intersected with Central's
    allowlist rather than extended by consumer input.
    """
    require(isinstance(config, dict), "Configuration must be an object")
    unknown = sorted(set(config) - CONFIG_FIELDS)
    require(not unknown, f"Unknown configuration fields: {', '.join(unknown)}")
    require(config.get("schema") == SCHEMA, f"schema must be {SCHEMA}")
    require(PROJECT.fullmatch(config.get("project") or ""),
            "project must be a short lower-case identifier")
    require(PROMPT_PATH.fullmatch(config.get("prompt") or "") and
            ".." not in (config.get("prompt") or ""),
            "prompt must be a version-controlled .central-ai/intelligence/*.md path")
    events = config.get("events")
    require(isinstance(events, list) and events, "events must be a non-empty list")
    require(len(events) == len(set(events)), "events must be unique")
    for event in events:
        require(event in ALLOWED_EVENTS, f"Unsupported event: {event}")
    capabilities = config.get("capabilities") or []
    require(isinstance(capabilities, list), "capabilities must be a list")
    require(len(capabilities) == len(set(capabilities)),
            "capabilities must be unique")
    for capability in capabilities:
        require(capability in ALLOWED_CAPABILITIES,
                f"Unsupported capability: {capability}")
    domains = config.get("network_domains") or []
    require(isinstance(domains, list), "network_domains must be a list")
    if domains:
        require("network" in capabilities,
                "network_domains requires the network capability")
    for domain in domains:
        require(isinstance(domain, str) and re.fullmatch(
            r"[a-z0-9*][a-z0-9.*-]*\.[a-z]{2,}", domain),
            f"Invalid network domain: {domain}")
    budgets = config.get("budgets") or {}
    require(isinstance(budgets, dict), "budgets must be an object")
    unknown = sorted(set(budgets) - BUDGET_FIELDS)
    require(not unknown, f"Unknown budget fields: {', '.join(unknown)}")
    _bounded_int(budgets.get("max_runtime_minutes", 30), 1,
                 MAX_RUNTIME_MINUTES, "max_runtime_minutes")
    _bounded_int(budgets.get("max_proposals", 3), 1, MAX_PROPOSALS,
                 "max_proposals")
    _bounded_int(budgets.get("max_runs_per_day", 4), 1, MAX_RUNS_PER_DAY,
                 "max_runs_per_day")
    publication = config.get("publication") or {}
    require(isinstance(publication, dict), "publication must be an object")
    unknown = sorted(set(publication) - PUBLICATION_FIELDS)
    require(not unknown, f"Unknown publication fields: {', '.join(unknown)}")
    labels = publication.get("labels") or []
    require(isinstance(labels, list), "publication labels must be a list")
    for label in labels:
        require(isinstance(label, str) and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9 _.:-]{0,49}", label),
            f"Invalid publication label: {label}")
    require("ai-task" not in labels,
            "publication labels cannot grant the implementation trigger")
    _bounded_int(publication.get("max_new_issues_per_day", 2), 1, 10,
                 "max_new_issues_per_day")
    return {
        "schema": SCHEMA,
        "project": config["project"],
        "prompt": config["prompt"],
        "events": list(events),
        "capabilities": list(capabilities),
        "network_domains": list(domains),
        "budgets": {
            "max_runtime_minutes": budgets.get("max_runtime_minutes", 30),
            "max_proposals": budgets.get("max_proposals", 3),
            "max_runs_per_day": budgets.get("max_runs_per_day", 4),
        },
        "publication": {
            "labels": list(labels),
            "max_new_issues_per_day": publication.get(
                "max_new_issues_per_day", 2),
        },
    }


def discover_configs(root):
    """Find the project-intelligence declarations in one pinned checkout.

    Installing the thin caller is the opt-in: there is no workflow input or
    repository variable that enables a project. Every ``*.json`` directly
    under ``.central-ai/intelligence`` is one project declaration, validated
    with the same closed contract as any other configuration input. Duplicate
    project names are rejected because provenance and durable state are keyed
    by project.
    """
    directory = Path(root) / CONFIG_DIRECTORY
    if not directory.exists():
        return []
    require(directory.is_dir() and not directory.is_symlink(),
            "Project intelligence configuration directory must be a real directory")
    entries = []
    names = set()
    for path in sorted(directory.glob("*.json")):
        require(path.is_file() and not path.is_symlink(),
                f"Project intelligence configuration must be a regular file: {path.name}")
        config = validate_config(load(path))
        require(config["project"] not in names,
                f"Duplicate project intelligence project: {config['project']}")
        names.add(config["project"])
        entries.append({
            "path": path.relative_to(root).as_posix(),
            "project": config["project"],
            "config": config,
        })
        require(len(entries) <= MAX_CONFIGS,
                f"At most {MAX_CONFIGS} project intelligence configurations are supported")
    return entries


def event_key(event):
    """Stable identity of one delivered event.

    GitHub may deliver the same event more than once, and a workflow may be
    re-run. The delivery id plus the object identity and head ref make a replay
    a no-op while a genuinely new event gets a new key.
    """
    require(isinstance(event, dict), "Event must be an object")
    for field in ("delivery", "event", "action", "repository"):
        require(isinstance(event.get(field), str) and event[field],
                f"Event is missing {field}")
    require(REPOSITORY.fullmatch(event["repository"]),
            "Event has an invalid repository")
    target = event.get("object") or {}
    require(isinstance(target.get("id"), (int, str)) and target.get("id") != "",
            "Event is missing object id")
    return digest({
        "delivery": event["delivery"],
        "event": event["event"],
        "action": event["action"],
        "repository": event["repository"],
        "object": {"kind": target.get("kind") or "", "id": target["id"]},
        "ref": event.get("ref") or "",
    })


def event_name(event):
    """Normalised ``<event>.<action>`` name used by the subscription contract."""
    require(isinstance(event, dict), "Event must be an object")
    for field in ("event", "action"):
        require(isinstance(event.get(field), str) and event[field],
                f"Event is missing {field}")
    return f"{event['event']}.{event['action']}"


def event_subscribed(config, event):
    """Whether this project configured the delivered event.

    The configured event list is the only wake-up authority. An event the
    project did not subscribe to never reserves a run, produces a sandbox plan
    or accepts an assessment, so an unrelated repository event cannot consume
    the project's budget.
    """
    return event_name(event) in config["events"]


def self_generated(event, actor, labels, automation_actor):
    """Prevent the intelligence agent from re-triggering itself.

    This capability creates backlog issues, so an issue event caused by the
    automation identity, or carrying the provenance label it writes, is never
    an input to a new assessment. Other event kinds are not suppressed merely
    because automation produced them: a diagnostic dispatch or a workflow
    completion from a bot can be a legitimate wake-up.
    """
    if PROVENANCE_LABEL in (labels or []):
        return True
    if event.get("event") != "issues":
        return False
    return (actor or "").lower() == (automation_actor or "").lower()


def run_state(state, key, now, max_attempts=MAX_ATTEMPTS):
    """Reconcile a previous invocation for the same event key.

    Terminal outcomes are never replayed. Failed attempts and interrupted
    (expired) runs share the bounded attempt budget, so repeated crashes or
    timeouts cannot retry forever.
    """
    runs = [run for run in (state.get("runs") or [])
            if run.get("event_key") == key]
    if any(run.get("outcome") in OUTCOMES and
           run.get("outcome") != "failed" for run in runs):
        return {"decision": "skip", "reason": "event already has a terminal outcome"}
    started = [run for run in runs if run.get("outcome") == "started"]
    if started:
        deadline = parse_time(started[-1]["started_at"]) + timedelta(
            minutes=started[-1].get("max_runtime_minutes", 30))
        if now < deadline:
            return {"decision": "skip", "reason": "assessment still running"}
    failed = [run for run in runs if run.get("outcome") == "failed"]
    # Every started run still in state is expired once the latest one is: they
    # are interrupted attempts and must consume the same budget as failures.
    attempts = len(failed) + len(started)
    if attempts >= max_attempts:
        return {"decision": "exhausted",
                "reason": f"{attempts} interrupted or failed attempts for this event"}
    if started:
        return {"decision": "retry", "reason": "interrupted assessment expired"}
    return {"decision": "retry" if failed else "run",
            "reason": "retry after a bounded failure" if failed else "new event"}


def terminal_outcome(state, key):
    """The recorded terminal outcome for an event key, or ``None``.

    ``run_state`` deliberately returns one skip decision for both a still
    running assessment and a terminal replay. Publication needs to distinguish
    them before it performs any durable write.
    """
    for run in state.get("runs") or []:
        if (run.get("event_key") == key and run.get("outcome") in OUTCOMES and
                run.get("outcome") != "failed"):
            return run["outcome"]
    return None


def _rolling_runs(state, now):
    cutoff = now - timedelta(days=1)
    runs = []
    for run in state.get("runs") or []:
        if run.get("outcome") not in OUTCOMES and run.get("outcome") != "started":
            continue
        stamp = run.get("finished_at") or run.get("started_at")
        if parse_time(stamp) >= cutoff:
            runs.append(run)
    return runs


def within_budget(config, state, now):
    """Check the rolling-day run budget and the proposal budget.

    In-flight (``started``) runs are counted in the rolling window: the budget
    is reserved when a run starts, not only when it finishes, so concurrent
    assessments cannot exceed ``max_runs_per_day``.
    """
    runs = _rolling_runs(state, now)
    limit = config["budgets"]["max_runs_per_day"]
    if len(runs) >= limit:
        return {"allowed": False, "reason": f"daily run budget exhausted ({len(runs)}/{limit})"}
    published = sum(run.get("published_issues", 0) for run in runs)
    issue_limit = config["publication"]["max_new_issues_per_day"]
    if published >= issue_limit:
        return {"allowed": False,
                "reason": f"daily issue budget exhausted ({published}/{issue_limit})"}
    return {"allowed": True, "reason": "within budget"}


def remaining_issue_budget(config, state, now):
    """How many backlog issues this project may still create in the window."""
    published = sum(run.get("published_issues", 0)
                    for run in _rolling_runs(state, now))
    return max(0, config["publication"]["max_new_issues_per_day"] - published)


def validate_state(state):
    """Validate a persisted run-state document.

    The hosted caller owns durability (an artifact, a state issue or a small
    committed document); this function only defines the shape and fails closed
    on unknown fields or malformed records.
    """
    require(isinstance(state, dict), "State must be an object")
    unknown = sorted(set(state) - STATE_FIELDS)
    require(not unknown, f"Unknown state fields: {', '.join(unknown)}")
    require(state.get("schema", SCHEMA) == SCHEMA, f"schema must be {SCHEMA}")
    runs = state.get("runs") or []
    require(isinstance(runs, list), "state runs must be a list")
    normalised = []
    for run in runs:
        require(isinstance(run, dict), "Each state run must be an object")
        require(isinstance(run.get("event_key"), str) and run["event_key"],
                "State run is missing event_key")
        outcome = run.get("outcome")
        require(outcome in OUTCOMES or outcome == "started",
                f"Unsupported state outcome: {outcome}")
        if outcome == "started":
            parse_time(run.get("started_at"))
            if "max_runtime_minutes" in run:
                _bounded_int(run["max_runtime_minutes"], 1, MAX_RUNTIME_MINUTES,
                             "max_runtime_minutes")
        else:
            parse_time(run.get("finished_at"))
            if "published_issues" in run:
                _bounded_int(run["published_issues"], 0, 10,
                             "published_issues")
        normalised.append(dict(run))
    return {"schema": SCHEMA, "runs": normalised}


def begin_run(state, config, event, now):
    """Reserve one run and return the decision plus the updated state.

    A reservation is written before any agent work starts, so a crash leaves an
    expiring ``started`` record instead of a silent gap. Replayed events and
    exhausted budgets reserve nothing. The caller persists ``state``.
    """
    state = validate_state(state)
    key = event_key(event)
    if not event_subscribed(config, event):
        return {"decision": "skip", "reason": "event is not subscribed",
                "state": state}
    decision = run_state(state, key, now)
    if decision["decision"] not in ("run", "retry"):
        return {**decision, "state": state}
    budget = within_budget(config, state, now)
    if not budget["allowed"]:
        return {"decision": "budget", "reason": budget["reason"],
                "state": state}
    run = {
        "event_key": key,
        "outcome": "started",
        "started_at": format_time(now),
        "max_runtime_minutes": config["budgets"]["max_runtime_minutes"],
    }
    return {"decision": decision["decision"], "reason": decision["reason"],
            "state": {"schema": SCHEMA, "runs": [*state["runs"], run]}}


def finish_run(state, event, outcome, now, published_issues=0):
    """Record a terminal outcome for the reserved run.

    Recording is idempotent: a replay after a terminal outcome changes nothing.
    A failed attempt stays retryable until the bounded attempt budget is spent.
    """
    state = validate_state(state)
    require(outcome in OUTCOMES, f"Unsupported outcome: {outcome}")
    require(type(published_issues) is int and published_issues >= 0,
            "published_issues must be a non-negative integer")
    key = event_key(event)
    runs = [dict(run) for run in state["runs"]]
    if any(run["event_key"] == key and run["outcome"] in OUTCOMES and
           run["outcome"] != "failed" for run in runs):
        return {"recorded": False, "reason": "event already has a terminal outcome",
                "state": state}
    reserved = [index for index, run in enumerate(runs)
                if run["event_key"] == key and run["outcome"] == "started"]
    if not reserved:
        return {"recorded": False, "reason": "no reserved run for this event",
                "state": state}
    run = runs[reserved[-1]]
    run["outcome"] = outcome
    run["finished_at"] = format_time(now)
    if published_issues:
        run["published_issues"] = published_issues
    return {"recorded": True, "reason": "recorded",
            "state": {"schema": SCHEMA, "runs": runs}}


def read_state(path):
    """Load a durable run-state document, or an empty one on first use.

    The caller decides *where* the document is durable (a workflow artifact, a
    state issue or a small committed file); this function only reads it back
    through the same fail-closed validation as any other state input.
    """
    path = Path(path)
    if not path.exists():
        return {"schema": SCHEMA, "runs": []}
    return validate_state(load(path))


def write_state(path, state):
    """Validate and atomically replace a durable run-state document.

    A temporary sibling plus ``os.replace`` means a crash never leaves a
    half-written document that a later invocation would trust.
    """
    state = validate_state(state)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return state


def state_issue_title(project):
    return f"Central project intelligence state ({project})"


def render_state_issue(project, state):
    """Render one durable state issue body with an exact leading marker.

    The issue is the caller-owned durable store: every invocation reads the
    same document, so budgets and event replay survive a new runner. It is
    rendered compactly and pruned before writing because an issue body is
    bounded.
    """
    state = validate_state(state)
    body = "\n".join([
        f"<!-- central-project-intelligence-state v=1 project={project} -->",
        "Durable invocation state for the project intelligence capability. "
        "This issue is machine-managed; do not edit its body.",
        json.dumps(state, sort_keys=True, separators=(",", ":")),
        "",
    ])
    require(len(body) <= MAX_STATE_BODY,
            "Project intelligence state is too large; prune it before writing")
    return body


def parse_state_issue(body, project):
    """Read back a state issue body, failing closed on corruption.

    Only the leading marker is trusted. A body that belongs to another project,
    has no marker, or contains an invalid state document is refused rather than
    silently reset, so corruption cannot release budgets.
    """
    lines = (body or "").splitlines()
    match = STATE_MARKER.match(lines[0]) if lines else None
    require(match is not None,
            "State issue does not begin with a project intelligence marker")
    require(match[1] == project,
            f"State issue belongs to project {match[1]}, not {project}")
    document = "\n".join(lines[1:]).strip()
    start = document.find("{")
    require(start >= 0, "State issue is missing its state document")
    try:
        state, _ = json.JSONDecoder().raw_decode(document[start:])
    except json.JSONDecodeError as exc:
        raise ValueError("State issue contains invalid JSON") from exc
    return validate_state(state)


def prune_state(state, now, retention_days=STATE_RETENTION_DAYS,
                max_runs=STATE_MAX_RUNS):
    """Bound the durable document so it cannot grow without limit.

    In-flight reservations are always kept (they still protect the runtime
    deadline and attempt budget). Finished runs are kept for the replay window
    and then by recency up to ``max_runs``.
    """
    state = validate_state(state)
    cutoff = now - timedelta(days=retention_days)
    kept = []
    for run in state["runs"]:
        if run["outcome"] == "started":
            deadline = parse_time(run["started_at"]) + timedelta(
                minutes=run.get("max_runtime_minutes", 30))
            if now < deadline:
                kept.append(run)
            else:
                # An expired reservation is an interrupted attempt. Keep its
                # budget effect but stop treating it as in flight forever.
                kept.append({**run, "outcome": "failed",
                             "finished_at": format_time(deadline)})
            continue
        stamp = parse_time(run.get("finished_at") or run.get("started_at"))
        if stamp >= cutoff:
            kept.append(run)
    require(max_runs >= 1, "max_runs must be positive")
    if len(kept) > max_runs:
        started = [run for run in kept if run["outcome"] == "started"]
        finished = [run for run in kept if run["outcome"] != "started"]
        room = max(0, max_runs - len(started))
        finished = sorted(
            finished,
            key=lambda run: parse_time(run.get("finished_at") or run["started_at"]),
            reverse=True)[:room]
        selected = {id(run) for run in started + finished}
        kept = [run for run in kept if id(run) in selected]
    return validate_state({"schema": SCHEMA, "runs": kept})


def _state_lock(path):
    """Serialise read-modify-write transitions on one state document.

    Concurrent invocations for different events share the rolling-day budget,
    so the load/decide/save sequence must not interleave. The lock is released
    when the returned handle is closed.
    """
    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX hosts
        return handle
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def reserve_run(path, config, event, now):
    """Durably reserve one assessment under a locked read-modify-write.

    This is the transition a hosted caller performs *before* starting agent
    work: an interrupted invocation leaves a persisted expiring reservation,
    and a replay across processes sees it.
    """
    handle = _state_lock(path)
    try:
        state = read_state(path)
        result = begin_run(state, config, event, now)
        if result["state"] != state:
            write_state(path, result["state"])
        return result
    finally:
        handle.close()


def complete_run(path, event, outcome, now, published_issues=0):
    """Durably record a terminal outcome under the same locked transition."""
    handle = _state_lock(path)
    try:
        state = read_state(path)
        result = finish_run(state, event, outcome, now, published_issues)
        if result["state"] != state:
            write_state(path, result["state"])
        return result
    finally:
        handle.close()


def load_prompt(root, config):
    """Read the project prompt from the pinned approved checkout.

    The real path is resolved before the containment check, so a symlink cannot
    escape `.central-ai/intelligence/`. The digest binds provenance to the exact
    prompt revision; capability authority still comes only from Central's
    allowlist, never from the prompt text.
    """
    base = (Path(root) / ".central-ai/intelligence").resolve()
    path = (Path(root) / config["prompt"]).resolve()
    require(path.is_file(), "prompt file was not found in the pinned revision")
    require(path == base or base in path.parents,
            "prompt must stay inside .central-ai/intelligence")
    text = path.read_text(encoding="utf-8")
    return {
        "path": config["prompt"],
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "text": text,
    }


CODEOWNERS_LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")


def codeowners_patterns(root):
    """Read path patterns from the pinned revision's CODEOWNERS file.

    Prompt protection is evidence only when it comes from the same pinned
    checkout as the prompt. The caller does not get to assert the patterns:
    owner names and comments are discarded here, and a missing or empty file
    fails closed. GitHub still enforces the protection; this only reports it.
    """
    root = Path(root)
    path = next((root / candidate for candidate in CODEOWNERS_LOCATIONS
                 if (root / candidate).is_file()), None)
    require(path is not None,
            "No CODEOWNERS file was found in the pinned revision")
    patterns = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line.split()[0])
    require(patterns, "CODEOWNERS contains no path patterns")
    return patterns


def prompt_protection(config):
    """The protection a consumer repository must apply to prompt content.

    A prompt is part of the capability's authority surface even though it
    cannot grant capabilities: it defines objectives and methods. It therefore
    has to be reviewed like any other trusted configuration.
    """
    return {
        "schema": SCHEMA,
        "prompt": config["prompt"],
        "directory": PROMPT_DIRECTORY + "/",
        "required_patterns": [PROMPT_DIRECTORY + "/**"],
        "owner_approval": "required",
        "revision": "pinned approved revision only",
    }


def _protection_covers(pattern, path):
    """Whether one ruleset/CODEOWNERS path glob covers ``path``.

    Only path patterns are accepted; the caller strips a CODEOWNERS owner. A
    trailing slash means the whole directory, and a plain prefix covers its
    descendants, matching the intent of both rulesets and CODEOWNERS.
    """
    require(isinstance(pattern, str) and pattern.strip(),
            "Protection patterns must be non-empty strings")
    value = pattern.strip().lstrip("/")
    if value.endswith("/"):
        value += "**"
    if value in ("*", "**"):
        return True
    if fnmatchcase(path, value):
        return True
    prefix = value.rstrip("*").rstrip("/")
    return bool(prefix) and (path == prefix or path.startswith(prefix + "/"))


def verify_prompt_protection(config, patterns):
    """Check that repository protection covers the configured prompt path.

    ``patterns`` are the path globs from the consumer's ruleset or CODEOWNERS
    as read from the pinned approved revision. The result is evidence for the
    hosted caller; it never expands capabilities.
    """
    require(isinstance(patterns, list) and patterns,
            "At least one protection pattern is required")
    matched = sorted({pattern for pattern in patterns
                      if _protection_covers(pattern, config["prompt"])})
    require(matched,
            "prompt path is not covered by repository protection")
    return {**prompt_protection(config), "verified": True,
            "matched_patterns": matched}



def execution_plan(config, event, state, now, revision, prompt_digest):
    """Describe the bounded sandbox for one event; it grants nothing itself.

    The hosted caller must be allowed to act only when ``allowed`` is true, must
    check out exactly ``revision``, must run with read-only repository access,
    no publication credentials and the listed capabilities/domains, and must
    deny every operation in ``denied_operations``.
    """
    require(isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision),
            "revision must be a full lowercase 40-character commit SHA")
    require(isinstance(prompt_digest, str) and
            re.fullmatch(r"[0-9a-f]{64}", prompt_digest),
            "prompt_digest must be a sha256 hex digest")
    state = validate_state(state)
    key = event_key(event)
    if not event_subscribed(config, event):
        decision = {"decision": "skip", "reason": "event is not subscribed"}
    else:
        decision = run_state(state, key, now)
        budget = within_budget(config, state, now)
        if not budget["allowed"]:
            decision = {"decision": "budget", "reason": budget["reason"]}
    return {
        "schema": SCHEMA,
        "project": config["project"],
        "event_key": key,
        "decision": decision["decision"],
        "reason": decision["reason"],
        "allowed": decision["decision"] in ("run", "retry"),
        "revision": revision,
        "prompt_digest": prompt_digest,
        "workspace": "ephemeral",
        "repository_access": "read-only",
        "capabilities": list(config["capabilities"]),
        "network_domains": list(config["network_domains"]),
        "max_runtime_minutes": config["budgets"]["max_runtime_minutes"],
        "publication_credentials": [],
        "denied_operations": list(DENIED_OPERATIONS),
    }


def _labels(issue):
    return sorted(label if isinstance(label, str) else (label.get("name") or "")
                  for label in issue.get("labels") or [])


def _eligible_refinement_target(issue):
    """An existing issue may be refined only while it is unclaimed.

    A claimed issue has a frozen contract. Assignments are owner holds, and an
    existing AI branch, pull request or admission claim means delivery owns it.
    """
    if (issue.get("state") or "").lower() != "open":
        return "target issue is not open"
    if issue.get("assignees"):
        return "target issue is assigned (owner hold)"
    if issue.get("frozen") or "frozen" in _labels(issue):
        return "target issue contract is frozen"
    if issue.get("active_claim"):
        return "target issue has an active admission claim"
    if issue.get("branch_exists"):
        return "target issue already has an AI branch"
    if issue.get("open_pr"):
        return "target issue already has an open pull request"
    return None


def proposal_fingerprint(proposal):
    """Content identity used for deduplication across events and runs."""
    return digest({
        "kind": proposal["kind"],
        "target": proposal.get("target"),
        "title": " ".join((proposal.get("title") or "").lower().split()),
        "acceptance_criteria": [
            " ".join(str(item).lower().split())
            for item in proposal.get("acceptance_criteria") or []],
    })


def existing_fingerprints(backlog, project=None):
    """Fingerprints already published, recovered from the leading marker.

    Only the first line is trusted provenance: an issue body also contains
    untrusted proposal text, so a marker-looking line further down must never
    poison deduplication. When ``project`` is given, a marker from another
    project is ignored.
    """
    found = {}
    for issue in backlog or []:
        if (issue.get("state") or "").lower() != "open":
            continue
        lines = (issue.get("body") or "").splitlines()
        match = PROVENANCE_MARKER.match(lines[0]) if lines else None
        if not match:
            continue
        if project is not None and match[1] != project:
            continue
        found.setdefault(match[3], []).append(issue.get("number"))
    return found


def neutralise(value):
    """Escape HTML comment openers in untrusted text.

    Proposal fields are rendered into a trusted issue body. Neutralising the
    opener keeps untrusted text from ever looking like provenance or hiding
    content from a reader.
    """
    return value.replace("<!--", "&lt;!--")


def validate_proposal(proposal, backlog, max_proposals=MAX_PROPOSALS):
    """Validate one untrusted proposal and return a normalised copy."""
    require(isinstance(proposal, dict), "Proposal must be an object")
    unknown = sorted(set(proposal) - PROPOSAL_FIELDS)
    require(not unknown,
            "Proposal contains unauthorised fields: " + ", ".join(unknown))
    kind = proposal.get("kind")
    require(kind in KINDS, f"Unsupported proposal kind: {kind}")
    target = proposal.get("target")
    if kind == "new-issue":
        require(target in (None, 0), "A new issue proposal cannot target an issue")
    else:
        require(type(target) is int and target > 0,
                "A refinement must target an existing issue number")
    title = proposal.get("title")
    require(isinstance(title, str) and 10 <= len(title.strip()) <= MAX_TITLE,
            f"Proposal title must be 10-{MAX_TITLE} characters")
    require("\n" not in title, "Proposal title must be one line")
    require(proposal.get("priority") in PRIORITIES,
            "Proposal priority must be P0-P3")
    rationale = proposal.get("rationale")
    require(isinstance(rationale, str) and rationale.strip(),
            "Proposal needs a rationale")
    evidence = proposal.get("evidence")
    require(isinstance(evidence, list) and evidence,
            "Proposal needs at least one evidence item")
    for item in evidence:
        require(isinstance(item, str) and item.strip(),
                "Evidence items must be non-empty strings")
    criteria = proposal.get("acceptance_criteria")
    require(isinstance(criteria, list) and criteria,
            "Proposal needs acceptance criteria")
    for item in criteria:
        require(isinstance(item, str) and item.strip(),
                "Acceptance criteria must be non-empty strings")
    dependencies = proposal.get("dependencies") or []
    require(isinstance(dependencies, list), "dependencies must be a list")
    for dependency in dependencies:
        require(type(dependency) is int and dependency > 0,
                "Dependencies must be issue numbers")
    confidence = proposal.get("confidence")
    require(type(confidence) in (int, float) and 0 <= confidence <= 1,
            "confidence must be between 0 and 1")
    if kind == "refine-issue":
        match = next((issue for issue in backlog or []
                      if issue.get("number") == target), None)
        require(match is not None, f"Refinement target #{target} was not found")
        reason = _eligible_refinement_target(match)
        require(reason is None, reason)
    return {
        "kind": kind,
        "target": target if kind == "refine-issue" else None,
        "title": title.strip(),
        "priority": proposal["priority"],
        "rationale": rationale.strip(),
        "evidence": [item.strip() for item in evidence],
        "acceptance_criteria": [item.strip() for item in criteria],
        "dependencies": sorted(set(dependencies)),
        "confidence": confidence,
    }


def validate_assessment(config, assessment, event, backlog, now):
    """Validate an agent assessment and classify every proposal.

    The result is a machine-readable record with a terminal outcome. It grants
    no publication authority: ``accepted`` proposals still go through the
    trusted publication step and the ordinary Central admission policy.
    """
    require(isinstance(assessment, dict), "Assessment must be an object")
    require(assessment.get("schema") == SCHEMA, f"schema must be {SCHEMA}")
    require(assessment.get("project") == config["project"],
            "Assessment project does not match configuration")
    key = event_key(event)
    require(event_subscribed(config, event),
            "Assessment event is not subscribed by the configuration")
    require(assessment.get("event_key") == key,
            "Assessment is for a different event")
    proposals = assessment.get("proposals")
    require(isinstance(proposals, list), "proposals must be a list")
    require(len(proposals) <= config["budgets"]["max_proposals"],
            f"At most {config['budgets']['max_proposals']} proposals are allowed")
    known = existing_fingerprints(backlog, config["project"])
    seen = set()
    accepted, duplicates, denied = [], [], []
    for index, raw in enumerate(proposals):
        try:
            proposal = validate_proposal(raw, backlog)
        except ValueError as exc:
            denied.append({"index": index, "reason": str(exc)})
            continue
        fingerprint = proposal_fingerprint(proposal)
        if fingerprint in known:
            duplicates.append({"index": index, "fingerprint": fingerprint,
                               "issues": known[fingerprint]})
            continue
        if fingerprint in seen:
            duplicates.append({"index": index, "fingerprint": fingerprint,
                               "issues": []})
            continue
        seen.add(fingerprint)
        accepted.append({**proposal, "fingerprint": fingerprint})
    summary = assessment.get("summary")
    require(summary is None or isinstance(summary, str),
            "summary must be a string")
    no_op_reason = assessment.get("no_op_reason")
    require(no_op_reason is None or (isinstance(no_op_reason, str) and
                                    no_op_reason.strip()),
            "no_op_reason must be a non-empty string")
    if not proposals:
        require(no_op_reason,
                "An empty assessment must explain why it is a no-op")
    if accepted:
        outcome = "published"
    elif duplicates and not denied:
        outcome = "duplicate"
    elif denied:
        outcome = "denied"
    else:
        outcome = "no-op"
    return {
        "schema": SCHEMA,
        "project": config["project"],
        "event_key": key,
        "generated_at": format_time(now),
        "outcome": outcome,
        "summary": (summary or "")[:2_000],
        "no_op_reason": no_op_reason,
        # Derived from the trusted classification, never from agent output.
        "next_action": NEXT_ACTIONS[outcome],
        "accepted": accepted,
        "duplicates": duplicates,
        "denied": denied,
    }


def bound_publication(report, remaining):
    """Apply the remaining daily issue budget to a classified assessment.

    The run budget is reserved before the agent starts, but one assessment can
    still contain more accepted proposals than the remaining issue budget. The
    excess is recorded as denied (never silently dropped) and the outcome and
    next action are re-derived from the bounded result.
    """
    require(type(remaining) is int and remaining >= 0,
            "remaining issue budget must be a non-negative integer")
    accepted = report.get("accepted") or []
    if len(accepted) <= remaining:
        return report
    kept = accepted[:remaining]
    excess = [{
        "index": None,
        "fingerprint": proposal["fingerprint"],
        "reason": "daily issue budget exhausted",
    } for proposal in accepted[remaining:]]
    denied = list(report.get("denied") or []) + excess
    if kept:
        outcome = "published"
    elif report.get("duplicates") and not denied:
        outcome = "duplicate"
    elif excess and not report.get("duplicates") and not report.get("denied"):
        outcome = "budget"
    elif denied:
        outcome = "denied"
    else:
        outcome = "no-op"
    return {**report, "outcome": outcome, "next_action": NEXT_ACTIONS[outcome],
            "accepted": kept, "denied": denied}


def issue_title(proposal):
    return f"[{proposal['priority']}] {proposal['title']}"


def issue_body(config, event, proposal):
    """Render a published issue body with replayable provenance."""
    key = event_key(event)
    fingerprint = proposal_fingerprint(proposal)
    lines = [
        f"<!-- central-project-intelligence v=1 project={config['project']} "
        f"event={key} proposal={fingerprint} -->",
        f"Project intelligence proposal from `{config['project']}`.",
        "",
        f"Source event: `{neutralise(event['event'])}."
        f"{neutralise(event['action'])}` "
        f"({neutralise(str(event.get('object', {}).get('kind', 'object')))} "
        f"{neutralise(str(event.get('object', {}).get('id', '')))}).",
        f"Priority: {proposal['priority']}.",
        "",
        "## Rationale",
        "",
        neutralise(proposal["rationale"]),
        "",
        "## Evidence",
        "",
        *[f"- {neutralise(item)}" for item in proposal["evidence"]],
        "",
        "## Acceptance criteria",
        "",
        *[f"- [ ] {neutralise(item)}" for item in proposal["acceptance_criteria"]],
    ]
    if proposal["dependencies"]:
        lines += ["", "## Dependencies", "",
                  *[f"- #{number}" for number in proposal["dependencies"]]]
    lines += [
        "",
        "## Provenance",
        "",
        "This issue was proposed by the project intelligence capability and "
        "admitted by trusted Central policy. The proposal is evidence-backed "
        "input, not an authorisation to start delivery; the ordinary scheduler "
        "and admission gate remain authoritative.",
        "",
    ]
    body = "\n".join(lines)
    require(len(body) <= MAX_BODY, "Rendered issue body is too large")
    return body


def publication_plan(config, report, event):
    """Describe the only durable writes the trusted step may perform.

    The plan is data. A trusted publisher applies it with least-privilege
    credentials, creates issues as backlog input, and never applies ``ai-task``,
    dispatches a worker or edits a claimed issue. Refinements are expressed as a
    linked follow-up proposal, not an edit of frozen requirements.
    """
    labels = list(config["publication"]["labels"])
    actions = []
    for proposal in report["accepted"]:
        if proposal["kind"] == "new-issue":
            actions.append({
                "action": "create-issue",
                "title": issue_title(proposal),
                "body": issue_body(config, event, proposal),
                "labels": labels,
            })
        else:
            actions.append({
                "action": "create-issue",
                "title": issue_title(proposal),
                "body": issue_body(config, event, proposal) + (
                    f"\nLinked refinement of #{proposal['target']}. The original "
                    "issue is not edited; if it is claimed, this follow-up is the "
                    "only permitted route.\n"),
                "labels": labels,
                "refines": proposal["target"],
            })
    return {
        "schema": SCHEMA,
        "project": config["project"],
        "event_key": report["event_key"],
        "outcome": report["outcome"],
        "actions": actions,
        "next_action": report["next_action"],
    }


def render_run_record(report, event, outcome=None):
    """Machine-readable provenance and terminal outcome for one invocation."""
    return {
        "schema": SCHEMA,
        "project": report["project"],
        "event_key": report["event_key"],
        "event": f"{event['event']}.{event['action']}",
        "repository": event["repository"],
        "object": event.get("object") or {},
        "outcome": outcome or report["outcome"],
        "next_action": report["next_action"],
        "accepted": len(report["accepted"]),
        "duplicates": len(report["duplicates"]),
        "denied": len(report["denied"]),
        "no_op_reason": report.get("no_op_reason"),
        "finished_at": report.get("generated_at"),
    }


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)

    config_command = commands.add_parser("validate-config")
    config_command.add_argument("--config", required=True)

    key_command = commands.add_parser("event-key")
    key_command.add_argument("--event", required=True)

    state_command = commands.add_parser("run-state")
    state_command.add_argument("--state", required=True)
    state_command.add_argument("--event", required=True)
    state_command.add_argument("--now", required=True)

    begin_command = commands.add_parser("begin-run")
    begin_command.add_argument("--state", required=True)
    begin_command.add_argument("--config", required=True)
    begin_command.add_argument("--event", required=True)
    begin_command.add_argument("--now", required=True)

    finish_command = commands.add_parser("finish-run")
    finish_command.add_argument("--state", required=True)
    finish_command.add_argument("--event", required=True)
    finish_command.add_argument("--outcome", required=True, choices=OUTCOMES)
    finish_command.add_argument("--now", required=True)
    finish_command.add_argument("--published-issues", type=int, default=0)

    reserve_command = commands.add_parser("reserve")
    reserve_command.add_argument("--state-file", required=True)
    reserve_command.add_argument("--config", required=True)
    reserve_command.add_argument("--event", required=True)
    reserve_command.add_argument("--now", required=True)

    complete_command = commands.add_parser("complete")
    complete_command.add_argument("--state-file", required=True)
    complete_command.add_argument("--event", required=True)
    complete_command.add_argument("--outcome", required=True, choices=OUTCOMES)
    complete_command.add_argument("--now", required=True)
    complete_command.add_argument("--published-issues", type=int, default=0)

    protection_command = commands.add_parser("verify-prompt-protection")
    protection_command.add_argument("--config", required=True)
    protection_command.add_argument("--patterns", action="append")
    protection_command.add_argument("--prompt-root")

    plan_command = commands.add_parser("plan")
    plan_command.add_argument("--config", required=True)
    plan_command.add_argument("--event", required=True)
    plan_command.add_argument("--state", required=True)
    plan_command.add_argument("--now", required=True)
    plan_command.add_argument("--revision", required=True)
    plan_command.add_argument("--prompt-root", required=True)

    assess_command = commands.add_parser("assess")
    assess_command.add_argument("--config", required=True)
    assess_command.add_argument("--assessment", required=True)
    assess_command.add_argument("--event", required=True)
    assess_command.add_argument("--backlog", required=True)
    assess_command.add_argument("--now", required=True)
    assess_command.add_argument("--plan", action="store_true")

    args = parser.parse_args(argv)
    if (args.command == "verify-prompt-protection" and
            not (args.patterns or args.prompt_root)):
        parser.error("verify-prompt-protection needs --patterns or --prompt-root")
    try:
        if args.command == "validate-config":
            print(json.dumps(validate_config(load(args.config)),
                             indent=2, sort_keys=True))
        elif args.command == "event-key":
            print(event_key(load(args.event)))
        elif args.command == "run-state":
            print(json.dumps(run_state(load(args.state), event_key(load(args.event)),
                                       parse_time(args.now)), sort_keys=True))
        elif args.command == "begin-run":
            config = validate_config(load(args.config))
            print(json.dumps(begin_run(load(args.state), config, load(args.event),
                                       parse_time(args.now)),
                             indent=2, sort_keys=True))
        elif args.command == "finish-run":
            print(json.dumps(finish_run(load(args.state), load(args.event),
                                        args.outcome, parse_time(args.now),
                                        args.published_issues),
                             indent=2, sort_keys=True))
        elif args.command == "reserve":
            config = validate_config(load(args.config))
            print(json.dumps(reserve_run(args.state_file, config,
                                         load(args.event), parse_time(args.now)),
                             indent=2, sort_keys=True))
        elif args.command == "complete":
            print(json.dumps(complete_run(
                args.state_file, load(args.event), args.outcome,
                parse_time(args.now), args.published_issues),
                indent=2, sort_keys=True))
        elif args.command == "verify-prompt-protection":
            config = validate_config(load(args.config))
            patterns = list(args.patterns or [])
            if args.prompt_root:
                patterns = codeowners_patterns(args.prompt_root) + patterns
            print(json.dumps(verify_prompt_protection(config, patterns),
                             indent=2, sort_keys=True))
        elif args.command == "plan":
            config = validate_config(load(args.config))
            prompt = load_prompt(args.prompt_root, config)
            print(json.dumps(execution_plan(
                config, load(args.event), load(args.state), parse_time(args.now),
                args.revision, prompt["sha256"]), indent=2, sort_keys=True))
        else:
            config = validate_config(load(args.config))
            event = load(args.event)
            report = validate_assessment(config, load(args.assessment), event,
                                         load(args.backlog), parse_time(args.now))
            value = (publication_plan(config, report, event) if args.plan
                     else render_run_record(report, event))
            print(json.dumps(value, indent=2, sort_keys=True))
        return 0
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
