#!/usr/bin/env bash
# Bounded continuation of an authorised initial implementation on the same
# runner. Do not dispatch another workflow or bypass artifact validation.
set -euo pipefail
: "${TRUSTED_SCRIPTS:?}" "${BRANCH:?}" "${BASE_SHA:?}" "${SPEC_FILE:?}" "${INSTRUCTIONS_FILE:?}" "${PR_SUMMARY_FILE:?}" "${MODEL:?}" "${MODEL_VARIANT:?}"
source "$(dirname "$0")/diagnostic-session.sh"
previous_diagnostic=""
for attempt in 1 2 3 4 5; do
  # A continuation starts from a new trusted checkpoint. Never reuse its
  # predecessor's graph; rebuild outside the checkout before the agent runs.
  if [ "${CENTRAL_GRAPHIFY_ENABLED:-false}" = true ] && [ "$attempt" -gt 1 ]; then
    bash "${TRUSTED_SCRIPTS}/graphify-context.sh" build
  fi
  start_diagnostic_attempt
  prompt="$(cat "${INSTRUCTIONS_FILE}")"
  if [ "${CENTRAL_GRAPHIFY_ENABLED:-false}" = true ]; then
    prompt+="$(bash "${TRUSTED_SCRIPTS}/graphify-context.sh" prompt)"
  fi
  if [ "$attempt" -gt 1 ]; then
    prompt+=$'\n\n'
    prompt+="Continuation attempt $attempt of 5. The trusted workflow has preserved the previous file changes at a local checkpoint on ${BRANCH}. Git metadata remains read-only. Do not recreate or reset the branch, stage or commit. Inspect the existing changes against the pinned base ${BASE_SHA}; retain useful work and complete only the outstanding requirements and focused validation. The preceding agent was interrupted or left unresolved validation. Inspect the diagnostic evidence and rerun the exact unresolved diagnostic command on the final source (not a reworded command or a different check); do not repeat unchanged failing diagnostics."
  fi
  echo "::notice::Initial implementation attempt $attempt of 5."
  rc=0
  run_observed_agent "$attempt" "${MODEL}" timeout --kill-after=10s 60m bash "${TRUSTED_SCRIPTS}/run-snapshot-agent.sh" run --auto --archived --format json --model "${MODEL}#${MODEL_VARIANT}" --file "${SPEC_FILE}" "$prompt" || rc=$?
  finish_diagnostic_attempt "$rc" || rc=$?
  if [ "$rc" -eq 0 ]; then
    exit 0
  fi
  # Enforced per-run ceiling and no-progress stop from trusted telemetry.
  spend_rc=0
  spend_out="$(python3 "${TRUSTED_SCRIPTS}/spend-guard.py" \
    --metrics-file "${CENTRAL_METRICS_FILE:-${RUNNER_TEMP:-/tmp}/central-trusted-metrics/central-agent-metrics.jsonl}" \
    --attempt "$attempt")" || spend_rc=$?
  if [ "${spend_rc}" -ne 0 ]; then
    note="$(sed -n 's/^note=//p' <<<"${spend_out}" | head -n 1)"
    if [ "${spend_rc}" -eq 3 ] || [ "${spend_rc}" -eq 4 ]; then
      echo "::warning::${note:-Spend guard stopped implementation continuation.}"
    else
      note="Spend guard configuration or execution error (exit ${spend_rc}); refusing further attempts."
      echo "::error::${note}"
    fi
    if [ -n "${GITHUB_OUTPUT:-}" ]; then
      printf 'spend_guard_note=%s\n' "${note}" >>"${GITHUB_OUTPUT}"
    fi
    if [ "${spend_rc}" -eq 3 ] || [ "${spend_rc}" -eq 4 ]; then
      exit "$rc"
    fi
    exit "${spend_rc}"
  fi
  # GNU timeout returns 124 on deadline or 137 if SIGKILL is required.
  # 137 can also indicate another SIGKILL (e.g. OOM), so only retry after
  # the same safe checkpoint checks, within the bounded attempt budget.
  # Exit 42 is recoverable only when the diagnostic hook registered; a
  # missing guard is an infrastructure/configuration failure, not agent work.
  recoverable=false
  if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
    recoverable=true
  elif [ "$rc" -eq 42 ] && [ -n "${AI_GUARD_STATE:-}" ] && [ -s "$AI_GUARD_STATE/loaded" ]; then
    recoverable=true
  fi
  if [ "$rc" -eq 42 ]; then
    signature="$(diagnostic_retry_signature || true)"
    if [ -n "$signature" ] && [ "$signature" = "$previous_diagnostic" ]; then
      echo '::warning::Retry stopped: unchanged source and unresolved diagnostic fingerprints after continuation. Preserve checkpoint and escalate.'
      exit "$rc"
    fi
    previous_diagnostic="$signature"
  else
    previous_diagnostic=""
  fi
  if [ "$recoverable" != true ] || [ "$attempt" -eq 5 ]; then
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
