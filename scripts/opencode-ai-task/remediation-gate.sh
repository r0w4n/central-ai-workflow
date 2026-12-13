#!/usr/bin/env bash
#
# Fetch and revalidate all GitHub state for one automated CI-remediation
# decision, then delegate the policy to the pure remediation-authorise.sh.
#
# Reads the persistent remediation state (single sticky PR comment), the pull
# request, the linked issue and the check runs of the CURRENT head commit.
# Stale events for superseded commits never reach the policy: the check runs
# are always fetched for the head commit that exists right now.
#
# Inputs (environment):
#   REPOSITORY, PR_NUMBER, REMEDIATION_EVENT (checks-failed|checks-passed)
#   REQUIRED_AUTHOR, EXPECTED_PR_AUTHOR, APPROVED_BASE_BRANCH
#   TRIGGER_ACTOR
#   MAX_ATTEMPTS        optional attempt limit (default 3)
#   CURRENT_RUN_ID      optional: this run's id (in-progress recheck)
# Output: key=value lines; consumed by the authorise job's decision step.
#
# Check-run listing failures exit non-zero with an explicit ::error
# diagnostic (the caller needs 'checks: read' and 'actions: read'); they are
# never silently treated as "no failing checks".

set -euo pipefail

. "$(dirname "$0")/lib.sh"

REPOSITORY="${REPOSITORY:?REPOSITORY is required}"
PR_NUMBER="${PR_NUMBER:?PR_NUMBER is required}"
REMEDIATION_EVENT="${REMEDIATION_EVENT:?REMEDIATION_EVENT is required}"
REQUIRED_AUTHOR="${REQUIRED_AUTHOR:?REQUIRED_AUTHOR is required}"
EXPECTED_PR_AUTHOR="${EXPECTED_PR_AUTHOR:?EXPECTED_PR_AUTHOR is required}"
APPROVED_BASE_BRANCH="${APPROVED_BASE_BRANCH:?APPROVED_BASE_BRANCH is required}"
TRIGGER_ACTOR="${TRIGGER_ACTOR:?TRIGGER_ACTOR is required}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-3}"
CURRENT_RUN_ID="${CURRENT_RUN_ID:-}"

fail() { echo "::error::$1" >&2; exit 1; }
require_numeric "${PR_NUMBER}" || fail "pr_number must be numeric"

STATE_MARKER="<!-- central-ai-remediation pr=${PR_NUMBER} "

# For explicit conflict handoffs the authoritative branch ref, not the PR
# projection, supplies the base pin. Re-read it at both decision boundaries.
verify_conflict_base() {
  local pr="$1" live_base
  [ "$(jq -r '.base.ref // ""' <<<"$pr")" = "$APPROVED_BASE_BRANCH" ] &&
    [ "$(jq -r '.base.repo.full_name // ""' <<<"$pr")" = "$REPOSITORY" ] ||
    fail "confirmed conflict target repository or branch changed"
  live_base="$(gh api "repos/${REPOSITORY}/git/ref/heads/${APPROVED_BASE_BRANCH}" --jq '.object.sha')" ||
    fail "could not verify authoritative conflict base"
  [ "$live_base" = "$EXPECTED_CONFLICT_BASE" ] || fail "confirmed conflict base changed"
}

PR_DATA="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")" ||
  fail "could not read pull request #${PR_NUMBER}"
HEAD_SHA="$(jq -r '.head.sha // ""' <<<"${PR_DATA}")"
if [ -n "${EXPECTED_CONFLICT_HEAD:-}${EXPECTED_CONFLICT_BASE:-}" ]; then
  [[ "${EXPECTED_CONFLICT_HEAD:-}" =~ ^[0-9a-f]{40}$ && "${EXPECTED_CONFLICT_BASE:-}" =~ ^[0-9a-f]{40}$ ]] ||
    fail "invalid exact conflict snapshot"
  [ "${HEAD_SHA}" = "${EXPECTED_CONFLICT_HEAD}" ] ||
    fail "confirmed conflict head changed before remediation"
  verify_conflict_base "$PR_DATA"
fi
BRANCH="$(jq -r '.head.ref // ""' <<<"${PR_DATA}")"
if [[ "${BRANCH}" =~ ^ai/issue-([0-9]+)$ ]]; then
  ISSUE_NUMBER="${BASH_REMATCH[1]}"
else
  ISSUE_NUMBER=0
fi

ISSUE_DATA='{}'
if [ "${ISSUE_NUMBER}" != 0 ]; then
  ISSUE_DATA="$(gh api "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}")" ||
    fail "could not read linked issue #${ISSUE_NUMBER}"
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
RECOVERY_CHECKPOINT=false
# Only an approved bot-authored, still-draft PR with the trusted checkpoint
# wording can enter completion review; normal green drafts are unaffected.
if [ "$(jq -r '.draft // false' <<<"${PR_DATA}")" = true ] &&
   grep -Fq '**Incomplete recovery checkpoint.**' <<<"${PR_BODY}"; then
  RECOVERY_CHECKPOINT=true
fi
if grep -qE '<!-- central-ai-generated-pr -->|Created automatically by OpenCode from issue #[0-9]+' <<<"${PR_BODY}"; then
  PR_MARKER=true
fi

# --- Persistent remediation state: one sticky record per lifecycle kind ------
# CI and conflict recovery are independent lifecycles. A record without the
# optional kind field is a CI episode (all pre-split records), so an escalation
# in one lifecycle can never suppress or overwrite the other.
CI_STATUS=none; CI_EPISODE_SHA=""; CI_LAST_HEAD=""; CI_ATTEMPT=0; CI_MAX=""
CI_RUN_ID=""; CI_UPDATED_AT=0; CI_COMMENT_ID=""; CI_SIGNATURE=""; CI_SIGNATURES=""
CONFLICT_STATUS=none; CONFLICT_EPISODE_SHA=""; CONFLICT_LAST_HEAD=""; CONFLICT_ATTEMPT=0; CONFLICT_MAX=""
CONFLICT_RUN_ID=""; CONFLICT_UPDATED_AT=0; CONFLICT_COMMENT_ID=""; CONFLICT_STORED_IDENTITY=""
COMMENTS="$(gh api --paginate "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments" --jq '.[] | select(.user.type == "Bot") | [.id, .updated_at, ((.body // "") | split("\n")[0]), .user.login, ((.body // "") | split("\n")[1] // "")] | @tsv')" || {
  echo "::error::Could not list PR #${PR_NUMBER} comments (GET /issues/${PR_NUMBER}/comments); the authorise job needs pull-requests: read." >&2
  exit 1
}
SYNC_CONFLICT_CONFIRMED=false
CONFLICT_IDENTITY=""
CONFLICT_MARKER_BASE="${EXPECTED_CONFLICT_BASE:-$(jq -r '.base.sha // ""' <<<"${PR_DATA}")}"
SYNC_CONFLICT_RE="<!-- central-ai-sync-conflict pr=${PR_NUMBER} head=${HEAD_SHA} base=${CONFLICT_MARKER_BASE} identity=([0-9a-f]{64}) -->"
REVIEW_COMMENT_ID=0
REVIEW_STATUS=""
REVIEW_UPDATED_AT=0
IMPLEMENTATION_PHASE=""
while IFS=$'\t' read -r COMMENT_ID COMMENT_UPDATED COMMENT_BODY COMMENT_AUTHOR COMMENT_SECOND; do
  if [ "${COMMENT_AUTHOR}" = "${EXPECTED_PR_AUTHOR}" ] &&
     [[ "${COMMENT_BODY}" =~ ${SYNC_CONFLICT_RE} ]]; then
    SYNC_CONFLICT_CONFIRMED=true
    CONFLICT_IDENTITY="${BASH_REMATCH[1]}"
  fi
  [ "${COMMENT_AUTHOR:-github-actions[bot]}" = 'github-actions[bot]' ] || continue
  case "${COMMENT_BODY}" in
    "<!-- central-ai-remediation pr=${PR_NUMBER} "*) ;;
    "<!-- central-ai-revision "*)
      # A revision status comment records whether a human-requested revision
      # run is still in flight (status=accepted): an outstanding revision must
      # block a ready-for-review declaration.
      REVISION_STATUS="$(sed -n 's/.*central-ai-revision .*status=\([a-z-]*\).*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
      continue
      ;;
    "<!-- central-ai-implementation "*)
      # The early draft PR records implementation progress separately from CI.
      # Incomplete implementation recovery must not be mistaken for a failing
      # completed change.
      IMPLEMENTATION_PHASE="$(sed -n 's/.* phase=\([a-z-]*\).*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
      continue
      ;;
    "<!-- central-ai-advisory-review comment="*)
      # The latest claim is authoritative: an in-progress review owns the PR
      # and a remediation must not edit the branch underneath it.
      if [ "${COMMENT_ID}" -ge "${REVIEW_COMMENT_ID}" ]; then
        REVIEW_COMMENT_ID="${COMMENT_ID}"
        REVIEW_STATUS="$(sed -n 's/^### Independent AI review: \(in progress\).*/\1/p' <<<"${COMMENT_SECOND}")"
        REVIEW_UPDATED_AT="$(jq -rn --arg t "${COMMENT_UPDATED}" '$t | fromdateiso8601')"
      fi
      continue
      ;;
    *) continue ;;
  esac
  PARSED_STATUS="$(sed -n 's/.*central-ai-remediation pr='"${PR_NUMBER}"' episode=\([^ ]*\) attempt=\([0-9]*\) max=\([0-9]*\) status=\([^ ]*\) run=\([^ ]*\) head=\([^ ]*\).*/\4/p' <<<"${COMMENT_BODY}" | head -n 1)"
  if [ -n "${PARSED_STATUS}" ]; then
    PARSED_EPISODE="$(sed -n 's/.*episode=\([^ ]*\).*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_ATTEMPT="$(sed -n 's/.*attempt=\([0-9]*\).*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_MAX="$(sed -n 's/.* max=\([0-9]*\) .*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_RUN_ID="$(sed -n 's/.*run=\([^ ]*\).*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_LAST_HEAD="$(sed -n 's/.*head=\([^ ]*\).*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_KIND="$(sed -n 's/.* kind=\([a-z]*\) identity=.*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_IDENTITY="$(sed -n 's/.* identity=\([0-9a-f]*\) -->.*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_SIGNATURE="$(sed -n 's/.* signature=\([0-9a-f]*\) -->.*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_SIGNATURES="$(sed -n 's/.* signatures=\([0-9a-f,]*\) -->.*/\1/p' <<<"${COMMENT_BODY}" | head -n 1)"
    PARSED_UPDATED_AT="$(jq -rn --arg t "${COMMENT_UPDATED}" '$t | fromdateiso8601')"
    if [ "${PARSED_KIND}" = conflict ]; then
      CONFLICT_COMMENT_ID="${COMMENT_ID}"; CONFLICT_UPDATED_AT="${PARSED_UPDATED_AT}"
      CONFLICT_STATUS="${PARSED_STATUS}"; CONFLICT_EPISODE_SHA="${PARSED_EPISODE}"
      CONFLICT_ATTEMPT="${PARSED_ATTEMPT}"; CONFLICT_MAX="${PARSED_MAX}"
      CONFLICT_RUN_ID="${PARSED_RUN_ID}"; CONFLICT_LAST_HEAD="${PARSED_LAST_HEAD}"
      CONFLICT_STORED_IDENTITY="${PARSED_IDENTITY}"
    else
      CI_COMMENT_ID="${COMMENT_ID}"; CI_UPDATED_AT="${PARSED_UPDATED_AT}"
      CI_STATUS="${PARSED_STATUS}"; CI_EPISODE_SHA="${PARSED_EPISODE}"
      CI_ATTEMPT="${PARSED_ATTEMPT}"; CI_MAX="${PARSED_MAX}"
      CI_RUN_ID="${PARSED_RUN_ID}"; CI_LAST_HEAD="${PARSED_LAST_HEAD}"
      CI_SIGNATURE="${PARSED_SIGNATURE}"
      CI_SIGNATURES="${PARSED_SIGNATURES}"
    fi
  fi
done <<<"${COMMENTS}"
if [ -n "${EXPECTED_CONFLICT_BASE:-}" ]; then
  EPISODE_KIND=conflict
  STATE_STATUS="${CONFLICT_STATUS}"; STATE_EPISODE_SHA="${CONFLICT_EPISODE_SHA}"
  STATE_LAST_HEAD="${CONFLICT_LAST_HEAD}"; STATE_ATTEMPT="${CONFLICT_ATTEMPT}"
  STATE_MAX="${CONFLICT_MAX}"; STATE_RUN_ID="${CONFLICT_RUN_ID}"
  STATE_UPDATED_AT="${CONFLICT_UPDATED_AT}"; STATE_COMMENT_ID="${CONFLICT_COMMENT_ID}"
  STATE_IDENTITY="${CONFLICT_STORED_IDENTITY}"
else
  EPISODE_KIND=ci
  STATE_STATUS="${CI_STATUS}"; STATE_EPISODE_SHA="${CI_EPISODE_SHA}"
  STATE_LAST_HEAD="${CI_LAST_HEAD}"; STATE_ATTEMPT="${CI_ATTEMPT}"
  STATE_MAX="${CI_MAX}"; STATE_RUN_ID="${CI_RUN_ID}"
  STATE_UPDATED_AT="${CI_UPDATED_AT}"; STATE_COMMENT_ID="${CI_COMMENT_ID}"
  STATE_IDENTITY=""
fi
[ -z "${STATE_COMMENT_ID}" ] && STATE_STATUS=none
[ -n "${REVISION_STATUS:-}" ] || REVISION_STATUS=""
IMPLEMENTATION_PENDING=false
if grep -Fq '<!-- central-ai-implementation-pending -->' <<<"${PR_BODY}" &&
   [ "${IMPLEMENTATION_PHASE:-}" != completed ]; then
  IMPLEMENTATION_PENDING=true
fi
REVIEW_ACTIVE=false
if [ "${REVIEW_STATUS:-}" = "in progress" ] &&
   [ "$(( $(date +%s) - REVIEW_UPDATED_AT ))" -lt 5400 ]; then
  REVIEW_ACTIVE=true
fi

# --- Check runs of the current head -------------------------------------------
# An API failure must be distinguishable from a verified empty or green
# result: a 403/500 here aborts with an explicit diagnostic instead of being
# silently converted into "no failed checks".
CHECK_ROWS="$(gh api --paginate "repos/${REPOSITORY}/commits/${HEAD_SHA}/check-runs?per_page=100" \
  --jq '.check_runs[] | [.status, (.conclusion // ""), (.name // "")] | @tsv')" || {
  echo "::error::Could not list check runs for ${HEAD_SHA:0:12} (GET /repos/${REPOSITORY}/commits/<sha>/check-runs). Failing checks cannot be verified; grant the caller workflow 'checks: read' (job-log excerpts additionally need 'actions: read') and retry." >&2
  exit 1
}
FAILED_CHECKS=""
COMPLETED_TOTAL=0
PENDING_TOTAL=0
while IFS=$'\t' read -r CR_STATUS CR_CONCLUSION CR_NAME; do
  [ -n "${CR_STATUS}" ] || continue
  if [ "${CR_STATUS}" != "completed" ]; then
    PENDING_TOTAL=$((PENDING_TOTAL + 1))
    continue
  fi
  COMPLETED_TOTAL=$((COMPLETED_TOTAL + 1))
  case "${CR_CONCLUSION}" in
    failure | timed_out | startup_failure | action_required)
      FAILED_CHECKS+="${CR_NAME}"$'\n'
      ;;
  esac
done <<<"${CHECK_ROWS}"
FAILED_CHECKS="$(printf '%s' "${FAILED_CHECKS}" | sort -u | paste -sd'|' -)"

# The head must still be the commit whose check runs were just evaluated: a
# push between the PR read and the check-run listing would make this decision
# stale, so the PR is re-read and the head re-verified before any policy runs.
PR_DATA_NOW="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")" ||
  fail "could not re-read pull request #${PR_NUMBER} after listing check runs"
HEAD_SHA_NOW="$(jq -r '.head.sha // ""' <<<"${PR_DATA_NOW}")"
if [ "${HEAD_SHA_NOW}" != "${HEAD_SHA}" ]; then
  fail "pull request #${PR_NUMBER} head changed while check runs were being evaluated (${HEAD_SHA:0:12} -> ${HEAD_SHA_NOW:0:12}); the evaluation is stale and must be retried"
fi
if [ -n "${EXPECTED_CONFLICT_BASE:-}" ]; then
  verify_conflict_base "$PR_DATA_NOW"
  [ "$SYNC_CONFLICT_CONFIRMED" = true ] || fail "trusted exact conflict marker missing"
fi
# mergeable is null while GitHub is still computing; treat that as pending
# verification, never as a green result.
MERGEABLE="$(jq -r 'if .mergeable == null then "" else (.mergeable | tostring) end' <<<"${PR_DATA_NOW}")"
MERGEABLE_STATE="$(jq -r '.mergeable_state // ""' <<<"${PR_DATA_NOW}")"
if [ -z "${EXPECTED_CONFLICT_BASE:-}" ] &&
   [ "$(jq -r '.base.sha // ""' <<<"${PR_DATA_NOW}")" != "$(jq -r '.base.sha // ""' <<<"${PR_DATA}")" ]; then
  SYNC_CONFLICT_CONFIRMED=false
fi

# --- Relation of the current head to the episode's last known head ------------
# Old failure comments may have an empty head= field. Use the recorded
# episode start as a conservative fallback, so a descendant PR head cannot
# reset the attempt counter and start another paid retry episode.
RELATION=none
COMPARE_BASE="${STATE_LAST_HEAD:-${STATE_EPISODE_SHA}}"
if [ -n "${COMPARE_BASE}" ]; then
  if [ "${COMPARE_BASE}" = "${HEAD_SHA}" ]; then
    RELATION=identical
  else
    RELATION="$(gh api "repos/${REPOSITORY}/compare/${COMPARE_BASE}...${HEAD_SHA}" --jq '.status // "diverged"' 2>/dev/null)" || RELATION=diverged
    case "${RELATION}" in ahead | behind | identical | diverged) ;; *) RELATION=diverged ;; esac
  fi
fi

CI_RETRY_COMPLETE=false
if [ "$STATE_STATUS" = ci-retry ] && [ "$STATE_LAST_HEAD" = "$HEAD_SHA" ]; then
  require_numeric "$STATE_RUN_ID" || fail "invalid reserved CI run ID"
  RETRY="$(gh api "repos/${REPOSITORY}/actions/runs/${STATE_RUN_ID}")" || fail "could not verify reserved CI retry"
  if jq -e --arg sha "$HEAD_SHA" --arg repo "$REPOSITORY" --arg pr "$PR_NUMBER" \
    '.head_sha == $sha and .repository.full_name == $repo and .event == "pull_request" and
     any(.pull_requests[]?; (.number | tostring) == $pr and .head.sha == $sha) and
     .run_attempt >= 2 and .status == "completed"' <<<"$RETRY" >/dev/null; then
    CI_RETRY_COMPLETE=true
  fi
fi

# --- Shared-failure correlation (CI kind only) --------------------------------
# A structured test signature may already be under active remediation on
# another open AI PR. This only defers one bounded observation window; it never
# marks checks green or suppresses the failure after the other episode ends.
FAILURE_SIGNATURE=""
FAILURE_SIGNATURES=""
SHARED_SOURCE=""
SHARED_ELIGIBLE=false
case "${STATE_STATUS}" in
  none | completed | failed | ready-for-review) SHARED_ELIGIBLE=true ;;
esac
if [ "${SHARED_ELIGIBLE}" = true ] && [ "${EPISODE_KIND}" = ci ] \
   && [ "${REMEDIATION_EVENT}" = checks-failed ] \
   && [ -n "${FAILED_CHECKS}" ] && [ "${DRY_RUN:-false}" != true ]; then
  SIG_DIR="$(mktemp -d "${RUNNER_TEMP:-/tmp}/central-signature.XXXXXX")"
  CHANGED_PATHS="${SIG_DIR}/changed-paths.txt"
  : >"${CHANGED_PATHS}"
  if gh api --paginate "repos/${REPOSITORY}/pulls/${PR_NUMBER}/files?per_page=100" \
       --jq '.[].filename' >"${CHANGED_PATHS}" 2>/dev/null; then
    if CONTEXT_OUT="$(REPOSITORY="${REPOSITORY}" HEAD_SHA="${HEAD_SHA}" CONTEXT_DIR="${SIG_DIR}" \
         bash "$(dirname "$0")/fetch-remediation-context.sh" 2>/dev/null)"; then
      CONTEXT_FILE="$(sed -n 's/^context_file=//p' <<<"${CONTEXT_OUT}" | head -n 1)"
      if [ -n "${CONTEXT_FILE}" ] && [ -f "${CONTEXT_FILE}" ]; then
        SIG_OUT="$(python3 "$(dirname "$0")/failure-signature.py" "${CONTEXT_FILE}" "${CHANGED_PATHS}")" || SIG_OUT=""
        FAILURE_SIGNATURE="$(sed -n 's/^signature=//p' <<<"${SIG_OUT}" | head -n 1)"
        FAILURE_SIGNATURES="$(sed -n 's/^signatures=//p' <<<"${SIG_OUT}" | head -n 1)"
      fi
    else
      echo "::warning::Failure signature evidence unavailable; shared-failure correlation skipped." >&2
    fi
  else
    echo "::warning::Changed-file inventory unavailable; shared-failure correlation skipped to avoid suppressing a PR-introduced regression." >&2
  fi
  if [ -n "${FAILURE_SIGNATURES}" ]; then
    CORRELATION="$(REPOSITORY="${REPOSITORY}" PR_NUMBER="${PR_NUMBER}" \
      APPROVED_BASE="${APPROVED_BASE_BRANCH}" AUTOMATION_PR_AUTHOR="${EXPECTED_PR_AUTHOR}" \
      SIGNATURE="${FAILURE_SIGNATURES}" python3 "$(dirname "$0")/remediation-correlate.py" scan)" || CORRELATION=""
    if [ "$(sed -n 's/^decision=//p' <<<"${CORRELATION}" | head -n 1)" = wait ]; then
      SHARED_SOURCE="$(sed -n 's/^source_pr=//p' <<<"${CORRELATION}" | head -n 1)"
    fi
  fi
  rm -rf "${SIG_DIR}"
fi

DECISION="$(GATE_CI_RETRY_COMPLETE="$CI_RETRY_COMPLETE" GATE_REMEDIATION_EVENT="${REMEDIATION_EVENT}" \
  GATE_FAILED_CHECKS="${FAILED_CHECKS}" \
  GATE_RECOVERY_CHECKPOINT="${RECOVERY_CHECKPOINT}" \
  GATE_PR_STATE="$(jq -r '.state // ""' <<<"${PR_DATA}")" \
  GATE_PR_MERGED="$(jq -r '.merged // false' <<<"${PR_DATA}")" \
  GATE_PR_BASE="$(jq -r '.base.ref // ""' <<<"${PR_DATA}")" \
  GATE_PR_HEAD_REPOSITORY="$(jq -r '.head.repo.full_name // ""' <<<"${PR_DATA}")" \
  GATE_PR_HEAD_BRANCH="${BRANCH}" \
  GATE_PR_AUTHOR="$(jq -r '.user.login // ""' <<<"${PR_DATA}")" \
  GATE_PR_AUTOMATION_MARKER="${PR_MARKER}" \
  GATE_EXPECTED_PR_AUTHOR="${EXPECTED_PR_AUTHOR}" \
  GATE_EXPECTED_REPOSITORY="${REPOSITORY}" \
  GATE_APPROVED_BASE="${APPROVED_BASE_BRANCH}" \
  GATE_REQUIRED_AUTHOR="${REQUIRED_AUTHOR}" \
  GATE_TRIGGER_ACTOR="${TRIGGER_ACTOR}" \
  GATE_ISSUE_NUMBER="${ISSUE_NUMBER}" \
  GATE_ISSUE_STATE="$(jq -r '.state // ""' <<<"${ISSUE_DATA}")" \
  GATE_ISSUE_AUTHOR="$(jq -r '.user.login // ""' <<<"${ISSUE_DATA}")" \
  GATE_ISSUE_STATUS_CATEGORY="$(jq -r '.status.category // ""' <<<"${ISSUE_DATA}")" \
  GATE_ISSUE_BODY_NONEMPTY="${CLAIMED_BODY_NONEMPTY}" \
  GATE_EPISODE_STATUS="${STATE_STATUS}" \
  GATE_EPISODE_KIND="${EPISODE_KIND}" \
  GATE_EPISODE_IDENTITY="${STATE_IDENTITY}" \
  GATE_CONFLICT_IDENTITY="${CONFLICT_IDENTITY}" \
  GATE_EPISODE_SHA="${STATE_EPISODE_SHA}" \
  GATE_EPISODE_LAST_HEAD="${STATE_LAST_HEAD}" \
  GATE_EPISODE_ATTEMPT="${STATE_ATTEMPT}" \
  GATE_EPISODE_MAX="${STATE_MAX}" \
  GATE_EPISODE_RUN_ID="${STATE_RUN_ID}" \
  GATE_EPISODE_UPDATED_AT="${STATE_UPDATED_AT}" \
  GATE_HEAD_SHA="${HEAD_SHA}" \
  GATE_HEAD_RELATION="${RELATION}" \
  GATE_CHECK_TOTAL="${COMPLETED_TOTAL}" \
  GATE_PENDING_CHECKS="${PENDING_TOTAL}" \
  GATE_PR_MERGEABLE="${MERGEABLE}" \
  GATE_PR_MERGEABLE_STATE="${MERGEABLE_STATE}" \
  GATE_SYNC_CONFLICT_CONFIRMED="${SYNC_CONFLICT_CONFIRMED}" \
  GATE_REVISION_STATUS="${REVISION_STATUS}" \
  GATE_REVIEW_ACTIVE="${REVIEW_ACTIVE}" \
  GATE_IMPLEMENTATION_PENDING="${IMPLEMENTATION_PENDING}" \
  GATE_MAX_ATTEMPTS="${MAX_ATTEMPTS}" \
  GATE_CURRENT_RUN_ID="${CURRENT_RUN_ID}" \
  GATE_SHARED_SOURCE="${SHARED_SOURCE}" \
  GATE_FAILURE_SIGNATURE="${FAILURE_SIGNATURE}" \
  bash "$(dirname "$0")/remediation-authorise.sh")"

printf '%s\n' "${DECISION}"
printf 'issue_number=%s\n' "${ISSUE_NUMBER}"
printf 'pr_number=%s\n' "${PR_NUMBER}"
printf 'branch=%s\n' "${BRANCH}"
printf 'base_sha=%s\n' "${HEAD_SHA}"
printf 'failed_checks=%s\n' "${FAILED_CHECKS}"
printf 'status_comment_id=%s\n' "${STATE_COMMENT_ID}"
printf 'episode_status=%s\n' "${STATE_STATUS}"
printf 'episode_kind=%s\n' "${EPISODE_KIND}"
printf 'episode_identity=%s\n' "${STATE_IDENTITY}"
printf 'conflict_identity=%s\n' "${CONFLICT_IDENTITY}"
printf 'signature=%s\n' "${FAILURE_SIGNATURE}"
printf 'signatures=%s\n' "${FAILURE_SIGNATURES}"
printf 'shared_source=%s\n' "${SHARED_SOURCE}"
if [ -n "${STATE_EPISODE_SHA}" ]; then
  printf 'episode_sha=%s\n' "${STATE_EPISODE_SHA}"
else
  printf 'episode_sha=%s\n' "${HEAD_SHA}"
fi
