#!/usr/bin/env bash
# Fetch and revalidate all GitHub state for one PR revision request.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

REPOSITORY="${REPOSITORY:?REPOSITORY is required}"
PR_NUMBER="${PR_NUMBER:?PR_NUMBER is required}"
COMMENT_ID="${COMMENT_ID:?COMMENT_ID is required}"
REQUIRED_AUTHOR="${REQUIRED_AUTHOR:?REQUIRED_AUTHOR is required}"
EXPECTED_PR_AUTHOR="${EXPECTED_PR_AUTHOR:?EXPECTED_PR_AUTHOR is required}"
APPROVED_BASE_BRANCH="${APPROVED_BASE_BRANCH:?APPROVED_BASE_BRANCH is required}"
TRIGGER_ACTOR="${TRIGGER_ACTOR:?TRIGGER_ACTOR is required}"

fail() { echo "::error::$1" >&2; exit 1; }
require_numeric "$PR_NUMBER" || fail "pr_number must be numeric"
require_numeric "$COMMENT_ID" || fail "comment_id must be numeric"

PR_DATA="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")" || fail "could not read pull request #${PR_NUMBER}"
COMMENT_DATA="$(gh api "repos/${REPOSITORY}/issues/comments/${COMMENT_ID}")" || fail "could not read comment ${COMMENT_ID}"

# A comment ID is stable, its body is not. Pin the original body in every mode.
if ! jq -e '.created_at != null and .created_at == .updated_at' <<<"${COMMENT_DATA}" >/dev/null; then
  echo "proceed=false reason=edited or unverifiable revision comment acknowledge=public"
  exit 0
fi

COMMENT_PR_NUMBER="$(jq -r '.issue_url | split("/") | last' <<<"${COMMENT_DATA}")"
[ "$COMMENT_PR_NUMBER" = "$PR_NUMBER" ] || {
  echo "proceed=false reason=comment does not belong to pull request #${PR_NUMBER}"
  exit 0
}

BRANCH="$(jq -r '.head.ref // ""' <<<"${PR_DATA}")"
if [[ "$BRANCH" =~ ^ai/issue-([0-9]+)$ ]]; then
  ISSUE_NUMBER="${BASH_REMATCH[1]}"
else
  ISSUE_NUMBER=0
fi

ISSUE_DATA='{}'
if [ "$ISSUE_NUMBER" != 0 ]; then
  ISSUE_DATA="$(gh api "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}")" || fail "could not read linked issue #${ISSUE_NUMBER}"
fi

PR_BODY="$(jq -r '.body // ""' <<<"${PR_DATA}")"
if grep -Fq 'central-ai-issue-claim' <<<"${PR_BODY}"; then
  CONTRACT_SCRIPT="$(dirname "$0")/issue_contract.py"
  [ -f "${CONTRACT_SCRIPT}" ] || CONTRACT_SCRIPT="$(dirname "$0")/../adversarial-review/issue_contract.py"
  python3 "${CONTRACT_SCRIPT}" read-pr "${REPOSITORY}" "${ISSUE_NUMBER}" "${PR_NUMBER}" >/dev/null ||
    fail "linked issue claim is missing or invalid"
  CLAIMED_BODY_NONEMPTY=true
else
  CLAIMED_BODY_NONEMPTY="$(jq -r 'if ((.body // "") | length) > 0 then "true" else "false" end' <<<"${ISSUE_DATA}")"
fi
PR_MARKER=false
if grep -qE '<!-- central-ai-generated-pr -->|Created automatically by OpenCode from issue #[0-9]+' <<<"${PR_BODY}"; then
  PR_MARKER=true
fi

GATE_REQUIRED_AUTHOR="$REQUIRED_AUTHOR"
GATE_EXPECTED_PR_AUTHOR="$EXPECTED_PR_AUTHOR"
GATE_EXPECTED_REPOSITORY="$REPOSITORY"
GATE_APPROVED_BASE="$APPROVED_BASE_BRANCH"
GATE_PR_STATE="$(jq -r '.state // ""' <<<"${PR_DATA}")"
GATE_PR_MERGED="$(jq -r '.merged // false' <<<"${PR_DATA}")"
GATE_PR_BASE="$(jq -r '.base.ref // ""' <<<"${PR_DATA}")"
GATE_PR_HEAD_REPOSITORY="$(jq -r '.head.repo.full_name // ""' <<<"${PR_DATA}")"
GATE_PR_HEAD_BRANCH="$BRANCH"
GATE_PR_AUTHOR="$(jq -r '.user.login // ""' <<<"${PR_DATA}")"
GATE_PR_AUTOMATION_MARKER="$PR_MARKER"
GATE_COMMENT_AUTHOR="$(jq -r '.user.login // ""' <<<"${COMMENT_DATA}")"
GATE_COMMENT_USER_TYPE="$(jq -r '.user.type // ""' <<<"${COMMENT_DATA}")"
GATE_COMMENT_BODY="$(jq -r '.body // ""' <<<"${COMMENT_DATA}")"
GATE_TRIGGER_ACTOR="$TRIGGER_ACTOR"
GATE_ISSUE_NUMBER="$ISSUE_NUMBER"
GATE_ISSUE_STATE="$(jq -r '.state // ""' <<<"${ISSUE_DATA}")"
GATE_ISSUE_AUTHOR="$(jq -r '.user.login // ""' <<<"${ISSUE_DATA}")"
GATE_ISSUE_BODY_NONEMPTY="${CLAIMED_BODY_NONEMPTY}"
GATE_ISSUE_STATUS_CATEGORY="$(jq -r '.status.category // ""' <<<"${ISSUE_DATA}")"
export GATE_REQUIRED_AUTHOR GATE_EXPECTED_PR_AUTHOR GATE_EXPECTED_REPOSITORY GATE_APPROVED_BASE
export GATE_PR_STATE GATE_PR_MERGED GATE_PR_BASE GATE_PR_HEAD_REPOSITORY GATE_PR_HEAD_BRANCH
export GATE_PR_AUTHOR GATE_PR_AUTOMATION_MARKER GATE_COMMENT_AUTHOR GATE_COMMENT_USER_TYPE
export GATE_COMMENT_BODY GATE_TRIGGER_ACTOR GATE_ISSUE_NUMBER GATE_ISSUE_STATE GATE_ISSUE_AUTHOR
export GATE_ISSUE_BODY_NONEMPTY GATE_ISSUE_STATUS_CATEGORY

GATE_AUTO_HANDOFF_VERIFIED=false
if [ "${AUTO_REVIEW_ROUND:-0}" = 0 ] && [ -n "${CONTINUATION_HANDOFF_ID:-}" ]; then
  # Authenticated continuation handoff (#601): the recovery driver writes a
  # trusted episode comment before dispatching. Verify that exact durable
  # record live; caller inputs alone never authorise a revision.
  if ! [[ "${CONTINUATION_HANDOFF_ID}" =~ ^[1-9][0-9]*$ ]]; then
    fail "continuation handoff ID is not numeric"
  fi
  CONTINUATION_DATA="${RUNNER_TEMP:-/tmp}/continuation-handoff.json"
  if ! gh api "repos/${REPOSITORY}/issues/comments/${CONTINUATION_HANDOFF_ID}" >"${CONTINUATION_DATA}"; then
    fail "could not read continuation handoff comment"
  fi
  continuation_line="$(jq -r '.body // ""' "${CONTINUATION_DATA}" | head -n 1)"
  head_sha="$(jq -r '.head.sha // ""' <<<"${PR_DATA}")"
  base_sha="$(jq -r '.base.sha // ""' <<<"${PR_DATA}")"
  if ! jq -e --arg repo "${REPOSITORY}" --arg pr "${PR_NUMBER}" \
      '.user.login == "github-actions[bot]" and .user.type == "Bot"
       and .issue_url == ("https://api.github.com/repos/" + $repo + "/issues/" + $pr)
       and .created_at != null and .created_at == .updated_at' \
      "${CONTINUATION_DATA}" >/dev/null; then
    fail "continuation handoff is not an immutable trusted recovery record"
  fi
  continuation_pattern="^<!-- central-ai-recovery-episode pr=${PR_NUMBER} key=[0-9a-f]{64} class=revision outcome=dispatched .* head=${head_sha} base=${base_sha} .*-->$"
  if ! [[ "${continuation_line}" =~ ${continuation_pattern} ]]; then
    fail "continuation handoff marker does not bind this revision snapshot"
  fi
  GATE_AUTO_HANDOFF_VERIFIED=true
elif [ "${AUTO_REVIEW_ROUND:-0}" != 0 ]; then
  if ! handoff_error="$(PR_DATA="$PR_DATA" COMMENT_DATA="$COMMENT_DATA" \
      python3 "$(dirname "$0")/verify-review-handoff.py" 2>&1 >/dev/null)"; then
    printf '%s\n' "${handoff_error}" >&2
    reason="$(sed -n 's/^REVIEW_HANDOFF_REJECTED \(.*\)$/\1/p' <<<"${handoff_error}" | tail -n 1 | sed 's/^check=//')"
    if [ -z "${reason}" ]; then
      reason="$(grep -o '::error::.*' <<<"${handoff_error}" | tail -n 1 | sed 's/^::error:://')"
    fi
    reason="${reason:-unnamed validation error}"
    # Durable, machine-readable reason for the failed-revision status comment.
    # Keep check=... expected=... actual=... intact: that line is the next
    # bounded attempt's feedback and the final escalation's evidence (#575).
    printf 'failure_reason=review handoff rejected: %s\n' "${reason}"
    fail "automatic review handoff failed provenance or scope validation: ${reason}"
  fi
  GATE_AUTO_HANDOFF_VERIFIED=true
fi
export GATE_AUTO_HANDOFF_VERIFIED
DECISION="$(bash "$(dirname "$0")/authorise-revision.sh")"
REDRIVE_ATTEMPT=""
COMMENT_BODY_TRIMMED="$(jq -r '.body // ""' <<<"${COMMENT_DATA}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
if grep -q '^proceed=true' <<<"$DECISION" && [ "${COMMENT_BODY_TRIMMED}" = '/ai redrive' ]; then
  REDRIVE_SCRIPT="$(dirname "$0")/../adversarial-review/redrive.py"
  [ -f "${REDRIVE_SCRIPT}" ] || REDRIVE_SCRIPT="$(dirname "$0")/redrive.py"
  REDRIVE_OUT="$(REPOSITORY="$REPOSITORY" PR_NUMBER="$PR_NUMBER" COMMENT_ID="$COMMENT_ID" \
    REQUIRED_AUTHOR="$REQUIRED_AUTHOR" APPROVED_BASE="$APPROVED_BASE_BRANCH" \
    EXPECTED_PR_AUTHOR="$EXPECTED_PR_AUTHOR" TRIGGER_ACTOR="$TRIGGER_ACTOR" \
    python3 "${REDRIVE_SCRIPT}" owner --pr "$PR_NUMBER" --comment "$COMMENT_ID")"
  if ! grep -q '^proceed=true' <<<"${REDRIVE_OUT}"; then
    printf '%s\n' "${REDRIVE_OUT}"
    exit 0
  fi
  REDRIVE_ATTEMPT="$(sed -n 's/^redrive_attempt=//p' <<<"${REDRIVE_OUT}" | tail -n 1)"
  DECISION="$(grep '^proceed=true' <<<"${REDRIVE_OUT}" | head -n 1)"
fi
echo "$DECISION"
if grep -q '^proceed=true' <<<"$DECISION"; then
  echo "issue_number=${ISSUE_NUMBER}"
  echo "pr_number=${PR_NUMBER}"
  echo "comment_id=${COMMENT_ID}"
  echo "branch=${BRANCH}"
  echo "base_sha=$(jq -r '.head.sha // ""' <<<"${PR_DATA}")"
  echo "comment_sha256=$(jq -j .body <<<"${COMMENT_DATA}" | sha256sum | cut -d ' ' -f 1)"
  [ -z "${REDRIVE_ATTEMPT}" ] || echo "redrive_attempt=${REDRIVE_ATTEMPT}"
fi
