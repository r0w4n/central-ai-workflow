#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export GITHUB_WORKSPACE="$tmp/repo" RUNNER_TEMP="$tmp" TRUSTED_SCRIPTS="$here"
export AI_GUARD_STATE="$tmp/central-diagnostic-state"
mkdir -p "$AI_GUARD_STATE"
git init -q "$GITHUB_WORKSPACE"
cd "$GITHUB_WORKSPACE"
git config user.name Test
git config user.email test@example.com
echo base >source.txt
git add source.txt
git commit -qm base
export BASE_SHA="$(git rev-parse HEAD)"
source "$here/diagnostic-session.sh"
start_diagnostic_attempt
guard() { bash "$here/diagnostic-guard.sh" /bin/bash "$1" "${2:-65000}"; }
expect() {
  local wanted="$1" rc=0
  shift
  "$@" || rc=$?
  if [ "$rc" -ne "$wanted" ]; then
    echo "Expected exit $wanted, got $rc" >&2
    exit 1
  fi
}
# Real timeout with a shortened requested deadline. Preserve the child's
# output and exit code; an unchanged third attempt cannot execute.
cmd='echo useful-output; sleep 30'
expect 124 guard "$cmd" 5000
expect 124 guard "$cmd" 5000
expect 75 guard "$cmd" 5000
echo 'PASS: real blocked command bounded, repeated execution refused'
# The state survives a new agent attempt.
start_diagnostic_attempt
expect 75 guard "$cmd" 5000
printf 'registered\n' >"$AI_GUARD_STATE/loaded"
expect 42 finish_diagnostic_attempt 0
expect 124 finish_diagnostic_attempt 124
# An actual tracked patch allows a focused retry; committing the same patch
# does not reset the retry allowance.
echo fix >>source.txt
expect 124 guard "$cmd" 5000
git commit -qam checkpoint
expect 124 guard "$cmd" 5000
expect 75 guard "$cmd" 5000
echo 'PASS: repeat state persists through attempts and equivalent checkpoint commits'
# Preserve normal status and a genuinely successful retry after a code fix.
cmd='grep -qx corrected source.txt'
expect 1 guard "$cmd"
expect 1 guard "$cmd"
expect 75 guard "$cmd"
printf 'corrected\n' >source.txt
expect 0 guard "$cmd"
echo 'PASS: fixed command can succeed without suppressing other failures'
# New files are source evidence even before staging. Changes to the new
# test must grant a fresh attempt, while checkpointing the same contents does not.
rm -f "$AI_GUARD_STATE"/*.pending
printf 'bad\n' >new-test.txt
cmd='grep -qx good new-test.txt'
expect 1 guard "$cmd"
expect 1 guard "$cmd"
expect 75 guard "$cmd"
fingerprint_before="$(python3 "$here/diagnostic-evidence.py" "$GITHUB_WORKSPACE" "$BASE_SHA")"
printf 'good\n' >new-test.txt
fingerprint_after="$(python3 "$here/diagnostic-evidence.py" "$GITHUB_WORKSPACE" "$BASE_SHA")"
[ "$fingerprint_before" != "$fingerprint_after" ]
expect 0 guard "$cmd"
expect 0 finish_diagnostic_attempt 0
git add new-test.txt
git commit -qm 'checkpoint new test'
[ "$fingerprint_after" = "$(python3 "$here/diagnostic-evidence.py" "$GITHUB_WORKSPACE" "$BASE_SHA")" ]
echo 'PASS: untracked changes count as evidence, checkpoint identity is stable'
# An unrelated pass cannot clear an older blocker, even on changed source.
cmd=
expect 1 guard $'# ai-project-check: current failure\nfalse # current'
expect 42 finish_diagnostic_attempt 0
# A successful retry of the very same check clears its own record.
cmd=$'# ai-project-check: current verification\ntest -e "$RUNNER_TEMP/verified"'
expect 1 guard "$cmd"
touch "$RUNNER_TEMP/verified"
expect 0 guard "$cmd"
# Unrelated current failures still block.
expect 42 finish_diagnostic_attempt 0
echo 'PASS: unrelated success cannot clear a blocker; exact relevant rerun resolves it'
# Inspect production caps without waiting five minutes.
mkdir -p "$tmp/mock-bin"
cat >"$tmp/mock-bin/timeout" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$2"
MOCK
chmod +x "$tmp/mock-bin/timeout"
[ "$(PATH="$tmp/mock-bin:$PATH" guard 'echo ordinary')" = 58s ]
[ "$(PATH="$tmp/mock-bin:$PATH" guard $'# ai-project-check: full focused build\necho project-check' 305000)" = 298s ]
# Last five minutes: only short finalization commands.
export AI_GUARD_ATTEMPT_START="$(( $(date +%s) - 1801 ))"
expect 75 guard 'echo more diagnostics'
expect 0 guard 'git status'
expect 75 guard 'git status; echo bypass'
echo 'PASS: default cap, explicit longer check and finalization window'
# A command in scratch storage must not fail because the current directory
# is outside the Git repo.
start_diagnostic_attempt
(cd "$tmp" && expect 0 guard 'echo scratch')
# Exercise the real plugin callback with a mocked OpenCode V2 registration.
node --input-type=module - "$here/diagnostic-plugin/index.js" <<'JS'
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const plugin = (await import(pathToFileURL(process.argv[2]).href)).default;
let hook;
await plugin.setup({shell: {hook: async (name, cb) => {
  assert.equal(name, 'create.before'); hook = cb;
}}});
for (const [command, cap] of [['echo "hello world"', 65000], ['# ai-project-check: build\necho build', 305000]]) {
  const event = {command, cwd: process.cwd(), timeout: 600000, shell: '/bin/bash', env: {}};
  hook(event);
  assert.equal(event.timeout, cap);
  assert.ok(event.command.includes('diagnostic-guard.sh'));
  assert.equal(event.env.AI_GUARD_STATE, process.env.AI_GUARD_STATE);
}
console.log('PASS: shell lifecycle hook caps and wraps both paths');
JS
# All modes go through the same preparation and final status gate. Existing
# checkpoint/publishing tests continue to run in the same central CI suite.
workflow="$here/../../.github/workflows/opencode-ai-task.yml"
grep -q 'prepare_diagnostic_guard' "$workflow"
grep -q 'finish_diagnostic_attempt "\$rc"' "$workflow"
grep -q 'start_diagnostic_attempt' "$here/run-implementation-with-retries.sh"
grep -q 'finish_diagnostic_attempt "\$rc"' "$here/run-implementation-with-retries.sh"
echo 'PASS: implementation, revision and remediation use the common guard'
# ai-project-check: original verification\ngrep -qx fixed source.txt'
expect 1 guard "$cmd"
signature="$(diagnostic_retry_signature)"
[ "$signature" = "$(diagnostic_retry_signature)" ]
printf 'fixed\n' >source.txt
[ "$signature" != "$(diagnostic_retry_signature)" ]
expect 42 finish_diagnostic_attempt 0
expect 0 guard 
expect 1 guard $'# ai-project-check: current failure\nfalse # current'
expect 42 finish_diagnostic_attempt 0
# A successful retry of the very same check clears its own record.
cmd=$'# ai-project-check: current verification\ntest -e "$RUNNER_TEMP/verified"'
expect 1 guard "$cmd"
touch "$RUNNER_TEMP/verified"
expect 0 guard "$cmd"
# Unrelated current failures still block.
expect 42 finish_diagnostic_attempt 0
echo 'PASS: historical failures are auditable; current failures remain blocking'
# Inspect production caps without waiting five minutes.
mkdir -p "$tmp/mock-bin"
cat >"$tmp/mock-bin/timeout" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$2"
MOCK
chmod +x "$tmp/mock-bin/timeout"
[ "$(PATH="$tmp/mock-bin:$PATH" guard 'echo ordinary')" = 58s ]
[ "$(PATH="$tmp/mock-bin:$PATH" guard $'# ai-project-check: full focused build\necho project-check' 305000)" = 298s ]
# Last five minutes: only short finalization commands.
export AI_GUARD_ATTEMPT_START="$(( $(date +%s) - 1801 ))"
expect 75 guard 'echo more diagnostics'
expect 0 guard 'git status'
expect 75 guard 'git status; echo bypass'
echo 'PASS: default cap, explicit longer check and finalization window'
# A command in scratch storage must not fail because the current directory
# is outside the Git repo.
start_diagnostic_attempt
(cd "$tmp" && expect 0 guard 'echo scratch')
# Exercise the real plugin callback with a mocked OpenCode V2 registration.
node --input-type=module - "$here/diagnostic-plugin/index.js" <<'JS'
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const plugin = (await import(pathToFileURL(process.argv[2]).href)).default;
let hook;
await plugin.setup({shell: {hook: async (name, cb) => {
  assert.equal(name, 'create.before'); hook = cb;
}}});
for (const [command, cap] of [['echo "hello world"', 65000], ['# ai-project-check: build\necho build', 305000]]) {
  const event = {command, cwd: process.cwd(), timeout: 600000, shell: '/bin/bash', env: {}};
  hook(event);
  assert.equal(event.timeout, cap);
  assert.ok(event.command.includes('diagnostic-guard.sh'));
  assert.equal(event.env.AI_GUARD_STATE, process.env.AI_GUARD_STATE);
}
console.log('PASS: shell lifecycle hook caps and wraps both paths');
JS
# All modes go through the same preparation and final status gate. Existing
# checkpoint/publishing tests continue to run in the same central CI suite.
workflow="$here/../../.github/workflows/opencode-ai-task.yml"
grep -q 'prepare_diagnostic_guard' "$workflow"
grep -q 'finish_diagnostic_attempt "\$rc"' "$workflow"
grep -q 'start_diagnostic_attempt' "$here/run-implementation-with-retries.sh"
grep -q 'finish_diagnostic_attempt "\$rc"' "$here/run-implementation-with-retries.sh"
echo 'PASS: implementation, revision and remediation use the common guard'
# ai-project-check: unrelated build\ntrue'
expect 42 finish_diagnostic_attempt 0
expect 0 guard "$cmd"
expect 0 finish_diagnostic_attempt 0
expect 1 guard $'# ai-project-check: current failure\nfalse # current'
expect 42 finish_diagnostic_attempt 0
# A successful retry of the very same check clears its own record.
cmd=$'# ai-project-check: current verification\ntest -e "$RUNNER_TEMP/verified"'
expect 1 guard "$cmd"
touch "$RUNNER_TEMP/verified"
expect 0 guard "$cmd"
# Unrelated current failures still block.
expect 42 finish_diagnostic_attempt 0
echo 'PASS: historical failures are auditable; current failures remain blocking'
# Inspect production caps without waiting five minutes.
mkdir -p "$tmp/mock-bin"
cat >"$tmp/mock-bin/timeout" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$2"
MOCK
chmod +x "$tmp/mock-bin/timeout"
[ "$(PATH="$tmp/mock-bin:$PATH" guard 'echo ordinary')" = 58s ]
[ "$(PATH="$tmp/mock-bin:$PATH" guard $'# ai-project-check: full focused build\necho project-check' 305000)" = 298s ]
# Last five minutes: only short finalization commands.
export AI_GUARD_ATTEMPT_START="$(( $(date +%s) - 1801 ))"
expect 75 guard 'echo more diagnostics'
expect 0 guard 'git status'
expect 75 guard 'git status; echo bypass'
echo 'PASS: default cap, explicit longer check and finalization window'
# A command in scratch storage must not fail because the current directory
# is outside the Git repo.
start_diagnostic_attempt
(cd "$tmp" && expect 0 guard 'echo scratch')
# Exercise the real plugin callback with a mocked OpenCode V2 registration.
node --input-type=module - "$here/diagnostic-plugin/index.js" <<'JS'
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const plugin = (await import(pathToFileURL(process.argv[2]).href)).default;
let hook;
await plugin.setup({shell: {hook: async (name, cb) => {
  assert.equal(name, 'create.before'); hook = cb;
}}});
for (const [command, cap] of [['echo "hello world"', 65000], ['# ai-project-check: build\necho build', 305000]]) {
  const event = {command, cwd: process.cwd(), timeout: 600000, shell: '/bin/bash', env: {}};
  hook(event);
  assert.equal(event.timeout, cap);
  assert.ok(event.command.includes('diagnostic-guard.sh'));
  assert.equal(event.env.AI_GUARD_STATE, process.env.AI_GUARD_STATE);
}
console.log('PASS: shell lifecycle hook caps and wraps both paths');
JS
# All modes go through the same preparation and final status gate. Existing
# checkpoint/publishing tests continue to run in the same central CI suite.
workflow="$here/../../.github/workflows/opencode-ai-task.yml"
grep -q 'prepare_diagnostic_guard' "$workflow"
grep -q 'finish_diagnostic_attempt "\$rc"' "$workflow"
grep -q 'start_diagnostic_attempt' "$here/run-implementation-with-retries.sh"
grep -q 'finish_diagnostic_attempt "\$rc"' "$here/run-implementation-with-retries.sh"
echo 'PASS: implementation, revision and remediation use the common guard'
