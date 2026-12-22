#!/usr/bin/env python3
"""Decide whether consumer application validation must run for this event.

Central owns this generic policy; consumers keep their native event entry
points and application checks. The decision is deliberately conservative:
validation runs unless the event is provably an empty early implementation
draft, and a promotion is refused or reused only when the evidence is proven.

Values are ``true`` (run validation), ``false`` (verified empty draft) and
``blocked`` (the event must fail the required check rather than report a
skipped success).

The only deferrable event is the creation or reopening of a same-repository
automation draft whose AI branch has no changed files yet. A completed
implementation always arrives as a push (``synchronize``), which is never
deferred; the pending body marker is not used to infer completion, so a
completed push is validated even before Central clears that marker.
Incomplete checkpoints live on a separate ``ai/checkpoint/...`` branch with no
pull request, so they never reach this decision.

A ``ready_for_review`` promotion is never allowed to turn a skipped required
job into passing evidence:

- an empty head is refused outright (nothing was ever implemented);
- a non-empty promotion reuses only successful synchronize-event checks for
  the same PR/head/base, associated with a successful native eligibility check
  whose name binds that event and snapshot. Any PR author may qualify;
  automation identity is required only for the empty early-draft deferral.
  Promotion checks never become primary evidence. Unproven evidence runs real
  validation. Pending sibling promotion checks may be ignored only when their
  native eligibility marker identifies the same snapshot; failures are not
  ignored.

Environment (all values come from the native event payload):
  EVENT_NAME            github.event_name
  EVENT_ACTION          github.event.action
  PR_STATE              github.event.pull_request.state
  PR_DRAFT              github.event.pull_request.draft
  PR_AUTHOR             github.event.pull_request.user.login
  PR_HEAD_REPOSITORY    github.event.pull_request.head.repo.full_name
  PR_HEAD_REF           github.event.pull_request.head.ref
  PR_HEAD_SHA           github.event.pull_request.head.sha
  PR_BASE_SHA           github.event.pull_request.base.sha
  PR_BASE_REF           github.event.pull_request.base.ref
  PR_NUMBER             github.event.pull_request.number
  EVENT_SENDER          github.event.sender.login
  PR_CHANGED_FILES      github.event.pull_request.changed_files
  PR_BODY               github.event.pull_request.body
  REPOSITORY            github.repository
  RUN_ID                github.run_id
  AUTOMATION_PR_AUTHOR  the configured automation identity (workflow input)
  REQUIRED_CHECKS       JSON list of required check names (optional input)

Writes ``run_validation=true|false|blocked`` and ``reason=<short text>`` to
``$GITHUB_OUTPUT`` when set, otherwise to standard output.
"""
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import quote

PENDING_MARKER = "<!-- central-ai-implementation-pending -->"
ZERO = re.compile(r"0")
SHA = re.compile(r"[0-9a-f]{40}")
# A promotion may wait for the existing primary validation of the same head,
# never for a sibling promotion gate. Both bounds are deliberately short.
PRIMARY_WAIT_SECONDS = 120
PRIMARY_POLL_SECONDS = 15
MARKER = re.compile(
    r"(?:^| / )eligibility evidence v1 pr=([1-9][0-9]*) "
    r"base=([0-9a-f]{40}) event=([a-z_]+)$")


def check_runs(sha):
    """Return every check run of the head (all attempts, all pages)."""
    repository = os.environ["REPOSITORY"]
    raw = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp",
         f"repos/{repository}/commits/{sha}/check-runs?per_page=100&filter=all"],
        text=True, timeout=120)
    return [row for page in json.loads(raw) for row in page.get("check_runs", [])]


_JOB_ATTEMPTS = {}


def job_attempt(job_id):
    """Native run attempt of one job, or 0 when it cannot be proven."""
    job_id = str(job_id)
    if job_id not in _JOB_ATTEMPTS:
        try:
            raw = subprocess.check_output(
                ["gh", "api", f"repos/{os.environ['REPOSITORY']}/actions/jobs/{job_id}"],
                text=True, timeout=30)
            _JOB_ATTEMPTS[job_id] = int(json.loads(raw).get("run_attempt") or 0)
        except (subprocess.SubprocessError, ValueError, KeyError, TypeError):
            _JOB_ATTEMPTS[job_id] = 0
    return _JOB_ATTEMPTS[job_id]


def required(env):
    raw = env.get("REQUIRED_CHECKS", "")
    if not raw:
        return None
    try:
        names = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if (not isinstance(names, list) or not names or
            not all(isinstance(n, str) and n.strip() for n in names) or
            len(set(names)) != len(names)):
        return None
    return names


def live_base(env):
    repository = env["REPOSITORY"]
    ref = quote(env["PR_BASE_REF"], safe="/")
    raw = subprocess.check_output(
        ["gh", "api", f"repos/{repository}/git/ref/heads/{ref}"],
        text=True, timeout=30)
    return json.loads(raw)["object"]["sha"]


def check_key(row, env):
    """Bind native Actions check rows to the repository, head and suite."""
    if (row.get("head_sha") != env["PR_HEAD_SHA"]
            or (row.get("app") or {}).get("slug") != "github-actions"):
        return None
    repo = re.escape(env["REPOSITORY"])
    match = re.fullmatch(rf"https://github\.com/{repo}/actions/runs/([0-9]+)/job/[0-9]+",
                         row.get("details_url") or "")
    suite = (row.get("check_suite") or {}).get("id")
    if not match or not isinstance(suite, int) or suite <= 0:
        return None
    return match[1], suite


def green(row):
    return row.get("status") == "completed" and row.get("conclusion") == "success"


def pending_or_green(row):
    return green(row) or (row.get("status") in
        ("queued", "in_progress", "waiting", "pending", "requested")
        and row.get("conclusion") is None)


def marker_records(rows, env):
    markers = {}
    for row in rows:
        match = MARKER.search(row.get("name") or "")
        key = check_key(row, env)
        if match and key:
            markers.setdefault(key, []).append((match.groups(), row))
    return markers


def primary_states(rows, names, env):
    """State of the existing synchronize-event validation per required check."""
    markers = marker_records(rows, env)
    snapshot = (env["PR_NUMBER"], env["PR_BASE_SHA"])
    states = {}
    for row in rows:
        name = row.get("name")
        if name not in names:
            continue
        key = check_key(row, env)
        if not key or key[0] == env["RUN_ID"]:
            continue
        records = markers.get(key, [])
        if (not records or any(meta[:2] != snapshot for meta, _ in records)
                or len({meta[2] for meta, _ in records}) != 1
                or records[0][0][2] != "synchronize"):
            continue
        if green(row) and all(green(m) for _, m in records):
            value = "green"
        elif pending_or_green(row) and all(pending_or_green(m) for _, m in records):
            value = "pending"
        else:
            value = "failed"
        if states.get(name) != "failed":
            states[name] = value
    return states


def promotion_evidence(rows, names, env):
    """Use only primary synchronize checks, never reuse a reuse.

    Native eligibility check names encode event metadata at run creation,
    unlike mutable PR associations on the checks API. Unknown rows cannot
    authorize reuse.

    All attempts of a job are resolved to one authoritative terminal attempt
    per (required name, primary run). A later verified success supersedes that
    job's earlier failure; a distinct unresolved failure in another run still
    blocks. Sibling jobs keep their own verified lineage.
    """
    markers = marker_records(rows, env)
    snapshot = (env["PR_NUMBER"], env["PR_BASE_SHA"])
    grouped = {}
    for row in rows:
        name = row.get("name")
        if name not in names:
            continue
        key = check_key(row, env)
        if key and key[0] == env["RUN_ID"]:
            continue
        records = markers.get(key, []) if key else []
        event = records[0][0][2] if records else None
        if (key is None or not records
                or any(meta[:2] != snapshot for meta, _ in records)
                or len({meta[2] for meta, _ in records}) != 1):
            event = None
        identity = (name, key[0] if key else "unknown")
        job = re.search(r"/job/([0-9]+)", row.get("details_url") or "")
        grouped.setdefault(identity, []).append(
            (row, records, event, int(job[1]) if job else 0))
    proven, problems = set(), []
    for (name, _), entries in grouped.items():
        # Attempts of one job are ordered by native run attempt, then check-run
        # id. Two distinct jobs that merely share a name in one run stay in the
        # same attempt and must agree; a rerun is a later attempt and is the
        # only thing that may supersede an earlier failure.
        if len(entries) > 1:
            # Attempt lineage must be provable. The number of jobs carrying a
            # name is stable within one run definition, so exactly one row per
            # attempt proves the later rows are reruns of the same logical job.
            # A repeated attempt, or any unknown attempt, is ambiguous and
            # retains validation - never a pick.
            attempts = [job_attempt(entry[3]) if entry[3] else 0 for entry in entries]
            if any(value == 0 for value in attempts) or \
                    len(attempts) != len(set(attempts)):
                problems.append(f"{name}: ambiguous attempt lineage")
                continue
            newest = max(attempts)
            top = [entry for entry, attempt in zip(entries, attempts)
                   if attempt == newest]
        else:
            top = entries
        events = {entry[2] for entry in top}
        if events == {"synchronize"} and all(
                green(row) and all(green(m) for _, m in records)
                for row, records, _, _ in top):
            proven.add(name)
        elif events == {"ready_for_review"}:
            if not all(pending_or_green(row) and all(pending_or_green(m) for _, m in records)
                       for row, records, _, _ in top):
                problems.append(f"{name}: unsuccessful promotion attempt")
        else:
            problems.append(f"{name}: not successful primary validation")
    problems.extend(f"{name}: no primary evidence" for name in names if name not in proven)
    return problems


def decide(env, fetch=None, fetch_base=None):
    """Return (run_validation, reason), run_validation being true/false/blocked."""
    if env.get("EVENT_NAME") != "pull_request":
        return True, "not a pull request event"
    action = env.get("EVENT_ACTION", "")
    if action in ("opened", "reopened"):
        if env.get("PR_STATE") != "open":
            return True, "pull request is not open"
        if env.get("PR_DRAFT") != "true":
            return True, "pull request is not a draft"
        automation = env.get("AUTOMATION_PR_AUTHOR", "")
        if not automation:
            return True, "no automation author configured"
        if env.get("PR_AUTHOR") != automation:
            return True, "pull request is not authored by the automation identity"
        if env.get("PR_HEAD_REPOSITORY") != env.get("REPOSITORY"):
            return True, "head is not a same-repository branch"
        if not env.get("PR_HEAD_REF", "").startswith("ai/issue-"):
            return True, "branch is not an AI task branch"
        if PENDING_MARKER not in env.get("PR_BODY", ""):
            return True, "no implementation-pending marker"
        if not ZERO.fullmatch(env.get("PR_CHANGED_FILES", "")):
            return True, "changed-file count is missing, unknown, or non-zero"
        return False, "verified empty early implementation draft"
    if action == "ready_for_review":
        if ZERO.fullmatch(env.get("PR_CHANGED_FILES", "")):
            return "blocked", ("promotion of an empty implementation: no changed files; "
                               "push the completed work before marking it ready")
        if (env.get("PR_STATE") != "open" or env.get("PR_DRAFT") != "false"
                or env.get("PR_HEAD_REPOSITORY") != env.get("REPOSITORY")
                or not re.fullmatch(r"ai/issue-[1-9][0-9]*", env.get("PR_HEAD_REF", ""))
                or not re.fullmatch(r"[1-9][0-9]*", env.get("PR_CHANGED_FILES", ""))):
            return True, "not a verified promotion snapshot; running validation"
        names = required(env)
        if names is None:
            return True, "required checks are not configured; running validation"
        sha = env.get("PR_HEAD_SHA", "")
        if not SHA.fullmatch(sha):
            return True, "head SHA is missing; running validation"
        if (not SHA.fullmatch(env.get("PR_BASE_SHA", ""))
                or not env.get("PR_BASE_REF")
                or not re.fullmatch(r"[1-9][0-9]*", env.get("PR_NUMBER", ""))
                or not re.fullmatch(r"[1-9][0-9]*", env.get("RUN_ID", ""))):
            return True, "snapshot metadata is missing; running validation"
        try:
            if (fetch_base or live_base)(env) != env["PR_BASE_SHA"]:
                return True, "target base changed; running validation"
            deadline = time.monotonic() + PRIMARY_WAIT_SECONDS
            while True:
                rows = (fetch or check_runs)(sha)
                states = primary_states(rows, names, env)
                if (len(states) != len(names) or "failed" in states.values()
                        or all(value == "green" for value in states.values())):
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(PRIMARY_POLL_SECONDS)
            problems = promotion_evidence(rows, names, env)
            if (fetch_base or live_base)(env) != env["PR_BASE_SHA"]:
                return True, "target base changed during evidence read; running validation"
        except Exception as exc:  # noqa: BLE001 - fail towards real validation
            return True, f"validation evidence could not be read ({type(exc).__name__}); running validation"
        if problems:
            return True, ("promotion without proven exact-head/base evidence: "
                          + "; ".join(problems) + "; running validation")
        return False, "exact head and base already validated by every required check"
    return True, f"{action or 'unknown'} events are always validated"


def main():
    run, reason = decide(os.environ)
    value = {True: "true", False: "false"}.get(run, run)
    lines = f"run_validation={value}\nreason={reason}\n"
    destination = os.environ.get("GITHUB_OUTPUT")
    if destination:
        with open(destination, "a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)
    print(("Running validation: " if run is True else
           "Refusing promotion: " if run == "blocked" else "Deferring validation: ")
          + reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
