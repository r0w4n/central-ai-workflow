#!/usr/bin/env bash
# Behaviour of the stable delivery-status interface with a stubbed reporter.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/delivery-status-tests.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

pass=0
fail=0
check() { if eval "$2"; then pass=$((pass + 1)); echo "PASS: $1"; else fail=$((fail + 1)); echo "FAIL: $1"; fi; }

cat >"$tmp/report.py" <<'STUB'
#!/usr/bin/env python3
import os, sys
with open(os.environ["STUB_LOG"], "a") as out:
    out.write(" ".join(sys.argv[1:]) + "\n")
sys.exit(int(os.environ.get("STUB_RC", "0")))
STUB

export GITHUB_REPOSITORY=r0w4n/central-ai-workflow
export GITHUB_RUN_ID=123 GITHUB_RUN_ATTEMPT=1 GITHUB_SERVER_URL=https://github.com
export GITHUB_WORKFLOW='OpenCode AI task' GITHUB_JOB=prepare
export DELIVERY_REPORT_SCRIPT="$tmp/report.py"
export STUB_LOG="$tmp/calls.log"
: >"$STUB_LOG"

out="$(unset PR_NUMBER; bash "$here/delivery-status.sh" start implementation)"
check "no pull request is a no-op" "[ ! -s '$STUB_LOG' ] && grep -q 'issue-level reporting' <<<'$out'"

out="$(PR_NUMBER=0 bash "$here/delivery-status.sh" start implementation)"
check "pull request zero is a no-op" "[ ! -s '$STUB_LOG' ]"

PR_NUMBER=120 MODEL=test-model MODEL_VARIANT=high AUTO_REVIEW_ROUND=2 \
  DELIVERY_REASON='agent timed out' DELIVERY_NEXT='resume from checkpoint' \
  bash "$here/delivery-status.sh" stage implementation failed >/dev/null
line="$(tail -n 1 "$STUB_LOG")"
check "stage mode forwards the explicit status and evidence" \
  "grep -q '^stage ' <<<'$line' && grep -q -- '--stage implementation' <<<'$line' && grep -q -- '--status failed' <<<'$line' && grep -q -- '--run-id 123' <<<'$line' && grep -q -- '--attempt 1' <<<'$line' && grep -q -- '--model test-model' <<<'$line' && grep -q -- '--effort high' <<<'$line' && grep -q -- '--round 2' <<<'$line' && grep -q -- '--reason agent timed out' <<<'$line' && grep -q -- '--next resume from checkpoint' <<<'$line'"

: >"$STUB_LOG"
PR_NUMBER=120 bash "$here/delivery-status.sh" reconcile implementation >/dev/null
line="$(tail -n 1 "$STUB_LOG")"
check "reconcile mode omits an explicit status" \
  "grep -q '^reconcile ' <<<'$line' && ! grep -q -- '--status' <<<'$line'"

: >"$STUB_LOG"
PR_NUMBER=120 STUB_RC=7 bash "$here/delivery-status.sh" start implementation >/dev/null 2>&1
check "a reporting failure does not fail delivery" "[ '$?' -eq 0 ]"
if PR_NUMBER=120 STUB_RC=7 DELIVERY_STRICT=1 bash "$here/delivery-status.sh" start implementation >/dev/null 2>&1; then
  check "strict test mode propagates a reporting failure" "false"
else
  check "strict test mode propagates a reporting failure" "true"
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
