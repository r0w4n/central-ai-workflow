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
git merge-base --is-ancestor "$BASE_SHA" HEAD
[ -z "$(git rev-list --merges "$BASE_SHA"..HEAD)" ]
[ -z "$(git remote)" ]
# Prior commits may be trusted timeout checkpoints, never agent commits.
hooks_dir="$(mktemp -d "$RUNNER_TEMP/capture-hooks.XXXXXX")"
git add -A -- .
if ! git diff --cached --quiet; then
  git -c core.hooksPath="$hooks_dir" -c commit.gpgsign=false \
    commit -m "$message"
fi
if [ "${TASK_MODE:-implementation}" = implementation ]; then
  [ "$(git rev-list --count "$BASE_SHA"..HEAD)" -ge 1 ]
fi
[ -z "$(git status --porcelain)" ]
