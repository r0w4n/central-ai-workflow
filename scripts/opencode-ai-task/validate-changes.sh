#!/usr/bin/env bash
#
# Validate (and optionally re-export) an OpenCode implementation artifact.
#
# This script is security-critical and always executed from a TRUSTED
# checkout: the validate job checks out the base revision and runs this
# script from that tree; the publish job re-runs it the same way. It is
# never executed from the artifact or from agent-controlled content.
#
# What it does:
#   1. verifies the artifact's SHA256SUMS manifest,
#   2. cross-checks meta.json against the expected issue/branch/base,
#   3. scans patch text for symlinks, submodules, .git paths and traversal,
#   4. applies the patches with `git am` into a disposable clone of the
#      trusted base revision, with Git hooks and credential helpers
#      disabled, never touching the network,
#   5. inspects the resulting tree: protected paths, unexpected modes,
#      exact commit count, clean tree,
#   6. optionally re-exports a validated artifact (VALIDATED_OUT).
#
# Every failure is fail-closed: exit 1 with a ::error annotation.
#
# Inputs (environment):
#   ARTIFACT_DIR   downloaded artifact to validate (required)
#   TRUSTED_REPO   path to a checkout of the trusted base revision (required)
#   BASE_SHA       expected base commit (required)
#   BRANCH         expected task branch ai/issue-<n> (required)
#   ISSUE_NUMBER   expected issue number (required)
#   WORK_DIR       where to create the disposable clone (required)
#   VALIDATED_OUT  optional: also export a regenerated validated artifact

set -euo pipefail

. "$(dirname "$0")/lib.sh"

ARTIFACT_DIR="${ARTIFACT_DIR:?ARTIFACT_DIR is required}"
TRUSTED_REPO="${TRUSTED_REPO:?TRUSTED_REPO is required}"
BASE_SHA="${BASE_SHA:?BASE_SHA is required}"
BRANCH="${BRANCH:?BRANCH is required}"
ISSUE_NUMBER="${ISSUE_NUMBER:?ISSUE_NUMBER is required}"
WORK_DIR="${WORK_DIR:?WORK_DIR is required}"
VALIDATED_OUT="${VALIDATED_OUT:-}"
AUTOMATION_SHA="${AUTOMATION_SHA:?AUTOMATION_SHA is required}"
TASK_MODE="${TASK_MODE:-implementation}"
PR_NUMBER="${PR_NUMBER:-0}"
COMMENT_ID="${COMMENT_ID:-0}"

fail() { echo "::error::$1" >&2; exit 1; }

# Inspection is an explicit maintainer-only CLI path, never artifact metadata
# or an environment switch. The normal validate/publish callers pass no args.
# It cannot produce a publication artifact and cannot be used for checkpoints,
# conflict reconstruction or remediation. Its success is NOT release approval.
INSPECT_PROPOSAL=false
APPLY_PROPOSAL=false
PROPOSAL_PATHS=()
if [ "$#" -ne 0 ]; then
  case "$1" in
    --inspect-protected-proposal) INSPECT_PROPOSAL=true ;;
    --apply-protected-proposal) INSPECT_PROPOSAL=true; APPLY_PROPOSAL=true ;;
    *) fail "unknown validation option" ;;
  esac
  shift
  [ "$#" -gt 0 ] || fail "explicit proposal path allowlist is required"
  if [ "$APPLY_PROPOSAL" = true ]; then
    [ -n "$VALIDATED_OUT" ] || fail "proposal application requires a validated export"
    [ "${PROPOSAL_APPROVED:-}" = true ] ||
      fail "proposal application requires an independently verified owner approval"
  else
    [ -z "$VALIDATED_OUT" ] || fail "proposal inspection cannot export a publication artifact"
  fi
  [ "$TASK_MODE" != remediation ] || fail "proposal inspection does not authorise remediation"
  [ "${PR_KIND:-ai}" = ai ] || fail "proposal inspection requires an AI task"
  [ -z "${RESUME_CHECKPOINT_SHA:-}" ] || fail "proposal inspection cannot resume checkpoints"
  for path in "$@"; do
    [[ "$path" =~ ^\.github/workflows/[a-zA-Z0-9_-]+\.ya?ml$ ]] || fail "proposal path must be an exact workflow filename"
    PROPOSAL_PATHS+=("$path")
  done
fi

require_numeric "${ISSUE_NUMBER}" || fail "issue number is not numeric"
case "${TASK_MODE}" in implementation|revision|remediation) ;; *) fail "invalid task mode" ;; esac
require_numeric "${PR_NUMBER}" || fail "PR number is not numeric"
require_numeric "${COMMENT_ID}" || fail "comment ID is not numeric"
PR_KIND="${PR_KIND:-ai}"
case "$PR_KIND" in
  ai)
    [ "${BRANCH}" = "ai/issue-${ISSUE_NUMBER}" ] ||
      fail "branch '${BRANCH}' does not match ai/issue-${ISSUE_NUMBER}"
    ;;
  dependabot)
    require_dependabot_identity || fail "invalid Dependabot revision identity"
    ;;
  *) fail "unknown PR kind" ;;
esac

# --- 1. artifact integrity -----------------------------------------------------
[ -d "${ARTIFACT_DIR}" ] || fail "artifact directory is missing"
verify_checksums "${ARTIFACT_DIR}" || fail "artifact checksum verification failed"

# --- 2. metadata cross-check ---------------------------------------------------
META="${ARTIFACT_DIR}/meta.json"
[ -f "${META}" ] || fail "meta.json missing"
META_BASE="$(json_string_value "${META}" base_sha)"
META_BRANCH="$(json_string_value "${META}" branch)"
META_ISSUE="$(json_string_value "${META}" issue_number)"
META_COUNT="$(json_number_value "${META}" commit_count)"
META_COMPLEXITY="$(json_string_value "${META}" complexity)"
META_MODEL="$(json_string_value "${META}" model)"
META_AUTOMATION_SHA="$(json_string_value "${META}" automation_sha)"
META_TASK_MODE="$(json_string_value "${META}" task_mode)"
META_PR_KIND="$(json_string_value "${META}" pr_kind)"
[ "${META_PR_KIND:-ai}" = "$PR_KIND" ] || fail "artifact PR kind mismatch"
META_PR_NUMBER="$(json_number_value "${META}" pr_number)"
META_COMMENT_ID="$(json_number_value "${META}" comment_id)"
[ "${META_TASK_MODE}" = "${TASK_MODE}" ] || fail "artifact task_mode mismatch"
[ "${META_PR_NUMBER}" = "${PR_NUMBER}" ] || fail "artifact PR number mismatch"
[ "${META_COMMENT_ID}" = "${COMMENT_ID}" ] || fail "artifact comment ID mismatch"
[ "${META_BASE}" = "${BASE_SHA}" ] || fail "artifact base_sha mismatch"
PATCH_BASE="$(json_string_value "${META}" patch_base_sha)"
PATCH_BASE="${PATCH_BASE:-${BASE_SHA}}"
if [ "${PATCH_BASE}" != "${BASE_SHA}" ]; then
  [ "$PR_KIND" != dependabot ] || fail "Dependabot history rewrite is not enabled"
  [ "${TASK_MODE}" != implementation ] || fail "implementation cannot rewrite history"
  [[ "${TARGET_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "rebase target is not pinned"
  [ "${PATCH_BASE}" = "${TARGET_SHA}" ] || fail "artifact patch base does not match pinned target"
fi
[ "${META_BRANCH}" = "${BRANCH}" ] || fail "artifact branch mismatch"
[ "${META_ISSUE}" = "${ISSUE_NUMBER}" ] || fail "artifact issue mismatch"
require_numeric "${META_COUNT}" || fail "artifact commit_count invalid"
[ "${META_AUTOMATION_SHA}" = "${AUTOMATION_SHA}" ] || fail "artifact automation version mismatch"
case "${META_COMPLEXITY}" in simple|medium|complex) ;; *) fail "artifact complexity invalid" ;; esac
[ -n "${META_MODEL}" ] || fail "artifact model is missing"
# GitHub artifact transport omits empty directories. Zero incremental patches
# are only valid for an independently authorised unchanged checkpoint.
if [ "${META_COUNT}" = 0 ]; then
  [ "$PATCH_BASE" = "$BASE_SHA" ] &&
    [ "$(json_string_value "$META" head_sha)" = "$BASE_SHA" ] ||
    fail "unchanged checkpoint artifact head mismatch"
  if [ -e "${ARTIFACT_DIR}/patches" ] || [ -L "${ARTIFACT_DIR}/patches" ]; then
    [ -d "${ARTIFACT_DIR}/patches" ] && [ ! -L "${ARTIFACT_DIR}/patches" ] &&
      [ -z "$(find "${ARTIFACT_DIR}/patches" -mindepth 1 -print)" ] ||
      fail "unchanged checkpoint artifact contains unexpected patches"
  fi
else
  [ -d "${ARTIFACT_DIR}/patches" ] || fail "patches directory missing"
fi

if [ "$INSPECT_PROPOSAL" = true ]; then
  [ "$PATCH_BASE" = "$BASE_SHA" ] || fail "proposal inspection cannot reconstruct conflicts"
  [ "$META_COUNT" != 0 ] || fail "proposal inspection requires explicit changes"
fi

# --- 3. patch text pre-scan ----------------------------------------------------
# Reject structures before Git ever sees them.
if grep -l -E -- '^new file mode (120000|160000)$' "${ARTIFACT_DIR}"/patches/*.patch >/dev/null 2>&1; then
  fail "patches create symlinks or submodules, which are not permitted"
fi
if grep -l -E -- '^diff --git a/\.git(/| )' "${ARTIFACT_DIR}"/patches/*.patch >/dev/null 2>&1; then
  fail "patches touch Git-internal paths"
fi
if grep -l -E -- '^\+\+\+ b/(\.\.|/)' "${ARTIFACT_DIR}"/patches/*.patch >/dev/null 2>&1; then
  fail "patches contain path traversal or absolute paths"
fi
if grep -l -E -- '^\+\+\+ b/.*\.gitmodules$' "${ARTIFACT_DIR}"/patches/*.patch >/dev/null 2>&1; then
  fail "patches add Git submodules"
fi

# --- 4. disposable clone with hooks and helpers disabled -----------------------
rm -rf "${WORK_DIR}"
git clone -q "${TRUSTED_REPO}" "${WORK_DIR}" ||
  fail "could not clone the trusted base revision"

HOOK_DIR="${WORK_DIR}.no-hooks"
mkdir -p "${HOOK_DIR}"
git -C "${WORK_DIR}" config core.hooksPath "${HOOK_DIR}"
git -C "${WORK_DIR}" config credential.helper ""
git -C "${WORK_DIR}" config user.name "opencode-ai-task[bot]"
git -C "${WORK_DIR}" config user.email "opencode-ai-task[bot]@users.noreply.github.com"

CLONED_SHA="$(git -C "${WORK_DIR}" rev-parse HEAD)"
[ "${CLONED_SHA}" = "${BASE_SHA}" ] || fail "trusted checkout is not at the expected base commit"

if [ "${PATCH_BASE}" != "${BASE_SHA}" ]; then
  git -C "${WORK_DIR}" merge-base "${BASE_SHA}" "${PATCH_BASE}" >/dev/null || fail "rebase target has no shared history"
  if git -C "${WORK_DIR}" merge-base --is-ancestor "${PATCH_BASE}" "${BASE_SHA}"; then
    fail "rebase target does not advance the existing PR"
  fi
fi
git -C "${WORK_DIR}" checkout -q -b "${BRANCH}" "${PATCH_BASE}" ||
  fail "could not create the task branch in the validation clone"

DIFF_BASE="$PATCH_BASE"
if [ "${META_COUNT}" = 0 ]; then
  require_unchanged_checkpoint "$WORK_DIR" ||
    fail "zero-commit artifact is not an authorised unchanged implementation checkpoint"
  # Recheck the full preserved checkpoint against the draft PR on a fresh
  # runner without trusting the agent or recreating the checkpoint commits.
  DIFF_BASE="$PR_HEAD"
else
  if ! git -C "${WORK_DIR}" am "${ARTIFACT_DIR}"/patches/*.patch >"${WORK_DIR}.am.log" 2>&1; then
    tail -n 20 "${WORK_DIR}.am.log" >&2
    rm -f "${WORK_DIR}.am.log"
    fail "patch series could not be applied cleanly"
  fi
  rm -f "${WORK_DIR}.am.log"
fi

# --- 5. inspect the resulting tree --------------------------------------------
if [ -n "$(git -C "${WORK_DIR}" status --porcelain)" ]; then
  fail "applied changes left an unclean tree"
fi

TREE_DIFF="$(git -C "${WORK_DIR}" diff --name-only "${DIFF_BASE}..${BRANCH}")"
if [ -z "${TREE_DIFF}" ]; then
  fail "the patch series produces no file changes"
fi

# Reconstructed PRs must not contain unresolved markers, even if a capture
# artifact was produced outside the expected trusted execution path.
if [ "$PATCH_BASE" != "$BASE_SHA" ]; then
  diff_check="$(LC_ALL=C git -C "$WORK_DIR" diff --check "$PATCH_BASE" HEAD 2>&1 || true)"
  if grep -q "leftover conflict marker" <<<"$diff_check"; then
    fail "reconstructed PR contains conflict markers"
  fi
fi

# Disable rename detection so both sides of a rename remain in scope.
# Do not ignore a failed git diff in a security check.
PROTECTED="$(git -C "${WORK_DIR}" diff --no-renames --name-only "${DIFF_BASE}..${BRANCH}" -- \
  .github .githooks scripts/opencode-ai-task scripts/delivery-report)" ||
  fail "could not inspect protected paths"
if [ "$INSPECT_PROPOSAL" = true ]; then
  [ -n "$PROTECTED" ] || fail "proposal contains no protected workflow change"
  # Only modifications to explicitly named existing, regular non-executable
  # workflow files are accepted. Examine each commit, not just the net diff.
  # NUL-separated paths prevent newline, quoting and rename ambiguities.
  scope_file="$(mktemp)"
  trap 'rm -f "$scope_file"' EXIT
  for commit in $(git -C "$WORK_DIR" rev-list "$PATCH_BASE..$BRANCH"); do
    git -C "$WORK_DIR" diff-tree --no-commit-id -r --no-renames --name-status -z "${commit}^" "$commit" >"$scope_file" ||
      fail "could not inspect proposal commit"
    while IFS= read -r -d '' status && IFS= read -r -d '' path; do
      allowed=false
      for permitted in "${PROPOSAL_PATHS[@]}"; do
        if [ "$path" = "$permitted" ]; then allowed=true; break; fi
      done
      [ "$allowed" = true ] || fail "proposal changes a path outside its explicit allowlist"
      [ "$status" = M ] || fail "proposal can only modify existing workflow files"
      old_mode="$(git -C "$WORK_DIR" ls-tree "${commit}^" -- "$path" | cut -d ' ' -f 1)"
      new_mode="$(git -C "$WORK_DIR" ls-tree "$commit" -- "$path" | cut -d ' ' -f 1)"
      [ "$old_mode" = 100644 ] && [ "$new_mode" = 100644 ] ||
        fail "proposal workflow must remain a regular non-executable file"
    done <"$scope_file"
  done
elif [ -n "${PROTECTED}" ]; then
  echo "::error::The implementation modifies protected CI, hook or automation security paths:" >&2
  echo "${PROTECTED}" >&2
  fail "protected paths were modified"
fi

if [ "${PR_KIND}" = dependabot ]; then
  bash "$(dirname "$0")/preserve-dependabot-update.sh" "${WORK_DIR}"
fi

UNEXPECTED_MODES="$(git -C "${WORK_DIR}" ls-files -s | awk '$1 == "120000" || $1 == "160000" {print $4}')"
if [ -n "${UNEXPECTED_MODES}" ]; then
  echo "::error::The implementation introduces symlinks or submodules:" >&2
  echo "${UNEXPECTED_MODES}" >&2
  fail "symlinks or submodules are not permitted"
fi

APPLIED_COUNT="$(git -C "${WORK_DIR}" rev-list --count "${PATCH_BASE}..${BRANCH}")"
[ "${APPLIED_COUNT}" = "${META_COUNT}" ] ||
  fail "applied commit count (${APPLIED_COUNT}) does not match the artifact (${META_COUNT})"

MERGES="$(git -C "${WORK_DIR}" rev-list --merges "${PATCH_BASE}..${BRANCH}" | wc -l | tr -d ' ')"
[ "${MERGES}" -eq 0 ] || fail "merge commits appeared during validation"

# --- 6. optional validated re-export ------------------------------------------
if [ -n "${VALIDATED_OUT}" ]; then
  rm -rf "${VALIDATED_OUT}"
  mkdir -p "${VALIDATED_OUT}/patches"
  git -C "${WORK_DIR}" format-patch --binary --no-signature \
    -o "${VALIDATED_OUT}/patches" "${PATCH_BASE}..${BRANCH}" >/dev/null ||
    fail "could not regenerate the validated artifact"
  cp -f "${ARTIFACT_DIR}/pr-summary.md" "${ARTIFACT_DIR}/issue-title.txt" \
    "${ARTIFACT_DIR}/meta.json" "${VALIDATED_OUT}/"
  sed 's/"validated": "false"/"validated": "true"/' "${ARTIFACT_DIR}/meta.json" \
    >"${VALIDATED_OUT}/meta.json"
  write_checksums "${VALIDATED_OUT}"
  verify_checksums "${VALIDATED_OUT}" || fail "validated artifact checksum failed"
  # The validated artifact must again contain no Git internals.
  if find "${VALIDATED_OUT}" -type d -name '.git' | grep -q .; then
    fail "validated artifact unexpectedly contains Git metadata"
  fi
fi

if [ "$INSPECT_PROPOSAL" = true ]; then
  echo "Inspection only: candidate tree $(git -C "$WORK_DIR" rev-parse HEAD^{tree}); base $BASE_SHA; issue $ISSUE_NUMBER. No publication artifact or release approval."
else
  echo "Validation passed: ${APPLIED_COUNT} commit(s), clean tree, no protected paths, no symlinks/submodules."
fi

