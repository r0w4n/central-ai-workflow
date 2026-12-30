#!/usr/bin/env bash
#
# Publication sequence for both OpenCode task modes. Initial implementations
# push a new branch and create a pull request. Revisions update the existing
# pull-request branch only when its remote head still equals the authorised
# base SHA; they never create a second pull request.
#
# Runs in the publish job from a TRUSTED checkout. GitHub credentials are
# supplied via GIT_ASKPASS only; the token never appears in a remote URL or
# Git configuration. An uncertain PR-create response never deletes published
# work: a later fresh publisher reconciles the existing branch and PR.
#
# Inputs (environment):
#   PUBLISH_WORK      working clone with the validated changes applied
#   ARTIFACT_DIR      downloaded VALIDATED artifact (meta.json, patches/,
#                     pr-summary.md, issue-title.txt)
#   BRANCH, ISSUE_NUMBER, BASE_SHA, DEFAULT_BRANCH
#   PR_DRAFT          must be true; trusted bounded review owns handover
#   PR_CHECKPOINT     true when this is an incomplete task checkpoint
#   CHECKPOINT_TOKEN  optional workflow token for isolated checkpoint pushes
#   GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT  unique isolated checkpoint identity
#   PR_NUMBER, PR_HEAD  the early draft PR and its pinned head (0/empty legacy)
#   CHECKPOINT_BRANCH separate branch that preserves incomplete work
#   USING_APP_TOKEN   "true" when GH_TOKEN is a GitHub App installation token;
#                     adjusts the automation notes in the pull request body
#   GH_TOKEN          write token (via askpass; not stored anywhere)
#   RUN_URL           optional workflow run link for the PR body
#   NOTIFY_GH         set to 0 in tests to skip calls that need gh
# Outputs:
#   Prints the created PR URL as "PR_URL=<url>" on success.
# Exits 1 (fail closed) before pushing whenever anything is invalid.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

PUBLISH_WORK="${PUBLISH_WORK:?PUBLISH_WORK is required}"
ARTIFACT_DIR="${ARTIFACT_DIR:?ARTIFACT_DIR is required}"
BRANCH="${BRANCH:?BRANCH is required}"
ISSUE_NUMBER="${ISSUE_NUMBER:?ISSUE_NUMBER is required}"
BASE_SHA="${BASE_SHA:?BASE_SHA is required}"
DEFAULT_BRANCH="${DEFAULT_BRANCH:?DEFAULT_BRANCH is required}"
REPOSITORY="${REPOSITORY:?REPOSITORY is required}"
# Testable override: the complete remote URL. Defaults to the real GitHub.
REMOTE_URL="${REMOTE_URL:-https://github.com/${REPOSITORY}.git}"
RUN_URL="${RUN_URL:-}"
PR_DRAFT="${PR_DRAFT:-true}"
USING_APP_TOKEN="${USING_APP_TOKEN:-false}"
PR_BODY_FILE="${PR_BODY_FILE:-${RUNNER_TEMP:-/tmp}/opencode-pr-body.md}"
TASK_MODE="${TASK_MODE:-implementation}"
PR_NUMBER="${PR_NUMBER:-0}"
PR_HEAD="${PR_HEAD:-}"
COMMENT_ID="${COMMENT_ID:-0}"
PR_CHECKPOINT="${PR_CHECKPOINT:-false}"
CHECKPOINT_BRANCH="${CHECKPOINT_BRANCH:-ai/checkpoint/issue-${ISSUE_NUMBER}}"
PUBLICATION_RESULT_FILE="${PUBLICATION_RESULT_FILE:-${RUNNER_TEMP:-/tmp}/opencode-publication-result}"

fail() { echo "::error::$1" >&2; exit 1; }

verify_implementation_claim() {
  if [ -n "${ISSUE_CLAIM_ID:-}" ]; then
    GH_TOKEN="${CLAIM_READ_TOKEN:-${GH_TOKEN}}" python3 "$(dirname "$0")/../adversarial-review/issue_contract.py" \
      verify-publication "${REPOSITORY}" "${ISSUE_NUMBER}" "${ISSUE_CLAIM_ID}" "${ISSUE_CLAIM_SHA256:-}" >/dev/null ||
      fail "claimed issue contract could not be verified before publication"
  fi
}

require_numeric "${ISSUE_NUMBER}" || fail "issue number is not numeric"
case "${TASK_MODE}" in implementation|revision|remediation) ;; *) fail "TASK_MODE must be implementation, revision or remediation" ;; esac
require_numeric "${PR_NUMBER}" || fail "PR_NUMBER must be numeric"
require_numeric "${COMMENT_ID}" || fail "COMMENT_ID must be numeric"
if [ "${TASK_MODE}" != implementation ]; then
  [ "${PR_NUMBER}" -gt 0 ] || fail "revision PR number is missing"
  if [ "${TASK_MODE}" = revision ]; then
    [ "${COMMENT_ID}" -gt 0 ] || fail "revision comment ID is missing"
  fi
fi
case "${PR_DRAFT}" in true) ;; *) fail "agent PRs must be drafts until trusted handover" ;; esac
case "${USING_APP_TOKEN}" in true|false) ;; *) fail "USING_APP_TOKEN must be true or false" ;; esac
case "${PR_CHECKPOINT}" in true|false) ;; *) fail "PR_CHECKPOINT must be true or false" ;; esac
if [ "${TASK_MODE}" = implementation ] && [ "${PR_NUMBER}" -gt 0 ] && ! [[ "${PR_HEAD:-}" =~ ^[0-9a-f]{40}$ ]]; then
  fail "PR_HEAD is required when publishing to an existing pull request"
fi

# --- Validate the artifact metadata BEFORE any push ---------------------------
META="${ARTIFACT_DIR}/meta.json"
[ -f "${META}" ] || fail "meta.json is missing from the validated artifact"
META_ISSUE="$(json_string_value "${META}" issue_number)"
META_BRANCH="$(json_string_value "${META}" branch)"
META_BASE="$(json_string_value "${META}" base_sha)"
META_MODEL="$(json_string_value "${META}" model)"
META_COMPLEXITY="$(json_string_value "${META}" complexity)"
META_AUTOMATION_SHA="$(json_string_value "${META}" automation_sha)"
META_TASK_MODE="$(json_string_value "${META}" task_mode)"
META_PR_KIND="$(json_string_value "${META}" pr_kind)"
PR_KIND="${PR_KIND:-ai}"
[ "${META_PR_KIND:-ai}" = "${PR_KIND}" ] || fail "artifact PR kind mismatch"
case "${PR_KIND}" in
  ai) ;;
  dependabot)
    require_dependabot_identity || fail "invalid Dependabot revision identity"
    [ "${USING_APP_TOKEN}" = true ] || fail "Dependabot revision requires App publication credentials"
    [ "${DEPENDABOT_REVISION_ENABLED:-false}" = true ] || fail "Dependabot publication is not enabled"
    ;;
  *) fail "invalid PR kind" ;;
esac
META_PR_NUMBER="$(json_number_value "${META}" pr_number)"
META_COMMENT_ID="$(json_number_value "${META}" comment_id)"
[ "${META_TASK_MODE}" = "${TASK_MODE}" ] || fail "artifact task mode does not match this run"
[ "${META_PR_NUMBER}" = "${PR_NUMBER}" ] || fail "artifact PR number does not match this run"
[ "${META_COMMENT_ID}" = "${COMMENT_ID}" ] || fail "artifact comment ID does not match this run"
[ "${META_ISSUE}" = "${ISSUE_NUMBER}" ] ||
  fail "artifact issue (${META_ISSUE:-<missing>}) does not match the task issue (${ISSUE_NUMBER})"
[ "${META_BRANCH}" = "${BRANCH}" ] ||
  fail "artifact branch (${META_BRANCH:-<missing>}) does not match the task branch (${BRANCH})"
[ "${META_BASE}" = "${BASE_SHA}" ] ||
  fail "artifact base does not match the pinned base revision"
PATCH_BASE="$(json_string_value "${META}" patch_base_sha)"
PATCH_BASE="${PATCH_BASE:-${BASE_SHA}}"
if [ "${PATCH_BASE}" != "${BASE_SHA}" ]; then
  [ "${PR_KIND}" != dependabot ] || fail "Dependabot history rewrite is not enabled"
  [ "${TASK_MODE}" != implementation ] || fail "implementation cannot rewrite history"
  [[ "${TARGET_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "rebase target is not pinned"
  [ "${PATCH_BASE}" = "${TARGET_SHA}" ] || fail "artifact patch base does not match pinned target"
fi
require_numeric "${META_ISSUE}" || fail "artifact issue number is invalid"
[ "${META_AUTOMATION_SHA}" = "${AUTOMATION_SHA:?AUTOMATION_SHA is required}" ] ||
  fail "artifact automation version does not match the reusable workflow"
case "${META_COMPLEXITY}" in simple|medium|complex) ;; *) fail "artifact complexity is invalid" ;; esac

TITLE_FILE="${ARTIFACT_DIR}/issue-title.txt"
[ -f "${TITLE_FILE}" ] || fail "issue-title.txt is missing from the validated artifact"
ISSUE_TITLE="$(head -n 1 "${TITLE_FILE}")"
[ -n "${ISSUE_TITLE}" ] || fail "issue title in the validated artifact is empty"

SUMMARY_FILE="${ARTIFACT_DIR}/pr-summary.md"
[ -f "${SUMMARY_FILE}" ] || fail "pr-summary.md is missing from the validated artifact"
SUMMARY="$(cat "${SUMMARY_FILE}")"
if [ "${TASK_MODE}" = implementation ]; then
  SUMMARY="$(python3 "$(dirname "$0")/../adversarial-review/issue_reference.py" "${SUMMARY_FILE}")" ||
    fail "could not sanitize agent issue references"
fi

# --- Build the pull request body for a new implementation ---------------------
if [ "${TASK_MODE}" = implementation ]; then
  {
  echo "<!-- central-ai-generated-pr -->"
  if [ -n "${ISSUE_CLAIM_ID:-}" ]; then
    [[ "${ISSUE_CLAIM_ID}" =~ ^[1-9][0-9]*$ && "${ISSUE_CLAIM_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] ||
      fail "invalid issue claim provenance"
    echo "<!-- central-ai-issue-claim id=${ISSUE_CLAIM_ID} sha256=${ISSUE_CLAIM_SHA256} -->"
  fi
  if [ "${PR_CHECKPOINT:-false}" = true ]; then echo "<!-- central-ai-checkpoint-pending -->"; fi
  echo "## Summary"
  echo
  echo "${SUMMARY}"
  echo
  echo "## Automation notes"
  echo
  echo "- Created automatically by OpenCode from issue #${ISSUE_NUMBER}."
  echo "- Complexity: \`${META_COMPLEXITY}\`; model: \`${META_MODEL:-unknown}\`."
  echo "- Central automation revision: \`${META_AUTOMATION_SHA}\`."
  echo "- Draft pull request: the trusted review handover marks this ready only after required checks and review pass."
  if [ "${USING_APP_TOKEN}" = "true" ]; then
    echo "- CI checks for this PR start automatically; the pull request was created with a GitHub App token."
  else
    echo "- CI checks for this PR were created by \`GITHUB_TOKEN\` and are held for approval; approve the workflow runs from the pull request page to start the repository checks."
  fi
  if [ -n "${RUN_URL}" ]; then
    echo "- Workflow run: ${RUN_URL}"
  fi
  echo
  echo "Closes #${ISSUE_NUMBER}"
  } >"${PR_BODY_FILE}"
fi

# --- Git hygiene before anything authenticated --------------------------------
git -C "${PUBLISH_WORK}" config credential.helper ""
NO_HOOKS_DIR="${PUBLISH_WORK}-no-hooks"
mkdir -p "${NO_HOOKS_DIR}"
git -C "${PUBLISH_WORK}" config core.hooksPath "${NO_HOOKS_DIR}"

# --- Credentials via askpass only ---------------------------------------------
ASKPASS="${RUNNER_TEMP:-/tmp}/git-askpass.$$.sh"
cat >"${ASKPASS}" <<'ASKPASS'
#!/bin/sh
case "$1" in
  Username*) printf '%s\n' "x-access-token" ;;
  *)         printf '%s\n' "${GH_TOKEN}" ;;
esac
ASKPASS
chmod 700 "${ASKPASS}"
export GIT_ASKPASS="${ASKPASS}"
export GIT_TERMINAL_PROMPT=0

git -C "${PUBLISH_WORK}" remote add publish-origin "${REMOTE_URL}" 2>/dev/null ||
  git -C "${PUBLISH_WORK}" remote set-url publish-origin "${REMOTE_URL}"
cleanup() {
  git -C "${PUBLISH_WORK}" remote remove publish-origin 2>/dev/null || true
  rm -f "${ASKPASS}"
}
trap cleanup EXIT

# Check the candidate against the live approved target without checking out,
# rebasing or executing consumer code in this credentialed job.
# Only a confirmed merge conflict is eligible for automated conflict recovery.
verify_live_target() {
  git -C "${PUBLISH_WORK}" fetch --no-tags --no-recurse-submodules --no-auto-gc publish-origin "refs/heads/${DEFAULT_BRANCH}" ||
    fail "could not fetch the current approved target"
  REMOTE_TARGET="$(git -C "${PUBLISH_WORK}" rev-parse --verify 'FETCH_HEAD^{commit}')" ||
    fail "could not resolve the current approved target"
  git -C "${PUBLISH_WORK}" merge-base --is-ancestor "${TARGET_SHA}" "${REMOTE_TARGET}" ||
    fail "approved target history was rewritten while the revision was running"
  if [ "${REMOTE_TARGET}" != "${TARGET_SHA}" ]; then
    local rc=0
    git -C "${PUBLISH_WORK}" merge-tree --write-tree "${REMOTE_TARGET}" HEAD >/dev/null || rc=$?
    case "${rc}" in
      0) echo "::notice::Approved target advanced to ${REMOTE_TARGET}; validated revision still merges cleanly." ;;
      1)
        if [ -n "${GITHUB_OUTPUT:-}" ]; then
          echo "target_conflict=true" >>"${GITHUB_OUTPUT}"
        fi
        fail "approved target advanced and conflicts with the validated revision; fresh conflict remediation required"
        ;;
      *) fail "could not verify mergeability against the current approved target" ;;
    esac
  fi
}

# --- Push only the approved task branch --------------------------------------
if [ "${TASK_MODE}" != implementation ]; then
  # Revalidate the mutable PR state immediately before the authenticated push.
  PR_DATA="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")" || fail "could not re-read pull request #${PR_NUMBER}"
  [ "$(jq -r '.state // ""' <<<"${PR_DATA}")" = open ] || fail "pull request is no longer open"
  [ "$(jq -r '.merged // false' <<<"${PR_DATA}")" = false ] || fail "pull request is already merged"
  [ "$(jq -r '.base.ref // ""' <<<"${PR_DATA}")" = "${DEFAULT_BRANCH}" ] || fail "pull request base changed"
  [ "$(jq -r '.head.repo.full_name // ""' <<<"${PR_DATA}")" = "${REPOSITORY}" ] || fail "pull request head repository changed"
  [ "$(jq -r '.head.ref // ""' <<<"${PR_DATA}")" = "${BRANCH}" ] || fail "pull request head branch changed"
  [ "$(jq -r '.head.sha // ""' <<<"${PR_DATA}")" = "${BASE_SHA}" ] || fail "pull request head changed while the revision was running"

  REMOTE_HEAD="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "refs/heads/${BRANCH}" | awk 'NR == 1 {print $1}')"
  [ "${REMOTE_HEAD}" = "${BASE_SHA}" ] || fail "remote branch head changed while the revision was running"
  if [ "${PATCH_BASE}" = "${BASE_SHA}" ]; then
    git -C "${PUBLISH_WORK}" merge-base --is-ancestor "${BASE_SHA}" HEAD || fail "revision does not preserve existing PR history"
  else
    verify_live_target
    git -C "${PUBLISH_WORK}" merge-base --is-ancestor "${TARGET_SHA}" HEAD || fail "revision is not based on the pinned target"
    git -C "${PUBLISH_WORK}" merge-base "${BASE_SHA}" "${TARGET_SHA}" >/dev/null || fail "rebase target has no shared history"
    if git -C "${PUBLISH_WORK}" merge-base --is-ancestor "${TARGET_SHA}" "${BASE_SHA}"; then
      fail "rebase target does not advance the existing PR"
    fi
    # The validated artifact reconstructs the resolved tree on the pinned
    # target. Publish that tree as a normal merge with the original PR head
    # first and target second, retaining both histories. No consumer code or
    # hook runs in this credentialed job.
    resolved_tree="$(git -C "${PUBLISH_WORK}" rev-parse 'HEAD^{tree}')"
    merge_commit="$(GIT_AUTHOR_NAME='central-ai-publisher' GIT_AUTHOR_EMAIL='central-ai-publisher@users.noreply.github.com' \
      GIT_COMMITTER_NAME='central-ai-publisher' GIT_COMMITTER_EMAIL='central-ai-publisher@users.noreply.github.com' \
      git -C "${PUBLISH_WORK}" commit-tree "${resolved_tree}" -p "${BASE_SHA}" -p "${TARGET_SHA}" \
      -m "Merge ${DEFAULT_BRANCH} into ${BRANCH} after conflict resolution")" || fail "could not construct resolved merge commit"
    git -C "${PUBLISH_WORK}" update-ref "refs/heads/${BRANCH}" "${merge_commit}" || fail "could not select resolved merge commit"
    git -C "${PUBLISH_WORK}" merge-base --is-ancestor "${BASE_SHA}" HEAD || fail "merge commit lost PR history"
  fi

  if [ "${PR_KIND}" = dependabot ]; then
    # Fetch and compare the live target, reject conflicts even if it did not move,
    # and re-check all API pins immediately before the exact-head push.
    verify_live_target
    [ "${REMOTE_TARGET}" = "${TARGET_SHA}" ] || fail "Dependabot approved target changed"
    git -C "${PUBLISH_WORK}" merge-tree --write-tree "${TARGET_SHA}" HEAD >/dev/null ||
      fail "Dependabot revision conflicts with approved target; use native rebase first"
    bash "$(dirname "$0")/preserve-dependabot-update.sh" "${PUBLISH_WORK}"
    bash "$(dirname "$0")/recheck-dependabot.sh"
  fi

  if [ -n "${COMMENT_SHA256:-}" ]; then
    # Revalidate immutable feedback after the untrusted worker has finished.
    # Keep the Dependabot provenance recheck ahead of this shared content check.
    comment_data="$(gh api "repos/${REPOSITORY}/issues/comments/${COMMENT_ID}")" || fail "could not re-read revision request"
    jq -e '.created_at != null and .created_at == .updated_at' <<<"$comment_data" >/dev/null || fail "revision request was edited"
    [ "$(jq -j .body <<<"$comment_data" | sha256sum | cut -d ' ' -f 1)" = "$COMMENT_SHA256" ] || fail "revision request content changed"
  fi

  if [ "${PR_CHECKPOINT}" = true ]; then
    # A failed worker's structurally valid artifact is not a completed change.
    # Preserve it on a run-specific ref outside the task branch namespace.
    # No caller-supplied branch name, force update, PR update or success output.
    [[ "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]*$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ]] ||
      fail "isolated checkpoint requires a trusted run identity"
    isolated="ai/checkpoint/pr-${PR_NUMBER}/${TASK_MODE}/${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
    ref="refs/heads/${isolated}"
    new_head="$(git -C "${PUBLISH_WORK}" rev-parse HEAD)"
    [[ "$new_head" =~ ^[0-9a-f]{40}$ && "$new_head" != "$BASE_SHA" ]] ||
      fail "isolated checkpoint does not advance the pinned head"
    existing="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "$ref")" ||
      fail "could not inspect isolated checkpoint ref"
    existing="$(awk 'NR == 1 {print $1}' <<<"$existing")"
    if [ -z "$existing" ]; then
      # A create-only lease prevents even a fast-forward overwrite of a
      # competing checkpoint. Prefer the workflow token to avoid push events.
      GH_TOKEN="${CHECKPOINT_TOKEN:-${GH_TOKEN}}" git -C "${PUBLISH_WORK}" push --no-verify \
        --force-with-lease="$ref:" publish-origin "HEAD:$ref" ||
        fail "isolated checkpoint create rejected"
    elif [ "$existing" != "$new_head" ]; then
      fail "isolated checkpoint ref already contains different work"
    fi
    confirmed="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "$ref")" ||
      fail "could not verify isolated checkpoint ref"
    [ "$(awk 'NR == 1 {print $1}' <<<"$confirmed")" = "$new_head" ] ||
      fail "isolated checkpoint push could not be confirmed"
    if [ -n "${GITHUB_OUTPUT:-}" ]; then
      {
        echo "isolated_checkpoint_branch=$isolated"
        echo "isolated_checkpoint_head=$new_head"
      } >>"${GITHUB_OUTPUT}"
    fi
    echo "::notice::Incomplete ${TASK_MODE} preserved at $isolated ($new_head); PR branch was not updated."
    exit 0
  fi

  # Every AI revision is a descendant of the original PR head. A normal
  # non-force push atomically rejects a competing branch write.
  git -C "${PUBLISH_WORK}" push --no-verify \
    publish-origin "HEAD:refs/heads/${BRANCH}" ||
    fail "revision push was rejected because the PR branch changed"
  # Record the confirmed side effect before any subsequent API or target check.
  # The reporting job can recover without replaying the agent or the push.
  NEW_HEAD="$(git -C "${PUBLISH_WORK}" rev-parse HEAD)"
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "published_head=${NEW_HEAD}" >>"${GITHUB_OUTPUT}"
  fi
  # Catch a target update in the interval between the pre-push check and push.
  # Do not roll back a published branch: that could overwrite another writer.
  if [ "${PATCH_BASE}" != "${BASE_SHA}" ]; then
    verify_live_target
  fi
else
  if [ "${PR_NUMBER}" -gt 0 ]; then
    # The early draft PR already exists. Re-verify its exact pinned state; the
    # implementation branch is only advanced for completed work.
    PR_DATA="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")" || fail "could not re-read pull request #${PR_NUMBER}"
    [ "$(jq -r '.state // ""' <<<"${PR_DATA}")" = open ] || fail "pull request is no longer open"
    [ "$(jq -r '.merged // false' <<<"${PR_DATA}")" = false ] || fail "pull request is already merged"
    [ "$(jq -r '.draft // false' <<<"${PR_DATA}")" = true ] || fail "pull request left draft; owner handover owns it"
    [ "$(jq -r '.base.ref // ""' <<<"${PR_DATA}")" = "${DEFAULT_BRANCH}" ] || fail "pull request base changed"
    [ "$(jq -r '.head.repo.full_name // ""' <<<"${PR_DATA}")" = "${REPOSITORY}" ] || fail "pull request head repository changed"
    [ "$(jq -r '.head.ref // ""' <<<"${PR_DATA}")" = "${BRANCH}" ] || fail "pull request head branch changed"
    [ "$(jq -r '.head.sha // ""' <<<"${PR_DATA}")" = "${PR_HEAD}" ] || fail "pull request head changed while the implementation was running"

    REMOTE_HEAD="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "refs/heads/${BRANCH}" | awk 'NR == 1 {print $1}')"
    [ "${REMOTE_HEAD}" = "${PR_HEAD}" ] || fail "remote pull-request branch changed while the implementation was running"
    git -C "${PUBLISH_WORK}" merge-base --is-ancestor "${PR_HEAD}" HEAD ||
      fail "the implementation does not descend from the early pull-request head"

    if [ "$(json_number_value "$META" commit_count)" = 0 ]; then
      require_unchanged_checkpoint "$PUBLISH_WORK" ||
        fail "cannot publish an unauthorised unchanged checkpoint"
      REMOTE_CHECKPOINT="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "refs/heads/${CHECKPOINT_BRANCH}" | awk 'NR == 1 {print $1}')"
      [ "$REMOTE_CHECKPOINT" = "$BASE_SHA" ] ||
        fail "checkpoint branch changed while the implementation was running"
    fi

    if [ "${PR_CHECKPOINT}" = true ]; then
      # Incomplete work never reaches the PR branch: that would start consumer
      # CI, previews, review and CI remediation for an unfinished change.
      REMOTE_CHECKPOINT="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "refs/heads/${CHECKPOINT_BRANCH}" | awk 'NR == 1 {print $1}')"
      if [ -n "${REMOTE_CHECKPOINT}" ] && [ "${REMOTE_CHECKPOINT}" != "${BASE_SHA}" ]; then
        fail "checkpoint branch changed while the implementation was running"
      fi
      verify_implementation_claim
      git -C "${PUBLISH_WORK}" push --no-verify \
        publish-origin "HEAD:refs/heads/${CHECKPOINT_BRANCH}" ||
        fail "checkpoint push was rejected because the checkpoint branch changed"
      NEW_HEAD="$(git -C "${PUBLISH_WORK}" rev-parse HEAD)"
      CONFIRMED_CHECKPOINT="$(git -C "${PUBLISH_WORK}" ls-remote publish-origin "refs/heads/${CHECKPOINT_BRANCH}" | awk 'NR == 1 {print $1}')"
      [ "${CONFIRMED_CHECKPOINT}" = "${NEW_HEAD}" ] || fail "checkpoint push could not be confirmed"
      if [ -n "${GITHUB_OUTPUT:-}" ]; then
        echo "checkpoint_published=true" >>"${GITHUB_OUTPUT}"
        echo "checkpoint_head=${NEW_HEAD}" >>"${GITHUB_OUTPUT}"
        echo "implementation_head=${NEW_HEAD}" >>"${GITHUB_OUTPUT}"
        echo "implementation_outcome=checkpoint" >>"${GITHUB_OUTPUT}"
      fi
      cleanup
      echo "CHECKPOINT_HEAD=${NEW_HEAD}"
      echo "::notice::Incomplete checkpoint preserved on ${CHECKPOINT_BRANCH}; the draft pull request was not updated."
      exit 0
    fi

    verify_implementation_claim
    git -C "${PUBLISH_WORK}" push --no-verify \
      publish-origin "HEAD:refs/heads/${BRANCH}" ||
      fail "implementation push was rejected because the PR branch changed"
    NEW_HEAD="$(git -C "${PUBLISH_WORK}" rev-parse HEAD)"
    if [ -n "${GITHUB_OUTPUT:-}" ]; then
      echo "published_head=${NEW_HEAD}" >>"${GITHUB_OUTPUT}"
    fi
    verify_published_head "${NEW_HEAD}" "${PR_HEAD}" ||
      fail "the completed implementation could not be confirmed on the pull request"
    verify_implementation_claim
    if [ -n "${GITHUB_OUTPUT:-}" ]; then
      echo "implementation_head=${NEW_HEAD}" >>"${GITHUB_OUTPUT}"
      echo "implementation_outcome=completed" >>"${GITHUB_OUTPUT}"
    fi
    if ! gh api -X PATCH "repos/${REPOSITORY}/pulls/${PR_NUMBER}" -F body=@"${PR_BODY_FILE}" >/dev/null; then
      echo "::warning::The completed implementation was pushed but the pull request body could not be updated."
    fi
    {
      echo "commit_sha=${NEW_HEAD}"
      echo "pr_url=https://github.com/${REPOSITORY}/pull/${PR_NUMBER}"
    } >"${PUBLICATION_RESULT_FILE}"
    if [ -n "${GITHUB_OUTPUT:-}" ]; then
      echo "implementation_completed=true" >>"${GITHUB_OUTPUT}"
    fi
    cleanup
    echo "PR_URL=https://github.com/${REPOSITORY}/pull/${PR_NUMBER}"
    echo "COMMIT_SHA=${NEW_HEAD}"
    echo "::notice::Completed implementation published to draft pull request #${PR_NUMBER}."
    exit 0
  fi
  verify_implementation_claim
  git -C "${PUBLISH_WORK}" push --no-verify publish-origin "${BRANCH}:${BRANCH}" ||
    fail "pushing ${BRANCH} failed"
fi

# --- Revisions stop here: update the existing PR, never create another --------
if [ "${TASK_MODE}" != implementation ]; then
  NEW_HEAD="$(git -C "${PUBLISH_WORK}" rev-parse HEAD)"
  {
    echo "commit_sha=${NEW_HEAD}"
    echo "pr_url=https://github.com/${REPOSITORY}/pull/${PR_NUMBER}"
  } >"${PUBLICATION_RESULT_FILE}"
  cleanup
  echo "PR_URL=https://github.com/${REPOSITORY}/pull/${PR_NUMBER}"
  echo "COMMIT_SHA=${NEW_HEAD}"
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "publication_verified=true" >>"${GITHUB_OUTPUT}"
  fi
  echo "::notice::Revision pushed to existing pull request #${PR_NUMBER}."
  exit 0
fi

# --- Create a new pull request; preserve work after an uncertain response -----
DRAFT_FLAG=(--draft)
if ! gh pr create ${DRAFT_FLAG[@]+"${DRAFT_FLAG[@]}"} \
    --repo "${REPOSITORY}" \
    --base "${DEFAULT_BRANCH}" \
    --head "${BRANCH}" \
    --title "ai: issue #${ISSUE_NUMBER}: ${ISSUE_TITLE}" \
    --body-file "${PR_BODY_FILE}"; then
  echo "::warning::PR creation response was unsuccessful; verifying the remote side effect."
  existing_pr="$(gh pr list --repo "${REPOSITORY}" --head "${BRANCH}" --base "${DEFAULT_BRANCH}" --state open --json url --jq '.[0].url // empty')" || existing_pr=""
  if ! [[ "$existing_pr" =~ ^https://github\.com/${REPOSITORY}/pull/[0-9]+$ ]]; then
    echo "::error::PR publication is pending reconciliation. The branch and opencode-validated artifact are preserved; do not rerun the coding agent."
    exit 1
  fi
  echo "::notice::Recovered the existing pull request after an uncertain creation response."
fi

cleanup

PR_URL="$(gh pr view "${BRANCH}" --repo "${REPOSITORY}" --json url --jq '.url')"
{
  echo "commit_sha=$(git -C "${PUBLISH_WORK}" rev-parse HEAD)"
  echo "pr_url=${PR_URL}"
} >"${PUBLICATION_RESULT_FILE}"
echo "PR_URL=${PR_URL}"
echo "::notice::Draft pull request created: ${PR_URL}"
if [ "${USING_APP_TOKEN}" != "true" ]; then
  echo "::notice::Its CI workflow runs are held for approval; approve them from the pull request page to start the repository checks."
fi

