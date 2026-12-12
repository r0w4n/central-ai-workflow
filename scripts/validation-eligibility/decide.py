#!/usr/bin/env python3
"""Decide whether consumer application validation must run for this event.

Central owns this generic policy; consumers keep their native event entry
points and application checks. The decision is deliberately conservative:
validation runs unless the event is provably an empty early implementation
draft, so missing or unexpected metadata can never suppress a check.

The only deferrable event is the creation or reopening of a same-repository
automation draft whose AI branch has no changed files yet. A completed
implementation always arrives as a push (``synchronize``), which is never
deferred; the pending body marker is not used to infer completion, so a
completed push is validated even before Central clears that marker.
Incomplete checkpoints live on a separate ``ai/checkpoint/...`` branch with no
pull request, so they never reach this decision.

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
  AUTOMATION_PR_AUTHOR  the configured automation identity (workflow input)

Writes ``run_validation=true|false`` and ``reason=<short text>`` to
``$GITHUB_OUTPUT`` when set, otherwise to standard output.
"""
import os
import re
import sys

PENDING_MARKER = "<!-- central-ai-implementation-pending -->"
ZERO = re.compile(r"0")


def decide(env):
    """Return (run_validation, reason) for the supplied event metadata."""
    if env.get("EVENT_NAME") != "pull_request":
        return True, "not a pull request event"
    action = env.get("EVENT_ACTION", "")
    if action not in ("opened", "reopened"):
        return True, f"{action or 'unknown'} events are always validated"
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
    changed = env.get("PR_CHANGED_FILES", "")
    if not ZERO.fullmatch(changed):
        return True, "changed-file count is missing, unknown, or non-zero"
    return False, "verified empty early implementation draft"


def main():
    run, reason = decide(os.environ)
    lines = f"run_validation={'true' if run else 'false'}\nreason={reason}\n"
    destination = os.environ.get("GITHUB_OUTPUT")
    if destination:
        with open(destination, "a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)
    print(("Running validation: " if run else "Deferring validation: ") + reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
