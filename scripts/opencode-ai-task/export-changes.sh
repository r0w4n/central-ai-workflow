#!/usr/bin/env bash
#
# Export the committed implementation changes as a restricted artifact.
#
# Runs in the implement job, AFTER the agent process has exited, from a
# trusted snapshot of this script (see the workflow's trusted-script
# snapshot step). The artifact deliberately contains only:
#   patches/     numbered `git format-patch` files (--binary)
#   meta.json    issue number, branch, base/head SHA, commit count
#   pr-summary.md, issue-title.txt
#   SHA256SUMS
# No .git metadata, hooks, configuration or credentials are ever included.
#
# Inputs (environment):
#   BRANCH           expected task branch, e.g. ai/issue-5
#   BASE_SHA         base commit the agent branched from
#   ARTIFACT_DIR     directory to write the artifact into (created fresh)
#   PR_SUMMARY_FILE  agent-written summary (optional)
#   ISSUE_TITLE_FILE one-line issue title (optional)
#
# Fails closed (exit 1) on any condition that is not exactly as expected.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

BRANCH="${BRANCH:?BRANCH is required}"
BASE_SHA="${BASE_SHA:?BASE_SHA is required}"
ARTIFACT_DIR="${ARTIFACT_DIR:?ARTIFACT_DIR is required}"
COMPLEXITY="${COMPLEXITY:?COMPLEXITY is required}"
AUTOMATION_SHA="${AUTOMATION_SHA:?AUTOMATION_SHA is required}"
TASK_MODE="${TASK_MODE:-implementation}"
PR_NUMBER="${PR_NUMBER:-0}"
COMMENT_ID="${COMMENT_ID:-0}"

fail() { echo "::error::$1" >&2; exit 1; }

PR_KIND="${PR_KIND:-ai}"
case "$PR_KIND" in
  ai)
    require_numeric "${BRANCH#ai/issue-}" ||
      fail "task branch '${BRANCH}' does not match ai/issue-<number>"
    ISSUE_NUMBER="${BRANCH#ai/issue-}"
    ;;
  dependabot)
    require_dependabot_identity || fail "invalid Dependabot revision identity"
    ;;
  *) fail "unknown PR kind" ;;
esac
case "${TASK_MODE}" in implementation|revision|remediation) ;; *) fail "invalid task mode" ;; esac
require_numeric "${PR_NUMBER}" || fail "PR number is not numeric"
require_numeric "${COMMENT_ID}" || fail "comment ID is not numeric"
if [ "${TASK_MODE}" != implementation ]; then
  [ "${PR_NUMBER}" -gt 0 ] || fail "revision PR number is missing"
  if [ "${TASK_MODE}" = revision ]; then
    [ "${COMMENT_ID}" -gt 0 ] || fail "revision comment ID is missing"
  fi
fi

CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
[ "${CURRENT_BRANCH}" = "${BRANCH}" ] ||
  fail "implementation did not finish on ${BRANCH} (on '${CURRENT_BRANCH}')"

# Normal revisions append to the pinned PR head. A rebase instead exports
# the complete linear PR series relative to the independently pinned target.
PATCH_BASE="${BASE_SHA}"
if ! git merge-base --is-ancestor "${BASE_SHA}" "${BRANCH}"; then
  [ "$PR_KIND" != dependabot ] || fail "Dependabot history rewrite is not enabled"
  [ "${TASK_MODE}" != implementation ] || fail "implementation does not preserve pinned base"
  [[ "${TARGET_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "rebase target is not pinned"
  git merge-base "${BASE_SHA}" "${TARGET_SHA}" >/dev/null || fail "rebase target has no shared history"
  if git merge-base --is-ancestor "${TARGET_SHA}" "${BASE_SHA}"; then
    fail "rebase target does not advance the existing PR"
  fi
  git merge-base --is-ancestor "${TARGET_SHA}" "${BRANCH}" || fail "revision is not based on the pinned target"
  PATCH_BASE="${TARGET_SHA}"
fi

COMMIT_COUNT="$(git rev-list --count "${PATCH_BASE}..${BRANCH}")"
if [ "${COMMIT_COUNT}" -eq 0 ]; then
  require_unchanged_checkpoint || fail "no commits were made on ${BRANCH}"
fi

# Merge commits cannot be represented by format-patch; require linear history.
MERGES="$(git rev-list --merges "${PATCH_BASE}..${BRANCH}" | wc -l | tr -d ' ')"
[ "${MERGES}" -eq 0 ] ||
  fail "merge commits found on ${BRANCH}; linear history is required"

if [ -n "$(git status --porcelain)" ]; then
  echo "::error::OpenCode left uncommitted changes:" >&2
  git status --porcelain >&2
  fail "the working tree is not clean"
fi

# Build the artifact from scratch so no stale content can survive.
rm -rf "${ARTIFACT_DIR}"
mkdir -p "${ARTIFACT_DIR}/patches"

git format-patch --binary --no-signature \
  -o "${ARTIFACT_DIR}/patches" "${PATCH_BASE}..${BRANCH}" >/dev/null ||
  fail "could not generate patch files"

PATCH_COUNT="$(find "${ARTIFACT_DIR}/patches" -type f -name '*.patch' | wc -l | tr -d ' ')"
[ "${PATCH_COUNT}" -eq "${COMMIT_COUNT}" ] ||
  fail "patch count (${PATCH_COUNT}) does not match commit count (${COMMIT_COUNT})"

if [ -n "${PR_SUMMARY_FILE:-}" ] && [ -f "${PR_SUMMARY_FILE}" ]; then
  cp -f "${PR_SUMMARY_FILE}" "${ARTIFACT_DIR}/pr-summary.md"
else
  printf '%s\n' "_(no summary produced)_" >"${ARTIFACT_DIR}/pr-summary.md"
fi

if [ -n "${ISSUE_TITLE_FILE:-}" ] && [ -f "${ISSUE_TITLE_FILE}" ]; then
  cp -f "${ISSUE_TITLE_FILE}" "${ARTIFACT_DIR}/issue-title.txt"
else
  printf '%s\n' "" >"${ARTIFACT_DIR}/issue-title.txt"
fi

HEAD_SHA="$(git rev-parse HEAD)"
cat >"${ARTIFACT_DIR}/meta.json" <<EOF
{"task_mode": "${TASK_MODE}", "pr_kind": "${PR_KIND}", "issue_number": "${ISSUE_NUMBER}", "pr_number": ${PR_NUMBER}, "comment_id": ${COMMENT_ID}, "branch": "${BRANCH}", "base_sha": "${BASE_SHA}", "patch_base_sha": "${PATCH_BASE}", "head_sha": "${HEAD_SHA}", "commit_count": ${COMMIT_COUNT}, "complexity": "${COMPLEXITY}", "model": "${MODEL:-}", "automation_sha": "${AUTOMATION_SHA}", "validated": "false"}
EOF

write_checksums "${ARTIFACT_DIR}"
verify_checksums "${ARTIFACT_DIR}" || fail "artifact checksum verification failed"

# Defensive sweep: the artifact must never contain Git internals.
if find "${ARTIFACT_DIR}" -type d -name '.git' | grep -q .; then
  fail "artifact unexpectedly contains Git metadata"
fi

echo "Exported ${COMMIT_COUNT} commit(s) to ${ARTIFACT_DIR}:"
find "${ARTIFACT_DIR}" -type f | LC_ALL=C sort

