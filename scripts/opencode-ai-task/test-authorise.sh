#!/usr/bin/env bash
#
# Mocked-payload tests for scripts/opencode-ai-task/authorise.sh.
#
# Runs the authorisation gate against simulated GitHub event data and verifies
# each policy scenario without any network access, credentials or model calls.
# The trigger model under test: an implementation starts on the authorised
# owner's ai-task label or an explicit manual dispatch. A verified checkpoint
# resume may continue from any reporting status; assignments and automatic
# GitHub status transitions are refused.
# Usage: bash scripts/opencode-ai-task/test-authorise.sh

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
gate="$here/authorise.sh"

pass=0
fail=0

run_gate() {
  # $1 = expected outcome ("allow" | "deny"); remaining env passed through.
  local expected="$1"
  local out rc
  out="$(bash "$gate" 2>/dev/null)" && rc=0 || rc=$?
  if [ "$expected" = "allow" ]; then
    if [ "$rc" -eq 0 ] && grep -q '^proceed=true' <<<"$out"; then
      pass=$((pass + 1))
      echo "PASS: $scenario"
    else
      fail=$((fail + 1))
      echo "FAIL: $scenario (expected allow, got rc=$rc, out=$out)"
    fi
  else
    if [ "$rc" -eq 0 ] && grep -q '^proceed=false' <<<"$out"; then
      pass=$((pass + 1))
      echo "PASS: $scenario"
    else
      fail=$((fail + 1))
      echo "FAIL: $scenario (expected deny, got rc=$rc, out=$out)"
    fi
  fi
}

# Baseline environment for a status_changed trigger evaluation: an explicit
# Backlog -> Todo move by the authorised user, verified live.
export GATE_TRIGGER=status_changed \
  GATE_ISSUE_STATE=open GATE_ISSUE_AUTHOR=r0w4n GATE_SENDER=r0w4n \
  GATE_IS_PULL_REQUEST=false GATE_BODY_NONEMPTY=true \
  GATE_REQUIRED_AUTHOR=r0w4n \
  GATE_ISSUE_STATUS_CATEGORY=planned \
  GATE_EVENT_STATUS_CATEGORY=planned \
  GATE_EVENT_STATUS_FROM_CATEGORY=backlog \
  GATE_ASSIGNMENT_TRIGGERED=false

scenario="allowed: authorised user explicitly moves their issue from Backlog to Todo"
run_gate allow

scenario="rejected: issue created by another user"
GATE_ISSUE_AUTHOR=someone-else run_gate deny

scenario="rejected: status change made by another user"
GATE_SENDER=someone-else run_gate deny

scenario="rejected: closed issue"
GATE_ISSUE_STATE=closed run_gate deny

scenario="rejected: status event belongs to a pull request"
GATE_IS_PULL_REQUEST=true run_gate deny

scenario="rejected: empty issue description"
GATE_BODY_NONEMPTY=false run_gate deny

scenario="allowed: case-insensitive login comparison matches GitHub semantics"
GATE_ISSUE_AUTHOR=R0W4N GATE_SENDER=R0w4n run_gate allow

scenario="rejected: event status is not a planned status (Done)"
GATE_EVENT_STATUS_CATEGORY=completed run_gate deny
scenario="rejected: event status is not a planned status (In progress)"
GATE_EVENT_STATUS_CATEGORY=started run_gate deny

scenario="rejected: previous status was not Backlog (created in Todo)"
GATE_EVENT_STATUS_FROM_CATEGORY=planned run_gate deny
scenario="rejected: first status assignment (from = none) is not a Backlog move"
GATE_EVENT_STATUS_FROM_CATEGORY= run_gate deny

# GitHub automatically moves an issue from Backlog to Todo when a person is
# assigned, with the assigner as the event sender. The timeline correlation is
# the only available distinction, so it is fail-closed.
scenario="rejected: status change coincided with an assignment (automatic transition)"
GATE_ASSIGNMENT_TRIGGERED=true run_gate deny

scenario="rejected: transition could not be verified as intentional (missing timeline evidence)"
GATE_ASSIGNMENT_TRIGGERED= run_gate deny

# Revalidation: the live status must still be Todo when the decision is made.
scenario="rejected: live issue status is no longer Todo (stale or redelivered event)"
GATE_ISSUE_STATUS_CATEGORY=backlog run_gate deny
scenario="rejected: live issue status is In progress; the event is stale"
GATE_ISSUE_STATUS_CATEGORY=started run_gate deny
scenario="rejected: live issue status is Done"
GATE_ISSUE_STATUS_CATEGORY=completed run_gate deny
scenario="rejected: live issue status is unknown (status feature unavailable)"
GATE_ISSUE_STATUS_CATEGORY= run_gate deny

# --- Manual dispatch recovery ---------------------------------------------------
scenario="allowed: manual dispatch recovery with the issue still in Todo"
GATE_TRIGGER=dispatch run_gate allow

scenario="allowed: manual dispatch recovery of an interrupted In progress run"
GATE_TRIGGER=dispatch GATE_ISSUE_STATUS_CATEGORY=started run_gate allow

scenario="rejected: manual dispatch from Backlog was never deliberately submitted"
GATE_TRIGGER=dispatch GATE_ISSUE_STATUS_CATEGORY=backlog run_gate deny

scenario="rejected: manual dispatch with an unknown issue status"
GATE_TRIGGER=dispatch GATE_ISSUE_STATUS_CATEGORY= run_gate deny

scenario="rejected: dispatch by another user"
GATE_TRIGGER=dispatch GATE_SENDER=someone-else run_gate deny

scenario="allowed: verified checkpoint resume dispatched by the approved automation"
GATE_TRIGGER=dispatch GATE_ISSUE_STATUS_CATEGORY=started GATE_SENDER='github-actions[bot]' \
  GATE_TRUSTED_RESUME=true GATE_AUTOMATION_ACTOR='github-actions[bot]' run_gate allow

scenario="allowed: verified checkpoint resume is not stranded by a Backlog status"
GATE_TRIGGER=dispatch GATE_ISSUE_STATUS_CATEGORY=backlog GATE_SENDER='github-actions[bot]' \
  GATE_TRUSTED_RESUME=true GATE_AUTOMATION_ACTOR='github-actions[bot]' run_gate allow

scenario="rejected: trusted-resume claim from an unapproved actor"
GATE_TRIGGER=dispatch GATE_SENDER=someone-else \
  GATE_TRUSTED_RESUME=true GATE_AUTOMATION_ACTOR='github-actions[bot]' run_gate deny

scenario="rejected: trusted resume is not accepted for a non-dispatch trigger"
GATE_SENDER='github-actions[bot]' GATE_TRUSTED_RESUME=true \
  GATE_AUTOMATION_ACTOR='github-actions[bot]' run_gate deny

# --- Trusted admission dispatch (Central self-maintenance, #237) ----------------
scenario="allowed: admitted dispatch by the automation with a verified claim"
GATE_TRIGGER=dispatch GATE_ISSUE_STATUS_CATEGORY=backlog GATE_SENDER='github-actions[bot]' \
  GATE_ADMISSION_VERIFIED=true GATE_AUTOMATION_ACTOR='github-actions[bot]' \
  GATE_HAS_AI_LABEL=true run_gate allow

scenario="rejected: admitted dispatch without the live ai-task label"
GATE_TRIGGER=dispatch GATE_SENDER='github-actions[bot]' \
  GATE_ADMISSION_VERIFIED=true GATE_AUTOMATION_ACTOR='github-actions[bot]' \
  GATE_HAS_AI_LABEL=false run_gate deny

scenario="rejected: admission claim from an unapproved actor"
GATE_TRIGGER=dispatch GATE_SENDER=someone-else \
  GATE_ADMISSION_VERIFIED=true GATE_AUTOMATION_ACTOR='github-actions[bot]' \
  GATE_HAS_AI_LABEL=true run_gate deny

scenario="rejected: admission is not accepted for a non-dispatch trigger"
GATE_TRIGGER=labeled GATE_EVENT_LABEL=ai-task GATE_SENDER='github-actions[bot]' \
  GATE_ADMISSION_VERIFIED=true GATE_AUTOMATION_ACTOR='github-actions[bot]' \
  GATE_HAS_AI_LABEL=true run_gate deny

scenario="allowed: admitted dispatch for a bot-authored issue"
GATE_TRIGGER=dispatch GATE_ISSUE_AUTHOR='github-actions[bot]' \
  GATE_SENDER='github-actions[bot]' GATE_ADMISSION_VERIFIED=true \
  GATE_AUTOMATION_ACTOR='github-actions[bot]' GATE_HAS_AI_LABEL=true run_gate allow

scenario="rejected: bot-authored issue without admission"
GATE_TRIGGER=dispatch GATE_ISSUE_AUTHOR='github-actions[bot]' GATE_SENDER=r0w4n run_gate deny

# Label-based implementation: verify the event and current label independently.
scenario="allowed: authorised user adds ai-task label"
GATE_TRIGGER=labeled GATE_EVENT_LABEL=ai-task GATE_HAS_AI_LABEL=true run_gate allow
scenario="rejected: different label event"
GATE_TRIGGER=labeled GATE_EVENT_LABEL=other GATE_HAS_AI_LABEL=true run_gate deny
scenario="rejected: label removed before authorisation"
GATE_TRIGGER=labeled GATE_EVENT_LABEL=ai-task GATE_HAS_AI_LABEL=false run_gate deny
scenario="rejected: label trigger from another user"
GATE_TRIGGER=labeled GATE_EVENT_LABEL=ai-task GATE_HAS_AI_LABEL=true GATE_SENDER=someone-else run_gate deny

scenario="configuration error surfaces as failure (rc=1)"
if env -u GATE_REQUIRED_AUTHOR bash "$gate" >/dev/null 2>&1; then
  fail=$((fail + 1))
  echo "FAIL: $scenario (expected nonzero exit)"
else
  pass=$((pass + 1))
  echo "PASS: $scenario"
fi

scenario="configuration error: unknown trigger kind (rc=1)"
if GATE_TRIGGER=unknown bash "$gate" >/dev/null 2>&1; then
  fail=$((fail + 1))
  echo "FAIL: $scenario (expected nonzero exit)"
else
  pass=$((pass + 1))
  echo "PASS: $scenario"
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
