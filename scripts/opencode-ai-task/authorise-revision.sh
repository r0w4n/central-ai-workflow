#!/usr/bin/env bash
#
# Pure policy gate for pull-request revision requests. Network/API lookups are
# performed by revision-gate.sh; this script only evaluates the resulting
# trusted fields so the policy can be unit-tested without GitHub access.
#
# Feedback model: an authorised human may either use the explicit
# "/ai revise <feedback>" command or write an ordinary actionable comment.
# Bot comments, automation status updates, non-actionable discussion and
# unauthorised feedback are ignored silently. Recognised but malformed
# commands and under-specified feedback from the authorised user always get an
# acknowledgement reply (acknowledge=public), never silence.

set -euo pipefail

required_author="${GATE_REQUIRED_AUTHOR:?GATE_REQUIRED_AUTHOR is required}"
expected_pr_author="${GATE_EXPECTED_PR_AUTHOR:?GATE_EXPECTED_PR_AUTHOR is required}"
expected_repository="${GATE_EXPECTED_REPOSITORY:?GATE_EXPECTED_REPOSITORY is required}"
approved_base="${GATE_APPROVED_BASE:?GATE_APPROVED_BASE is required}"

here="$(dirname "$0")"
is_redrive=false
[ "$(printf '%s' "${GATE_COMMENT_BODY:-}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')" = '/ai redrive' ] && is_redrive=true
deny() {
  local ack="${2:-silent}"
  # An owner's redrive command on non-Central work is refused visibly, never
  # silently. Non-owner commands stay silent, consistent with /ai revise.
  if [ "${is_redrive}" = true ] && [ "${ack}" = silent ] &&
     [ "$(lowercase "${GATE_COMMENT_AUTHOR:-}")" = "$(lowercase "$required_author")" ] &&
     [ "${GATE_COMMENT_USER_TYPE:-}" = User ] &&
     [ "$(lowercase "${GATE_TRIGGER_ACTOR:-}")" = "$(lowercase "$required_author")" ]; then
    ack=public
  fi
  echo "proceed=false reason=$1 acknowledge=${ack}"; exit 0
}
allow() { echo "proceed=true reason=$1 acknowledge=public"; exit 0; }
lowercase() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
# Deny reasons are consumed line-based by the workflow (key=value protocol), so
# any untrusted comment text quoted in a reason is collapsed to one line.
single_line() { printf '%s' "$1" | jq -rRs 'gsub("\\s+"; " ")'; }
# The same GitHub App may surface as '<slug>[bot]' (REST) or 'app/<slug>'
# (GraphQL/PR-list projections); both identify the approved automation.
normalise_login() { lowercase "$1" | sed -e 's|^app/||' -e 's|\[bot\]$||'; }

comment_body="${GATE_COMMENT_BODY:-}"

[ "${GATE_PR_STATE:-}" = open ] || deny "pull request is not open"
[ "${GATE_PR_MERGED:-false}" = false ] || deny "pull request is already merged"
[ "${GATE_PR_BASE:-}" = "$approved_base" ] || deny "pull request base is not approved"
[ "${GATE_PR_HEAD_REPOSITORY:-}" = "$expected_repository" ] || deny "pull request head is not in the expected repository"

if ! [[ "${GATE_PR_HEAD_BRANCH:-}" =~ ^ai/issue-([0-9]+)$ ]]; then
  deny "pull request head is not an approved AI branch"
fi
[ "${BASH_REMATCH[1]}" = "${GATE_ISSUE_NUMBER:-}" ] || deny "pull request branch does not identify the linked issue"

[ "$(normalise_login "${GATE_PR_AUTHOR:-}")" = "$(normalise_login "$expected_pr_author")" ] ||
  deny "pull request was not created by the approved automation"
[ "${GATE_PR_AUTOMATION_MARKER:-false}" = true ] || deny "pull request lacks Central AI provenance"

# From here on the requester may be the authorised human; comment-content
# problems are answered publicly. Everything before this point is a
# repository-provenance problem and is ignored silently.
if [ "${GATE_AUTO_HANDOFF_VERIFIED:-false}" != true ]; then
[ "${GATE_COMMENT_USER_TYPE:-}" = User ] || deny "revision author must be a human GitHub user"
[ "$(lowercase "${GATE_COMMENT_AUTHOR:-}")" = "$(lowercase "$required_author")" ] ||
  deny "revision author is not authorised"
[ "$(lowercase "${GATE_TRIGGER_ACTOR:-}")" = "$(lowercase "$required_author")" ] ||
  deny "workflow actor is not authorised"

CLASSIFICATION="$(GATE_COMMENT_BODY="${comment_body}" bash "${here}/feedback-classify.sh")"
# The classifier emits one JSON object; parse it with jq. The feedback value
# may span multiple lines, so line-based parsing would silently truncate it.
CLASS="$(jq -r '.class // ""' <<<"${CLASSIFICATION}")"
FEEDBACK="$(jq -r '.feedback // ""' <<<"${CLASSIFICATION}")"

case "${CLASS}" in
  revise)
    : ;;
  redrive)
    : ;;
  feedback)
    : ;;
  revise-empty)
    deny "the /ai revise command must be followed by feedback describing the requested change" public
    ;;
  unknown-command)
    deny "the /ai command '$(single_line "${comment_body}")' is not recognised; use '/ai revise <feedback>', '/ai redrive' or write the requested change as an ordinary comment" public
    ;;
  clarify)
    deny "the comment does not describe a concrete change; reply with the specific change you want, or use '/ai revise <feedback>'" public
    ;;
  non-actionable)
    deny "comment is a reaction or status note, not actionable feedback" silent
    ;;
  *)
    deny "comment could not be classified" silent
    ;;
esac

[ "${CLASS}" = redrive ] || {
  [ -n "${FEEDBACK}" ] && printf '%s' "${FEEDBACK}" | grep -q '[^[:space:]]' ||
    deny "revision feedback is empty" public
}

fi

[ "${GATE_ISSUE_STATE:-}" = open ] || deny "linked issue is not open" public
[ "$(lowercase "${GATE_ISSUE_AUTHOR:-}")" = "$(lowercase "$required_author")" ] ||
  deny "linked issue author is not authorised" public
case "${GATE_ISSUE_STATUS_CATEGORY:-}" in
  planned | started) ;;
  *) deny "linked issue is not an active AI task (status category '${GATE_ISSUE_STATUS_CATEGORY:-none}')" public ;;
esac
[ "${GATE_ISSUE_BODY_NONEMPTY:-false}" = true ] || deny "linked issue description is empty" public

allow "revision request, pull request provenance and linked issue verified"
