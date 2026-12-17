#!/usr/bin/env bash
# Supervisor sweep (#237/#356): classify every open AI pull request so nothing
# is silently stranded. A PR whose implementation marker says in-progress but
# whose recorded run is terminal, with no active run, needs intervention.
set -euo pipefail
REPOSITORY="${REPOSITORY:-r0w4n/central-ai-workflow}"
gh pr list --repo "${REPOSITORY}" --state open --json number,headRefName,isDraft,files \
  --jq '.[] | select(.headRefName | test("^ai/issue-[0-9]+$")) | "\(.number) \(.headRefName) draft=\(.isDraft) files=\(.files|length)"' |
while read -r number branch draft files; do
  marker="$(gh api "repos/${REPOSITORY}/issues/${number}/comments?per_page=100" --paginate \
    --jq '[.[].body | select(contains("central-ai-implementation"))] | last // ""' 2>/dev/null |
    grep -oE 'phase=[a-z-]+ attempt=[0-9]+ max=[0-9]+.*run=[0-9]+' | tail -1 || true)"
  phase="$(sed -n 's/^phase=\([a-z-]*\).*/\1/p' <<<"${marker}")"
  run="$(sed -n 's/.*run=\([0-9]*\)$/\1/p' <<<"${marker}")"
  run_state="none"
  if [ -n "${run}" ]; then
    run_state="$(gh run view "${run}" --repo "${REPOSITORY}" --json status,conclusion \
      --jq '"\(.status)/\(.conclusion // "-")"' 2>/dev/null || echo "unreadable")"
  fi
  stranded=false
  case "${run_state}" in
    completed/*) [ "${phase}" = in-progress ] && stranded=true ;;
  esac
  [ "${files}" = 0 ] && [ "${draft}" = draft=true ] && [ "${stranded}" = false ] && \
    [ "${run_state}" = none ] && stranded=true
  echo "#${number} ${branch} ${draft} files=${files} phase=${phase:-none} run=${run:-none} run_state=${run_state} stranded=${stranded}"
done
