#!/usr/bin/env bash
# Cooperative execution guard, not a security sandbox. Runs only on the
# unprivileged agent runner. Never print command text into workflow summaries.
set -euo pipefail
: "${AI_GUARD_STATE:?}" "${AI_GUARD_ATTEMPT_START:?}" "${BASE_SHA:?}" "${GITHUB_WORKSPACE:?}"
shell="$1"; command="$2"; requested_ms="$3"
state="$AI_GUARD_STATE"
mkdir -p "$state"
budget=60
project_check=0
identity="$command"
# A longer project check needs an explicit reason. Do not count a changed
# reason as new evidence for an otherwise identical command.
if [[ "$command" == '# ai-project-check: '?*$'\n'* ]]; then
  budget=300
  project_check=1
  identity="${command#*$'\n'}"
fi
key="$(printf '%s\0%s' "$PWD" "$identity" | sha256sum | cut -d' ' -f1)"
# Use the patch rather than HEAD so checkpoint commits alone do not reset the
# allowance. Always inspect the target repo even for commands in scratch dirs.
evidence="$(git -C "$GITHUB_WORKSPACE" diff --no-ext-diff --binary "$BASE_SHA" -- | sha256sum | cut -d' ' -f1)"
attempt_file="$state/$key.$evidence.count"
pending="$state/$key.pending"
# Record the source evidence associated with each unresolved command.
record_pending() { printf '%s\n%s\n' "$evidence" "$1" >"$pending"; }
exec 9>"$state/$key.lock"
if ! flock -n 9; then
  echo 'Diagnostic already running; wait for its result instead of starting a duplicate.' >&2
  exit 75
fi
elapsed=$(( $(date +%s) - AI_GUARD_ATTEMPT_START ))
remaining=$(( 1800 - elapsed ))
if (( remaining <= 0 )); then
  # Finalization only: allow simple Git commands, not chained diagnostics.
  if [[ "$command" =~ ^git[[:space:]]+(status|diff|add|commit|log|show|rev-parse)([[:space:]]|$) ]] &&
     [[ "$command" != *';'* && "$command" != *'&'* && "$command" != *'|'* &&
        "$command" != *'$'* && "$command" != *'`'* && "$command" != *$'\n'* &&
        "$command" != *'<'* && "$command" != *'>'* ]]; then
    budget=15
  else
    record_pending 'finalization window reached'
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
  record_pending 'insufficient diagnostic time remaining'
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  record_pending 'repeated unsuccessful diagnostic'
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" 9>&- || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
  # A successful explicitly identified project check can supersede older
  # source evidence, not a failure on the same source. Do not credit checks
  # that themselves changed the tracked patch.
  if (( project_check == 1 )); then
    final_evidence="$(git -C "$GITHUB_WORKSPACE" diff --no-ext-diff --binary "$BASE_SHA" -- | sha256sum | cut -d' ' -f1)"
    if [ "$final_evidence" = "$evidence" ]; then
      touch "$state/$evidence.project-pass"
    fi
  fi
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 || project_check == 1 )); then
    record_pending "diagnostic failed (exit $rc; attempt $count)"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
