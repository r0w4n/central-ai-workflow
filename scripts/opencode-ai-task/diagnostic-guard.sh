#!/usr/bin/env bash
# Cooperative execution guard, not a security sandbox. Runs only on the
# unprivileged agent runner. Never print command text into workflow summaries.
set -euo pipefail
: "${AI_GUARD_STATE:?}" "${AI_GUARD_ATTEMPT_START:?}" "${BASE_SHA:?}" "${GITHUB_WORKSPACE:?}"
shell="$1"; command="$2"; requested_ms="$3"
state="$AI_GUARD_STATE"
mkdir -p "$state"
budget=60
validation_check=0
identity="$command"
# A longer project check needs an explicit reason. Do not count a changed
# reason as new evidence for an otherwise identical command.
if [[ "$command" == '# ai-project-check: '?*$'\n'* ]]; then
  budget=300
  identity="${command#*$'\n'}"
  validation_check=1
elif [[ "$command" == '# ai-validation: '?*$'\n'* ]]; then
  identity="${command#*$'\n'}"
  validation_check=1
fi
key="$(printf '%s\0%s\0%s' "$PWD" "$shell" "$identity" | {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum
  elif command -v shasum >/dev/null 2>&1; then shasum -a 256
  else echo 'sha256 tool missing' >&2; exit 1
  fi
} | cut -d' ' -f1)"
# Use current changed source rather than HEAD, including untracked source.
# A checkpoint commit of identical files must not reset the allowance.
evidence="$(python3 "$(dirname "$0")/diagnostic-evidence.py" "$GITHUB_WORKSPACE" "$BASE_SHA")"
attempt_file="$state/$key.$evidence.count"
pending="$state/$key.pending"
# Record the source evidence associated with each unresolved command.
record_pending() {
  printf '%s\n%s\n' "$evidence" "$1" >"$pending"
  printf 'Diagnostic pending: fingerprint=%s evidence=%s reason=%s\n' "$key" "$evidence" "$1" >&2
}
validation_blocked() {
  if (( validation_check == 1 )) || [ -f "$pending" ]; then
    record_pending "$1"
  fi
}
duplicate() {
  echo 'Diagnostic already running; wait for its result instead of starting a duplicate.' >&2
  exit 75
}
# Cooperative duplicate protection, not a security boundary. GNU flock is
# available on the Ubuntu runner; a directory lock keeps local macOS runs
# honest instead of failing every guarded command.
if command -v flock >/dev/null 2>&1; then
  exec 9>"$state/$key.lock"
  flock -n 9 || duplicate
else
  lock="$state/$key.lock.d"
  mkdir "$lock" 2>/dev/null || duplicate
  trap 'rmdir "$lock" 2>/dev/null || true' EXIT
fi
elapsed=$(( $(date +%s) - AI_GUARD_ATTEMPT_START ))
remaining=$(( 3300 - elapsed ))
if (( elapsed >= 2400 && remaining > 0 && validation_check == 0 )); then
  echo 'Validation reserve is active: run the focused checks already identified, or finalize and report unfinished work.' >&2
  exit 75
fi
if (( remaining <= 0 )); then
  # Finalization only: allow simple Git commands, not chained diagnostics.
  if [[ "$command" =~ ^git[[:space:]]+(status|diff|add|commit|log|show|rev-parse)([[:space:]]|$) ]] &&
     [[ "$command" != *';'* && "$command" != *'&'* && "$command" != *'|'* &&
        "$command" != *'$'* && "$command" != *'`'* && "$command" != *$'\n'* &&
        "$command" != *'<'* && "$command" != *'>'* ]]; then
    budget=15
  else
    validation_blocked 'finalization window reached'
    echo 'Diagnostic budget exhausted; commit useful work and report unresolved validation now.' >&2
    exit 75
  fi
else
  (( budget <= remaining )) || budget="$remaining"
fi
# Keep the process-group TERM/KILL grace inside the advertised wall-clock cap.
# Respect a shorter caller deadline where possible.
requested=$(( requested_ms / 1000 - 2 ))
(( requested >= 1 )) || requested=1
(( budget <= requested )) || budget="$requested"
if (( budget <= 2 )); then
  validation_blocked 'insufficient diagnostic time remaining'
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  validation_blocked 'repeated unsuccessful diagnostic'
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
command_started="$(date +%s)"
# Reserve the execution before launch. A cancelled check has no verified result.
count=$((count + 1))
printf '%s\n' "$count" >"$attempt_file"
if (( validation_check == 1 )); then
  printf '%s\n%s\n' "$evidence" 'validation did not finish' >"$pending"
fi
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" 9>&- || rc=$?
if (( validation_check == 1 )); then
  duration=$(( $(date +%s) - command_started ))
  printf '%s\n' "$duration" >>"$state/validation-seconds"
fi
if (( rc == 0 )); then
  final_evidence="$(python3 "$(dirname "$0")/diagnostic-evidence.py" "$GITHUB_WORKSPACE" "$BASE_SHA")"
  # Only the same successful command on stable source clears its own blocker.
  # A different project check, however broad, cannot erase this evidence.
  if [ "$final_evidence" = "$evidence" ]; then
    if [ -f "$pending" ]; then
      printf 'Diagnostic resolved: fingerprint=%s evidence=%s exit=0\n' "$key" "$evidence" >&2
    fi
    rm -f "$pending" "$attempt_file"
  else
    validation_blocked 'source changed during validation'
  fi
else
  case "$rc" in
    124) reason="diagnostic timed out (exit $rc; attempt $count)" ;;
    126 | 127 | 137) reason="diagnostic could not complete (exit $rc; attempt $count)" ;;
    *) reason="diagnostic failed (exit $rc; attempt $count)" ;;
  esac
  validation_blocked "$reason"
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
