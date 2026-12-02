#!/usr/bin/env bash
# Bounded continuation of an authorised initial implementation on the same
# runner. Do not dispatch another workflow or bypass artifact validation.
set -euo pipefail
: "${TRUSTED_SCRIPTS:?}" "${BRANCH:?}" "${BASE_SHA:?}" "${SPEC_FILE:?}" "${INSTRUCTIONS_FILE:?}" "${PR_SUMMARY_FILE:?}" "${MODEL:?}" "${MODEL_VARIANT:?}"
for attempt in 1 2 3; do
  prompt="$(cat "${INSTRUCTIONS_FILE}")"
  if [ "$attempt" -gt 1 ]; then
    prompt+=$'\n\n'
    prompt+="Continuation attempt $attempt of 3. You are already on the authorised branch ${BRANCH} at the saved checkpoint. Do not recreate or reset the branch. Inspect existing commits and changes against the pinned base ${BASE_SHA}; retain useful work and complete only the outstanding requirements and focused validation. The preceding agent exhausted its time limit. Do not repeat unchanged failing diagnostics."
  fi
  echo "::notice::Initial implementation attempt $attempt of 3."
  rc=0
  timeout --kill-after=10s 35m opencode run --auto --archived --model "${MODEL}#${MODEL_VARIANT}" --file "${SPEC_FILE}" "$prompt" || rc=$?
  if [ "$rc" -eq 0 ]; then
    exit 0
  fi
  # GNU timeout returns 124 on deadline. Other failures are not assumed
  # transient; leave them to the existing fail-closed checkpoint stage.
  if [ "$rc" -ne 124 ] || [ "$attempt" -eq 3 ]; then
    exit "$rc"
  fi
  # The existing trusted checkpoint verifies branch and base ancestry and
  # commits useful work. If no checkpoint is possible, stop and report.
  if ! bash "${TRUSTED_SCRIPTS}/checkpoint-on-failure.sh"; then
    echo "::warning::No safe checkpoint available for continuation."
    exit "$rc"
  fi
  rm -f "${PR_SUMMARY_FILE}"
done
