#!/usr/bin/env bash
# Trusted shared coding-agent setup; never move to a newer main.
set -euo pipefail
: "${BASE_SHA:?}" "${BRANCH:?}"
. "$(dirname "$0")/lib.sh"
case "${TASK_MODE:-implementation}" in implementation|revision|remediation) ;; *) exit 1 ;; esac
case "${PR_KIND:-ai}" in
  ai) [[ "$BRANCH" =~ ^ai/issue-[0-9]+$ ]] ;;
  dependabot) require_dependabot_identity ;;
  *) exit 1 ;;
esac
[ "$(git rev-parse HEAD)" = "$BASE_SHA" ] || {
  echo "::error::Checkout does not match authorised base" >&2
  exit 1
}
[ -z "$(git status --porcelain)" ] || {
  echo "::error::Setup left unexpected tracked or unignored changes" >&2
  exit 1
}
if [ "${TASK_MODE:-implementation}" != implementation ] && [ -n "${TARGET_SHA:-}" ]; then
  if ! git merge-tree --write-tree "$TARGET_SHA" "$BASE_SHA" >/dev/null; then
    echo "::error::Pinned target conflicts with PR; trusted conflict handoff is not implemented in this draft" >&2
    exit 1
  fi
fi
git switch -c "$BRANCH"
while IFS= read -r remote; do
  [ -z "$remote" ] || git remote remove "$remote"
done < <(git remote)
