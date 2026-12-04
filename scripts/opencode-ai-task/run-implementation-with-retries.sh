#!/usr/bin/env bash
# Bounded continuation of an authorised initial implementation on the same
# runner. Do not dispatch another workflow or bypass artifact validation.
set -euo pipefail
: "${TRUSTED_SCRIPTS:?}" "${BRANCH:?}" "${BASE_SHA:?}" "${SPEC_FILE:?}" "${INSTRUCTIONS_FILE:?}" "${PR_SUMMARY_FILE:?}" "${MODEL:?}" "${MODEL_VARIANT:?}"
source "$(dirname "$0")/diagnostic-session.sh"
for attempt in 1 2 3; do
  start_diagnostic_attempt
  prompt="$(cat "${INSTRUCTIONS_FILE}")"
  if [ "$attempt" -gt 1 ]; then
    prompt+=$'\n\n'
    prompt+="Continuation attempt $attempt of 3. The trusted workflow has preserved the previous file changes at a local checkpoint on ${BRANCH}. Git metadata remains read-only. Do not recreate or reset the branch, stage or commit. Inspect the existing changes against the pinned base ${BASE_SHA}; retain useful work and complete only the outstanding requirements and focused validation. The preceding agent exhausted its time limit. Do not repeat unchanged failing diagnostics."
  fi
  echo "::notice::Initial implementation attempt $attempt of 3."
  rc=0
  timeout --kill-after=10s 35m bash "${TRUSTED_SCRIPTS}/run-snapshot-agent.sh" run --auto --archived --model "${MODEL}#${MODEL_VARIANT}" --file "${SPEC_FILE}" "$prompt" || rc=$?
  finish_diagnostic_attempt "$rc" || rc=$?
  if [ "$rc" -eq 0 ]; then
    exit 0
  fi
  # GNU timeout returns 124 on deadline or 137 if SIGKILL is required.
  # 137 can also indicate another SIGKILL (e.g. OOM), so only retry after
  # the same safe checkpoint checks, within the bounded attempt budget.
  if { [ "$rc" -ne 124 ] && [ "$rc" -ne 137 ]; } || [ "$attempt" -eq 3 ]; then
    exit "$rc"
  fi
  echo "::warning::Agent interrupted (exit ${rc}); attempting safe checkpoint before retry."
  # The existing trusted checkpoint verifies branch and base ancestry and
  # commits useful work. If no checkpoint is possible, stop and report.
  if ! bash "${TRUSTED_SCRIPTS}/checkpoint-on-failure.sh"; then
    echo "::warning::No safe checkpoint available for continuation."
    exit "$rc"
  fi
  rm -f "${PR_SUMMARY_FILE}"
done
