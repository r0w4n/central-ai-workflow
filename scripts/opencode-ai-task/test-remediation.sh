#!/usr/bin/env bash

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fixtures="${here}/fixtures/revision"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

run_gate() { bash "${here}/remediation-authorise.sh"; }

export GATE_REMEDIATION_EVENT=checks-failed
export GATE_FAILED_CHECKS='Quality assurance / code-and-unit|CodeQL (rust)'
export GATE_REQUIRED_AUTHOR=r0w4n
export GATE_EXPECTED_PR_AUTHOR='central-ai-publisher[bot]'
export GATE_EXPECTED_REPOSITORY=r0w4n/example
export GATE_APPROVED_BASE=main
export GATE_PR_STATE=open
export GATE_PR_MERGED=false
export GATE_PR_BASE=main
export GATE_PR_HEAD_REPOSITORY=r0w4n/example
export GATE_PR_HEAD_BRANCH=ai/issue-17
export GATE_PR_AUTHOR='central-ai-publisher[bot]'
export GATE_PR_AUTOMATION_MARKER=true
export GATE_ISSUE_NUMBER=17
export GATE_ISSUE_STATE=open
export GATE_ISSUE_AUTHOR=r0w4n
export GATE_ISSUE_STATUS_CATEGORY=started
export GATE_ISSUE_BODY_NONEMPTY=true
export GATE_TRIGGER_ACTOR='github-actions[bot]'
export GATE_EPISODE_STATUS=none
export GATE_EPISODE_ATTEMPT=0
export GATE_HEAD_SHA=1111111111111111111111111111111111111111
export GATE_HEAD_RELATION=none
export GATE_CHECK_TOTAL=3
export GATE_PENDING_CHECKS=0
export GATE_MAX_ATTEMPTS=3
export GATE_NOW=1000000
export GATE_STALE_SECONDS=7200
# Readiness fields (empty means "not verified"); per-test overrides rely on
# these being exported so temporary assignments reach the gate.
export GATE_PR_MERGEABLE=''
export GATE_PR_MERGEABLE_STATE=''
export GATE_SYNC_CONFLICT_CONFIRMED=false
export GATE_REVISION_STATUS=''
export GATE_REVIEW_ACTIVE=false
export GATE_EPISODE_RUN_ID=''
export GATE_CURRENT_RUN_ID=''
export GATE_EPISODE_UPDATED_AT=0

OUT="$(run_gate)"
check "first failure starts an episode" "grep -q '^proceed=true' <<<\"$OUT\""
check "first attempt is one" "grep -q '^attempt=1$' <<<\"$OUT\""
check "limit is echoed for the status comment" "grep -q '^max_attempts=3$' <<<\"$OUT\""

GATE_REVIEW_ACTIVE=true OUT="$(run_gate)"
check "an in-progress independent review defers remediation" \
  "grep -q 'remediation waits for its verdict' <<<\"\$OUT\" && grep -q 'proceed=false' <<<\"\$OUT\""
GATE_REVISION_STATUS=accepted OUT="$(run_gate)"
check "an accepted revision defers remediation" \
  "grep -q 'remediation waits for its result' <<<\"\$OUT\" && grep -q 'proceed=false' <<<\"\$OUT\""
GATE_REVIEW_ACTIVE=false GATE_REVISION_STATUS=''

GATE_TRIGGER_ACTOR=r0w4n OUT="$(run_gate)"
check "the repository owner may trigger remediation" "grep -q '^proceed=true' <<<\"$OUT\""
GATE_TRIGGER_ACTOR=mallory OUT="$(run_gate)"
check "unapproved trigger actors are ignored" "grep -q '^proceed=false' <<<\"$OUT\""
GATE_TRIGGER_ACTOR='github-actions[bot]' GATE_FAILED_CHECKS='' OUT="$(run_gate)"
check "stale events without verifiable failures are skipped" "grep -q '^proceed=false' <<<\"$OUT\""
GATE_FAILED_CHECKS='Quality assurance / code-and-unit|CodeQL (rust)'
export GATE_SHARED_SOURCE=99
OUT="$(run_gate)"
check "an identical signature under active remediation elsewhere defers a new CI attempt" \
  "grep -q 'action=skip' <<<\"$OUT\" && grep -q 'already being remediated on PR #99' <<<\"$OUT\""
GATE_EPISODE_STATUS=in_progress GATE_CURRENT_RUN_ID=900 GATE_EPISODE_RUN_ID=900
OUT="$(run_gate)"
check "the owning in-progress run is not blocked by its own signature" "grep -q '^proceed=true' <<<\"$OUT\""
export GATE_SHARED_SOURCE=''
GATE_EPISODE_STATUS=none GATE_CURRENT_RUN_ID='' GATE_EPISODE_RUN_ID=''
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' OUT="$(run_gate)"
check "checks-passed without an episode is skipped" "grep -q 'action=skip' <<<\"$OUT\""
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD=1111111111111111111111111111111111111111 GATE_HEAD_RELATION=identical GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=clean OUT="$(run_gate)"
check "checks-passed closes a verified green episode" "grep -q 'action=close-episode' <<<\"$OUT\""
check "closing an episode is announced publicly" "grep -q 'acknowledge=public' <<<\"$OUT\""
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_PENDING_CHECKS=0 GATE_CHECK_TOTAL=3 GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=clean GATE_EPISODE_STATUS=escalated GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_LAST_HEAD=1111111111111111111111111111111111111111 GATE_HEAD_RELATION=identical OUT="$(run_gate)"
check "verified green CI closes an obsolete escalated episode without an agent" \
  "grep -q 'action=close-episode' <<<\"$OUT\" && grep -q 'acknowledge=public' <<<\"$OUT\""
GATE_EPISODE_STATUS=none GATE_EPISODE_ATTEMPT=0 GATE_HEAD_RELATION=none GATE_PR_MERGEABLE='' GATE_PR_MERGEABLE_STATE=''
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_CHECK_TOTAL=0 OUT="$(run_gate)"
check "checks-passed without verified completed checks does not close the episode" "grep -q 'readiness cannot be verified' <<<\"$OUT\""
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_PENDING_CHECKS=2 OUT="$(run_gate)"
check "checks-passed with pending checks does not close the episode" "grep -q 'still pending' <<<\"$OUT\""
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='Quality assurance / code-and-unit' OUT="$(run_gate)"
check "checks-passed with recorded failures does not close the episode" "grep -q 'episode stays open' <<<\"$OUT\""

# Recovered green drafts are reviewed once, using the same bounded state.
# Isolate every override: earlier negative tests deliberately leave pending
# checks and other state set in this shell.
run_recovery_gate() {
  env GATE_RECOVERY_CHECKPOINT=true GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' \
    GATE_CHECK_TOTAL=3 GATE_PENDING_CHECKS=0 GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=clean \
    GATE_EPISODE_STATUS=none GATE_EPISODE_ATTEMPT=0 GATE_CURRENT_RUN_ID='' GATE_EPISODE_RUN_ID='' \
    GATE_REVISION_STATUS='' "$@" bash "${here}/remediation-authorise.sh"
}
OUT="$(run_recovery_gate)"
check "green recovered draft starts a completion review" "grep -q 'action=remediate' <<<\"$OUT\" && grep -q '^attempt=1$' <<<\"$OUT\""
OUT="$(run_recovery_gate GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_CURRENT_RUN_ID=901 GATE_EPISODE_RUN_ID=901)"
check "completion review can recheck its own authorisation" "grep -q 'action=remediate' <<<\"$OUT\" && grep -q '^attempt=1$' <<<\"$OUT\""
OUT="$(run_recovery_gate GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=3)"
check "recovery completion review respects its attempt ceiling" "grep -q 'action=escalate' <<<\"$OUT\""
OUT="$(run_recovery_gate GATE_EPISODE_STATUS=completed GATE_EPISODE_ATTEMPT=1)"
check "completed recovery closes rather than starting another agent" "grep -q 'action=close-episode' <<<\"$OUT\""
OUT="$(run_recovery_gate GATE_PENDING_CHECKS=1)"
check "recovery cannot bypass pending CI checks" "grep -q 'action=skip' <<<\"$OUT\""
# --- Ready-for-review readiness: mergeability and outstanding runs -------------
# Regression: Rudiment PR #44 was announced ready for review while GitHub
# reported the pull request unmergeable (mergeable=false, CONFLICTING) because
# the close decision relied on check runs alone.
GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_EPISODE_STATUS=completed \
  GATE_CHECK_TOTAL=3 GATE_PENDING_CHECKS=0 \
  GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD=1111111111111111111111111111111111111111 \
  GATE_HEAD_RELATION=identical GATE_PR_MERGEABLE=false GATE_PR_MERGEABLE_STATE=dirty OUT="$(run_gate)"
check "a conflicted pull request is never closed as ready for review" \
  "grep -q 'merge conflicts that must be resolved; readiness cannot be declared' <<<\"\$OUT\" && grep -q 'action=skip' <<<\"\$OUT\""
GATE_PR_MERGEABLE=false GATE_PR_MERGEABLE_STATE=unknown OUT="$(run_gate)"
check "an unverified mergeability state is pending, never success" \
  "grep -q 'mergeability is not verified yet' <<<\"\$OUT\""
GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=dirty OUT="$(run_gate)"
check "a dirty mergeable_state blocks readiness even when mergeable is true" \
  "grep -q 'merge conflicts that must be resolved' <<<\"\$OUT\""
GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=unstable GATE_REVISION_STATUS=accepted OUT="$(run_gate)"
check "an in-flight revision run blocks a ready-for-review close" \
  "grep -q 'a revision run is still in progress' <<<\"\$OUT\""
GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=clean GATE_REVISION_STATUS='' GATE_REVIEW_ACTIVE=true OUT="$(run_gate)"
check "an in-flight independent review blocks a ready-for-review close" \
  "grep -q 'an independent review is still in progress' <<<\"\$OUT\""
GATE_REVIEW_ACTIVE=false
GATE_REVISION_STATUS='' GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 \
  GATE_EPISODE_RUN_ID=901 GATE_CURRENT_RUN_ID=902 GATE_EPISODE_UPDATED_AT=999000 GATE_NOW=1000000 OUT="$(run_gate)"
check "a fresh in-progress remediation run blocks a ready-for-review close" \
  "grep -q 'a remediation run is still in progress' <<<\"\$OUT\""
# The remediation run itself may recheck: the owning run closing on green is fine.
GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_RUN_ID=902 \
  GATE_CURRENT_RUN_ID=902 GATE_EPISODE_UPDATED_AT=999000 GATE_NOW=1000000 OUT="$(run_gate)"
check "the owning run may close its own green episode" "grep -q 'action=close-episode' <<<\"\$OUT\""
# An abandoned (stale) in-progress state does not block closure: nothing is running.
GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_RUN_ID=901 \
  GATE_CURRENT_RUN_ID=902 GATE_EPISODE_UPDATED_AT=1000 GATE_NOW=1000000 OUT="$(run_gate)"
check "a stale in-progress remediation state does not block closure" \
  "grep -q 'action=close-episode' <<<\"\$OUT\""
# Completed checks with everything verified still closes (regression control).
GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_RUN_ID=901 \
  GATE_CURRENT_RUN_ID=902 GATE_EPISODE_UPDATED_AT=1000 GATE_NOW=1000000 \
  GATE_REVISION_STATUS=completed OUT="$(run_gate)"
check "a verified green mergeable episode still closes" "grep -q 'action=close-episode' <<<\"\$OUT\""
# A conflicted PR may have no CI runs because GitHub cannot create a merge ref.
GATE_REMEDIATION_EVENT=checks-failed GATE_FAILED_CHECKS='' GATE_CHECK_TOTAL=0 GATE_PR_MERGEABLE=false GATE_PR_MERGEABLE_STATE=dirty GATE_EPISODE_STATUS=none OUT="$(run_gate)"
check "confirmed conflict without failing checks is actionable" "grep -q 'proceed=true' <<<\"\$OUT\""
GATE_REMEDIATION_EVENT=checks-failed GATE_FAILED_CHECKS='' GATE_CHECK_TOTAL=0 GATE_PR_MERGEABLE='' GATE_PR_MERGEABLE_STATE=unknown GATE_EPISODE_STATUS=none OUT="$(run_gate)"
check "unknown mergeability without failing checks does not trigger recovery" "grep -q 'proceed=false' <<<\"\$OUT\""
GATE_SYNC_CONFLICT_CONFIRMED=true GATE_REMEDIATION_EVENT=checks-failed GATE_FAILED_CHECKS='' GATE_CHECK_TOTAL=0 GATE_PR_MERGEABLE=false GATE_PR_MERGEABLE_STATE=draft GATE_EPISODE_STATUS=none OUT="$(run_gate)"
check "trusted exact-snapshot conflict remains actionable after draft transition" "grep -q 'proceed=true' <<<\"\$OUT\""
GATE_SYNC_CONFLICT_CONFIRMED=false GATE_REMEDIATION_EVENT=checks-failed GATE_FAILED_CHECKS='' GATE_CHECK_TOTAL=0 GATE_PR_MERGEABLE=false GATE_PR_MERGEABLE_STATE=draft GATE_EPISODE_STATUS=none OUT="$(run_gate)"
check "draft state alone cannot claim a conflict" "grep -q 'proceed=false' <<<\"\$OUT\""
# Restore the checks-failed baseline for the attempt-accounting tests below.
GATE_REMEDIATION_EVENT=checks-failed
GATE_FAILED_CHECKS='Quality assurance / code-and-unit|CodeQL (rust)'
GATE_EPISODE_STATUS=none
GATE_EPISODE_ATTEMPT=0
GATE_EPISODE_LAST_HEAD=''
GATE_HEAD_RELATION=none
GATE_EPISODE_RUN_ID=''
GATE_CURRENT_RUN_ID=''
GATE_EPISODE_UPDATED_AT=0
GATE_NOW=1000000
GATE_REVISION_STATUS=''
GATE_REMEDIATION_EVENT=checks-failed GATE_CHECK_TOTAL=3 GATE_PENDING_CHECKS=0
GATE_PR_AUTHOR=mallory OUT="$(run_gate)"
check "PR provenance is enforced" "grep -q 'approved automation' <<<\"$OUT\""
GATE_PR_AUTHOR='app/central-ai-publisher' OUT="$(run_gate)"
check "the app/ login form of the approved App is accepted" "grep -q '^proceed=true' <<<\"$OUT\""
GATE_EXPECTED_PR_AUTHOR='app/central-ai-publisher' GATE_PR_AUTHOR='central-ai-publisher[bot]' OUT="$(run_gate)"
check "the [bot] login form of the expected App is accepted" "grep -q '^proceed=true' <<<\"$OUT\""
GATE_EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' GATE_PR_AUTHOR='central-ai-publisher[bot]'

# --- Attempt accounting per failure episode -----------------------------------
GATE_REMEDIATION_EVENT=checks-failed
GATE_FAILED_CHECKS='Quality assurance / code-and-unit|CodeQL (rust)'
# Episode failed once on the same head: the retry consumes attempt two.
GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD=1111111111111111111111111111111111111111 GATE_HEAD_RELATION=identical OUT="$(run_gate)"
check "repeated failure consumes the next attempt" "grep -q '^attempt=2$' <<<\"$OUT\""
# The remediation pushed (completed, head ahead of the recorded push) and CI
# failed again: same episode, attempt two.
GATE_EPISODE_STATUS=completed GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD=2222222222222222222222222222222222222222 GATE_HEAD_RELATION=ahead OUT="$(run_gate)"
check "a failed fix on the same chain continues the episode" "grep -q '^attempt=2$' <<<\"$OUT\""
# Regression: legacy failure comments omitted head=. The gate compares with
# the episode origin, so a descendant may not reset the three-attempt limit.
GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=2 GATE_EPISODE_LAST_HEAD='' GATE_HEAD_RELATION=ahead OUT="$(run_gate)"
check "legacy missing-head failure consumes attempt three" "grep -q '^attempt=3$' <<<\"$OUT\""
GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_LAST_HEAD='' GATE_HEAD_RELATION=ahead OUT="$(run_gate)"
check "descendant head never bypasses attempt ceiling" "grep -q 'action=escalate' <<<\"$OUT\""
# An unrelated head (force-push) starts a fresh episode.
GATE_EPISODE_STATUS=completed GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_LAST_HEAD=2222222222222222222222222222222222222222 GATE_HEAD_RELATION=diverged OUT="$(run_gate)"
check "an unrelated head starts a fresh episode" "grep -q '^attempt=1$' <<<\"$OUT\""
# Third attempt failed: escalation instead of a fourth run.
GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_LAST_HEAD=1111111111111111111111111111111111111111 GATE_HEAD_RELATION=identical OUT="$(run_gate)"
check "the attempt limit escalates to a human" "grep -q 'action=escalate' <<<\"$OUT\""
check "escalation is announced publicly" "grep -q 'acknowledge=public' <<<\"$OUT\""
# An escalated episode never re-runs automatically.
GATE_EPISODE_STATUS=escalated GATE_EPISODE_ATTEMPT=3 OUT="$(run_gate)"
check "escalated episodes require human intervention" "grep -q 'action=skip' <<<\"$OUT\""
# The linked issue must still be an active AI task (Todo / In progress /
# In review); the ai-task label dependency is gone.
GATE_EPISODE_STATUS=none GATE_ISSUE_STATUS_CATEGORY=backlog OUT="$(run_gate)"
check "remediation is refused when the linked issue is not an active AI task" \
  "grep -q 'not an active AI task' <<<\"\$OUT\""
GATE_ISSUE_STATUS_CATEGORY=started OUT="$(run_gate)"
check "remediation accepts a linked issue in an active status" \
  "grep -q '^proceed=true' <<<\"\$OUT\""
# Configurable limit: cap of one escalates after the first attempt.
GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=1 GATE_MAX_ATTEMPTS=1 OUT="$(run_gate)"
check "the attempt limit is configurable" "grep -q 'action=escalate' <<<\"$OUT\""
# An in-progress state deduplicates concurrent triggers...
NOW_TS=1000
export GATE_EPISODE_RUN_ID=901
GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_UPDATED_AT=900 GATE_EPISODE_LAST_HEAD=1111111111111111111111111111111111111111 GATE_HEAD_RELATION=identical GATE_NOW=1000 GATE_MAX_ATTEMPTS=3 OUT="$(run_gate)"
check "in-progress remediation deduplicates triggers" "grep -q 'already in progress' <<<\"$OUT\""
# ...but the owning run may recheck itself (implement job) without advancing.
export GATE_CURRENT_RUN_ID=901
OUT="$(run_gate)"
check "the owning run can recheck its own state" "grep -q '^proceed=true' <<<\"$OUT\""
check "a recheck does not consume an attempt" "grep -q '^attempt=1$' <<<\"$OUT\""
# ...and a stale in-progress state is taken over with attempt accounting.
GATE_CURRENT_RUN_ID='' GATE_NOW=1000000 GATE_EPISODE_UPDATED_AT=1000 OUT="$(run_gate)"
check "abandoned in-progress state is taken over" "grep -q '^attempt=2$' <<<\"$OUT\""
# A ready-for-review episode re-opens when new failures arrive on a new head.
GATE_EPISODE_STATUS=ready-for-review GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD=2222222222222222222222222222222222222222 GATE_HEAD_RELATION=diverged OUT="$(run_gate)"
check "new failures after review restart the episode" "grep -q '^attempt=1$' <<<\"$OUT\""

# --- Network gate: deterministic gh stub --------------------------------------
mkdir -p "$tmp/bin"
STATE_COMMENT_ID=555
STATE_BODY='<!-- central-ai-remediation pr=42 episode=1111111111111111111111111111111111111111 attempt=1 max=3 status=failed run=900 head=1111111111111111111111111111111111111111 -->

### Automatic remediation attempt failed'
CHECK_RUNS_PAGE='{"total_count":2,"check_runs":[{"name":"Quality assurance / code-and-unit","id":7001,"status":"completed","conclusion":"failure","details_url":"https://example.invalid/7001"},{"name":"CodeQL (rust)","id":7002,"status":"completed","conclusion":"failure","details_url":"https://example.invalid/7002"},{"name":"fast","id":7003,"status":"completed","conclusion":"success","details_url":""}]}'
# The stub emulates 'gh api --paginate <url> --jq <expr>' by applying the
# caller's jq expression to a realistic API response.
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) jq -r "\${jq_expr:-.}" "$fixtures/pull-request.json" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}' ;;
  *"check-runs"*) printf '%s\n' '${CHECK_RUNS_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"

OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' \
  MAX_ATTEMPTS=3 GATE_NOW=999999999999 \
  bash "${here}/remediation-gate.sh")"
check "gate reads the episode state from the sticky comment" "grep -q '^attempt=2$' <<<\"\$OUT\""
check "gate derives the linked issue" "grep -q '^issue_number=17$' <<<\"\$OUT\""
check "gate pins the current head" "grep -q '^base_sha=1111111111111111111111111111111111111111$' <<<\"\$OUT\""
check "gate lists only failing checks" "grep -q '^failed_checks=CodeQL .rust.|Quality assurance / code-and-unit$' <<<\"\$OUT\""
check "gate returns the state comment id" "grep -q '^status_comment_id=555$' <<<\"\$OUT\""
check "gate repeats the failure episode" "grep -q '^proceed=true' <<<\"\$OUT\""

# The gate also surfaces an in-progress independent review claim so that a
# remediation cannot edit the branch underneath the reviewer.
REVIEW_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) jq -r "\${jq_expr:-.}" "$fixtures/pull-request.json" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\t%s\t%s\n' 900 "${REVIEW_TS}" '<!-- central-ai-advisory-review comment=899 -->' 'github-actions[bot]' '### Independent AI review: in progress' ;;
  *"check-runs"*) printf '%s\n' '${CHECK_RUNS_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 GATE_NOW=999999999999 \
  bash "${here}/remediation-gate.sh")"
check "gate exposes an in-progress independent review" \
  "grep -q 'an independent review is in progress' <<<\"\$OUT\""

# A check-run listing API failure is an explicit diagnostic, never a silent
# "no failing checks".
cat >"$tmp/bin/gh" <<'FAKEGH'
#!/usr/bin/env bash
case "$*" in
  *"check-runs"*) echo 'HTTP 403: checks scope missing' >&2; exit 1 ;;
  *"pulls/42"*) echo '{}' ;;
  *"issues/42/comments"*) printf '' ;;
  *) echo 'HTTP 500' >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
if OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh" 2>"$tmp/err.txt")"; then
  ko "check-run API failures abort the gate"
else
  ok "check-run API failures abort the gate"
fi
check "the API error names the missing scope" "grep -q 'checks: read' '$tmp/err.txt'"
check "the API error is a workflow error annotation" "grep -q '::error::' '$tmp/err.txt'"

# A genuinely empty check-run page is distinct from an API error: nothing can
# be verified, so neither remediation nor episode closure proceeds.
EMPTY_PAGE='{"total_count":0,"check_runs":[]}'
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) jq -r "\${jq_expr:-.}" "$fixtures/pull-request.json" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}' ;;
  *"check-runs"*) echo '${EMPTY_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "an empty verified check-run page blocks remediation" "grep -q 'no failed checks could be verified' <<<\"\$OUT\""
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-passed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "an empty verified check-run page blocks episode closure" "grep -q 'action=skip' <<<\"\$OUT\""

# Pending checks are visible to the gate and block a premature closure.
PENDING_PAGE='{"total_count":2,"check_runs":[{"name":"Quality assurance / code-and-unit","id":7001,"status":"completed","conclusion":"failure","details_url":""},{"name":"Performance regression checks","id":7004,"status":"in_progress","conclusion":null,"details_url":""}]}'
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) jq -r "\${jq_expr:-.}" "$fixtures/pull-request.json" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}' ;;
  *"check-runs"*) printf '%s\n' '${PENDING_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-passed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "pending checks block episode closure" "grep -q 'action=skip' <<<\"\$OUT\""
check "pending checks do not consume an attempt" "grep -q '^attempt=1$' <<<\"\$OUT\""
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "a verified failure amid pending checks still remediates" "grep -q '^proceed=true' <<<\"\$OUT\""

# --- Gate-level readiness verification ------------------------------------------
# A green, completed check-run page must still not close a conflicted PR:
# the gate reads mergeability from the pull request and the policy refuses a
# ready-for-review declaration while the PR does not merge cleanly.
CONFLICTED_PAGE="$(sed -e 's/"mergeable": true/"mergeable": false/' -e 's/"mergeable_state": "clean"/"mergeable_state": "dirty"/' "$fixtures/pull-request.json")"
GREEN_PAGE='{"total_count":1,"check_runs":[{"name":"checks","id":7009,"status":"completed","conclusion":"success","details_url":""}]}'
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) printf '%s' '${CONFLICTED_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}' ;;
  *"check-runs"*)
    # Green page for the close attempt, failing page for the remediation attempt.
    if [ "\${REMEDIATION_EVENT:-}" = checks-passed ]; then
      printf '%s\n' '${GREEN_PAGE}' | jq -r "\${jq_expr:-.}"
    else
      printf '%s\n' '${CHECK_RUNS_PAGE}' | jq -r "\${jq_expr:-.}"
    fi
    ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-passed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "a green conflicted pull request is not closed as ready for review" \
  "grep -q 'merge conflicts that must be resolved' <<<\"\$OUT\" && grep -q 'action=skip' <<<\"\$OUT\""
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "a conflicted pull request may still receive remediation for real failures" \
  "grep -q '^proceed=true' <<<\"\$OUT\""

# An in-flight revision run (status=accepted on the revision status comment)
# blocks a ready-for-review declaration.
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) jq -r "\${jq_expr:-.}" "$fixtures/pull-request.json" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*)
    printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}'
    printf '%s\t%s\t%s\n' 9100 "2026-11-27T10:05:00Z" '<!-- central-ai-revision comment=9001 status=accepted run=77 -->'
    ;;
  *"check-runs"*) printf '%s\n' '${GREEN_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-passed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "an in-flight revision run blocks episode closure at the gate" \
  "grep -q 'a revision run is still in progress' <<<\"\$OUT\""

# The head must still be current after the check runs are listed: a push during
# evaluation aborts the gate with an explicit stale-evaluation diagnostic.
HEAD_COUNT_FILE="$tmp/head-calls"
: >"$HEAD_COUNT_FILE"
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*)
    n=\$(( \$(cat "$HEAD_COUNT_FILE" 2>/dev/null || echo 0) + 1 ))
    echo \$n >"$HEAD_COUNT_FILE"
    if [ \$n -eq 1 ]; then
      jq -r "\${jq_expr:-.}" "$fixtures/pull-request.json"
    else
      sed 's/1111111111111111111111111111111111111111/9999999999999999999999999999999999999999/' "$fixtures/pull-request.json" | jq -r "\${jq_expr:-.}"
    fi
    ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}' ;;
  *"check-runs"*) printf '%s\n' '${GREEN_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *"compare/"*) echo '{"status":"identical"}' ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
if OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-passed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh" 2>"$tmp/err.txt")"; then
  ko "a head change during evaluation aborts the gate"
else
  ok "a head change during evaluation aborts the gate"
fi
check "the stale-head diagnostic names the race" \
  "grep -q 'head changed while check runs were being evaluated' '$tmp/err.txt' && grep -q '::error::' '$tmp/err.txt'"

# A forked head never reaches the policy layer.
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "\$@"; do
  [ "\${prev}" = "--jq" ] && jq_expr="\${arg}"
  prev="\${arg}"
done
case "\$*" in
  *"pulls/42"*) sed 's/r0w4n\/example/mallory\/fork/' "$fixtures/pull-request.json" | jq -r "\${jq_expr:-.}" ;;
  *"issues/17"*) jq -r "\${jq_expr:-.}" "$fixtures/issue.json" ;;
  *"issues/42/comments"*) printf '%s\t%s\t%s\n' "${STATE_COMMENT_ID}" "2026-11-27T10:00:00Z" '${STATE_BODY}' ;;
  *"check-runs"*) printf '%s\n' '${CHECK_RUNS_PAGE}' | jq -r "\${jq_expr:-.}" ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
  bash "${here}/remediation-gate.sh")"
check "fork heads are refused before any agent run" "grep -q '^proceed=false' <<<\"\$OUT\""

# --- Status comments ------------------------------------------------------------
STATUS_DRY_RUN=1 STATUS=in_progress REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=2 MAX_ATTEMPTS=3 \
  FAILED_CHECKS='CodeQL (rust)|Quality assurance / code-and-unit' RUN_ID=900 \
  RUN_URL=https://example.invalid/runs/900 COMMENT_FILE="$tmp/status.md" \
  bash "${here}/remediation-status.sh" >/dev/null
check "in-progress marker carries the episode state" \
  "grep -q 'central-ai-remediation pr=42 episode=1111111111111111111111111111111111111111 attempt=2 max=3 status=in_progress run=900' '$tmp/status.md'"
check "in-progress lists attempt and limit" "grep -q 'attempt 2 of 3' '$tmp/status.md'"
check "in-progress lists failing checks" "grep -q 'CodeQL (rust)' '$tmp/status.md'"

CI_SIGNATURE="$(printf 'a%.0s' {1..64})"
STATUS_DRY_RUN=1 STATUS=in_progress REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=2 MAX_ATTEMPTS=3 \
  HEAD_SHA=2222222222222222222222222222222222222222 SIGNATURE="$CI_SIGNATURE" \
  RUN_ID=900 COMMENT_FILE="$tmp/status-signature.md" bash "${here}/remediation-status.sh" >/dev/null
check "the CI status records the structured failure signature" \
  "grep -q 'signature=${CI_SIGNATURE}' '$tmp/status-signature.md'"

CI_SIGNATURE_SET="${CI_SIGNATURE},$(printf 'b%.0s' {1..64})"
STATUS_DRY_RUN=1 STATUS=in_progress REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=2 MAX_ATTEMPTS=3 \
  HEAD_SHA=2222222222222222222222222222222222222222 SIGNATURES="$CI_SIGNATURE_SET" \
  RUN_ID=900 COMMENT_FILE="$tmp/status-signature-set.md" bash "${here}/remediation-status.sh" >/dev/null
check "the CI status records the correlated signature set" \
  "grep -q 'signatures=${CI_SIGNATURE_SET}' '$tmp/status-signature-set.md'"
if STATUS_DRY_RUN=1 STATUS=in_progress REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=1 MAX_ATTEMPTS=3 \
  SIGNATURES='not-a-signature' COMMENT_FILE="$tmp/bad-signature.md" \
  bash "${here}/remediation-status.sh" >/dev/null 2>&1; then
  ko "invalid signature sets are refused"
else
  ok "invalid signature sets are refused"
fi

CONFLICT_ID="$(printf 'd%.0s' {1..64})"
STATUS_DRY_RUN=1 STATUS=in_progress KIND=conflict IDENTITY="$CONFLICT_ID" SIGNATURE="$CI_SIGNATURE" \
  REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=1 MAX_ATTEMPTS=3 \
  RUN_ID=900 COMMENT_FILE="$tmp/conflict-ignores-signature.md" bash "${here}/remediation-status.sh" >/dev/null
check "a conflict record never carries a CI signature" \
  "grep -q 'kind=conflict identity=${CONFLICT_ID} -->' '$tmp/conflict-ignores-signature.md'"

STATUS_DRY_RUN=1 STATUS=in_progress KIND=conflict IDENTITY="$CONFLICT_ID" REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=1 MAX_ATTEMPTS=3 \
  RUN_ID=900 COMMENT_FILE="$tmp/conflict-status.md" bash "${here}/remediation-status.sh" >/dev/null
check "conflict status is kind-scoped and identity-scoped" \
  "grep -q 'kind=conflict identity=${CONFLICT_ID}' '$tmp/conflict-status.md'"
check "conflict status describes conflict remediation" \
  "grep -q 'Automatic conflict remediation in progress' '$tmp/conflict-status.md'"
if STATUS_DRY_RUN=1 STATUS=in_progress KIND=conflict REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=1 MAX_ATTEMPTS=3 \
  RUN_ID=900 COMMENT_FILE="$tmp/no-identity.md" bash "${here}/remediation-status.sh" >/dev/null 2>&1; then
  ko "conflict status requires an identity"
else
  ok "conflict status requires an identity"
fi
STATUS_DRY_RUN=1 STATUS=escalated KIND=conflict IDENTITY="$CONFLICT_ID" REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=2 MAX_ATTEMPTS=3 \
  RUN_ID=900 COMMENT_FILE="$tmp/conflict-escalated.md" bash "${here}/remediation-status.sh" >/dev/null
check "conflict escalation names the identity and the owner choice" \
  "grep -q 'materially different conflict reopens' '$tmp/conflict-escalated.md'"

STATUS_DRY_RUN=1 STATUS=failed REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=2 MAX_ATTEMPTS=3 \
  HEAD_SHA=2222222222222222222222222222222222222222 \
  RUN_ID=900 COMMENT_FILE="$tmp/failed.md" bash "$here/remediation-status.sh" >/dev/null
check "failed remediation marker preserves its current head" \
  "grep -q 'attempt=2 max=3 status=failed run=900 head=2222222222222222222222222222222222222222' '$tmp/failed.md'"

STATUS_DRY_RUN=1 STATUS=escalated REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=3 MAX_ATTEMPTS=3 \
  FAILED_CHECKS='CodeQL (rust)' RUN_ID=900 RUN_URL=https://example.invalid/runs/900 \
  COMMENT_FILE="$tmp/escalated.md" bash "${here}/remediation-status.sh" >/dev/null
check "escalation asks for human intervention" "grep -q 'human intervention required' '$tmp/escalated.md'"
check "escalation documents the episode start" "grep -q '111111111111' '$tmp/escalated.md'"

STATUS_DRY_RUN=1 STATUS=escalated REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=1 MAX_ATTEMPTS=3 \
  HEAD_SHA=2222222222222222222222222222222222222222 \
  REASON="No safe reproducible patch" COMMENT_FILE="$tmp/early.md" \
  bash "$here/remediation-status.sh" >/dev/null
check "early escalation reports the actual attempt without falsely claiming the limit" \
  "grep -q 'after \\*\\*attempt 1 of 3\\*\\*' '$tmp/early.md' && ! grep -q 'limit reached' '$tmp/early.md'"
check "early escalation retains the agent diagnosis" \
  "grep -q 'No safe reproducible patch' '$tmp/early.md'"

STATUS_DRY_RUN=1 STATUS=ready-for-review REPOSITORY=r0w4n/example PR_NUMBER=42 \
  EPISODE_SHA=1111111111111111111111111111111111111111 ATTEMPT=2 MAX_ATTEMPTS=3 \
  RUN_ID=900 COMMENT_FILE="$tmp/ready.md" bash "${here}/remediation-status.sh" >/dev/null
check "ready-for-review closes CI only and keeps merging manual" "grep -q 'bounded independent review decides' '$tmp/ready.md' && grep -q 'Nothing is merged automatically' '$tmp/ready.md'"

# A CI-only retry reserves the original CI run; stale events cannot launch
# another coding agent, and a completed failed retry is escalated.
OUT="$(env GATE_EPISODE_STATUS=ci-retry GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD="$GATE_HEAD_SHA" GATE_HEAD_RELATION=identical GATE_CI_RETRY_COMPLETE=false GATE_REMEDIATION_EVENT=checks-failed GATE_FAILED_CHECKS=Browser GATE_ISSUE_STATUS_CATEGORY=started bash "$here/remediation-authorise.sh")"
check "reserved CI retry ignores stale failure events" "grep -q 'action=skip' <<<\"$OUT\" && grep -q 'bounded CI retry is not complete' <<<\"$OUT\""
OUT="$(env GATE_EPISODE_STATUS=ci-retry GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD="$GATE_HEAD_SHA" GATE_HEAD_RELATION=identical GATE_CI_RETRY_COMPLETE=true GATE_REMEDIATION_EVENT=checks-failed GATE_FAILED_CHECKS=Browser GATE_ISSUE_STATUS_CATEGORY=started bash "$here/remediation-authorise.sh")"
check "failed CI-only retry escalates without a second model call" "grep -q 'action=escalate' <<<\"$OUT\""
OUT="$(env GATE_EPISODE_STATUS=ci-retry GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_LAST_HEAD="$GATE_HEAD_SHA" GATE_HEAD_RELATION=identical GATE_CI_RETRY_COMPLETE=true GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_ISSUE_STATUS_CATEGORY=started GATE_CHECK_TOTAL=3 GATE_PENDING_CHECKS=0 GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=clean GATE_REVISION_STATUS='' GATE_RECOVERY_CHECKPOINT=false bash "$here/remediation-authorise.sh")"
check "successful CI-only retry closes through normal verification" "grep -q 'action=close-episode' <<<\"$OUT\""

# Exact conflict handoff: the REST projection reports an older base, but
# the live branch ref and trusted App marker independently identify the pair.
PIN_HEAD=1111111111111111111111111111111111111111
PIN_BASE=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
PIN_IDENTITY="$(printf 'd%.0s' {1..64})"
OTHER_IDENTITY="$(printf 'e%.0s' {1..64})"
export PIN_HEAD PIN_BASE PIN_IDENTITY OTHER_IDENTITY
export LIVE_BASE="$PIN_BASE" MARKER_AUTHOR='central-ai-publisher[bot]' MARKER_IDENTITY="$PIN_IDENTITY"
jq --arg head "$PIN_HEAD" '.head.sha=$head | .base.sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" | .base.repo.full_name="r0w4n/example" | .mergeable=null | .mergeable_state="unknown"' \
  "$fixtures/pull-request.json" >"$tmp/stale-pr.json"
export STALE_PR="$tmp/stale-pr.json" CONFLICT_ISSUE="$fixtures/issue.json"
# The conflict lifecycle has its own sticky record; a CI escalation must remain
# independent of it.
CI_ESCALATED="<!-- central-ai-remediation pr=42 episode=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa attempt=3 max=3 status=escalated run=900 head=${PIN_HEAD} -->"
CONFLICT_ESCALATED="<!-- central-ai-remediation pr=42 episode=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb attempt=2 max=3 status=escalated run=901 head=${PIN_HEAD} kind=conflict identity=${PIN_IDENTITY} -->"
export CI_ESCALATED CONFLICT_ESCALATED CONFLICT_LINE="$CONFLICT_ESCALATED" CI_LINE="$CI_ESCALATED"
cat >"$tmp/bin/gh" <<'FAKEGH'
#!/usr/bin/env bash
jq_expr=""
prev=""
for arg in "$@"; do
  [ "${prev}" = "--jq" ] && jq_expr="${arg}"
  prev="${arg}"
done
case "$*" in
  *"git/ref/heads/main"*) echo "$LIVE_BASE" ;;
  *"pulls/42"*) cat "$STALE_PR" ;;
  *"issues/17"*) cat "$CONFLICT_ISSUE" ;;
  *"issues/42/comments"*)
    printf '%s\t%s\t%s\t%s\t%s\n' 9200 "2026-11-27T10:00:00Z" "<!-- central-ai-sync-conflict pr=42 head=$PIN_HEAD base=$PIN_BASE identity=$MARKER_IDENTITY -->" "$MARKER_AUTHOR" "Conflict confirmed"
    if [ -n "$CI_LINE" ]; then
      printf '%s\t%s\t%s\t%s\t%s\n' 9100 "2026-11-27T09:00:00Z" "$CI_LINE" 'github-actions[bot]' 'CI paused'
    fi
    if [ -n "$CONFLICT_LINE" ]; then
      printf '%s\t%s\t%s\t%s\t%s\n' 9201 "2026-11-27T10:00:00Z" "$CONFLICT_LINE" 'github-actions[bot]' 'Conflict paused'
    fi
    ;;
  *"check-runs"*)
    if [ -n "${CI_FAILING:-}" ]; then
      printf '%s\n' '{"total_count":1,"check_runs":[{"name":"CI","id":1,"status":"completed","conclusion":"failure","details_url":""}]}' | jq -r "${jq_expr:-.}"
    fi
    ;;
  *) echo "unexpected gh call" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
exact_gate() {
  PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
    REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
    APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 \
    EXPECTED_CONFLICT_HEAD="$PIN_HEAD" EXPECTED_CONFLICT_BASE="$PIN_BASE" \
    bash "$here/remediation-gate.sh"
}
OUT="$(CONFLICT_LINE='' exact_gate)"
check "a CI escalation does not suppress conflict recovery" "grep -q '^proceed=true' <<<\"\$OUT\""
OUT="$(exact_gate)"
check "an identical escalated conflict stays stopped" "grep -q 'action=skip' <<<\"\$OUT\" && grep -q 'exact conflict' <<<\"\$OUT\""
OUT="$(CONFLICT_LINE='' MARKER_IDENTITY="$OTHER_IDENTITY" exact_gate)"
check "a changed conflict identity reopens the conflict episode" "grep -q '^proceed=true' <<<\"\$OUT\""
OUT="$(MARKER_IDENTITY="$OTHER_IDENTITY" exact_gate)"
check "the stored episode is re-evaluated against the exact conflict identity" "grep -q '^proceed=true' <<<\"\$OUT\""
OUT="$(CONFLICT_LINE='' MARKER_IDENTITY="$PIN_IDENTITY" exact_gate)"
check "stale REST base accepts trusted exact conflict against live target" "grep -q '^proceed=true' <<<\"\$OUT\""
if LIVE_BASE=cccccccccccccccccccccccccccccccccccccccc exact_gate >"$tmp/exact.out" 2>"$tmp/exact.err"; then
  ko "changed live target rejects conflict handoff"
else
  check "changed live target rejects conflict handoff" "grep -q 'confirmed conflict base changed' '$tmp/exact.err'"
fi
if MARKER_IDENTITY='' exact_gate >"$tmp/exact.out" 2>"$tmp/exact.err"; then
  ko "a conflict marker without an identity rejects handoff"
else
  check "a conflict marker without an identity rejects handoff" "grep -q 'trusted exact conflict marker missing' '$tmp/exact.err'"
fi
if MARKER_AUTHOR=untrusted-bot exact_gate >"$tmp/exact.out" 2>"$tmp/exact.err"; then
  ko "untrusted conflict marker rejects handoff"
else
  check "untrusted conflict marker rejects handoff" "grep -q 'trusted exact conflict marker missing' '$tmp/exact.err'"
fi

# --- Conflict lifecycle is separate from the CI failure chain ------------------
conflict_gate() {
  env GATE_EPISODE_KIND=conflict GATE_CONFLICT_IDENTITY="$PIN_IDENTITY" \
    GATE_SYNC_CONFLICT_CONFIRMED=true GATE_PR_MERGEABLE=false GATE_PR_MERGEABLE_STATE=dirty \
    GATE_FAILED_CHECKS='' GATE_ISSUE_STATUS_CATEGORY=started \
    GATE_EPISODE_RUN_ID='' GATE_CURRENT_RUN_ID='' GATE_HEAD_RELATION=identical \
    GATE_EPISODE_LAST_HEAD="$GATE_HEAD_SHA" "$@" bash "$here/remediation-authorise.sh"
}
OUT="$(conflict_gate GATE_EPISODE_STATUS=none GATE_EPISODE_ATTEMPT=0)"
check "first conflict attempt starts a bounded episode" \
  "grep -q '^proceed=true' <<<\"$OUT\" && grep -q '^attempt=1$' <<<\"\$OUT\""
OUT="$(conflict_gate GATE_EPISODE_STATUS=escalated GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_IDENTITY="$PIN_IDENTITY")"
check "an escalated identical conflict stays stopped" \
  "grep -q 'action=skip' <<<\"$OUT\" && grep -q 'exact conflict' <<<\"\$OUT\""
OUT="$(conflict_gate GATE_EPISODE_STATUS=escalated GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_IDENTITY="$OTHER_IDENTITY")"
check "a materially changed conflict starts a new episode" \
  "grep -q '^proceed=true' <<<\"$OUT\" && grep -q '^attempt=1$' <<<\"\$OUT\""
OUT="$(conflict_gate GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=2 GATE_EPISODE_IDENTITY="$PIN_IDENTITY")"
check "a repeated identical conflict consumes the next attempt" "grep -q '^attempt=3$' <<<\"$OUT\""
OUT="$(conflict_gate GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=3 GATE_EPISODE_IDENTITY="$PIN_IDENTITY")"
check "conflict attempts exhaust into a public escalation" \
  "grep -q 'action=escalate' <<<\"$OUT\" && grep -q 'acknowledge=public' <<<\"\$OUT\""
OUT="$(conflict_gate GATE_EPISODE_STATUS=failed GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_IDENTITY="$OTHER_IDENTITY")"
check "a changed conflict identity resets attempts" "grep -q '^attempt=1$' <<<\"$OUT\""
OUT="$(conflict_gate GATE_EPISODE_STATUS=in_progress GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_IDENTITY="$PIN_IDENTITY" GATE_EPISODE_UPDATED_AT=999000 GATE_NOW=1000000)"
check "a fresh identical conflict run deduplicates" "grep -q 'already in progress' <<<\"$OUT\""
OUT="$(conflict_gate GATE_REMEDIATION_EVENT=checks-passed GATE_FAILED_CHECKS='' GATE_CHECK_TOTAL=3 GATE_PENDING_CHECKS=0 GATE_PR_MERGEABLE=true GATE_PR_MERGEABLE_STATE=clean GATE_EPISODE_STATUS=completed GATE_EPISODE_ATTEMPT=1 GATE_EPISODE_IDENTITY="$PIN_IDENTITY" GATE_HEAD_RELATION=ahead GATE_EPISODE_LAST_HEAD="$GATE_HEAD_SHA")"
check "a resolved conflict closes its episode when CI and mergeability are green" \
  "grep -q 'action=close-episode' <<<\"$OUT\""

# The reverse direction: the CI lifecycle keeps its own escalation while the
# conflict record is present and cannot reset it.
exact_ci_gate() {
  PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 REMEDIATION_EVENT=checks-failed \
    REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
    APPROVED_BASE_BRANCH=main TRIGGER_ACTOR='github-actions[bot]' MAX_ATTEMPTS=3 CI_FAILING=1 \
    bash "$here/remediation-gate.sh"
}
OUT="$(exact_ci_gate)"
check "an escalated CI episode still stops CI remediation" "grep -q 'action=skip' <<<\"$OUT\""
OUT="$(CI_LINE='' exact_ci_gate)"
check "a conflict escalation does not suppress CI remediation" "grep -q '^proceed=true' <<<\"$OUT\""

echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
