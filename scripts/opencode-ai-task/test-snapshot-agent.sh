#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/local-test-support.sh"
require_bwrap "snapshot agent"

# Use runner temp (not /tmp, which the sandbox gives a private mount).
tmp="$(mktemp -d "${RUNNER_TEMP:-$HOME}/snapshot-test.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
export GITHUB_WORKSPACE="$tmp/work" RUNNER_TEMP="$tmp/temp" BRANCH=ai/issue-180 ISSUE_NUMBER=180
mkdir -p "$GITHUB_WORKSPACE" "$RUNNER_TEMP" "$tmp/bin" "$tmp/trusted"
export TRUSTED_SCRIPTS="$tmp/trusted" SPEC_FILE="$tmp/spec" INSTRUCTIONS_FILE="$tmp/instructions"
echo spec >"$SPEC_FILE"; echo instructions >"$INSTRUCTIONS_FILE"
git init -q "$GITHUB_WORKSPACE"
cd "$GITHUB_WORKSPACE"
git config user.name Test; git config user.email test@example.com
echo base >source.txt; git add .; git commit -qm base
export BASE_SHA="$(git rev-parse HEAD)"
git remote add origin https://github.com/example/example.git
# A moving upstream is irrelevant: branch must start at the pinned commit.
git switch -qc other
echo upstream >upstream.txt; git add .; git commit -qm upstream
git switch -q --detach "$BASE_SHA"
bash "$here/prepare-implementation-workspace.sh"
[ "$(git rev-parse HEAD)" = "$BASE_SHA" ]
[ -z "$(git remote)" ]
cat >"$tmp/bin/opencode" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${GH_TOKEN:-}" ] && [ -z "${GITHUB_TOKEN:-}" ]
[ "${CENTRAL_AI_WORKFLOW:-}" = true ]
[ "${AI_TASK_MODE:-}" = "${TASK_MODE:-implementation}" ]
[ -z "$(git remote)" ]
[ "$(git rev-parse HEAD)" = "$BASE_SHA" ]
if git switch -c unwanted; then exit 1; fi
if git remote add origin https://github.com/example/example.git; then exit 1; fi
if printf 'corrupt' >.git/HEAD; then exit 1; fi
echo "implemented-${AI_TASK_MODE}" >source.txt
if git add source.txt; then exit 1; fi
git diff -- source.txt | grep -q implemented
MOCK
chmod +x "$tmp/bin/opencode"
PATH="$tmp/bin:$PATH" GH_TOKEN=fake GITHUB_TOKEN=fake bash "$here/run-snapshot-agent.sh"
[ "$(git rev-parse HEAD)" = "$BASE_SHA" ]
bash "$here/capture-implementation.sh"
[ "$(git rev-parse HEAD^)" = "$BASE_SHA" ]
[ "$(git rev-list --count "$BASE_SHA"..HEAD)" -eq 1 ]
[ -z "$(git status --porcelain)" ]
grep -qx implemented-implementation source.txt
for mode in revision remediation; do
  export TASK_MODE="$mode" PR_NUMBER=182
  export BASE_SHA="$(git rev-parse HEAD)"
  PATH="$tmp/bin:$PATH" GH_TOKEN=fake GITHUB_TOKEN=fake bash "$here/run-snapshot-agent.sh" || exit 1
  # Restore the unchanged file to exercise the legitimate no-change path.
  git restore source.txt
  bash "$here/capture-implementation.sh"
  [ "$(git rev-parse HEAD)" = "$BASE_SHA" ]
  echo "$mode" >source.txt
  bash "$here/capture-implementation.sh"
  [ "$(git rev-parse HEAD^)" = "$BASE_SHA" ]
  [ -z "$(git status --porcelain)" ]
done
echo 'PASS: coding agents cannot mutate target Git state; trusted capture retains pinned base'
