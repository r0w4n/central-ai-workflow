#!/usr/bin/env bash
# Revalidate all pins using trusted inputs, without executing PR code.
set -euo pipefail
here="$(dirname "$0")"
: "${BASE_SHA:?}" "${TARGET_SHA:?}" "${COMMENT_SHA256:?}" "${BRANCH:?}"
result="$(REPOSITORY="${REPOSITORY:?}" PR_NUMBER="${PR_NUMBER:?}" COMMENT_ID="${COMMENT_ID:?}" \
  REQUIRED_AUTHOR="${AUTHORISED_USER:?}" TRIGGER_ACTOR="${GITHUB_ACTOR:?}" \
  APPROVED_BASE_BRANCH="${DEFAULT_BRANCH:?}" EXPECTED_HEAD_SHA="$BASE_SHA" \
  EXPECTED_TARGET_SHA="$TARGET_SHA" EXPECTED_COMMENT_SHA256="$COMMENT_SHA256" \
  EXPECTED_BRANCH="$BRANCH" bash "$here/dependabot-revision-gate.sh")"
grep -q '^proceed=true ' <<<"$result" || { echo "::error::Dependabot authorisation pins no longer match"; exit 1; }
