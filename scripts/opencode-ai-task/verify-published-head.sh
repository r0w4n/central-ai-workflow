#!/usr/bin/env bash
# Confirm a successful exact-lease push has propagated to the PR REST API.
# Retry reads only; never overwrite a different/newer head.
set -euo pipefail
expected="${1:?published commit required}"
[[ "$expected" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::Invalid published commit SHA" >&2; exit 1; }
[[ "${BASE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::Invalid original head SHA" >&2; exit 1; }
[[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] || exit 1
for delay in 1 2 4 8 0; do
  if current="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq 'select(.state == "open") | .head.sha')"; then
    if [ "$current" = "$expected" ]; then
      exit 0
    fi
    if [ "$current" != "$BASE_SHA" ]; then
      echo "::error::Published commit exists, but PR is closed or its head changed; refusing to record stale success." >&2
      exit 1
    fi
  fi
  if [ "$delay" -gt 0 ]; then
    echo "::notice::Waiting for published head to become visible via GitHub API."
    sleep "$delay"
  fi
done
echo "::error::Publication succeeded but the PR head could not be confirmed; reconcile status, do not rerun implementation." >&2
exit 1
