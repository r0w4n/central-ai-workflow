#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export RUNNER_TEMP="$tmp" BRANCH=ai/issue-180 ISSUE_NUMBER=180 PR_NUMBER=182 COMMENT_ID=10
export TASK_MODE=revision PR_KIND=ai COMPLEXITY=medium MODEL=test AUTOMATION_SHA=test
export PR_SUMMARY_FILE="$tmp/summary" ARTIFACT_DIR="$tmp/artifact"
echo summary >"$PR_SUMMARY_FILE"
git init -q "$tmp/work"
cd "$tmp/work"
git config user.name Test; git config user.email test@example.com
echo original >source.txt; git add .; git commit -qm base
common="$(git rev-parse HEAD)"
git switch -qc upstream
echo upstream >source.txt; echo independent >upstream.txt; git add .; git commit -qm upstream
export TARGET_SHA="$(git rev-parse HEAD)"
git switch -qc old-pr "$common"
echo feature >source.txt; echo retained >feature.txt; git add .; git commit -qm feature
export BASE_SHA="$(git rev-parse HEAD)"
git clone -q . "$tmp/trusted"
git -C "$tmp/trusted" checkout -q --detach "$BASE_SHA"
git remote add origin https://github.com/example/example.git
for TASK_MODE in revision remediation; do
  export TASK_MODE
  git switch -q --detach "$BASE_SHA"
  git branch -D "$BRANCH" >/dev/null 2>&1 || true
  bash "$here/prepare-implementation-workspace.sh"
  [ "$(git rev-parse HEAD)" = "$TARGET_SHA" ]
  [ -z "$(git remote)" ]
  [ ! -e .git/MERGE_HEAD ]
  grep -q "^<<<<<<<" source.txt
  grep -qx retained feature.txt
  grep -qx independent upstream.txt
  if bash "$here/capture-implementation.sh"; then echo "accepted unresolved conflict"; exit 1; fi
  if bash "$here/checkpoint-on-failure.sh"; then echo "published interrupted conflict"; exit 1; fi
  printf "upstream and feature\n" >source.txt
  bash "$here/capture-implementation.sh"
  [ "$(git rev-parse HEAD^)" = "$TARGET_SHA" ]
  [ -z "$(git status --porcelain)" ]
  bash "$here/export-changes.sh"
  grep -q "\"patch_base_sha\": \"$TARGET_SHA\"" "$ARTIFACT_DIR/meta.json"
  TRUSTED_REPO="$tmp/trusted" WORK_DIR="$tmp/validation" bash "$here/validate-changes.sh"
  grep -qx "upstream and feature" "$tmp/validation/source.txt"
  grep -qx retained "$tmp/validation/feature.txt"
  grep -qx independent "$tmp/validation/upstream.txt"
  rm -f .git/central-conflict-target
done
echo "PASS: trusted conflict handoff, unresolved rejection and fresh validation"
