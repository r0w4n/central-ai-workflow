#!/usr/bin/env bash
#
# Fetch and revalidate all GitHub state for one implementation request, then
# delegate the policy to the pure authorise.sh.
#
# Implementation starts are triggered by an authorised ai-task label event or
# explicit manual dispatch; the pure gate still accepts status_changed for
# compatibility, though the reusable workflow does not route it. This script
# fetches the LIVE issue, correlates any status transition with the issue-event
# timeline to reject GitHub's automatic assignment-driven transitions, and
# evaluates the pure policy on trusted fields. Stale, delayed or redelivered
# events are refused because every decision uses the live issue, never the
# event payload.
#
# Inputs (environment):
#   REPOSITORY                     owner/name (defaults to GITHUB_REPOSITORY)
#   ISSUE_NUMBER                   issue to implement
#   TRIGGER                        status_changed | labeled | dispatch
#   EVENT_STATUS_CATEGORY          category the event moved the issue to
#   EVENT_STATUS_FROM_CATEGORY     category the event moved the issue from
#   EVENT_ISSUE_UPDATED_AT         issue.updated_at of the event payload (ISO)
#   AUTHORISED_USER                login allowed to author and trigger
#   TRUSTED_RESUME                 true only for a verified checkpoint resume
#   ADMISSION_VERIFIED             true only for a verified admission claim
#   AUTOMATION_ACTOR               approved automation login for that resume
#   ASSIGNMENT_WINDOW_SECONDS      assignment events this many seconds before
#                                  the transition are treated as its cause
#                                  (default 15)
#   ASSIGNMENT_SLACK_SECONDS       assignment events this many seconds after
#                                  the recorded transition timestamp still
#                                  count (default 5; covers clock/order fuzz)
#
# Output: the "proceed=... reason=..." decision of authorise.sh, plus
#   assignment_triggered=<true|false>
#   live_status_category=<category>
# API failures exit 1 with an explicit ::error diagnostic; they are never
# converted into a decision.

set -euo pipefail

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}}"
ISSUE_NUMBER="${ISSUE_NUMBER:?ISSUE_NUMBER is required}"
TRIGGER="${TRIGGER:?TRIGGER is required}"
AUTHORISED_USER="${AUTHORISED_USER:?AUTHORISED_USER is required}"
ASSIGNMENT_WINDOW_SECONDS="${ASSIGNMENT_WINDOW_SECONDS:-15}"
ASSIGNMENT_SLACK_SECONDS="${ASSIGNMENT_SLACK_SECONDS:-5}"

fail() { echo "::error::$1" >&2; exit 1; }

# Read-only GitHub calls are retried with backoff: a transient API failure
# must not be reported as an authorisation or implementation failure.
gh_read() {
  local attempt err
  for attempt in 1 2 3; do
    err="$(mktemp)"
    if gh api "$@" 2>"$err"; then rm -f "$err"; return 0; fi
    # Static gh diagnostic only; bounded and never the token.
    echo "::warning::GitHub read failed (attempt ${attempt}/3): $(tr '\n' ' ' <"$err" | cut -c1-300)" >&2
    rm -f "$err"
    sleep $((attempt * 5))
  done
  return 1
}

case "${TRIGGER}" in
  status_changed | labeled | dispatch) ;;
  *) fail "TRIGGER must be status_changed, labeled or dispatch" ;;
esac
case "${ISSUE_NUMBER}" in
  '' | *[!0-9]*) fail "issue_number must be numeric" ;;
esac

ISSUE_DATA="$(gh_read "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}")" ||
  fail "could not read issue #${ISSUE_NUMBER} (GET /repos/${REPOSITORY}/issues/${ISSUE_NUMBER})"

live_has_ai_label="$(jq -r '[.labels[]? | if type == "string" then . else .name end] | index("ai-task") != null' <<<"${ISSUE_DATA}")"
live_status_category="$(jq -r '.status.category // ""' <<<"${ISSUE_DATA}")"
live_status_name="$(jq -r '.status.name // ""' <<<"${ISSUE_DATA}")"
live_state="$(jq -r '.state // ""' <<<"${ISSUE_DATA}")"
live_author="$(jq -r '.user.login // ""' <<<"${ISSUE_DATA}")"
live_is_pr="$(jq -r 'if .pull_request == null then "false" else "true" end' <<<"${ISSUE_DATA}")"
live_body_nonempty="$(jq -r 'if ((.body // "") | length) > 0 then "true" else "false" end' <<<"${ISSUE_DATA}")"

ASSIGNMENT_TRIGGERED=""
if [ "${TRIGGER}" = status_changed ]; then
  # GitHub moves an issue from Backlog to Todo automatically when a person is
  # assigned, with the assigner as the event sender. The status_changed
  # payload carries no automatic/manual marker and the event timeline has no
  # status-change record, so a fresh assignment event is the only
  # distinguishing evidence: the automatic transition and its assignment are
  # one GitHub action and share their timestamp with the payload's
  # issue.updated_at. Fail closed when the timeline cannot prove otherwise.
  [ -n "${EVENT_ISSUE_UPDATED_AT:-}" ] ||
    fail "the status_changed payload did not include issue.updated_at; the transition cannot be verified"
  UPDATED_AT_EPOCH="$(jq -rn --arg t "${EVENT_ISSUE_UPDATED_AT}" '$t | fromdateiso8601')" ||
    fail "could not parse the event's issue.updated_at value '${EVENT_ISSUE_UPDATED_AT}'"
  LAST_ASSIGNED="$(gh_read --paginate "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}/events?per_page=100" \
    --jq '.[] | select(.event == "assigned") | .created_at' | tail -n 1)" ||
    fail "could not list the event timeline of issue #${ISSUE_NUMBER} (GET /repos/${REPOSITORY}/issues/${ISSUE_NUMBER}/events); the trigger cannot be verified"
  if [ -n "${LAST_ASSIGNED}" ]; then
    ASSIGNED_EPOCH="$(jq -rn --arg t "${LAST_ASSIGNED}" '$t | fromdateiso8601')" ||
      fail "could not parse the assigned event timestamp '${LAST_ASSIGNED}'"
    if [ "$((ASSIGNED_EPOCH + ASSIGNMENT_SLACK_SECONDS))" -ge "$UPDATED_AT_EPOCH" ] &&
      [ "$((UPDATED_AT_EPOCH - ASSIGNMENT_WINDOW_SECONDS))" -le "$ASSIGNED_EPOCH" ]; then
      ASSIGNMENT_TRIGGERED=true
    else
      ASSIGNMENT_TRIGGERED=false
    fi
  else
    ASSIGNMENT_TRIGGERED=false
  fi
fi

DECISION="$(GATE_REQUIRED_AUTHOR="${AUTHORISED_USER}" \
  GATE_TRIGGER="${TRIGGER}" \
  GATE_EVENT_LABEL="${EVENT_LABEL:-}" \
  GATE_HAS_AI_LABEL="${live_has_ai_label}" \
  GATE_ISSUE_STATE="${live_state}" \
  GATE_ISSUE_AUTHOR="${live_author}" \
  GATE_SENDER="${GATE_SENDER:?GATE_SENDER is required}" \
  GATE_IS_PULL_REQUEST="${live_is_pr}" \
  GATE_BODY_NONEMPTY="${live_body_nonempty}" \
  GATE_ISSUE_STATUS_CATEGORY="${live_status_category}" \
  GATE_EVENT_STATUS_CATEGORY="${EVENT_STATUS_CATEGORY:-}" \
  GATE_EVENT_STATUS_FROM_CATEGORY="${EVENT_STATUS_FROM_CATEGORY:-}" \
  GATE_ASSIGNMENT_TRIGGERED="${ASSIGNMENT_TRIGGERED}" \
  GATE_TRUSTED_RESUME="${TRUSTED_RESUME:-false}" \
  GATE_ADMISSION_VERIFIED="${ADMISSION_VERIFIED:-false}" \
  GATE_AUTOMATION_ACTOR="${AUTOMATION_ACTOR:-}" \
  bash "$(dirname "$0")/authorise.sh")"

printf '%s\n' "${DECISION}"
if [ -n "${ASSIGNMENT_TRIGGERED}" ]; then
  printf 'assignment_triggered=%s\n' "${ASSIGNMENT_TRIGGERED}"
fi
printf 'live_status_category=%s (%s)\n' "${live_status_category:-none}" "${live_status_name:-no status}"
