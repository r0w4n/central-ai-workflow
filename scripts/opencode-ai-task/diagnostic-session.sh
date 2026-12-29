#!/usr/bin/env bash
# Source from the trusted agent launch path, never from consumer code.
prepare_diagnostic_guard() {
  export AI_GUARD_STATE="${RUNNER_TEMP}/central-diagnostic-state"
  mkdir -p "$AI_GUARD_STATE"
  local config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/opencode"
  local config="$config_dir/opencode.json"
  mkdir -p "$config_dir"
  # Preserve an existing JSON configuration rather than replacing consumer
  # settings. A non-JSON file fails explicitly rather than disabling the guard.
  if [ ! -f "$config" ]; then printf '{}\n' >"$config"; fi
  jq --arg plugin "${TRUSTED_SCRIPTS}/diagnostic-plugin" \
    '.plugins = ((.plugins // []) | if index($plugin) then . else . + [$plugin] end)' "$config" >"$config.guard-tmp"
  mv "$config.guard-tmp" "$config"
}
start_diagnostic_attempt() {
  [ -n "${AI_GUARD_STATE:-}" ] || return 0
  rm -f "$AI_GUARD_STATE/loaded"
  rm -f "$AI_GUARD_STATE/validation-seconds"
  export AI_GUARD_ATTEMPT_START="$(date +%s)"
}
finish_diagnostic_attempt() {
  local rc="$1"
  [ -n "${AI_GUARD_STATE:-}" ] || return "$rc"
  local pending=0 file recorded reason key
  local elapsed validation_seconds=0
  elapsed=$(( $(date +%s) - ${AI_GUARD_ATTEMPT_START:-0} ))
  if [ -f "$AI_GUARD_STATE/validation-seconds" ]; then
    validation_seconds="$(awk '{if ($1 ~ /^[0-9]+$/) total += $1} END {print total+0}' "$AI_GUARD_STATE/validation-seconds")"
  fi
  printf 'CENTRAL_VALIDATION_BUDGET {"schema":1,"mode":"%s","reserve_seconds":900,"focused_command_seconds":%s,"attempt_elapsed_seconds":%s}\n' \
    "${TASK_MODE:-implementation}" "$validation_seconds" "$elapsed"
  for file in "$AI_GUARD_STATE"/*.pending; do
    [ -f "$file" ] || continue
    pending=$((pending + 1))
    key="$(basename "$file" .pending)"
    recorded="$(head -n 1 "$file")"
    reason="$(sed -n '2p' "$file")"
    # Logs expose only generated fingerprints and enumerated guard reasons,
    # never raw command strings or paths that may contain credentials.
    if [[ "$key" =~ ^[0-9a-f]{64}$ && "$recorded" =~ ^[0-9a-f]{64}$ &&
          "$reason" =~ ^(finalization\ window\ reached|insufficient\ diagnostic\ time\ remaining|repeated\ unsuccessful\ diagnostic|validation\ did\ not\ finish|source\ changed\ during\ validation|diagnostic\ (failed|timed\ out|could\ not\ complete)\ \(exit\ [0-9]+\;\ attempt\ [0-9]+\))$ ]]; then
      printf 'Unresolved diagnostic: fingerprint=%s evidence=%s reason=%s\n' "$key" "$recorded" "$reason"
      if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
        printf 'Unresolved diagnostic: fingerprint=%s evidence=%s reason=%s\n' "$key" "$recorded" "$reason" >>"$GITHUB_STEP_SUMMARY"
      fi
    else
      echo 'Unresolved diagnostic: malformed or legacy record (details withheld).'
    fi
  done
  if [ ! -s "$AI_GUARD_STATE/loaded" ]; then
    echo '::error::Central diagnostic shell hook did not register; validation is unverified.'
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
      echo 'Diagnostic guard did not register; validation unverified.' >>"$GITHUB_STEP_SUMMARY"
    fi
    [ "$rc" -ne 0 ] || rc=42
  fi
  if [ "$pending" -gt 0 ]; then
    echo "::warning::$pending unresolved diagnostic blocker(s); validation remains unverified."
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
      printf 'Diagnostic guard: %s unresolved blocker(s). See agent output for the failed commands and exit codes.\n' "$pending" >>"$GITHUB_STEP_SUMMARY"
    fi
    [ "$rc" -ne 0 ] || rc=42
  fi
  return "$rc"
}

# Return a stable signature only for a real unresolved guard episode. Ignore
# counters and reason wording: changing those alone cannot justify another
# model run. A changed source fingerprint or blocker set permits progress.
diagnostic_retry_signature() {
  [ -n "${AI_GUARD_STATE:-}" ] && [ -n "${GITHUB_WORKSPACE:-}" ] || return 1
  local file evidence
  local -a records=()
  for file in "$AI_GUARD_STATE"/*.pending; do
    [ -f "$file" ] || continue
    records+=("$(basename "$file"):$(head -n 1 "$file")")
  done
  [ "${#records[@]}" -gt 0 ] || return 1
  evidence="$(python3 "$(dirname "${BASH_SOURCE[0]}")/diagnostic-evidence.py" "$GITHUB_WORKSPACE" "$BASE_SHA")" || return 1
  printf '%s\n' "$evidence" "${records[@]}" | sha256sum | cut -d' ' -f1
}

# Observer runs OUTSIDE the agent timeout/process group, so interrupted
# attempts can still report partial usage. Never use telemetry as a QA gate.
run_observed_agent() {
  local attempt="$1"
  local observed_model="$2"
  shift 2
  local -a statuses=(0 0)
  local metrics_file="${CENTRAL_METRICS_FILE:-${RUNNER_TEMP:-/tmp}/central-trusted-metrics/central-agent-metrics.jsonl}"
  mkdir -p "$(dirname "${metrics_file}")"
  "$@" | CENTRAL_METRICS_FILE="${metrics_file}" python3 "$TRUSTED_SCRIPTS/observe-events.py" \
    --mode "${TASK_MODE:-implementation}" --attempt "$attempt" \
    --model "${observed_model:-${MODEL:-unknown}}#${MODEL_VARIANT:-unknown}" --render || statuses=("${PIPESTATUS[@]}")
  if [ "${statuses[1]}" -ne 0 ]; then
    echo "::warning::Agent event telemetry unavailable." >&2
  fi
  return "${statuses[0]}"
}
