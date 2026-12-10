#!/usr/bin/env bash
# Trusted authorisation job: make an accepted AI revision visibly agent-owned.
set -euo pipefail
[[ "${PR_NUMBER:?}" =~ ^[1-9][0-9]*$ && "${EXPECTED_HEAD:?}" =~ ^[0-9a-f]{40}$ ]] || exit 1
pr="$(gh api "repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}")"
jq -e --arg head "$EXPECTED_HEAD" --arg base "${EXPECTED_BASE:?}" \
  --arg base_sha "${EXPECTED_BASE_SHA:-}" \
  --arg author "${EXPECTED_PR_AUTHOR:?}" --arg repo "$GITHUB_REPOSITORY" \
  '.state == "open" and .merged == false and .head.sha == $head and
   .base.ref == $base and ($base_sha == "" or .base.sha == $base_sha) and
   .head.repo.full_name == $repo and
   .user.login == $author and (.head.ref | test("^ai/issue-[1-9][0-9]*$"))' <<<"$pr" >/dev/null || {
  echo '::error::PR changed before draft transition' >&2; exit 1;
}
if [ "$(jq -r '.draft' <<<"$pr")" = false ]; then
  GH_TOKEN="${DRAFT_TOKEN:?}" gh pr ready "$PR_NUMBER" --undo --repo "$GITHUB_REPOSITORY"
  echo "::notice::PR #${PR_NUMBER} returned to draft for authorised revision."
fi
