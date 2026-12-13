#!/usr/bin/env bash
# Route only genuine Dependabot PRs to the separate owner-command policy.
set -euo pipefail
here="$(dirname "$0")"
author="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq '.user.login')"
if [ "$author" != 'dependabot[bot]' ]; then
  exec bash "$here/revision-gate.sh"
fi
[ "${AUTO_REVIEW_ROUND:-0}" = 0 ] || { echo 'proceed=false reason=automatic review handoff is not supported for Dependabot acknowledge=silent'; exit 0; }
decision="$(bash "$here/dependabot-revision-gate.sh")"
if ! grep -q '^proceed=true ' <<<"$decision"; then
  if grep -q 'acknowledge=public' <<<"$decision"; then
    printf '%s\n' "$decision"
  else
    printf '%s acknowledge=silent\n' "$decision"
  fi
  exit 0
fi
# Phase two deliberately supports only fast-forward compatibility fixes.
# A behind PR is supported: the target is pinned and the merge is rechecked.
pr="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")" || { echo '::error::could not read Dependabot PR mergeability' >&2; exit 1; }
mergeable="$(jq -r 'if .mergeable == null then "" else (.mergeable|tostring) end' <<<"$pr")"
state="$(jq -r '.mergeable_state // ""' <<<"$pr")"
if [ "$mergeable" != true ]; then
  printf 'proceed=false reason=Dependabot PR is conflicting or mergeability is unknown; use native @dependabot rebase first acknowledge=public\n'
  exit 0
fi
case "$state" in
  dirty)
    printf 'proceed=false reason=Dependabot PR has merge conflicts; use native @dependabot rebase first acknowledge=public\n'
    exit 0 ;;
  unknown | '')
    printf 'proceed=false reason=Dependabot PR mergeability is not verified yet; retry shortly acknowledge=public\n'
    exit 0 ;;
esac
printf '%s\n' 'proceed=true reason=explicit owner request and Dependabot provenance verified acknowledge=public' 'pr_kind=dependabot' 'issue_number=0'
sed -n '/^branch=/p; /^base_sha=/p; /^target_sha=/p; /^comment_sha256=/p' <<<"$decision"
