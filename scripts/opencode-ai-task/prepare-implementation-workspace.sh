#!/usr/bin/env bash
# Trusted initial implementation setup; never move to a newer main.
set -euo pipefail
: "${BASE_SHA:?}" "${BRANCH:?}"
[[ "$BRANCH" =~ ^ai/issue-[0-9]+$ ]]
[ "$(git rev-parse HEAD)" = "$BASE_SHA" ] || {
  echo "::error::Checkout does not match authorised base" >&2
  exit 1
}
[ -z "$(git status --porcelain)" ] || {
  echo "::error::Setup left unexpected tracked or unignored changes" >&2
  exit 1
}
git switch -c "$BRANCH"
while IFS= read -r remote; do
  [ -z "$remote" ] || git remote remove "$remote"
done < <(git remote)
