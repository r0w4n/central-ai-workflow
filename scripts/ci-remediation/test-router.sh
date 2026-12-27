#!/usr/bin/env bash
#
# Behavioural tests for the Central CI remediation router
# (scripts/ci-remediation/router.sh). The real production script runs against
# a deterministic gh stub with realistic GitHub event payloads and API
# responses, covering dispatch, skips, rejections, quiescence and explicit
# API-error diagnostics.
#
# "Duplicate events do not start competing agents" is covered by the
# consumer's serialising concurrency group and by Central's in-progress
# episode deduplication (scripts/opencode-ai-task/test-remediation.sh).

set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCRIPT="$root/scripts/ci-remediation/router.sh"

pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# --- The production script is exercised directly ------------------------------
bash -n "$SCRIPT" || { echo "FAIL: router script has a syntax error"; exit 1; }
ok "router script parses"

# --- Fixtures -------------------------------------------------------------------
# Neutral same-repository AI pull request (ai/issue-37 by the automation App,
# carrying the generated-PR provenance marker that is part of the shared
# ownership predicate).
SHA=9982c96715bbdab465355600d050ddb73c68c2ce
NEW_SHA=1111111111111111111111111111111111111111
PR48="$(cat <<EOF
{"number":48,"state":"open","user":{"login":"central-ai-publisher[bot]"},"body":"<!-- central-ai-generated-pr -->","labels":[],"assignees":[],"base":{"ref":"main"},"head":{"ref":"ai/issue-37","sha":"${SHA}","repo":{"full_name":"r0w4n/example"}}}
EOF
)"
PR48_HUMAN="$(jq -c '.user.login = "r0w4n"' <<<"$PR48")"
PR48_FORK="$(jq -c '.head.repo.full_name = "mallory/fork"' <<<"$PR48")"
PR48_MOVED="$(jq -c --arg s "$NEW_SHA" '.head.sha = $s' <<<"$PR48")"
CHECKS_FAILED='{"total_count":2,"check_runs":[{"id":1,"name":"Quality assurance","status":"completed","conclusion":"failure","details_url":"https://example.invalid/1"},{"id":2,"name":"CodeQL static security analysis","status":"completed","conclusion":"success","details_url":""}]}'
CHECKS_GREEN='{"total_count":2,"check_runs":[{"id":1,"name":"Quality assurance","status":"completed","conclusion":"success","details_url":""},{"id":2,"name":"CodeQL static security analysis","status":"completed","conclusion":"success","details_url":""}]}'
CHECKS_PENDING='{"total_count":2,"check_runs":[{"id":1,"name":"Quality assurance","status":"completed","conclusion":"failure","details_url":""},{"id":2,"name":"Performance regression checks","status":"in_progress","conclusion":null,"details_url":""}]}'
CHECKS_MIXED='{"total_count":2,"check_runs":[{"id":21,"name":"Unit tests","status":"completed","conclusion":"failure","details_url":"https://github.com/r0w4n/example/actions/runs/900/job/21"},{"id":22,"name":"Browser correctness","status":"completed","conclusion":"cancelled","details_url":"https://github.com/r0w4n/example/actions/runs/901/job/22"}]}'
CHECKS_TWO_CANCELLED='{"total_count":3,"check_runs":[{"id":11,"name":"Browser correctness and accessibility","status":"completed","conclusion":"failure","details_url":"https://github.com/r0w4n/example/actions/runs/778/job/11"},{"id":12,"name":"Browser correctness","status":"completed","conclusion":"cancelled","details_url":"https://github.com/r0w4n/example/actions/runs/778/job/12"},{"id":13,"name":"Accessibility","status":"completed","conclusion":"cancelled","details_url":"https://github.com/r0w4n/example/actions/runs/778/job/13"}]}'
CHECKS_ACTION_REQUIRED='{"total_count":1,"check_runs":[{"id":31,"name":"Deploy approval","status":"completed","conclusion":"action_required","details_url":"https://github.com/r0w4n/example/actions/runs/902/job/31"}]}'
CHECKS_EXTERNAL_CANCELLED='{"total_count":1,"check_runs":[{"id":41,"name":"External scanner","status":"completed","conclusion":"cancelled","details_url":"https://example.invalid/scanner"}]}'
CHECKS_INTERRUPTED='{"total_count":2,"check_runs":[{"id":11,"name":"Browser correctness and accessibility","status":"completed","conclusion":"failure","details_url":"https://github.com/r0w4n/example/actions/runs/778/job/11"},{"id":12,"name":"Browser correctness","status":"completed","conclusion":"cancelled","details_url":"https://github.com/r0w4n/example/actions/runs/778/job/12"}]}'
CHECKS_RATE_LIMITED='{"total_count":1,"check_runs":[{"id":9,"name":"CodeQL static security analysis","status":"completed","conclusion":"failure","details_url":"https://github.com/r0w4n/example/actions/runs/777/job/9","output":{"title":"API rate limit exceeded","summary":"API rate limit exceeded for installation"}}]}'
DISPATCH_BODY_FILE="$tmp/dispatch-body.json"
RERUN_LOG="$tmp/rerun-calls.log"
CALL_LOG="$tmp/gh-calls.log"
run_fixture() { # $1 = attempt; the run must belong to the exact head
  printf '{"run_attempt":%s,"status":"completed","head_sha":"%s","repository":{"full_name":"r0w4n/example"},"head_repository":{"full_name":"r0w4n/example"}}' "$1" "$SHA"
}
GREEN_OUTPUT="$tmp/green-output"
export DISPATCH_BODY_FILE CALL_LOG RERUN_LOG

# --- gh stub --------------------------------------------------------------------
# Emulates 'gh api [--paginate] <url> -f k=v ... --jq <expr>' by applying the
# given jq expression to the fixture response of the matched URL. Fixtures
# are passed through the environment so the stub script itself stays static.
make_stub() { # $1 = commit-associated PR JSON array, $2 = pulls/48 JSON, $3 = check-runs response (JSON or "FAIL")
  ROUTER_COMMIT_PULLS_FIXTURE="$1"
  ROUTER_PR_FIXTURE="$2"
  ROUTER_CHECKS_FIXTURE="$3"
  export ROUTER_COMMIT_PULLS_FIXTURE ROUTER_PR_FIXTURE ROUTER_CHECKS_FIXTURE
  cat >"$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALL_LOG"
jq_expr=""
prev=""
for arg in "$@"; do
  [ "${prev}" = "--jq" ] && jq_expr="${arg}"
  prev="${arg}"
done
respond() { # $1 = response text, $2 = jq expr (may be empty)
  if [ -n "${2:-}" ]; then printf '%s' "$1" | jq -r "$2"; else printf '%s' "$1"; fi
}
case "$*" in
  *"actions/workflows/opencode-ai-task.yml/dispatches"*)
    cat >"$DISPATCH_BODY_FILE"
    ;;
  *"actions/jobs/"*"/rerun"* | *"actions/runs/"*"/rerun"*)
    [ "${ROUTER_RERUN_FAIL:-0}" = 1 ] && exit 1
    printf '%s\n' "$*" >>"$RERUN_LOG"
    ;;
  *"actions/jobs/"*)
    job_fixture="${ROUTER_JOB_FIXTURE:-}"
    [ -n "${job_fixture}" ] || job_fixture='{"run_id":0,"head_sha":""}'
    respond "${job_fixture}" "${jq_expr:-}"
    ;;
  *"actions/runs/"*)
    respond "${ROUTER_RUN_FIXTURE}" "${jq_expr:-}"
    ;;
  *"check-runs"*)
    if [ "${ROUTER_CHECKS_FIXTURE}" = "FAIL" ]; then
      echo 'HTTP 403: checks scope missing' >&2
      exit 1
    fi
    respond "${ROUTER_CHECKS_FIXTURE}" "${jq_expr:-}"
    ;;
  *"repos/r0w4n/example/pulls/48"*)
    # The pulls projection supplies the PR's labels and assignees for the
    # hold check within the job's pull-requests: read scope.
    respond "${ROUTER_PR_FIXTURE}" "${jq_expr:-}"
    ;;
  *"repos/r0w4n/example/issues/"*)
    if [ "${ROUTER_ISSUE_READ_FAIL:-0}" = 1 ]; then
      echo 'HTTP 503: issue read failed' >&2
      exit 1
    fi
    issue_fixture="${ROUTER_ISSUE_FIXTURE:-}"
    [ -n "${issue_fixture}" ] || issue_fixture='{"labels":[],"assignees":[]}'
    respond "${issue_fixture}" "${jq_expr:-}"
    ;;
  *"repos/r0w4n/example/commits/"*"/pulls"*)
    respond "${ROUTER_COMMIT_PULLS_FIXTURE}" "${jq_expr:-}"
    ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
STUB
  chmod +x "$tmp/bin/gh"
}

run_router() { # extra env assignments as arguments (later values win)
  : >"$GREEN_OUTPUT"
  env \
    REPOSITORY=r0w4n/example \
    AUTOMATION_PR_AUTHOR='central-ai-publisher[bot]' \
    APPROVED_BASE_BRANCH=main \
    AI_TASK_WORKFLOW=opencode-ai-task.yml \
    REMEDIATION_MAX_ATTEMPTS=3 \
    GITHUB_OUTPUT="$GREEN_OUTPUT" \
    DRY_RUN= \
    QUIESCE_TIMEOUT_SECONDS="${QUIESCE_TIMEOUT_SECONDS:-0}" \
    QUIESCE_POLL_SECONDS="${QUIESCE_POLL_SECONDS:-60}" \
    "$@" \
    PATH="$tmp/bin:$PATH" \
    bash "$SCRIPT"
}

expect_no_dispatch() {
  [ ! -s "$DISPATCH_BODY_FILE" ] || ko "unexpected dispatch body: $(cat "$DISPATCH_BODY_FILE")"
  ! grep -q 'dispatches' "$CALL_LOG" 2>/dev/null
}

mkdir -p "$tmp/bin"

# --- 1. Failed check on an authorised AI PR dispatches remediation --------------
make_stub "[${PR48}]" "$PR48" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" \
  TRIGGER_RUN_ID=46150276705 \
  REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a failed check dispatches remediation without a comment" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""
check "the failing check is named in the log" "grep -q 'Quality assurance' <<<\"\$OUT\""
check "the dispatch targets the caller workflow" "grep -q 'actions/workflows/opencode-ai-task.yml/dispatches' '$CALL_LOG'"
DISPATCH_MODE="$(jq -r '.inputs.task_mode' "$DISPATCH_BODY_FILE")"
check "the dispatch runs in remediation mode on the approved base" \
  "[ \"\$(jq -r '.ref' '$DISPATCH_BODY_FILE')\" = main ] && [ \"\$DISPATCH_MODE\" = remediation ]"
check "the dispatch carries the PR number" "[ \"\$(jq -r '.inputs.pr_number' '$DISPATCH_BODY_FILE')\" = 48 ]"
check "the dispatch carries the checks-failed event" \
  "[ \"\$(jq -r '.inputs.remediation_event' '$DISPATCH_BODY_FILE')\" = checks-failed ]"
check "the dispatch carries the attempt limit" \
  "[ \"\$(jq -r '.inputs.remediation_max_attempts' '$DISPATCH_BODY_FILE')\" = 3 ]"
check "the triggering run id is forwarded through remediation_run_id" \
  "[ \"\$(jq -r '.inputs.remediation_run_id' '$DISPATCH_BODY_FILE')\" = 46150276705 ]"
check "the dispatch is not a dry run" "[ \"\$(jq -r '.inputs.dry_run' '$DISPATCH_BODY_FILE')\" = false ]"
check "a failed check cannot queue green episode closure" "[ ! -s '$GREEN_OUTPUT' ]"
check "no PR comment is posted" "! grep -q 'issues/48/comments' '$CALL_LOG'"

# --- 1b. A rate-limit check failure is re-driven, never revised -----------------
make_stub "[${PR48}]" "$PR48" "$CHECKS_RATE_LIMITED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 1)"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" \
  TRIGGER_RUN_ID=46150276705 \
  REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a rate-limited required check re-runs the failed jobs" \
  "grep -q 'actions/runs/777/rerun-failed-jobs' '$RERUN_LOG'"
check "the re-drive is reported as infrastructure work" \
  "grep -q 'rate-limit infrastructure failures' <<<\"\$OUT\""
check "a rate-limited check requests no code revision" \
  "! grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"
expect_no_dispatch && ok "a rate-limited check dispatches no remediation" || ko "a rate-limited check dispatches no remediation"

# --- 1c. A cancelled prerequisite behind a failed aggregate is re-driven ------
make_stub "[${PR48}]" "$PR48" "$CHECKS_INTERRUPTED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 1)"
export ROUTER_JOB_FIXTURE='{"run_id":778,"head_sha":"'"$SHA"'","status":"completed","conclusion":"cancelled"}'
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" \
  TRIGGER_RUN_ID=46150276705 \
  REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a cancelled prerequisite re-runs that job, not successful siblings" \
  "grep -q 'actions/jobs/12/rerun' '$RERUN_LOG' && ! grep -q 'actions/runs/778/rerun' '$RERUN_LOG'"
check "the interrupted re-drive is reported as infrastructure" \
  "grep -q 'Interrupted checks' <<<\"\$OUT\""
check "an interrupted prerequisite requests no code revision" \
  "! grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"
expect_no_dispatch && ok "an interrupted prerequisite dispatches no remediation" || ko "an interrupted prerequisite dispatches no remediation"

# A job id is a hint like the run id: a job that does not belong to the
# verified run/head is refused.
export ROUTER_JOB_FIXTURE='{"run_id":999,"head_sha":"'"$SHA"'","status":"completed","conclusion":"cancelled"}'
make_stub "[${PR48}]" "$PR48" "$CHECKS_INTERRUPTED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 1)"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a foreign job is refused" "grep -q 'does not belong to verified run' <<<\"\$OUT\""
check "a foreign job is never re-run" "[ ! -s '$RERUN_LOG' ]"

# One attempt read bounds the pass to one job rerun.
export ROUTER_JOB_FIXTURE='{"run_id":778,"head_sha":"'"$SHA"'","status":"completed","conclusion":"cancelled"}'
make_stub "[${PR48}]" "$PR48" "$CHECKS_TWO_CANCELLED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
if [ "$(grep -c 'actions/jobs/' "$RERUN_LOG")" -eq 1 ]; then
  ok "two cancelled jobs issue exactly one rerun"
else
  ko "two cancelled jobs issue exactly one rerun"
fi

# Restore the rate-limit fixture for the bounded re-drive sequence below.
make_stub "[${PR48}]" "$PR48" "$CHECKS_RATE_LIMITED"
# After the budget resets, a later event for the same run re-drives it again,
# still bounded by the attempt limit and still without a code revision.
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 2)"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" \
  TRIGGER_RUN_ID=46150276705 \
  REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a later event after the first re-drive re-runs the failed jobs again" \
  "grep -q 'actions/runs/777/rerun-failed-jobs' '$RERUN_LOG'"
check "the second bounded re-drive still requests no code revision" \
  "! grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"

rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 3)"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" \
  TRIGGER_RUN_ID=46150276705 \
  REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "an exhausted re-drive is reported instead of looping" \
  "grep -q 're-drive is deferred' <<<\"\$OUT\""
check "an exhausted re-drive still requests no code revision" \
  "! grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"
check "an exhausted re-drive re-runs nothing" "[ ! -s '$RERUN_LOG' ]"
# --- 1d. Non-preemptive, bounded infrastructure handling ----------------------
export ROUTER_JOB_FIXTURE='{"run_id":901,"head_sha":"'"$SHA"'","status":"completed","conclusion":"cancelled"}'
make_stub "[${PR48}]" "$PR48" "$CHECKS_MIXED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 1)"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "an interrupted prerequisite does not suppress a deterministic failure" \
  "[ -s '$DISPATCH_BODY_FILE' ]"
check "the interrupted run is still re-driven" \
  "grep -q 'actions/jobs/22/rerun' '$RERUN_LOG'"
check "the deterministic run is not re-run" \
  "! grep -q 'actions/runs/900/rerun' '$RERUN_LOG'"

make_stub "[${PR48}]" "$PR48" "$CHECKS_INTERRUPTED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 3)"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "an interrupted run at the attempt cap is deferred with a named failure" \
  "grep -q 're-drive is deferred' <<<\"\$OUT\""
check "an interrupted run at the cap re-runs nothing" "[ ! -s '$RERUN_LOG' ]"
# The rerun budget is spent: the failure is no longer explained by a rerun,
# so it falls through as code evidence instead of silently stranding.
check "an interrupted run at the cap falls through as code evidence" \
  "grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"

rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RERUN_FAIL=1 ROUTER_RUN_FIXTURE="$(run_fixture 1)"
export ROUTER_JOB_FIXTURE='{"run_id":778,"head_sha":"'"$SHA"'","status":"completed","conclusion":"cancelled"}'
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a rejected rerun defers without a retry storm" \
  "grep -q 'retries once' <<<\"\$OUT\""
# Without a durable reservation the alternative to a silent strand is an
# explicit fall-through to ordinary failure handling; the deferral is visible.
check "a rejected rerun falls through to ordinary failure handling" \
  "grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"
unset ROUTER_RERUN_FAIL

rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE='{"run_attempt":1,"status":"completed","head_sha":"'"$NEW_SHA"'","repository":{"full_name":"r0w4n/example"},"head_repository":{"full_name":"r0w4n/example"}}'
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "a run of another head is refused" \
  "grep -q 'not a completed run of this exact head' <<<\"\$OUT\""
check "a run of another head is never re-run" "[ ! -s '$RERUN_LOG' ]"

make_stub "[${PR48}]" "$PR48" "$CHECKS_ACTION_REQUIRED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
export ROUTER_RUN_FIXTURE="$(run_fixture 1)"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "an approval gate is reported" "grep -q 'awaiting approval or permission' <<<\"\$OUT\""
check "an approval gate is neither re-run nor remediated" \
  "[ ! -s '$RERUN_LOG' ] && ! grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"

make_stub "[${PR48}]" "$PR48" "$CHECKS_EXTERNAL_CANCELLED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG" "$RERUN_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=46150276705 REMEDIATION_RUN_ID=46150276705 \
  DRY_RUN= RUN_URL=https://example.invalid/router 2>&1)"
check "an unattributable interrupted check requests nothing" \
  "[ ! -s '$RERUN_LOG' ] && ! grep -q 'opencode-ai-task.yml/dispatches' '$CALL_LOG'"

unset ROUTER_RUN_FIXTURE

# --- 2. Green checks close the episode ------------------------------------------
make_stub "[${PR48}]" "$PR48" "$CHECKS_GREEN"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=success \
  TRIGGER_HEAD_BRANCH=ai/issue-37 \
  TRIGGER_HEAD_SHA="$SHA" \
  TRIGGER_RUN_ID=46150276636 \
  REMEDIATION_RUN_ID=46150276636 2>&1)"
check "green checks select the PR for the same-run closure job" \
  "grep -qx 'green_pr=48' '$GREEN_OUTPUT'"
expect_no_dispatch && ok "green checks do not dispatch a second workflow" || ko "green checks do not dispatch a second workflow"

OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=success \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" DRY_RUN=true 2>&1)"
check "dry run does not queue green episode closure" "[ ! -s '$GREEN_OUTPUT' ]"

# --- 3. Human-created PRs, forks and foreign branches stay excluded --------------
make_stub "[${PR48_HUMAN}]" "$PR48_HUMAN" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=success \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "a human-created PR is not remediated" "grep -q 'not an authorised AI pull request' <<<\"\$OUT\""
expect_no_dispatch && ok "a human-created PR triggers no dispatch" || ko "a human-created PR triggers no dispatch"
check "a human-created PR cannot queue green episode closure" "[ ! -s '$GREEN_OUTPUT' ]"

make_stub "[${PR48_FORK}]" "$PR48_FORK" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
expect_no_dispatch && ok "a forked PR head triggers no dispatch" || ko "a forked PR head triggers no dispatch"

make_stub "[${PR48}]" "$PR48" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=renovate/lockfile TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "a non-AI branch exits immediately" "grep -q 'not an AI task branch' <<<\"\$OUT\""
expect_no_dispatch && ok "a non-AI branch triggers no dispatch" || ko "a non-AI branch triggers no dispatch"

# --- 3b. Ownership marker and deliberate holds (#677) ----------------------------
# The generated-PR marker is part of the shared ownership predicate: an
# automation-authored ai/issue-<n> PR without it is not Central's work.
PR48_NOMARKER="$(jq -c '.body = "no provenance marker" | .labels = [] | .assignees = []' <<<"$PR48")"
make_stub "[${PR48_NOMARKER}]" "$PR48_NOMARKER" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "an automation PR without the generated marker is not remediated" \
  "grep -q 'not an authorised AI pull request' <<<\"\$OUT\""
expect_no_dispatch && ok "a missing generated marker triggers no dispatch" \
  || ko "a missing generated marker triggers no dispatch"

PR48_LEGACY_MARKER="$(jq -c '.body = "- Created automatically by OpenCode from issue #37." | .labels = [] | .assignees = []' <<<"$PR48")"
make_stub "[${PR48_LEGACY_MARKER}]" "$PR48_LEGACY_MARKER" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "the legacy provenance sentence still authorises remediation" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""

# An ai-no-merge label or an owner assignment on the PR or its linked issue
# must stop the dispatch exactly as it stops the recovery driver. The holds
# are read from the pulls projection (the job's token has no issues scope
# for the PR itself; the linked ai-task issue is read from the issues API).
PR48_HELD="$(jq -c '.body = "<!-- central-ai-generated-pr -->" | .labels = [{"name":"ai-no-merge"}] | .assignees = []' <<<"$PR48")"
make_stub "[${PR48_HELD}]" "$PR48_HELD" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "an ai-no-merge hold is reported" "grep -q 'is held' <<<\"\$OUT\""
expect_no_dispatch && ok "an ai-no-merge bot PR receives no event-path remediation dispatch" \
  || ko "an ai-no-merge bot PR receives no event-path remediation dispatch"

PR48_OWNER_ASSIGNED="$(jq -c '.body = "<!-- central-ai-generated-pr -->" | .labels = [] | .assignees = [{"login":"r0w4n"}]' <<<"$PR48")"
make_stub "[${PR48_OWNER_ASSIGNED}]" "$PR48_OWNER_ASSIGNED" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "an owner-assignment hold is reported" "grep -q 'is held' <<<\"\$OUT\""
expect_no_dispatch && ok "an owner-assigned bot PR receives no event-path remediation dispatch" \
  || ko "an owner-assigned bot PR receives no event-path remediation dispatch"

# A collaborator assignment is not an owner hold: remediation proceeds.
PR48_COLLABORATOR="$(jq -c '.body = "<!-- central-ai-generated-pr -->" | .labels = [] | .assignees = [{"login":"some-collaborator"}]' <<<"$PR48")"
make_stub "[${PR48_COLLABORATOR}]" "$PR48_COLLABORATOR" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "a non-owner assignment still dispatches remediation" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""

# The route job reads the linked ai-task issue with its issues: read scope,
# so a hold on the linked issue stops the event path exactly as it stops the
# recovery driver and the liveness projection (#677 review round 2).
PR48_CLEAN="$(jq -c '.body = "<!-- central-ai-generated-pr -->" | .labels = [] | .assignees = []' <<<"$PR48")"
make_stub "[${PR48_CLEAN}]" "$PR48_CLEAN" "$CHECKS_FAILED"
export ROUTER_ISSUE_FIXTURE='{"labels":[{"name":"ai-no-merge"}],"assignees":[]}'
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "a hold on the linked issue is reported" "grep -q 'is held' <<<\"\$OUT\""
expect_no_dispatch && ok "a linked-issue hold triggers no dispatch" \
  || ko "a linked-issue hold triggers no dispatch"
check "the linked issue hold read uses the issues API" "grep -q 'issues/37' '$CALL_LOG'"
unset ROUTER_ISSUE_FIXTURE

# An owner assignment on the linked issue is also a hold.
export ROUTER_ISSUE_FIXTURE='{"labels":[],"assignees":[{"login":"r0w4n"}]}'
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "an owner assignment on the linked issue is reported as a hold" \
  "grep -q 'is held' <<<\"\$OUT\""
expect_no_dispatch && ok "a linked-issue owner assignment triggers no dispatch" \
  || ko "a linked-issue owner assignment triggers no dispatch"
unset ROUTER_ISSUE_FIXTURE

# A linked issue number containing a zero still resolves (regression: the
# original capture ([1-9]+) rejected every issue number with a zero digit,
# silently skipping the linked-issue hold for those PRs).
PR48_ZERO_ISSUE="$(jq -c '.head.ref = "ai/issue-40"' <<<"$PR48_CLEAN")"
make_stub "[${PR48_ZERO_ISSUE}]" "$PR48_ZERO_ISSUE" "$CHECKS_FAILED"
export ROUTER_ISSUE_FIXTURE='{"labels":[{"name":"ai-no-merge"}],"assignees":[]}'
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-40 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "a zero-digit issue number resolves its linked issue for holds" \
  "grep -q 'issues/40' '$CALL_LOG'"
check "a hold on issue #40 is reported" "grep -q 'is held' <<<\"\$OUT\""
expect_no_dispatch && ok "a zero-digit linked-issue hold triggers no dispatch" \
  || ko "a zero-digit linked-issue hold triggers no dispatch"
unset ROUTER_ISSUE_FIXTURE

# A clean PR and a clean linked issue dispatch normally.
export ROUTER_ISSUE_FIXTURE='{"labels":[],"assignees":[]}'
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
check "a clean PR and linked issue still dispatch remediation" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""
unset ROUTER_ISSUE_FIXTURE

# An unreadable hold source fails closed: this event is skipped. The PR
# resolves normally (first pulls read), then the hold read fails.
cat >"$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALL_LOG"
jq_expr=""; prev=""
for arg in "$@"; do [ "$prev" = "--jq" ] && jq_expr="$arg"; prev="$arg"; done
respond() { if [ -n "${2:-}" ]; then printf '%s' "$1" | jq -r "$2"; else printf '%s' "$1"; fi; }
case "$*" in
  *"repos/r0w4n/example/commits/"*"/pulls"*) respond '[{"number":48,"state":"open"}]' "${jq_expr:-}" ;;
  *"repos/r0w4n/example/pulls/48"*)
    if [ -f "${HOLD_READS_DIR:?}/pulls-read-count" ]; then
      echo 'HTTP 503: pulls read failed' >&2
      exit 1
    fi
    touch "${HOLD_READS_DIR}/pulls-read-count"
    respond "${HOLD_PR_FIXTURE}" "${jq_expr:-}" ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
STUB
chmod +x "$tmp/bin/gh"
HOLD_READS_DIR="$(mktemp -d)"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(HOLD_READS_DIR="$HOLD_READS_DIR" HOLD_PR_FIXTURE="$PR48_CLEAN" \
  run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
rm -rf "$HOLD_READS_DIR"
check "an unreadable hold source is reported as held" "grep -q 'is held' <<<\"\$OUT\""
expect_no_dispatch && ok "an unreadable hold source dispatches nothing" \
  || ko "an unreadable hold source dispatches nothing"

# A hold applied while checks are quiescing must still stop the dispatch:
# holds are re-read after the bounded wait, before any redrive or dispatch.
# The stub latches itself after serving the pre-quiesce hold read (so the
# first read is always the clean PR, regardless of scheduling) and then
# serves the held PR: the owner added ai-no-merge while checks were pending.
# The test does not race on a fixed sleep; the stub's own signal file
# synchronises the state change.
cat >"$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALL_LOG"
jq_expr=""; prev=""
for arg in "$@"; do [ "$prev" = "--jq" ] && jq_expr="$arg"; prev="$arg"; done
respond() { if [ -n "${2:-}" ]; then printf '%s' "$1" | jq -r "$2"; else printf '%s' "$1"; fi; }
case "$*" in
  *"actions/workflows/opencode-ai-task.yml/dispatches"*)
    cat >"$DISPATCH_BODY_FILE" ;;
  *"repos/r0w4n/example/pulls/48"*)
    if [ -f "${HOLD_DURING_QUIESCE_DIR:?}/hold-applied" ]; then
      respond "${ROUTER_PR_LATE_HOLD}" "${jq_expr:-}"
    else
      touch "${HOLD_DURING_QUIESCE_DIR}/pr-read"
      respond "${ROUTER_PR_FIXTURE}" "${jq_expr:-}"
    fi ;;
  *"repos/r0w4n/example/issues/"*)
    respond '{"labels":[],"assignees":[]}' "${jq_expr:-}" ;;
  *"repos/r0w4n/example/commits/"*"/pulls"*)
    respond "${ROUTER_COMMIT_PULLS_FIXTURE}" "${jq_expr:-}" ;;
  *"check-runs"*)
    if [ -f "${HOLD_DURING_QUIESCE_DIR:?}/hold-applied" ]; then
      respond "${ROUTER_CHECKS_FIXTURE}" "${jq_expr:-}"
    else
      # The first pending listing inside the quiesce loop is the moment the
      # owner applies the hold: latch it from the stub, not from the test.
      touch "${HOLD_DURING_QUIESCE_DIR}/hold-applied"
      respond '{"total_count":1,"check_runs":[{"id":1,"name":"Quality assurance","status":"in_progress","conclusion":null,"details_url":""}]}' "${jq_expr:-}"
    fi ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
STUB
chmod +x "$tmp/bin/gh"
export ROUTER_PR_LATE_HOLD="$(jq -c '.labels = [{"name":"ai-no-merge"}]' <<<"$PR48_CLEAN")"
export ROUTER_PR_FIXTURE="$PR48_CLEAN" ROUTER_COMMIT_PULLS_FIXTURE="[$PR48_CLEAN]" \
  ROUTER_CHECKS_FIXTURE="$CHECKS_FAILED"
HOLD_DURING_QUIESCE_DIR="$(mktemp -d)"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(HOLD_DURING_QUIESCE_DIR="$HOLD_DURING_QUIESCE_DIR" \
  QUIESCE_TIMEOUT_SECONDS=5 QUIESCE_POLL_SECONDS=1 \
  run_router \
  EVENT_NAME=workflow_run \
  TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  OWNER=r0w4n 2>&1)"
rm -rf "$HOLD_DURING_QUIESCE_DIR"
check "a hold applied during quiesce is reported" "grep -q 'is held after quiesce' <<<\"\$OUT\""
expect_no_dispatch && ok "a hold applied during quiesce stops the dispatch" \
  || ko "a hold applied during quiesce stops the dispatch"
unset ROUTER_PR_LATE_HOLD

# --- 4. API failures produce explicit diagnostics, never silent no-ops ----------
make_stub "[]" "$PR48" "$CHECKS_FAILED"
cat >"$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALL_LOG"
case "$*" in
  *"commits/"*"/pulls"*) echo 'HTTP 502' >&2; exit 1 ;;
  *) echo 'unexpected call' >&2; exit 1 ;;
esac
STUB
chmod +x "$tmp/bin/gh"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
if OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"; then
  ko "a PR-lookup API failure fails the evaluation loudly"
else
  ok "a PR-lookup API failure fails the evaluation loudly"
fi
check "the PR-lookup failure names the failed request" "grep -q '::error::.*PR lookup for commit' <<<\"\$OUT\""
expect_no_dispatch && ok "a failed PR lookup dispatches nothing" || ko "a failed PR lookup dispatches nothing"

make_stub "[${PR48}]" "$PR48" "FAIL"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
if OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"; then
  ko "a check-run API failure fails the evaluation loudly"
else
  ok "a check-run API failure fails the evaluation loudly"
fi
check "the check-run failure names the missing scope" "grep -q 'checks: read' <<<\"\$OUT\""
expect_no_dispatch && ok "a failed check-run lookup dispatches nothing" || ko "a failed check-run lookup dispatches nothing"

# An empty authorised-PR result is a genuine skip, not an error.
make_stub "[]" "$PR48" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "an empty PR lookup result skips cleanly" "grep -q 'No open authorised AI PR' <<<\"\$OUT\""
expect_no_dispatch && ok "an empty PR lookup result dispatches nothing" || ko "an empty PR lookup result dispatches nothing"

# --- 5. Stale events are dropped -------------------------------------------------
make_stub "[${PR48_MOVED}]" "$PR48_MOVED" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=success \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "an event for a superseded head is dropped" "grep -q 'not the PR head' <<<\"\$OUT\""
expect_no_dispatch && ok "a superseded head dispatches nothing" || ko "a superseded head dispatches nothing"
check "a superseded head cannot queue green episode closure" "[ ! -s '$GREEN_OUTPUT' ]"

# Pending checks outlive the (zero-length) quiesce budget; evaluation still
# runs on the current results and the timeout is reported.
make_stub "[${PR48}]" "$PR48" "$CHECKS_PENDING"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "a quiesce timeout is reported and evaluation continues" \
  "grep -q 'did not quiesce' <<<\"\$OUT\""
check "a verified failure amid pending checks still remediates" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""

# Pending checks with no failure yet must not hold a runner: every monitored
# completion wakes the router again, so the last one evaluates the handover.
CHECKS_PENDING_ONLY='{"total_count":1,"check_runs":[{"id":5,"name":"Quality assurance","status":"in_progress","conclusion":null,"details_url":""}]}'
make_stub "[${PR48}]" "$PR48" "$CHECKS_PENDING_ONLY"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
started=${SECONDS}
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  QUIESCE_POLICY=reenter QUIESCE_TIMEOUT_SECONDS=1080 QUIESCE_POLL_SECONDS=60 2>&1)"
elapsed=$((SECONDS - started))
check "re-enter mode exits immediately instead of polling" "[ ${elapsed} -lt 10 ]"
check "the re-enter guarantee is explained" "grep -q 're-entering' <<<\"\$OUT\""
expect_no_dispatch && ok "pending checks without failures dispatch nothing" || ko "pending checks without failures dispatch nothing"

# Wait mode keeps the bounded fallback: a zero budget proceeds with what exists.
make_stub "[${PR48}]" "$PR48" "$CHECKS_PENDING_ONLY"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 \
  QUIESCE_POLICY=wait QUIESCE_TIMEOUT_SECONDS=0 QUIESCE_POLL_SECONDS=60 2>&1)"
check "wait mode keeps the bounded quiesce fallback" "grep -q 'did not quiesce' <<<\"\$OUT\""

# A deferred early draft (draft + pending marker) must not queue episode closure
# merely because its application checks were skipped.
PR48_EARLY="$(jq -c '.draft = true | .body = "<!-- central-ai-generated-pr -->\n<!-- central-ai-implementation-pending -->"' <<<"$PR48")"
make_stub "[${PR48_EARLY}]" "$PR48_EARLY" "$CHECKS_GREEN"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=success \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "an early implementation draft does not queue episode closure" \
  "grep -q 'no completed validation evidence' <<<\"\$OUT\""
check "an early implementation draft writes no green handover" "[ ! -s '$GREEN_OUTPUT' ]"
PR48_DONE="$(jq -c '.draft = true | .body = "<!-- central-ai-generated-pr -->"' <<<"$PR48")"
make_stub "[${PR48_DONE}]" "$PR48_DONE" "$CHECKS_GREEN"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=success \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "a completed head still queues episode closure" "grep -qx 'green_pr=48' '$GREEN_OUTPUT'"

# A cancelled completion is a no-op, even if check runs look failed.
make_stub "[${PR48}]" "$PR48" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=cancelled \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "a cancelled completion is reported as not actionable" \
  "grep -q 'not actionable' <<<\"\$OUT\""
expect_no_dispatch && ok "a cancelled completion dispatches nothing" || ko "a cancelled completion dispatches nothing"

# Pagination: the authorised PR is on the second page of the commit association.
cat >"$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALL_LOG"
jq_expr=""; prev=""
for arg in "$@"; do [ "$prev" = "--jq" ] && jq_expr="$arg"; prev="$arg"; done
respond() { printf '%s' "$1" | jq -r "${jq_expr:-.}"; }
case "$*" in
  *"commits/"*"/pulls"*)
    while IFS= read -r page; do [ -n "$page" ] && respond "$page"; done <<<"${ROUTER_PAGES_FIXTURE}" ;;
  *"issues/48"*)
    issue_fixture="${ROUTER_PR_ISSUE_FIXTURE:-${ROUTER_ISSUE_FIXTURE:-}}"
    [ -n "$issue_fixture" ] || issue_fixture='{"labels":[],"assignees":[]}'
    respond "$issue_fixture" ;;
  *"issues/"*)
    issue_fixture="${ROUTER_ISSUE_FIXTURE:-}"
    [ -n "$issue_fixture" ] || issue_fixture='{"labels":[],"assignees":[]}'
    respond "$issue_fixture" ;;
  *"pulls/48"*) respond "${ROUTER_PR_FIXTURE}" ;;
  *"check-runs"*) respond "${ROUTER_CHECKS_FIXTURE}" ;;
  *"dispatches"*) cat >"$DISPATCH_BODY_FILE" ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
STUB
chmod +x "$tmp/bin/gh"
export ROUTER_PR_FIXTURE="$PR48" ROUTER_CHECKS_FIXTURE="$CHECKS_FAILED"
export ROUTER_PAGES_FIXTURE="[]
[${PR48}]"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_run TRIGGER_CONCLUSION=failure \
  TRIGGER_HEAD_BRANCH=ai/issue-37 TRIGGER_HEAD_SHA="$SHA" TRIGGER_RUN_ID=1 2>&1)"
check "a PR on a later association page is still resolved" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""

# --- 6. Manual recovery of an existing failed AI PR ------------------------------
make_stub "[${PR48}]" "$PR48" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_dispatch \
  INPUT_PR_NUMBER=48 DRY_RUN=false TRIGGER_RUN_ID= REMEDIATION_RUN_ID= 2>&1)"
check "manual recovery evaluates an existing AI PR" "grep -q 'Recovering AI PR #48' <<<\"\$OUT\""
check "manual recovery dispatches remediation" \
  "grep -q 'Dispatched checks-failed remediation for PR #48' <<<\"\$OUT\""
check "manual recovery is not a dry run" "[ \"\$(jq -r '.inputs.dry_run' '$DISPATCH_BODY_FILE')\" = false ]"

make_stub "[${PR48_HUMAN}]" "$PR48_HUMAN" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_dispatch \
  INPUT_PR_NUMBER=48 DRY_RUN=false 2>&1)"
check "manual recovery skips a non-AI PR" "grep -q 'not an open AI pull request' <<<\"\$OUT\""
expect_no_dispatch && ok "manual recovery of a non-AI PR dispatches nothing" || ko "manual recovery of a non-AI PR dispatches nothing"

# --- 7. Dry run evaluates without dispatching ------------------------------------
make_stub "[${PR48}]" "$PR48" "$CHECKS_FAILED"
rm -f "$DISPATCH_BODY_FILE" "$CALL_LOG"
OUT="$(run_router \
  EVENT_NAME=workflow_dispatch \
  INPUT_PR_NUMBER=48 DRY_RUN=true 2>&1)"
check "a dry run announces the dispatch it would make" "grep -q 'Dry run: would dispatch' <<<\"\$OUT\""
expect_no_dispatch && ok "a dry run dispatches nothing" || ko "a dry run dispatches nothing"

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]

[ "${fail}" -eq 0 ]
