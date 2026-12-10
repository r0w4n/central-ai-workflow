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
  export AI_GUARD_ATTEMPT_START="$(date +%s)"
}
finish_diagnostic_attempt() {
  local rc="$1"
  [ -n "${AI_GUARD_STATE:-}" ] || return "$rc"
  local pending=0 historical=0 evidence="" file recorded
  # A stale blocker remains auditable. Only fresh successful project-check
  # evidence can downgrade it, and current-source/legacy blockers fail closed.
  if [ -n "${BASE_SHA:-}" ] && [ -n "${GITHUB_WORKSPACE:-}" ]; then
    evidence="$(git -C "$GITHUB_WORKSPACE" diff --no-ext-diff --binary "$BASE_SHA" -- | sha256sum | cut -d' ' -f1)" || evidence=""
  fi
  for file in "$AI_GUARD_STATE"/*.pending; do
    [ -f "$file" ] || continue
    recorded="$(head -n 1 "$file")"
    if [[ "$recorded" =~ ^[0-9a-f]{64}$ ]] && [ -n "$evidence" ] &&
       [ "$recorded" != "$evidence" ] && [ -f "$AI_GUARD_STATE/$evidence.project-pass" ]; then
      historical=$((historical + 1))
    else
      pending=$((pending + 1))
    fi
  done
  if [ "$historical" -gt 0 ]; then
    echo "::notice::$historical historical diagnostic blocker(s) predate a successful project check on the final source; PR CI remains authoritative."
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
      printf 'Historical diagnostic blockers: %s (subsequent project check on final source passed).\n' "$historical" >>"$GITHUB_STEP_SUMMARY"
    fi
  fi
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

# Observer runs OUTSIDE the agent timeout/process group, so interrupted
# attempts can still report partial usage. Never use telemetry as a QA gate.
run_observed_agent() {
  local attempt="$1"; shift
  local -a statuses=(0 0)
  "$@" | python3 "$TRUSTED_SCRIPTS/observe-events.py" \
    --mode "${TASK_MODE:-implementation}" --attempt "$attempt" \
    --model "${MODEL:-unknown}#${MODEL_VARIANT:-unknown}" --render || statuses=("${PIPESTATUS[@]}")
  if [ "${statuses[1]}" -ne 0 ]; then
    echo "::warning::Agent event telemetry unavailable." >&2
  fi
  return "${statuses[0]}"
}
