#!/usr/bin/env bash
# Preserve a failed agent's useful work as an ordinary, restricted patch series.
# The result is untrusted until validate-changes.sh checks it on a fresh runner.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

BRANCH="${BRANCH:?BRANCH is required}"
BASE_SHA="${BASE_SHA:?BASE_SHA is required}"
PR_SUMMARY_FILE="${PR_SUMMARY_FILE:?PR_SUMMARY_FILE is required}"
RUNNER_TEMP="${RUNNER_TEMP:?RUNNER_TEMP is required}"

require_numeric "${BRANCH#ai/issue-}" || {
  echo "::error::invalid task branch" >&2
  exit 1
}
[ "$(cd "$(git rev-parse --show-toplevel)" && pwd -P)" = "$(pwd -P)" ] || {
  echo "::error::checkpoint must run at the target repository root" >&2
  exit 1
}
# An incomplete conflict resolution must never be published as a checkpoint.
if [ -e "$(git rev-parse --git-path central-conflict-target)" ]; then
  echo "::warning::Incomplete conflict resolution; retain the existing remote PR unchanged." >&2
  exit 2
fi
current_branch="$(git symbolic-ref --quiet --short HEAD || true)"
if [ -z "$current_branch" ] && [ "$(git rev-parse HEAD)" = "$BASE_SHA" ]; then
  git switch -c "$BRANCH"
elif [ "$current_branch" != "$BRANCH" ]; then
  echo "::error::cannot checkpoint unexpected branch '$current_branch'" >&2
  exit 1
fi
git merge-base --is-ancestor "$BASE_SHA" HEAD || {
  echo "::error::checkpoint history does not descend from the pinned base" >&2
  exit 1
}

# Git ignore rules prevent generated dependencies and local secrets from being
# added. Any staged paths still pass the same fresh-runner protected-path and
# file-mode validation as a successful implementation.
git add -A -- .
if ! git diff --cached --quiet; then
  hooks_dir="${RUNNER_TEMP}/checkpoint-no-hooks"
  mkdir -p "$hooks_dir"
  git -c core.hooksPath="$hooks_dir" -c commit.gpgsign=false \
    commit -m "wip: preserve interrupted AI task checkpoint"
fi
if [ "$(git rev-list --count "${BASE_SHA}..HEAD")" -lt 1 ]; then
  echo "::warning::No implementation changes were available to checkpoint."
  exit 2
fi

# Fail closed before publishing or escalating an invalid checkpoint. The
# checkpoint is isolated and never trusted by itself, but a checkpoint that
# touches protected automation paths, adds links/submodules, or preserves an
# unresolved conflict marker must not be offered for automatic resume.
validation_error=""
protected="$(git diff --no-renames --name-only "${BASE_SHA}..HEAD" -- \
  .github .githooks scripts/opencode-ai-task scripts/delivery-report)"
if [ -n "${protected}" ]; then
  validation_error="modified protected paths: $(printf '%s' "${protected}" | tr '\n' ' ')"
fi
if [ -z "${validation_error}" ]; then
  # Inspect only file modes introduced by this checkpoint. A consumer
  # repository may already track symlinks or submodules in its base commit;
  # unchanged pre-existing entries must not block an ordinary checkpoint.
  unexpected_modes="$(git diff --raw --no-renames --diff-filter=AM "${BASE_SHA}..HEAD" | \
    awk '($2 == "120000" || $2 == "160000") && $1 != $2 {print $6}')"
  if [ -n "${unexpected_modes}" ]; then
    validation_error="contains symlinks or submodules: $(printf '%s' "${unexpected_modes}" | tr '\n' ' ')"
  fi
fi
if [ -z "${validation_error}" ]; then
  if LC_ALL=C git diff --check "${BASE_SHA}" HEAD 2>&1 | grep -q 'leftover conflict marker'; then
    validation_error="contains unresolved conflict markers"
  fi
fi
checkpoint_head="$(git rev-parse HEAD)"
checkpoint_commits="$(git rev-list --count "${BASE_SHA}..HEAD")"
if [ -n "${validation_error}" ]; then
  {
    echo '**Checkpoint validation failed.** The interrupted run left changes that'
    echo 'cannot be offered for automatic resume or owner escalation.'
    echo
    echo "Reason: ${validation_error}"
    echo "Checkpoint validation: failed (${validation_error})"
  } >"$PR_SUMMARY_FILE"
  echo 'Checkpoint validation: failed'
  echo "::error::Checkpoint validation failed: ${validation_error}" >&2
  exit 1
fi

cat >"$PR_SUMMARY_FILE" <<'SUMMARY'
**Incomplete recovery checkpoint.** The agent stopped before finishing validation.
This branch preserves its commits and remaining tracked changes for a focused
revision. Local validation is unverified. The isolated checkpoint is not the
pull-request head and CI evidence from the existing PR does not validate it.
Review the preserved diff before authorising further work; do not merge it directly.
SUMMARY
printf '\nCheckpoint validation: passed (base %s head %s commits %s; no protected paths, symlinks, submodules, or conflict markers).\n' \
  "${BASE_SHA}" "${checkpoint_head}" "${checkpoint_commits}" >>"$PR_SUMMARY_FILE"
if [ -d "$RUNNER_TEMP/central-diagnostic-state" ]; then
  pending="$(find "$RUNNER_TEMP/central-diagnostic-state" -maxdepth 1 -name '*.pending' -type f | wc -l)"
  if [ "$pending" -gt 0 ]; then
    printf '\nDiagnostic guard recorded %s unresolved blocker(s). See the agent workflow log for command output and exit codes.\n' "$pending" >>"$PR_SUMMARY_FILE"
  fi
fi
echo "::notice::Checkpoint commit created; fresh-runner validation is required before publication."
