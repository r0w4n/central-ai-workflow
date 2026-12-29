#!/usr/bin/env bash
# A failed agent's dirty work must survive as a validated patch artifact.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
. "$here/local-test-support.sh"
tmp="$(mktemp -d /tmp/checkpoint-tests.XXXXXX)"
trap 'rm -rf "$tmp"' EXIT

git init -q "$tmp/target"
git -C "$tmp/target" config user.name Test
git -C "$tmp/target" config user.email test@example.com
printf 'base\n' >"$tmp/target/README.md"
git -C "$tmp/target" add README.md
git -C "$tmp/target" commit -qm base
base="$(git -C "$tmp/target" rev-parse HEAD)"
git -C "$tmp/target" checkout -q --detach
printf 'changed\n' >>"$tmp/target/README.md"
mkdir -p "$tmp/target/src"
printf 'new source\n' >"$tmp/target/src/module.txt"
echo 'Test issue' >"$tmp/title.txt"

(
  cd "$tmp/target"
  BRANCH=ai/issue-7 BASE_SHA="$base" RUNNER_TEMP="$tmp" \
    PR_SUMMARY_FILE="$tmp/summary.md" bash "$here/checkpoint-on-failure.sh" >/dev/null
  [ "$(git branch --show-current)" = ai/issue-7 ]
  [ -z "$(git status --porcelain)" ]
  git show --stat --oneline HEAD | grep -q 'src/module.txt'
  grep -q 'Incomplete recovery checkpoint' "$tmp/summary.md"
  BRANCH=ai/issue-7 BASE_SHA="$base" ARTIFACT_DIR="$tmp/artifact" \
    PR_SUMMARY_FILE="$tmp/summary.md" ISSUE_TITLE_FILE="$tmp/title.txt" \
    COMPLEXITY=medium MODEL=test-model AUTOMATION_SHA=1111111111111111111111111111111111111111 \
    bash "$here/export-changes.sh" >/dev/null
)
git clone -q "$tmp/target" "$tmp/trusted"
git -C "$tmp/trusted" checkout -q "$base"
ARTIFACT_DIR="$tmp/artifact" TRUSTED_REPO="$tmp/trusted" BASE_SHA="$base" \
  BRANCH=ai/issue-7 ISSUE_NUMBER=7 WORK_DIR="$tmp/validated-work" \
  AUTOMATION_SHA=1111111111111111111111111111111111111111 \
  bash "$here/validate-changes.sh" >/dev/null
grep -q 'new source' "$tmp/validated-work/src/module.txt"
echo 'PASS: interrupted tracked and new work survives fresh validation'

if (cd "$tmp/target" && BRANCH=ai/issue-8 BASE_SHA="$base" RUNNER_TEMP="$tmp" \
  PR_SUMMARY_FILE="$tmp/wrong.md" bash "$here/checkpoint-on-failure.sh" >/dev/null 2>&1); then
  echo 'FAIL: checkpoint accepted the wrong branch' >&2
  exit 1
fi
echo 'PASS: checkpoint refuses an unexpected branch'

# Exercise the trusted retry loop without consuming real model calls or wall
# clock time. The real checkpoint script is tested independently above.
mkdir -p "$tmp/mock-bin" "$tmp/mock-trusted"
cat >"$tmp/mock-bin/timeout" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = --kill-after=10s ] && [ "$2" = 60m ] && [ "$3" = bash ] && [[ "$4" == */run-snapshot-agent.sh ]]
count="$(cat "$MOCK_STATE/calls" 2>/dev/null || echo 0)"
count=$((count + 1))
echo "$count" >"$MOCK_STATE/calls"
printf '%s\n' "${!#}" >"$MOCK_STATE/prompt-$count"
case "$MOCK_SCENARIO" in
  recover) [ "$count" -ge 2 ] && exit 0 || exit 124 ;;
  recover_last) [ "$count" -ge 5 ] && exit 0 || exit 124 ;;
  timeout|unsafe) exit 124 ;;
  diagnostic) printf "registered\n" >"$AI_GUARD_STATE/loaded"; [ "$count" -ge 2 ] && exit 0 || exit 42 ;;
  diagnostic_limit) printf "registered\n" >"$AI_GUARD_STATE/loaded"; exit 42 ;;
  diagnostic_stalled)
    printf "registered\n" >"$AI_GUARD_STATE/loaded"
    printf '%064d\ndiagnostic failed (exit 1; attempt 2)\n' 0 >"$AI_GUARD_STATE/$(printf '%064d' 1).pending"
    exit 42 ;;
  
  error) exit 42 ;;
  *) exit 99 ;;
esac
MOCK
chmod +x "$tmp/mock-bin/timeout"
cat >"$tmp/mock-trusted/checkpoint-on-failure.sh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
echo checkpoint >>"$MOCK_STATE/checkpoints"
[ "$MOCK_SCENARIO" != unsafe ]
MOCK
cp "$here/spend-guard.py" "$tmp/mock-trusted/spend-guard.py"
cp "$here/observe-events.py" "$tmp/mock-trusted/observe-events.py"
cp "$here/model_id.py" "$tmp/mock-trusted/model_id.py"
for required in checkpoint-on-failure.sh spend-guard.py observe-events.py model_id.py; do
  if [ ! -f "$tmp/mock-trusted/$required" ]; then
    echo "FAIL: mock trusted directory is missing $required" >&2
    exit 1
  fi
done
printf 'Implement the original issue.\n' >"$tmp/original-prompt.md"
printf 'Original issue requirements\n' >"$tmp/original-spec.md"
run_retry_case() {
  local scenario="$1" expected_rc="$2" expected_calls="$3" expected_checkpoints="$4"
  local state="$tmp/retry-$scenario" rc=0
  mkdir -p "$state/guard"
  # Only diagnostic scenarios simulate a registered hook; plain exit 42 is not retryable.
  local guard_state=""
  case "$scenario" in diagnostic|diagnostic_limit|diagnostic_stalled) guard_state="$state/guard" ;; esac
  GITHUB_WORKSPACE="$tmp/target" AI_GUARD_STATE="$guard_state" PATH="$tmp/mock-bin:$PATH" MOCK_STATE="$state" MOCK_SCENARIO="$scenario" \
    TRUSTED_SCRIPTS="$tmp/mock-trusted" BRANCH=ai/issue-7 BASE_SHA="$base" \
    SPEC_FILE="$tmp/original-spec.md" INSTRUCTIONS_FILE="$tmp/original-prompt.md" \
    PR_SUMMARY_FILE="$state/summary.md" MODEL=test-model MODEL_VARIANT=high \
    bash "$here/run-implementation-with-retries.sh" >"$state/output" || rc=$?
  [ "$rc" -eq "$expected_rc" ]
  [ "$(cat "$state/calls")" -eq "$expected_calls" ]
  local checkpoint_count=0
  if [ -f "$state/checkpoints" ]; then
    checkpoint_count="$(wc -l <"$state/checkpoints")"
  fi
  [ "$checkpoint_count" -eq "$expected_checkpoints" ]
  if [ "$expected_calls" -gt 1 ]; then
    grep -q 'Implement the original issue' "$state/prompt-2"
    grep -q 'Continuation attempt 2 of 5' "$state/prompt-2"
    grep -q 'Do not recreate or reset the branch' "$state/prompt-2"
  fi
  echo "PASS: bounded continuation $scenario"
}
run_retry_case recover 0 2 1
run_retry_case recover_last 0 5 4
run_retry_case timeout 124 5 4
run_retry_case unsafe 124 1 1
run_retry_case error 42 1 0
run_retry_case diagnostic 0 2 1
run_retry_case diagnostic_limit 42 5 4
run_retry_case diagnostic_stalled 42 2 1

# Integration: real GNU timeout, real git checkpoint, and a deterministic
# stand-in for OpenCode. Shorten only the test deadline, not production.
ensure_timeout "$tmp/host-bin"
PATH="$tmp/host-bin:$PATH"
real_timeout="$(command -v timeout)"
mkdir -p "$tmp/real-bin"
cat >"$tmp/real-bin/timeout" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = --kill-after=10s ] && [ "$2" = 60m ] && [ "$3" = bash ] && [[ "$4" == */run-snapshot-agent.sh ]]
rc=0
"$REAL_TIMEOUT" --kill-after=0.2s 2s opencode "${@:5}" || rc=$?
printf '%s\n' "$rc" >>"$REAL_STATE/exit-codes"
exit "$rc"
MOCK
cat >"$tmp/real-bin/opencode" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
if [ ! -e "$REAL_STATE/started" ]; then
  if [ "$REAL_SCENARIO" = forced ]; then
    trap '' TERM
  else
    trap 'exit 0' TERM
  fi
  [ "$(git branch --show-current)" = "$BRANCH" ]
  printf 'interrupted source\n' > source.txt
  touch "$REAL_STATE/started"
  while :; do sleep 1; done
fi
[ "$(git branch --show-current)" = "$BRANCH" ]
[ "$(git log -1 --format=%s)" = 'wip: preserve interrupted AI task checkpoint' ]
[ -z "$(git status --porcelain)" ]
grep -qx 'interrupted source' source.txt
[[ "${!#}" == *'Continuation attempt 2 of 5'* ]]
printf 'finished source\n' >>source.txt
printf 'completed validation\n' >"$PR_SUMMARY_FILE"
MOCK
chmod +x "$tmp/real-bin/timeout" "$tmp/real-bin/opencode"

run_real_case() {
  local scenario="$1" expected_rc="$2"
  local state="$tmp/real-$scenario" base_sha
  mkdir -p "$state"
  git init -q "$state/repo"
  git -C "$state/repo" config user.name Test
  git -C "$state/repo" config user.email test@example.com
  git -C "$state/repo" commit --allow-empty -qm base
  base_sha="$(git -C "$state/repo" rev-parse HEAD)"
  (
    cd "$state/repo"
    BRANCH=ai/issue-9 BASE_SHA="$base_sha" bash "$here/prepare-implementation-workspace.sh"
    PATH="$tmp/real-bin:$PATH" REAL_TIMEOUT="$real_timeout" REAL_STATE="$state" \
      REAL_SCENARIO="$scenario" TRUSTED_SCRIPTS="$here" BRANCH=ai/issue-9 \
      BASE_SHA="$base_sha" RUNNER_TEMP="$state" SPEC_FILE="$tmp/original-spec.md" \
      INSTRUCTIONS_FILE="$tmp/original-prompt.md" PR_SUMMARY_FILE="$state/summary.md" \
      MODEL=test-model MODEL_VARIANT=high bash "$here/run-implementation-with-retries.sh"
    BRANCH=ai/issue-9 BASE_SHA="$base_sha" ISSUE_NUMBER=9 RUNNER_TEMP="$state" bash "$here/capture-implementation.sh"
    [ "$(git rev-list --count "$base_sha"..HEAD)" -eq 2 ]
    [ -z "$(git status --porcelain)" ]
    grep -qx 'finished source' source.txt
    grep -qx 'completed validation' "$state/summary.md"
    BRANCH=ai/issue-9 BASE_SHA="$base_sha" ARTIFACT_DIR="$state/artifact" \
      PR_SUMMARY_FILE="$state/summary.md" ISSUE_TITLE_FILE="$tmp/title.txt" \
      COMPLEXITY=medium MODEL=test-model AUTOMATION_SHA=1111111111111111111111111111111111111111 \
      bash "$here/export-changes.sh" >/dev/null
  )
  printf '%s\n0\n' "$expected_rc" >"$state/expected-exits"
  cmp "$state/expected-exits" "$state/exit-codes"
  git clone -q "$state/repo" "$state/trusted"
  git -C "$state/trusted" checkout -q "$base_sha"
  ARTIFACT_DIR="$state/artifact" TRUSTED_REPO="$state/trusted" BASE_SHA="$base_sha" \
    BRANCH=ai/issue-9 ISSUE_NUMBER=9 WORK_DIR="$state/validated-work" \
    AUTOMATION_SHA=1111111111111111111111111111111111111111 \
    bash "$here/validate-changes.sh" >/dev/null
  grep -qx 'interrupted source' "$state/validated-work/source.txt"
  grep -qx 'finished source' "$state/validated-work/source.txt"
  echo "PASS: real timeout $scenario ($expected_rc) resumes and validates"
}
run_real_case graceful 124
run_real_case forced 137
