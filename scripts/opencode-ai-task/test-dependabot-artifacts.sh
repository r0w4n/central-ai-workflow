#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export TASK_MODE=revision PR_KIND=dependabot ISSUE_NUMBER=0 PR_NUMBER=84 COMMENT_ID=123
export BRANCH=dependabot/cargo/sha2 AUTOMATION_SHA=1111111111111111111111111111111111111111 COMPLEXITY=medium MODEL=test
export ARTIFACT_DIR="$tmp/artifact" TRUSTED_REPO="$tmp/repo" WORK_DIR="$tmp/work" VALIDATED_OUT="$tmp/validated"
git init -q -b main "$TRUSTED_REPO"
cd "$TRUSTED_REPO"
git config user.email test@example.com
git config user.name test
printf 'version 1\n' >Cargo.lock
git add Cargo.lock
git commit -qm base
git checkout -qb "$BRANCH"
printf 'version 2\n' >Cargo.lock
git commit -qam 'Dependabot update'
export BASE_SHA="$(git rev-parse HEAD)"
export TARGET_SHA="$(git rev-parse main)"
printf 'compatibility fix\n' >fix.txt
git add fix.txt
git commit -qm 'fix compatibility'
bash "$here/export-changes.sh"
jq -e '.pr_kind == "dependabot" and .issue_number == "0" and .pr_number == 84 and .comment_id == 123' "$ARTIFACT_DIR/meta.json"
git checkout -q "$BASE_SHA"
bash "$here/validate-changes.sh"
[ -f "$VALIDATED_OUT/meta.json" ]
[ "$(git -C "$WORK_DIR" show HEAD:Cargo.lock)" = 'version 2' ]
[ "$(git -C "$WORK_DIR" show HEAD:fix.txt)" = 'compatibility fix' ]
reject() { if "$@"; then echo "unexpected success: $*" >&2; exit 1; fi; }
reject env PR_KIND=ai bash "$here/validate-changes.sh"
reject env ISSUE_NUMBER=84 bash "$here/validate-changes.sh"
reject env COMMENT_ID=124 bash "$here/validate-changes.sh"
reject env TASK_MODE=implementation bash "$here/validate-changes.sh"
reject env BRANCH=dependabot/cargo/other bash "$here/validate-changes.sh"
git checkout -q "$BRANCH"
printf 'version 1\n' >Cargo.lock
git commit -qam 'attempt to undo dependency update'
bash "$here/export-changes.sh"
git checkout -q "$BASE_SHA"
reject bash "$here/validate-changes.sh"
git checkout -q "$BRANCH"
git reset -q --hard HEAD^
mkdir -p .github/workflows
printf 'forbidden\n' >.github/workflows/unsafe.yml
git add .github/workflows/unsafe.yml
git commit -qm 'forbidden change'
bash "$here/export-changes.sh"
git checkout -q "$BASE_SHA"
reject bash "$here/validate-changes.sh"
# Reject rewritten Dependabot history until dependency-preservation checks
# and a separately authorised rebase publication path are available.
git checkout -q main
printf 'main advance\n' >main.txt
git add main.txt
git commit -qm 'advance main'
export TARGET_SHA="$(git rev-parse HEAD)"
git checkout -q "$BRANCH"
git reset -q --hard "$TARGET_SHA"
printf 'replacement\n' >Cargo.lock
git commit -qam 'rewrite dependency update'
reject bash "$here/export-changes.sh"
echo 'Dependabot artifact identity and isolation tests passed.'
