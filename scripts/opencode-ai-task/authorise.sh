#!/usr/bin/env bash
#
# Authorisation gate for the OpenCode AI task workflow.
#
# Decides whether an implementation request may start an OpenCode coding task.
# The script is pure: it reads only the environment variables listed below and
# performs no network access, so it can be unit-tested locally with mocked
# event payloads. Network lookups (the live issue, the assignment timeline and
# their error handling) live in implementation-gate.sh.
#
# Trigger model: an implementation starts when the authorised owner applies
# the ai-task label to their own open issue, or when they explicitly dispatch
# a recovery run. A verified checkpoint resume dispatched by the approved
# automation continues already-authorised work regardless of the issue's
# reporting status. Assignments and automatic GitHub status changes (issue
# creation, closing, reopening, linked pull requests, and assigning a person)
# never start an agent.
#
# Inputs (environment):
#   GATE_REQUIRED_AUTHOR          Login allowed to author and trigger issues.
#   GATE_TRIGGER                  status_changed | labeled | dispatch
#   GATE_ISSUE_STATE              Live issue state: "open" or "closed".
#   GATE_ISSUE_AUTHOR             Live login of the user who created the issue.
#   GATE_SENDER                   Login whose action produced the trigger.
#   GATE_IS_PULL_REQUEST          "true" when the issue record is a pull request.
#   GATE_BODY_NONEMPTY            "true" when the issue description is non-empty.
#   GATE_ISSUE_STATUS_CATEGORY    Live issue status category
#                                 (backlog|planned|started|completed|...|"").
#   GATE_EVENT_STATUS_CATEGORY    Category the event moved the issue to.
#   GATE_EVENT_STATUS_FROM_CATEGORY  Category the event moved the issue from.
#   GATE_ASSIGNMENT_TRIGGERED     "true" when the status change coincides with
#                                 an assignment (GitHub automatic transition),
#                                 "false" when verified otherwise. Required for
#                                 status_changed triggers; fail-closed.
#   GATE_TRUSTED_RESUME          "true" when a dispatch resumes a verified
#                                 implementation checkpoint owned by this issue.
#   GATE_ADMISSION_VERIFIED      "true" when a dispatch carries a verified,
#                                 unedited admission claim from protected
#                                 Central automation for the live issue snapshot.
#   GATE_AUTOMATION_ACTOR        Approved automation login for a trusted resume
#                                 or admission dispatch.
#
# Output:
#   A single line "proceed=<true|false> reason=<text>".
#   Exit code 0 for both allow and deny (policy outcomes); exit code 1 only for
#   configuration errors so the calling workflow can surface them as failures.
#
# Comparison is case-insensitive for logins to match GitHub's semantics.

set -euo pipefail

required_author="${GATE_REQUIRED_AUTHOR:?GATE_REQUIRED_AUTHOR is required}"
trigger="${GATE_TRIGGER:?GATE_TRIGGER is required}"

deny() {
  echo "proceed=false reason=$1"
  exit 0
}

allow() {
  echo "proceed=true reason=$1"
  exit 0
}

deny_because() {
  echo "denied: $1" >&2
  deny "$1"
}

issue_state="${GATE_ISSUE_STATE:-}"
issue_author="${GATE_ISSUE_AUTHOR:-}"
sender="${GATE_SENDER:-}"
is_pull_request="${GATE_IS_PULL_REQUEST:-false}"
body_nonempty="${GATE_BODY_NONEMPTY:-false}"
issue_status_category="${GATE_ISSUE_STATUS_CATEGORY:-}"

case "${trigger}" in
  status_changed | labeled | dispatch) ;;
  *) echo "denied: GATE_TRIGGER must be status_changed, labeled or dispatch" >&2; exit 1 ;;
esac

if [ -z "$issue_author" ] || [ -z "$sender" ]; then
  echo "denied: GATE_ISSUE_AUTHOR and GATE_SENDER must be set" >&2
  exit 1
fi

lowercase() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

admission_verified="${GATE_ADMISSION_VERIFIED:-false}"
# Admission is authority to dispatch work, never to relabel or resume events.
if [ "${admission_verified}" = true ] && [ "${trigger}" != dispatch ]; then
  deny_because "trusted admission is only valid for a dispatch trigger"
fi

# Never allow pull-request issues: AI tasks are created from development issues.
if [ "$is_pull_request" = "true" ]; then
  deny_because "event belongs to a pull request, not a development issue"
fi

# The issue itself must have been created by the authorised user, unless a
# verified admission claim already validated its provenance. The claim is
# produced only by trusted Central automation from the live issue snapshot.
if [ "$(lowercase "$issue_author")" != "$(lowercase "$required_author")" ] &&
  [ "${admission_verified}" != true ]; then
  deny_because "issue author '${issue_author}' is not '${required_author}'"
fi

# The triggering action must come from the authorised user: labels, automatic
# transitions and other users' activity never start an agent. The one exception
# is an automatic dispatch that resumes a verified implementation checkpoint;
# the caller proves that state from trusted PR markers before setting the flag.
if [ "$(lowercase "$sender")" != "$(lowercase "$required_author")" ]; then
  trusted_resume="${GATE_TRUSTED_RESUME:-false}"
  automation_actor="${GATE_AUTOMATION_ACTOR:-}"
  if [ "${trigger}" != dispatch ] ||
    { [ "${trusted_resume}" != true ] && [ "${admission_verified}" != true ]; } ||
    [ -z "${automation_actor}" ] ||
    [ "$(lowercase "$sender")" != "$(lowercase "$automation_actor")" ]; then
    deny_because "triggered by '${sender}', not '${required_author}'"
  fi
fi

# Closed issues never start new work.
if [ "$issue_state" != "open" ]; then
  deny_because "issue is ${issue_state:-<unknown>}"
fi

# An empty description carries no specification to implement.
if [ "$body_nonempty" != "true" ]; then
  deny_because "issue description is empty"
fi

case "${trigger}" in
  labeled)
    [ "${GATE_EVENT_LABEL:-}" = ai-task ] || deny_because "trigger was not the ai-task label"
    [ "${GATE_HAS_AI_LABEL:-}" = true ] || deny_because "ai-task label is no longer present"
    ;;
  status_changed)
    # Only an explicit move from a Backlog status to a planned status (Todo)
    # starts an agent. First status assignments (from = none) are excluded:
    # assigning a person to a status-less issue also lands in Todo, and they
    # are indistinguishable in the payload.
    if [ "${GATE_EVENT_STATUS_CATEGORY:-}" != "planned" ]; then
      deny_because "issue did not move to a planned status (event status category '${GATE_EVENT_STATUS_CATEGORY:-<none>}')"
    fi
    if [ "${GATE_EVENT_STATUS_FROM_CATEGORY:-}" != "backlog" ]; then
      deny_because "the issue did not move from Backlog (previous status category '${GATE_EVENT_STATUS_FROM_CATEGORY:-<none>}'); creating, closing, reopening, linked pull requests and assignments never start an agent"
    fi
    # GitHub moves an issue from Backlog to Todo automatically when a person is
    # assigned, with the authorised user as the sender. A fresh assignment
    # event is the only available distinction; when the transition coincides
    # with an assignment (or the timeline could not prove otherwise), do not
    # start an agent.
    case "${GATE_ASSIGNMENT_TRIGGERED:-}" in
      false) ;;
      true) deny_because "the status change coincided with an assignment (automatic GitHub transition); move the issue again to start the agent" ;;
      *) deny_because "the transition could not be verified as intentional (no assignment timeline evidence); move the issue again to start the agent" ;;
    esac
    ;;
  dispatch)
    # A verified admission claim authorises one bounded implementation
    # attempt without an owner status move; the claim already bound the live
    # issue snapshot. Otherwise an explicit manual recovery by the authorised
    # user requires the live status to show an active task (Todo or In
    # progress): Done, Not planned and duplicate statuses belong to closed
    # issues, and a Backlog issue was never deliberately submitted. A verified
    # checkpoint resume is already-authorised work, so its reporting status is
    # not a gate.
    if [ "${admission_verified}" = true ]; then
      [ "${GATE_HAS_AI_LABEL:-}" = true ] ||
        deny_because "ai-task label is not present on the admitted issue"
    elif [ "${GATE_TRUSTED_RESUME:-false}" != true ]; then
      case "${issue_status_category}" in
        planned | started) ;;
        *) deny_because "issue status is '${issue_status_category:-<none>}'; dispatch recovery requires Todo or In progress" ;;
      esac
    fi
    ;;
esac

# Revalidated live status: a stale, delayed or redelivered event must not
# start an agent after the issue moved on (for example back to Backlog).
if [ "${trigger}" = labeled ]; then
  allow "issue authorised: ai-task label and live issue verified"
fi
if [ "${trigger}" = dispatch ] && [ "${GATE_TRUSTED_RESUME:-false}" = true ]; then
  allow "issue authorised: verified checkpoint resume"
fi
if [ "${trigger}" = dispatch ] && [ "${admission_verified}" = true ]; then
  allow "issue authorised: trusted admission and live issue snapshot verified"
fi
case "${issue_status_category}" in
  planned) ;;
  started)
    [ "${trigger}" = dispatch ] ||
      deny_because "issue status is now '${issue_status_category}', not Todo; the event is stale"
    ;;
  *)
    deny_because "live issue status is '${issue_status_category:-<none>}', not Todo"
    ;;
esac

allow "issue authorised: author, trigger and live status verified"
