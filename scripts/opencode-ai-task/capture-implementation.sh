#!/usr/bin/env bash
# Trusted capture after the agent process has terminated.
set -euo pipefail
: "${BASE_SHA:?}" "${BRANCH:?}" "${ISSUE_NUMBER:?}" "${RUNNER_TEMP:?}"
case "${TASK_MODE:-implementation}" in
  implementation) message="feat: implement issue #${ISSUE_NUMBER}" ;;
  revision|remediation) : "${PR_NUMBER:?}"; message="fix: ${TASK_MODE} PR #${PR_NUMBER}" ;;
  *) exit 1 ;;
esac
[ "$(git symbolic-ref --short HEAD)" = "$BRANCH" ]
. "$(dirname "$0")/lib.sh"
patch_base="$(snapshot_patch_base)"
git merge-base --is-ancestor "$patch_base" HEAD
[ -z "$(git rev-list --merges "$patch_base"..HEAD)" ]
if [ "$patch_base" != "$BASE_SHA" ]; then
  [ "$(git rev-parse HEAD)" = "$patch_base" ]
  [ ! -e "$(git rev-parse --git-path MERGE_HEAD)" ]
  count=0
  while IFS= read -r -d '' path; do
    count=$((count + 1))
    [ -f "$path" ] && [ ! -L "$path" ] && grep -Iq . "$path" || {
      echo "::error::Conflict resolution must retain a regular text file" >&2; exit 1;
    }
    if grep -qE "^(<{7}|={7}|>{7}|[|]{7})( |$)" "$path"; then
      echo "::error::Unresolved conflict markers" >&2; exit 1
    fi
  done < <(git diff --name-only --diff-filter=U -z)
  [ "$count" -gt 0 ]
fi
[ -z "$(git remote)" ]
# Prior commits may be trusted timeout checkpoints, never agent commits.
hooks_dir="$(mktemp -d "$RUNNER_TEMP/capture-hooks.XXXXXX")"
git add -A -- .
[ -z "$(git ls-files -u)" ]
if [ "$patch_base" != "$BASE_SHA" ] && git diff --cached --quiet; then
  echo "::error::Conflict resolution produced no PR patch" >&2; exit 1
fi
if ! git diff --cached --quiet; then
  git -c core.hooksPath="$hooks_dir" -c commit.gpgsign=false \
    commit -m "$message"
fi
if [ "${TASK_MODE:-implementation}" = implementation ]; then
  if [ "$(git rev-list --count "$BASE_SHA"..HEAD)" -lt 1 ]; then
    require_unchanged_checkpoint || {
      echo "::error::No new commits and no authorised unchanged implementation checkpoint" >&2
      exit 1
    }
    echo "::notice::Successful implementation retained the pinned checkpoint unchanged; fresh validation is required."
  fi
fi
[ -z "$(git status --porcelain)" ]
