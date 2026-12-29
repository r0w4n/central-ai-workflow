#!/usr/bin/env bash
#
# Create or update the single persistent remediation status comment for one
# pull request. Every remediation episode for a PR reuses the same comment so
# the owner has one live status record:
#   - current remediation status
#   - failed checks
#   - attempt number and maximum attempts
#   - summary of corrective changes
#   - relevant workflow links and the final outcome
#
# Statuses: in_progress | completed | failed | escalated | ready-for-review
# The HTML marker carries the persistent episode state; remediation-gate.sh
# parses it back for attempt accounting.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

REPOSITORY="${REPOSITORY:?REPOSITORY is required}"
PR_NUMBER="${PR_NUMBER:?PR_NUMBER is required}"
STATUS="${STATUS:?STATUS is required}"
KIND="${KIND:-ci}"
IDENTITY="${IDENTITY:-}"
SIGNATURE="${SIGNATURE:-}"
SIGNATURES="${SIGNATURES:-}"
EPISODE_SHA="${EPISODE_SHA:-}"
ATTEMPT="${ATTEMPT:-0}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-3}"
FAILED_CHECKS="${FAILED_CHECKS:-}"
HEAD_SHA="${HEAD_SHA:-}"
RUN_URL="${RUN_URL:-}"
RUN_ID="${RUN_ID:-0}"
STATUS_COMMENT_ID="${STATUS_COMMENT_ID:-}"
SUMMARY_FILE="${SUMMARY_FILE:-}"
REASON="${REASON:-}"
COMMENT_FILE="${COMMENT_FILE:-${RUNNER_TEMP:-/tmp}/opencode-remediation-status.md}"
STATUS_DRY_RUN="${STATUS_DRY_RUN:-0}"

require_numeric "$PR_NUMBER" || { echo "invalid PR number" >&2; exit 1; }
require_numeric "$ATTEMPT" || { echo "invalid attempt" >&2; exit 1; }
require_numeric "$MAX_ATTEMPTS" || { echo "invalid max attempts" >&2; exit 1; }
require_numeric "$RUN_ID" || RUN_ID=0
[ -n "${EPISODE_SHA}" ] || { echo "EPISODE_SHA is required" >&2; exit 1; }
case "$KIND" in ci | conflict) ;; *) echo "invalid remediation kind" >&2; exit 1 ;; esac
if [ "$KIND" = conflict ]; then
  [[ "$IDENTITY" =~ ^[0-9a-f]{64}$ ]] || { echo "conflict identity is required" >&2; exit 1; }
  IDENTITY_SUFFIX=" kind=conflict identity=${IDENTITY}"
  SIGNATURE_SUFFIX=""
  SIGNATURES_SUFFIX=""
else
  IDENTITY_SUFFIX=""
  SIGNATURE_SUFFIX=""
  SIGNATURES_SUFFIX=""
  if [ -n "$SIGNATURE" ]; then
    [[ "$SIGNATURE" =~ ^[0-9a-f]{64}$ ]] || { echo "invalid failure signature" >&2; exit 1; }
    SIGNATURE_SUFFIX=" signature=${SIGNATURE}"
  fi
  if [ -n "$SIGNATURES" ]; then
    [[ "$SIGNATURES" =~ ^[0-9a-f]{64}(,[0-9a-f]{64}){0,49}$ ]] || { echo "invalid failure signature set" >&2; exit 1; }
    SIGNATURES_SUFFIX=" signatures=${SIGNATURES}"
  fi
fi
case "$STATUS" in in_progress | completed | failed | escalated | ready-for-review | ci-retry) ;;
  *) echo "invalid remediation status" >&2; exit 1 ;;
esac

episode_sha_short="${EPISODE_SHA:0:12}"

checks_list() {
  if [ -z "$FAILED_CHECKS" ]; then
    echo "(none could be verified)"
  else
    printf '%s\n' "$FAILED_CHECKS" | tr '|' '\n' | sed 's/^/- /'
  fi
}

{
  echo "<!-- central-ai-remediation pr=${PR_NUMBER} episode=${EPISODE_SHA} attempt=${ATTEMPT} max=${MAX_ATTEMPTS} status=${STATUS} run=${RUN_ID} head=${HEAD_SHA}${IDENTITY_SUFFIX}${SIGNATURE_SUFFIX}${SIGNATURES_SUFFIX} -->"
  case "$STATUS" in
    in_progress)
      if [ "$KIND" = conflict ]; then
        echo "### Automatic conflict remediation in progress"
        echo
        echo "OpenCode is automatically resolving the merge conflict against the target branch: **attempt ${ATTEMPT} of ${MAX_ATTEMPTS}**."
        echo
        echo "The pull request stays in draft until resolution is published, CI passes and an independent review decides readiness."
      else
        echo "### Automatic remediation in progress"
        echo
        echo "OpenCode is automatically reviewing a recovered implementation or remediating failed CI checks: **attempt ${ATTEMPT} of ${MAX_ATTEMPTS}**."
        echo
        echo "#### Failing checks"
        echo
        checks_list
      fi
      ;;
    completed)
      if [ "$KIND" = conflict ]; then
        echo "### Conflict resolution pushed"
      else
        echo "### Automatic remediation pushed"
      fi
      echo
      echo "Corrective changes were pushed to this PR in commit [\`${HEAD_SHA:0:12}\`](https://github.com/${REPOSITORY}/commit/${HEAD_SHA}) (attempt ${ATTEMPT} of ${MAX_ATTEMPTS})."
      echo
      echo "CI validation is running again on the updated head. When all required checks pass, this thread is updated with the CI outcome. The bounded independent review remains the only readiness handover. Merge approval stays manual."
      if [ -n "$SUMMARY_FILE" ] && [ -f "$SUMMARY_FILE" ]; then
        echo
        echo "#### Summary of corrective changes"
        echo
        head -c 6000 "$SUMMARY_FILE"
        echo
      fi
      ;;
    ci-retry)
      echo "### CI retry requested — no code changed"
      echo
      echo "The agent produced no safe patch. The original failed CI run (ID ${RUN_ID}) may be retried once on the same head. Local evidence is not a CI pass; if the retry fails, escalate without another coding-agent attempt."
      if [ -n "$SUMMARY_FILE" ] && [ -f "$SUMMARY_FILE" ]; then
        echo
        echo "#### Agent diagnosis (local evidence only)"
        head -c 6000 "$SUMMARY_FILE"
        echo
      fi
      ;;
    failed)
      echo "### Automatic remediation attempt failed"
      echo
      echo "Attempt ${ATTEMPT} of ${MAX_ATTEMPTS} did not complete successfully. A bounded retry is dispatched automatically; no manual action is needed yet."
      echo
      echo "#### Failing checks"
      echo
      checks_list
      if [ -n "${REASON}" ]; then
        echo
        echo "#### Diagnosis"
        echo
        echo "${REASON}"
      fi
      ;;
    escalated)
      if [ "$KIND" = conflict ]; then
        echo "### Automatic conflict remediation paused — human intervention required"
        echo
        echo "Automatic conflict resolution stopped after **attempt ${ATTEMPT} of ${MAX_ATTEMPTS}**. The exact conflict snapshot has identity \`${IDENTITY:0:12}\`."
        echo
        echo "A materially different conflict reopens a bounded episode. Otherwise resolve the conflict manually or change the source; repeated identical scans do not retry."
      elif [ "${ATTEMPT}" -lt "${MAX_ATTEMPTS}" ]; then
        echo "### Automatic remediation paused — human intervention required"
        echo
        echo "The agent produced no safe patch after **attempt ${ATTEMPT} of ${MAX_ATTEMPTS}**. Further automatic retries are stopped pending human review."
      else
        echo "### Automatic remediation limit reached — human intervention required"
        echo
        echo "Automatic remediation did not resolve the failing checks within **${MAX_ATTEMPTS} attempts** (episode started on commit [\`${episode_sha_short}\`](https://github.com/${REPOSITORY}/commit/${EPISODE_SHA})). No further automatic retries will run."
      fi
      echo
      echo "#### Failing checks"
      echo
      checks_list
      if [ -n "${REASON}" ]; then
        echo
        echo "#### Diagnosis"
        echo
        echo "${REASON}"
      fi
      if [ -n "${SUMMARY_FILE}" ] && [ -f "${SUMMARY_FILE}" ]; then
        echo
        echo "#### Agent findings (no patch published)"
        echo
        head -c 6000 "${SUMMARY_FILE}"
        echo
      fi
      echo
      echo "#### Suggested next steps"
      echo
      echo "- Review the linked workflow runs and their uploaded diagnostics artifacts below."
      echo "- Leave the required fix as a comment on this PR (an authorised comment starts a revision automatically), or run the caller workflow's manual revision mode."
      echo "- The underlying issue requirements remain unchanged."
      ;;
    ready-for-review)
      if [ "$KIND" = conflict ]; then
        echo "### Conflict resolved and branch current"
        echo
        echo "The merge conflict is resolved and the pull request merges cleanly (attempt ${ATTEMPT} of ${MAX_ATTEMPTS}). This closes the conflict-remediation episode only: mandatory CI and the bounded independent review decide whether the pull request is ready for human review. Nothing is merged automatically."
      else
        echo "### CI repaired and branch current"
        echo
        echo "All checks pass and the pull request merges cleanly after automatic remediation or completion review (attempt ${ATTEMPT} of ${MAX_ATTEMPTS}). This closes the CI-remediation episode only: the bounded independent review decides whether the pull request is ready for human review. Nothing is merged automatically."
      fi
      if [ -n "$SUMMARY_FILE" ] && [ -f "$SUMMARY_FILE" ]; then
        echo
        echo "#### Agent summary (local evidence only)"
        head -c 6000 "$SUMMARY_FILE"
        echo
      fi
      ;;
  esac
  if [ -n "$RUN_URL" ]; then
    echo
    echo "Workflow run: ${RUN_URL}"
  fi
} >"$COMMENT_FILE"

if [ "$STATUS_DRY_RUN" = 1 ]; then
  echo "COMMENT_FILE=${COMMENT_FILE}"
  exit 0
fi

if [ -z "$STATUS_COMMENT_ID" ]; then
  if ! STATUS_ROWS="$(gh api --paginate "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" --jq ".[] | select(.user.login == \"github-actions[bot]\" and .user.type == \"Bot\" and (.body | startswith(\"<!-- central-ai-remediation pr=${PR_NUMBER} \"))) | [.id, ((.body // \"\") | split(\"\\n\")[0])] | @tsv")"; then
    echo "::error::Could not list PR #${PR_NUMBER} timeline comments (GET /issues/${PR_NUMBER}/comments); this trusted job needs pull-requests: read." >&2
    exit 1
  fi
  # One record per lifecycle kind: a CI status and a conflict status must not
  # overwrite each other's escalation or attempt state.
  STATUS_COMMENT_ID=""
  while IFS=$'\t' read -r status_id status_line; do
    [ -n "${status_id}" ] || continue
    if [ "$KIND" = conflict ]; then
      [[ "$status_line" == *" kind=conflict "* ]] && STATUS_COMMENT_ID="$status_id"
    else
      [[ "$status_line" != *" kind="* ]] && STATUS_COMMENT_ID="$status_id"
    fi
  done <<<"${STATUS_ROWS}"
fi

if [ -n "$STATUS_COMMENT_ID" ]; then
  require_numeric "$STATUS_COMMENT_ID" || { echo "::error::invalid status comment ID" >&2; exit 1; }
  if ! patch_status_comment "repos/${REPOSITORY}/issues/comments/${STATUS_COMMENT_ID}" "$COMMENT_FILE"; then
    echo "::error::Could not update PR #${PR_NUMBER} remediation status (PATCH /issues/comments/${STATUS_COMMENT_ID}); this trusted job needs pull-requests: write for PR timeline comments." >&2
    exit 1
  fi
else
  if ! STATUS_COMMENT_ID="$(gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" -F body=@"$COMMENT_FILE" --jq '.id')"; then
    echo "::error::Could not create PR #${PR_NUMBER} remediation status (POST /issues/${PR_NUMBER}/comments); this trusted job needs pull-requests: write for PR timeline comments. Issues: write alone can return HTTP 403." >&2
    exit 1
  fi
  require_numeric "$STATUS_COMMENT_ID" || { echo "::error::invalid created status comment ID" >&2; exit 1; }
fi
echo "status_comment_id=${STATUS_COMMENT_ID}"
