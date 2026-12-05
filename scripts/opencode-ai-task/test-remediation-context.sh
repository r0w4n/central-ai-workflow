#!/usr/bin/env bash
#
# Behavioural tests for fetch-remediation-context.sh: failing-check listing,
# size-capped log excerpts, graceful degradation without log access, and
# untrusted-output handling.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

SHA=1111111111111111111111111111111111111111
CHECKS='{"check_runs":[
  {"name":"Quality assurance / code-and-unit","id":7001,"status":"completed","conclusion":"failure","details_url":"https://example.invalid/7001"},
  {"name":"CodeQL (rust)","id":7002,"status":"completed","conclusion":"failure","details_url":"https://example.invalid/7002"},
  {"name":"fast","id":7003,"status":"completed","conclusion":"success","details_url":""}
]}'
LOG1="$(printf 'step one ok\ngood line\n\033[31m##[error]\033[0mProcess completed with exit code 1\nFAIL drag_test\nstack line 1\nstack line 2\nfinal summary')"

mkdir -p "$tmp/bin"
cat >"$tmp/bin/gh" <<FAKEGH
#!/usr/bin/env bash
case "\$*" in
  *"check-runs"*) echo '${CHECKS}' | jq -r '.check_runs[] | select(.status == "completed") | select(.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "startup_failure" or .conclusion == "action_required") | [.name, (.id | tostring), .details_url, .conclusion] | @tsv' ;;
  *"actions/jobs/7001/logs"*)
    case " \$* " in *" --allow-escape-sequences "*) printf '%s\n' '${LOG1}' ;; *) echo 'terminal escape sequences rejected' >&2; exit 1 ;; esac ;;
  *"actions/jobs/7002/logs"*) echo 'HTTP 403: log access denied' >&2; exit 1 ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"

OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example HEAD_SHA="${SHA}" CONTEXT_DIR="$tmp/ctx" \
  bash "${here}/fetch-remediation-context.sh")"
check "both failing checks are listed" "grep -q '^failed_checks=CodeQL .rust.|Quality assurance / code-and-unit$' <<<\"$OUT\""
check "the passing check is not listed" "! grep -q 'failed_checks=.*fast' <<<\"$OUT\""
check "log excerpts are indented as untrusted data" "grep -q '^    ##\[error\]' '$tmp/ctx/remediation-context.md'"
check "error context is captured" "grep -q 'FAIL drag_test' '$tmp/ctx/remediation-context.md'"
if grep -qF "$(printf '\033')" "$tmp/ctx/remediation-context.md"; then
  ko "ANSI escape sequences are removed before the agent sees logs"
else
  ok "ANSI escape sequences are removed before the agent sees logs"
fi
check "unavailable job logs degrade gracefully with the API error" "grep -q 'could not be downloaded for this check run: HTTP 403: log access denied' '$tmp/ctx/remediation-context.md'"
check "each failed check has a section" "[ \"\$(grep -c '^## Failed check:' '$tmp/ctx/remediation-context.md')\" = 2 ]"
check "details links are included" "grep -q 'https://example.invalid/7001' '$tmp/ctx/remediation-context.md'"

# Browser QA log tails often omit the test name. Download only the known
# browser QA artifact and include bounded Playwright evidence, not raw traces.
cat >"$tmp/bin/gh" <<'FAKEGH'
#!/usr/bin/env bash
case "$*" in
  *"check-runs"*)
    echo '{"check_runs":[{"name":"Browser correctness and accessibility","id":7999,"status":"completed","conclusion":"failure","details_url":"https://github.com/r0w4n/example/actions/runs/8800/job/7999"}]}' |
      jq -r '.check_runs[] | select(.status == "completed") | [.name, (.id | tostring), .details_url, .conclusion] | @tsv'
    ;;
  *"actions/jobs/7999/logs"*)
    echo '##[error]Browser correctness tests failed (see artifact)'
    ;;
  *"run download 8800"*)
    dir=''
    prev=''
    for arg in "$@"; do
      if [ "$prev" = --dir ]; then dir="$arg"; fi
      prev="$arg"
    done
    [ -n "$dir" ] || exit 1
    mkdir -p "$dir/quality-results" "$dir/test-results/failure"
    printf 'Playwright failure: tempo popover exceeds 320px viewport\n' >"$dir/quality-results/latest.md"
    printf 'Expected: <=320 Received: 320.36\n' >"$dir/test-results/failure/error-context.md"
    ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example HEAD_SHA="${SHA}" CONTEXT_DIR="$tmp/browser" \
  bash "${here}/fetch-remediation-context.sh")"
check "consumer check names use the same generic log path" \
  "grep -q 'Browser correctness tests failed' '$tmp/browser/remediation-context.md'"
check "central does not infer or download consumer report formats" \
  "! grep -q 'tempo popover exceeds 320px' '$tmp/browser/remediation-context.md'"
check "no consumer artifacts were extracted" \
  "[ ! -e '$tmp/browser/qa-artifact-7999' ]"

# A check-run listing API failure must not fabricate failures: it aborts with
# an explicit diagnostic instead of degrading to an empty list.
cat >"$tmp/bin/gh" <<'FAKEGH'
#!/usr/bin/env bash
echo 'HTTP 403' >&2
exit 1
FAKEGH
chmod +x "$tmp/bin/gh"
if OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example HEAD_SHA="${SHA}" CONTEXT_DIR="$tmp/ctx2" \
  bash "${here}/fetch-remediation-context.sh" 2>"$tmp/err.txt")"; then
  ko "check-run API failures abort the context retrieval"
else
  ok "check-run API failures abort the context retrieval"
fi
check "the API error names the missing checks scope" "grep -q 'checks: read' '$tmp/err.txt'"
check "the API error is a workflow error annotation" "grep -q '::error::' '$tmp/err.txt'"
check "no fabricated context is written" "[ ! -f '$tmp/ctx2/remediation-context.md' ]"

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
