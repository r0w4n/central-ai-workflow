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
- a non-empty head is reused only when every configured required check
  already has a completed success on the exact head and no failed, skipped or
  pending attempt. Otherwise it is refused rather than silently rerunning the
  expensive suites or accepting stale evidence. Missing configuration or an
  API failure runs validation instead of suppressing it.

Environment (all values come from the native event payload):
  EVENT_NAME            github.event_name
  EVENT_ACTION          github.event.action
  PR_STATE              github.event.pull_request.state
  PR_DRAFT              github.event.pull_request.draft
  PR_AUTHOR             github.event.pull_request.user.login
  PR_HEAD_REPOSITORY    github.event.pull_request.head.repo.full_name
  PR_HEAD_REF           github.event.pull_request.head.ref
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

PENDING_MARKER = "<!-- central-ai-implementation-pending -->"
ZERO = re.compile(r"0")
FAILED = ("failure", "timed_out", "startup_failure", "action_required",
          "cancelled", "skipped", "neutral", "stale")


def check_runs(sha):
    """Return every check run of the head (all attempts, all pages)."""
    repository = os.environ["REPOSITORY"]
    raw = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp",
         f"repos/{repository}/commits/{sha}/check-runs?per_page=100"],
        text=True, timeout=120)
    return [row for page in json.loads(raw) for row in page.get("check_runs", [])]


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


def decide(env, fetch=None):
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
        names = required(env)
        if names is None:
            return True, "required checks are not configured; running validation"
        sha = env.get("PR_HEAD_SHA", "")
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            return True, "head SHA is missing; running validation"
        if fetch is None:
            fetch = check_runs
        try:
            rows = fetch(sha)
        except Exception as exc:  # noqa: BLE001 - fail towards running validation
            return True, f"check runs could not be read ({exc}); running validation"
        marker = f"/actions/runs/{env.get('RUN_ID', '')}/"
        rows = [r for r in rows if marker not in (r.get("details_url") or "")]
        problems = []
        for name in names:
            matched = [r for r in rows if r.get("name") == name]
            if not matched:
                problems.append(f"{name}: no evidence")
            elif any(r.get("status") != "completed" or r.get("conclusion") != "success"
                     for r in matched):
                problems.append(f"{name}: not a completed success")
        if problems:
            return "blocked", ("promotion without green exact-head evidence: "
                               + "; ".join(problems))
        return False, "exact head already validated by every required check"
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
