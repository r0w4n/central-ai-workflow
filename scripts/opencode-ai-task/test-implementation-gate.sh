#!/usr/bin/env bash
#
# Behavioural tests for implementation-gate.sh and set-issue-status.sh:
# live-issue revalidation, assignment-timeline correlation and lifecycle
# status updates, exercised against GitHub-shaped REST payloads through a
# deterministic gh stub.
#
# Regression model: an implementation starts only on an explicit Backlog ->
# Todo move by the authorised user; assigning a person moves an issue from
# Backlog to Todo automatically and must never start an agent.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fixtures="$here/fixtures/implementation"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

mkdir -p "$tmp/bin" "$fixtures"

# --- GitHub-shaped fixtures -----------------------------------------------------
ISSUE_TODO='{"number":17,"state":"open","title":"ai: Improve the metronome",
  "body":"Implement the metronome polish.","user":{"login":"r0w4n","type":"User"},
  "status":{"id":3,"name":"Todo","category":"planned"}}'
ISSUE_BACKLOG="$(jq '.status = {"id":2,"name":"Backlog","category":"backlog"}' <<<"$ISSUE_TODO")"
ISSUE_IN_PROGRESS="$(jq '.status = {"id":4,"name":"In progress","category":"started"}' <<<"$ISSUE_TODO")"
ISSUE_DONE="$(jq '.status = {"id":5,"name":"Done","category":"completed"}' <<<"$ISSUE_TODO")"

cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
apply() { # \$1 = response text
  if [ -n "\${jq_expr}" ]; then printf '%s' "\$1" | jq -r "\${jq_expr}"; else printf '%s' "\$1"; fi
}
case "\$*" in
  *-X\ PATCH*"issues/"*"") apply "\$(cat "\$GH_PATCH_LOG_TARGET" 2>/dev/null || echo '{}')"; cat "\$GH_PATCH_BODY_FILE" >>"\$GH_PATCH_LOG_TARGET" 2>/dev/null; echo '{"number":17}' >>"\$GH_PATCH_LOG_TARGET" ;;
  *issues/17/events*) apply "\$(cat "\$GH_TIMELINE_FILE")" ;;
  *"issues/17"*)
    if [ -n "\${GH_TRANSIENT_FLAG:-}" ] && [ -f "\${GH_TRANSIENT_FLAG}" ]; then
      rm -f "\${GH_TRANSIENT_FLAG}"
      echo 'HTTP 503' >&2
      exit 1
    fi
    if [ -f "\$GH_ISSUE_FILE" ]; then apply "\$(cat "\$GH_ISSUE_FILE")"; else echo 'HTTP 404' >&2; exit 1; fi
    ;;
  *"issues/999"*) echo 'HTTP 404' >&2; exit 1 ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example
export GH_ISSUE_FILE="$tmp/issue.json" GH_TIMELINE_FILE="$tmp/timeline.json"
export GH_PATCH_LOG_TARGET="$tmp/patch-log.jsonl"
: >"$GH_PATCH_LOG_TARGET"

set_issue() { printf '%s' "$1" >"$GH_ISSUE_FILE"; }
set_timeline() { printf '%s\n' "$1" >"$GH_TIMELINE_FILE"; }

# Timestamps: the "status change" happened at epoch 1,000,000,000.
CHANGED_AT="2011-09-09T01:46:40Z"
ASSIGNED_AT_SAME="2011-09-09T01:46:40Z"
ASSIGNED_AT_EARLIER="2011-09-09T01:45:00Z"

run_gate() { # $@ = env overrides (applied after the defaults, so they win)
  env \
    ISSUE_NUMBER=17 \
    TRIGGER="${GATE_TRIGGER_DEFAULT:-status_changed}" \
    EVENT_STATUS_CATEGORY="${EVENT_STATUS_DEFAULT:-planned}" \
    EVENT_STATUS_FROM_CATEGORY="${EVENT_STATUS_FROM_DEFAULT:-backlog}" \
    EVENT_ISSUE_UPDATED_AT="${CHANGED_AT}" \
    AUTHORISED_USER=r0w4n GATE_SENDER=r0w4n \
    "$@" \
    bash "$here/implementation-gate.sh"
}

# --- Deliberate Backlog -> Todo move ---------------------------------------------
set_issue "$ISSUE_TODO"
set_timeline '[{"event":"labeled","created_at":"2000-01-01T00:00:00Z","actor":{"login":"r0w4n"}}]'
OUT="$(run_gate)"
check "an explicit Backlog -> Todo move by the authorised user is authorised" \
  "grep -q '^proceed=true' <<<\"\$OUT\""
check "the decision records that no assignment caused the transition" \
  "grep -q '^assignment_triggered=false$' <<<\"\$OUT\""

# --- Transient read failure is retried, not reported as a failure ----------------
set_issue "$ISSUE_TODO"
set_timeline '[{"event":"labeled","created_at":"2000-01-01T00:00:00Z","actor":{"login":"r0w4n"}}]'
touch "$tmp/transient"
OUT="$(GH_TRANSIENT_FLAG="$tmp/transient" run_gate)"
check "a transient GitHub read failure is retried" "grep -q '^proceed=true' <<<\"\$OUT\""
[ ! -e "$tmp/transient" ] && ok "the retry consumed the transient failure" \
  || ko "the retry consumed the transient failure"

# --- Automatic assignment transition (GitHub moves Backlog -> Todo) --------------
set_timeline "[{\"event\":\"assigned\",\"created_at\":\"${ASSIGNED_AT_SAME}\",\"assigner\":{\"login\":\"r0w4n\"},\"assignee\":{\"login\":\"someone\"}}]"
OUT="$(run_gate)"
check "an assignment-driven automatic Backlog -> Todo transition is refused" \
  "grep -q '^proceed=false' <<<\"\$OUT\""
check "the refusal names the assignment correlation" \
  "grep -q 'coincided with an assignment' <<<\"\$OUT\""
check "the decision records assignment_triggered=true" \
  "grep -q '^assignment_triggered=true$' <<<\"\$OUT\""

# An old assignment (well before the move) does not block a deliberate move.
set_timeline "[{\"event\":\"assigned\",\"created_at\":\"${ASSIGNED_AT_EARLIER}\",\"assigner\":{\"login\":\"r0w4n\"},\"assignee\":{\"login\":\"someone\"}}]"
OUT="$(run_gate)"
check "an old assignment does not block a later deliberate Backlog -> Todo move" \
  "grep -q '^proceed=true' <<<\"\$OUT\""

# --- Live revalidation -----------------------------------------------------------
set_issue "$ISSUE_BACKLOG"
set_timeline '[{"event":"labeled","created_at":"2000-01-01T00:00:00Z","actor":{"login":"r0w4n"}}]'
OUT="$(run_gate)"
check "a stale event whose live status moved back to Backlog is refused" \
  "grep -q 'live issue status' <<<\"\$OUT\" && grep -q '^proceed=false' <<<\"\$OUT\""
set_issue "$ISSUE_DONE"
OUT="$(run_gate)"
check "a stale event for a Done issue is refused" "grep -q '^proceed=false' <<<\"\$OUT\""
set_issue "$ISSUE_IN_PROGRESS"
OUT="$(run_gate)"
check "a stale event for an In progress issue is refused (status moved on)" \
  "grep -q '^proceed=false' <<<\"\$OUT\""
set_issue "$ISSUE_TODO"

# --- Trigger-shape refusals ------------------------------------------------------
OUT="$(run_gate EVENT_STATUS_CATEGORY=started)"
check "a move into In progress never starts an agent" "grep -q '^proceed=false' <<<\"\$OUT\""
OUT="$(run_gate EVENT_STATUS_FROM_CATEGORY=planned)"
check "a move between non-Backlog statuses never starts an agent" "grep -q '^proceed=false' <<<\"\$OUT\""
OUT="$(run_gate EVENT_STATUS_FROM_CATEGORY=)"
check "a first status assignment (from = none) never starts an agent" "grep -q '^proceed=false' <<<\"\$OUT\""

# --- Authorisation and provenance ------------------------------------------------
set_issue "$(jq '.user.login = "someone-else"' <<<"$ISSUE_TODO")"
OUT="$(run_gate)"
check "an issue authored by someone else is refused" "grep -q 'issue author' <<<\"\$OUT\""
set_issue "$(jq '.user.login = "r0w4n"' <<<"$ISSUE_TODO")"
OUT="$(run_gate GATE_SENDER=mallory)"
check "a trigger by another user is refused" "grep -q \"triggered by 'mallory'\" <<<\"\$OUT\""
set_issue "$(jq '.state = "closed"' <<<"$ISSUE_TODO")"
OUT="$(run_gate)"
check "a closed issue is refused" "grep -q 'issue is closed' <<<\"\$OUT\""
set_issue "$(jq '.body = ""' <<<"$ISSUE_TODO" | jq '.state = "open"')"
OUT="$(run_gate)"
check "an empty issue description is refused" "grep -q 'description is empty' <<<\"\$OUT\""
set_issue "$ISSUE_TODO"

# --- Manual dispatch recovery ----------------------------------------------------
OUT="$(run_gate TRIGGER=dispatch)"
check "manual dispatch recovery with the issue in Todo is authorised" \
  "grep -q '^proceed=true' <<<\"\$OUT\""
set_issue "$ISSUE_IN_PROGRESS"
OUT="$(run_gate TRIGGER=dispatch)"
check "manual dispatch recovery of an interrupted In progress run is authorised" \
  "grep -q '^proceed=true' <<<\"\$OUT\""

# Production uses a GitHub Actions token for dispatch, not the publisher App.
OUT="$(run_gate TRIGGER=dispatch GATE_SENDER='github-actions[bot]' TRUSTED_RESUME=true AUTOMATION_ACTOR='github-actions[bot]')"
check "verified bot checkpoint continuation passes live issue gate" "grep -q '^proceed=true' <<<\"\$OUT\""
OUT="$(run_gate TRIGGER=dispatch GATE_SENDER='github-actions[bot]' TRUSTED_RESUME=false AUTOMATION_ACTOR='github-actions[bot]')"
check "bot cannot start a fresh implementation" "grep -q '^proceed=false' <<<\"\$OUT\""
OUT="$(run_gate TRIGGER=dispatch GATE_SENDER='central-ai-publisher[bot]' TRUSTED_RESUME=true AUTOMATION_ACTOR='github-actions[bot]')"
check "publisher identity cannot authorise a continuation dispatch" "grep -q '^proceed=false' <<<\"\$OUT\""

set_issue "$ISSUE_BACKLOG"
OUT="$(run_gate TRIGGER=dispatch)"
check "manual dispatch from Backlog is refused" "grep -q 'dispatch recovery requires' <<<\"\$OUT\""
set_issue "$ISSUE_TODO"

# --- API failures are explicit, never decisions ----------------------------------
set_timeline '[{"event":"labeled","created_at":"2000-01-01T00:00:00Z","actor":{"login":"r0w4n"}}]'
rm "$GH_ISSUE_FILE"
if OUT="$(run_gate 2>"$tmp/err.txt")"; then
  ko "a live-issue API failure aborts the gate"
else
  ok "a live-issue API failure aborts the gate"
fi
check "the live-issue failure names the endpoint" \
  "grep -q 'GET /repos/r0w4n/example/issues/17' '$tmp/err.txt' && grep -q '::error::' '$tmp/err.txt'"
set_issue "$ISSUE_TODO"
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
case "\$*" in
  *"issues/17/events"*) echo 'HTTP 500' >&2; exit 1 ;;
  *"issues/17"*) jq -r . "\$GH_ISSUE_FILE" ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
if OUT="$(run_gate 2>"$tmp/err.txt")"; then
  ko "a timeline API failure aborts the gate instead of allowing"
else
  ok "a timeline API failure aborts the gate instead of allowing"
fi
check "the timeline failure names the endpoint" \
  "grep -q 'issues/17/events' '$tmp/err.txt' && grep -q '::error::' '$tmp/err.txt'"

# --- set-issue-status.sh ----------------------------------------------------------
: >"$GH_PATCH_LOG_TARGET"
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
for arg in "\$@"; do
  case "\$arg" in
    status=*) printf '%s\n' "\${arg#status=}" >>"\$GH_PATCH_LOG_TARGET" ;;
  esac
done
case "\$*" in
  *issues/17*) jq -r . "\$GH_ISSUE_FILE" ;;
  *"issues/999"*) echo 'HTTP 403' >&2; exit 1 ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(ISSUE_NUMBER=17 STATUS="In progress" bash "$here/set-issue-status.sh")"
check "the accepted implementation moves the issue to In progress" \
  "grep -q '^In progress$' '$GH_PATCH_LOG_TARGET' && grep -q '^issue_status=In progress$' <<<\"\$OUT\""
if ISSUE_NUMBER=999 STATUS="In progress" bash "$here/set-issue-status.sh" >"$tmp/out" 2>"$tmp/err"; then
  ok "a lifecycle status failure is a warning, never an authorisation failure"
else
  ko "a lifecycle status failure is a warning, never an authorisation failure"
fi
check "the status failure explains the missing scope" \
  "grep -q 'issues: write' '$tmp/err'"
if ISSUE_NUMBER=17 STATUS="Approved" bash "$here/set-issue-status.sh" >/dev/null 2>&1; then
  ko "an invalid status name is rejected"
else
  ok "an invalid status name is rejected"
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
