#!/usr/bin/env bash
# Trusted capture after the agent process has terminated.
set -euo pipefail
: "${BASE_SHA:?}" "${BRANCH:?}" "${ISSUE_NUMBER:?}" "${RUNNER_TEMP:?}"
[ "$(git symbolic-ref --short HEAD)" = "$BRANCH" ]
git merge-base --is-ancestor "$BASE_SHA" HEAD
[ -z "$(git rev-list --merges "$BASE_SHA"..HEAD)" ]
[ -z "$(git remote)" ]
# Prior commits may be trusted timeout checkpoints, never agent commits.
hooks_dir="$(mktemp -d "$RUNNER_TEMP/capture-hooks.XXXXXX")"
git add -A -- .
if ! git diff --cached --quiet; then
  git -c core.hooksPath="$hooks_dir" -c commit.gpgsign=false \
    commit -m "feat: implement issue #${ISSUE_NUMBER}"
fi
[ "$(git rev-list --count "$BASE_SHA"..HEAD)" -ge 1 ]
[ -z "$(git status --porcelain)" ]
