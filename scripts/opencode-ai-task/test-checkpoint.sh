#!/usr/bin/env bash
# A failed agent's dirty work must survive as a validated patch artifact.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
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
[ "$1" = --kill-after=10s ] && [ "$2" = 35m ] && [ "$3" = opencode ]
count="$(cat "$MOCK_STATE/calls" 2>/dev/null || echo 0)"
count=$((count + 1))
echo "$count" >"$MOCK_STATE/calls"
printf '%s\n' "${!#}" >"$MOCK_STATE/prompt-$count"
case "$MOCK_SCENARIO" in
  recover) [ "$count" -ge 2 ] && exit 0 || exit 124 ;;
  timeout|unsafe) exit 124 ;;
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
printf 'Implement the original issue.\n' >"$tmp/original-prompt.md"
printf 'Original issue requirements\n' >"$tmp/original-spec.md"
run_retry_case() {
  local scenario="$1" expected_rc="$2" expected_calls="$3" expected_checkpoints="$4"
  local state="$tmp/retry-$scenario" rc=0
  mkdir -p "$state"
  PATH="$tmp/mock-bin:$PATH" MOCK_STATE="$state" MOCK_SCENARIO="$scenario" \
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
    grep -q 'Continuation attempt 2 of 3' "$state/prompt-2"
    grep -q 'Do not recreate or reset the branch' "$state/prompt-2"
  fi
  echo "PASS: bounded continuation $scenario"
}
run_retry_case recover 0 2 1
run_retry_case timeout 124 3 2
run_retry_case unsafe 124 1 1
run_retry_case error 42 1 0
