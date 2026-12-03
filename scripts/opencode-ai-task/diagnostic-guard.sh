#!/usr/bin/env bash
# Cooperative execution guard, not a security sandbox. Runs only on the
# unprivileged agent runner. Never print command text into workflow summaries.
set -euo pipefail
: "${AI_GUARD_STATE:?}" "${AI_GUARD_ATTEMPT_START:?}" "${BASE_SHA:?}"
shell="$1"; command="$2"; requested_ms="$3"
state="$AI_GUARD_STATE"
mkdir -p "$state"
key="$(printf '%s\0%s' "$PWD" "$command" | sha256sum | cut -d' ' -f1)"
# Include the actual patch rather than HEAD so checkpoint commits alone do not
# reset the retry allowance. New tracked/staged changes constitute new evidence.
evidence="$(git diff --no-ext-diff --binary "$BASE_SHA" -- | sha256sum | cut -d' ' -f1)"
attempt_file="$state/$key.$evidence.count"
pending="$state/$key.pending"
exec 9>"$state/$key.lock"
if ! flock -n 9; then
  echo 'Diagnostic already running; wait for its result instead of starting a duplicate.' >&2
  exit 75
fi
elapsed=$(( $(date +%s) - AI_GUARD_ATTEMPT_START ))
remaining=$(( 1800 - elapsed ))
budget=60
# Explicit opt-in only for a real project-owned check, with a reason on its own
# first line. This is a bounded escape hatch, not a consumer-specific allowlist.
if [[ "$command" == '# ai-project-check: '?*
  budget=300
fi
if (( remaining <= 0 )); then
  # Finalization only: allow simple Git commands, not chained diagnostics.
  if [[ "$command" =~ ^git[[:space:]]+(status|diff|add|commit|log|show|rev-parse)([[:space:]]|$) ]] &&
     [[ "$command" != *';'* && "$command" != *'&'* && "$command" != *'|'* &&
        "$command" != *'
    budget=15
  else
    printf 'finalization window reached\n' >"$pending"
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
  printf 'insufficient diagnostic time remaining\n' >"$pending"
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  printf 'repeated unsuccessful diagnostic\n' >"$pending"
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 )); then
    printf 'diagnostic failed (exit %s; attempt %s)\n' "$rc" "$count" >"$pending"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
* && "$command" != *'`'* && "$command" != *
    budget=15
  else
    printf 'finalization window reached\n' >"$pending"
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
  printf 'insufficient diagnostic time remaining\n' >"$pending"
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  printf 'repeated unsuccessful diagnostic\n' >"$pending"
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 )); then
    printf 'diagnostic failed (exit %s; attempt %s)\n' "$rc" "$count" >"$pending"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
\n'* &&
        "$command" != *'<'* && "$command" != *'>'* ]]; then
    budget=15
  else
    printf 'finalization window reached\n' >"$pending"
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
  printf 'insufficient diagnostic time remaining\n' >"$pending"
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  printf 'repeated unsuccessful diagnostic\n' >"$pending"
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 )); then
    printf 'diagnostic failed (exit %s; attempt %s)\n' "$rc" "$count" >"$pending"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
\n'* ]]; then
  budget=300
fi
if (( remaining <= 0 )); then
  # Finalization only: allow simple Git commands, not chained diagnostics.
  if [[ "$command" =~ ^git[[:space:]]+(status|diff|add|commit|log|show|rev-parse)([[:space:]]|$) ]] &&
     [[ "$command" != *';'* && "$command" != *'&'* && "$command" != *'|'* &&
        "$command" != *'
    budget=15
  else
    printf 'finalization window reached\n' >"$pending"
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
  printf 'insufficient diagnostic time remaining\n' >"$pending"
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  printf 'repeated unsuccessful diagnostic\n' >"$pending"
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 )); then
    printf 'diagnostic failed (exit %s; attempt %s)\n' "$rc" "$count" >"$pending"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
* && "$command" != *'`'* && "$command" != *
    budget=15
  else
    printf 'finalization window reached\n' >"$pending"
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
  printf 'insufficient diagnostic time remaining\n' >"$pending"
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  printf 'repeated unsuccessful diagnostic\n' >"$pending"
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 )); then
    printf 'diagnostic failed (exit %s; attempt %s)\n' "$rc" "$count" >"$pending"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
\n'* &&
        "$command" != *'<'* && "$command" != *'>'* ]]; then
    budget=15
  else
    printf 'finalization window reached\n' >"$pending"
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
  printf 'insufficient diagnostic time remaining\n' >"$pending"
  echo 'Insufficient diagnostic time; report the blocker.' >&2
  exit 75
fi
count="$(cat "$attempt_file" 2>/dev/null || echo 0)"
if (( count >= 2 )); then
  printf 'repeated unsuccessful diagnostic\n' >"$pending"
  echo 'Diagnostic blocked after two unsuccessful attempts with unchanged tracked evidence. Make a specific fix or report the blocker.' >&2
  exit 75
fi
rc=0
# GNU timeout creates a process group; do not use --foreground.
timeout --kill-after=2s "$((budget - 2))s" "$shell" -c "$command" || rc=$?
if (( rc == 0 )); then
  rm -f "$pending" "$attempt_file"
else
  count=$((count + 1))
  printf '%s\n' "$count" >"$attempt_file"
  if (( rc == 124 || rc == 137 || count >= 2 )); then
    printf 'diagnostic failed (exit %s; attempt %s)\n' "$rc" "$count" >"$pending"
  fi
  echo "Guarded command exited $rc (unsuccessful attempt $count/2 for this evidence)." >&2
fi
exit "$rc"
