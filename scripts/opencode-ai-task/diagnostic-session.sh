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
  local pending=0
  pending="$(find "$AI_GUARD_STATE" -maxdepth 1 -name '*.pending' -type f | wc -l)"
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
