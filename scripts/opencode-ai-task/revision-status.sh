#!/usr/bin/env bash
# Create or update the single audit/status comment for one revision request.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

REPOSITORY="${REPOSITORY:?REPOSITORY is required}"
PR_NUMBER="${PR_NUMBER:?PR_NUMBER is required}"
COMMENT_ID="${COMMENT_ID:?COMMENT_ID is required}"
STATUS="${STATUS:?STATUS is required}"
RUN_URL="${RUN_URL:-}"
RUN_ID="${RUN_ID:-0}"
STATUS_COMMENT_ID="${STATUS_COMMENT_ID:-}"
SUMMARY_FILE="${SUMMARY_FILE:-}"
COMMIT_SHA="${COMMIT_SHA:-}"
COMMENT_FILE="${COMMENT_FILE:-${RUNNER_TEMP:-/tmp}/opencode-revision-status.md}"
STATUS_DRY_RUN="${STATUS_DRY_RUN:-0}"

require_numeric "$PR_NUMBER" || { echo "invalid PR number" >&2; exit 1; }
require_numeric "$COMMENT_ID" || { echo "invalid comment ID" >&2; exit 1; }
case "$STATUS" in accepted|completed|failed|rejected|checkpoint-pending-ci|published-pending-reconciliation) ;; *) echo "invalid revision status" >&2; exit 1 ;; esac

{
  echo "<!-- central-ai-revision comment=${COMMENT_ID} status=${STATUS} run=${RUN_ID} -->"
  case "$STATUS" in
    accepted)
      echo "### Central AI revision accepted"
      echo
      echo "OpenCode is implementing the feedback from comment ${COMMENT_ID}. Requests for this PR are processed in order."
      ;;
    completed)
      echo "### Central AI revision completed"
      echo
      if [ "${NO_CHANGES:-0}" = 1 ]; then
        echo "The agent completed its diagnostic run against the existing PR head without producing code changes. No commit was pushed and no new CI run was triggered; review the summary below."
      elif [ -n "$COMMIT_SHA" ]; then
        echo "The requested changes were pushed to this PR in commit [\`${COMMIT_SHA:0:12}\`](https://github.com/${REPOSITORY}/commit/${COMMIT_SHA}). Existing checks and preview automation have been triggered again."
      else
        echo "The requested changes were pushed to this PR. Existing checks and preview automation have been triggered again."
      fi
      if [ -n "$SUMMARY_FILE" ] && [ -f "$SUMMARY_FILE" ]; then
        echo
        echo "#### Implementation summary"
        echo
        head -c 6000 "$SUMMARY_FILE"
        echo
      fi
      ;;
    checkpoint-pending-ci)
      [[ "$COMMIT_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "missing checkpoint commit" >&2; exit 1; }
      echo "### Central AI revision checkpoint published — CI validation pending"
      echo
      printf 'Trusted publication preserved commit [`%s`](https://github.com/%s/commit/%s). Local validation did not complete successfully; this is not a completed revision or a passing test result. Check CI on that exact commit and independently review the requested changes before accepting it.\n' "${COMMIT_SHA:0:12}" "$REPOSITORY" "$COMMIT_SHA"
      ;;
    published-pending-reconciliation)
      [[ "$COMMIT_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "missing published commit" >&2; exit 1; }
      echo "### Central AI revision published — reconciliation required"
      echo
      echo "The trusted push succeeded for commit [${COMMIT_SHA:0:12}](https://github.com/${REPOSITORY}/commit/${COMMIT_SHA}), but final verification or reporting did not complete. Do not replay this revision automatically. Confirm the current PR head and CI, then independently review the current changes. No merge was performed."
      ;;
    failed)
      echo "### Central AI revision failed"
      echo
      if [ -n "${FAILURE_REASON:-}" ]; then
        printf '%s\n\n' "$FAILURE_REASON"
      fi
      if [ -n "${MODEL:-}" ] && ! grep -q '^Model:' <<<"${FAILURE_REASON:-}"; then
        printf 'Model: `%s%s`\n\n' "$MODEL" "${MODEL_VARIANT:+#${MODEL_VARIANT}}"
      fi
      if [ -n "${FAILURE_EVIDENCE:-}" ] && ! grep -q '^Failure evidence:' <<<"${FAILURE_REASON:-}"; then
        printf 'Failure evidence: %s\n\n' "${FAILURE_EVIDENCE}"
      elif [ -z "${FAILURE_EVIDENCE:-}" ] && [ -n "${AGENT_EXIT_CODE:-}" ] && ! grep -q '^Failure evidence:' <<<"${FAILURE_REASON:-}"; then
        printf 'Failure evidence: outcome=failed exit_code=%s\n\n' "${AGENT_EXIT_CODE}"
      fi
      if grep -q 'attempt=' <<<"${FAILURE_EVIDENCE:-}${FAILURE_REASON:-}"; then
        attempts="${AGENT_ATTEMPTS:-}"
        if ! [[ "${attempts}" =~ ^[0-9]+$ ]]; then
          attempts="$(sed -n 's/.*attempt=\([0-9][0-9]*\).*/\1/p' <<<"${FAILURE_EVIDENCE:-}${FAILURE_REASON:-}" | head -n 1)"
        fi
        if [ "${attempts}" = 3 ]; then
          printf 'Automatic revision redrive stopped after the bounded 3 attempts; typed failure evidence is recorded above.\n\n'
        else
          printf 'Automatic revision redrive stopped early after %s agent attempt(s); typed failure evidence is recorded above.\n\n' "${attempts:-unknown}"
        fi
      fi
      if [ -n "${CHECKPOINT_VALIDATION:-}" ] && ! grep -q '^Checkpoint validation:' <<<"${FAILURE_REASON:-}"; then
        printf '%s\n\n' "${CHECKPOINT_VALIDATION}"
      fi
      if [ "${ESCALATION_STATUS:-}" = unset ]; then
        printf 'Escalation note: CENTRAL_AI_ESCALATION_MODEL is unset on the Central repository variables, so no escalation model was attempted after the bounded workhorse attempts failed.\n\n'
      fi
      if [ -n "${SPEND_GUARD:-}" ]; then
        printf 'Spend guard: %s\n\n' "${SPEND_GUARD}"
      fi
      echo "The revision run did not complete successfully. Review the workflow log and current PR head, then retry with the caller workflow's manual \`revision\` mode using PR \`${PR_NUMBER}\` and comment \`${COMMENT_ID}\`. Publication refuses an unexpected head, so a retry cannot silently overwrite another update."
      ;;
    rejected)
      echo "### Central AI revision rejected"
      echo
      echo "${REJECTION_REASON:-The request did not satisfy the revision security policy.}"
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
  if ! STATUS_IDS="$(gh api --paginate "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" --jq ".[] | select(.user.login == \"github-actions[bot]\" and .user.type == \"Bot\" and (.body | startswith(\"<!-- central-ai-revision comment=${COMMENT_ID} \"))) | .id")"; then
    echo "::error::Could not list PR #${PR_NUMBER} timeline comments (GET /issues/${PR_NUMBER}/comments); this trusted job needs pull-requests: read." >&2
    exit 1
  fi
  STATUS_COMMENT_ID="$(tail -n 1 <<<"${STATUS_IDS}")"
fi

if [ -n "$STATUS_COMMENT_ID" ]; then
  require_numeric "$STATUS_COMMENT_ID" || { echo "::error::invalid status comment ID" >&2; exit 1; }
  if ! patch_status_comment "repos/${REPOSITORY}/issues/comments/${STATUS_COMMENT_ID}" "$COMMENT_FILE"; then
    echo "::error::Could not update PR #${PR_NUMBER} revision status (PATCH /issues/comments/${STATUS_COMMENT_ID}); this trusted job needs pull-requests: write for PR timeline comments." >&2
    exit 1
  fi
else
  if ! STATUS_COMMENT_ID="$(gh api -X POST "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" -F body=@"$COMMENT_FILE" --jq '.id')"; then
    echo "::error::Could not create PR #${PR_NUMBER} revision status (POST /issues/${PR_NUMBER}/comments); this trusted job needs pull-requests: write for PR timeline comments. Issues: write alone can return HTTP 403." >&2
    exit 1
  fi
  require_numeric "$STATUS_COMMENT_ID" || { echo "::error::invalid created status comment ID" >&2; exit 1; }
fi
echo "status_comment_id=${STATUS_COMMENT_ID}"
