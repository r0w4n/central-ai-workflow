#!/usr/bin/env bash

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

export AUTOMATION_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
export COMPLEXITY=medium
export MODEL=test/model
export GH_TOKEN=dummy-token
BRANCH=ai/issue-17

make_commit_artifact() {
  local trusted="$1" agent="$2" base="$3" comment_id="$4" text="$5" out="$6" mode="${7:-revision}"
  git clone -q "$trusted" "$agent"
  git -C "$agent" checkout -q --detach "$base"
  git -C "$agent" checkout -q -b "$BRANCH"
  git -C "$agent" config user.name agent
  git -C "$agent" config user.email agent@example.com
  printf '%s\n' "$text" >>"$agent/app.txt"
  git -C "$agent" add app.txt
  git -C "$agent" commit -q -m "fix: revision from comment $comment_id"
  printf 'Revision %s implemented and tested.\n' "$comment_id" >"$tmp/summary-$comment_id.md"
  printf 'Original issue\n' >"$tmp/title-$comment_id.txt"
  (
    cd "$agent"
    TASK_MODE="$mode" PR_NUMBER=42 COMMENT_ID="$comment_id" ISSUE_NUMBER=17 \
      BRANCH="$BRANCH" BASE_SHA="$base" ARTIFACT_DIR="$out" \
      PR_SUMMARY_FILE="$tmp/summary-$comment_id.md" ISSUE_TITLE_FILE="$tmp/title-$comment_id.txt" \
      bash "$here/export-changes.sh" >/dev/null
  )
}

validate_and_apply() {
  local trusted="$1" base="$2" comment_id="$3" artifact="$4" prefix="$5" mode="${6:-revision}"
  TASK_MODE="$mode" PR_NUMBER=42 COMMENT_ID="$comment_id" ISSUE_NUMBER=17 \
    BRANCH="$BRANCH" BASE_SHA="$base" ARTIFACT_DIR="$artifact" TRUSTED_REPO="$trusted" \
    WORK_DIR="$tmp/${prefix}-validate" VALIDATED_OUT="$tmp/${prefix}-validated" \
    bash "$here/validate-changes.sh" >/dev/null
  TASK_MODE="$mode" PR_NUMBER=42 COMMENT_ID="$comment_id" ISSUE_NUMBER=17 \
    BRANCH="$BRANCH" BASE_SHA="$base" ARTIFACT_DIR="$tmp/${prefix}-validated" TRUSTED_REPO="$trusted" \
    WORK_DIR="$tmp/${prefix}-publish" bash "$here/apply-validated.sh" >"$tmp/${prefix}-apply.out"
}

write_fake_gh() {
  local head="$1"
  cat >"$tmp/bin/gh" <<FAKEGH
#!/bin/sh
echo "\$*" >>"$tmp/gh.log"
if [ "\$1" = api ]; then
  printf '%s\n' '{"state":"open","merged":false,"base":{"ref":"main"},"head":{"ref":"ai/issue-17","sha":"$head","repo":{"full_name":"r0w4n/example"}}}'
  exit 0
fi
echo "unexpected gh call" >&2
exit 1
FAKEGH
  chmod +x "$tmp/bin/gh"
}

mkdir -p "$tmp/bin"
git init -q "$tmp/trusted"
git -C "$tmp/trusted" config user.name test
git -C "$tmp/trusted" config user.email test@example.com
printf 'base\n' >"$tmp/trusted/app.txt"
git -C "$tmp/trusted" add app.txt
git -C "$tmp/trusted" commit -q -m base
BASE1="$(git -C "$tmp/trusted" rev-parse HEAD)"
git init -q --bare "$tmp/remote.git"
git -C "$tmp/trusted" push -q "$tmp/remote.git" "$BASE1:refs/heads/$BRANCH"

make_commit_artifact "$tmp/trusted" "$tmp/agent1" "$BASE1" 9001 first "$tmp/artifact1"
validate_and_apply "$tmp/trusted" "$BASE1" 9001 "$tmp/artifact1" first
WORK1="$(sed -n 's/^WORK=//p' "$tmp/first-apply.out")"
# Both incomplete task modes must preserve actual validated changes without
# advancing the PR head or returning a completed revision/publication result.
make_commit_artifact "$tmp/trusted" "$tmp/remediation-agent" "$BASE1" 0 remediation "$tmp/remediation-artifact" remediation
validate_and_apply "$tmp/trusted" "$BASE1" 0 "$tmp/remediation-artifact" remediation remediation
REMEDIATION_WORK="$(sed -n 's/^WORK=//p' "$tmp/remediation-apply.out")"
write_fake_gh "$BASE1"
for mode in revision remediation; do
  if [ "$mode" = revision ]; then
    work="$WORK1"; artifact="$tmp/first-validated"; comment_id=9001
  else
    work="$REMEDIATION_WORK"; artifact="$tmp/remediation-validated"; comment_id=0
  fi
  checkpoint_ref="refs/heads/ai/checkpoint/pr-42/$mode/12345-1"
  expected="$(git -C "$work" rev-parse HEAD)"
  : >"$tmp/$mode-checkpoint.out"
  PATH="$tmp/bin:$PATH" TASK_MODE="$mode" PR_NUMBER=42 COMMENT_ID="$comment_id" ISSUE_NUMBER=17 \
    BRANCH="$BRANCH" BASE_SHA="$BASE1" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
    REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$work" ARTIFACT_DIR="$artifact" \
    PR_CHECKPOINT=true GITHUB_RUN_ID=12345 GITHUB_RUN_ATTEMPT=1 GITHUB_OUTPUT="$tmp/$mode-checkpoint.out" \
    PUBLICATION_RESULT_FILE="$tmp/$mode-checkpoint-result" bash "$here/publish-pr.sh" >/dev/null
  check "$mode checkpoint retains validated tree" "[ \"$(git -C "$tmp/remote.git" rev-parse "$checkpoint_ref")\" = '$expected' ]"
  check "$mode checkpoint leaves PR unchanged" "[ \"$(git -C "$tmp/remote.git" rev-parse "refs/heads/$BRANCH")\" = '$BASE1' ]"
  check "$mode checkpoint reports only isolated outputs" "grep -qx 'isolated_checkpoint_head=$expected' '$tmp/$mode-checkpoint.out' && grep -qx 'isolated_checkpoint_branch=ai/checkpoint/pr-42/$mode/12345-1' '$tmp/$mode-checkpoint.out' && ! grep -Eq '^(published_head|revision_head|publication_verified)=' '$tmp/$mode-checkpoint.out' && [ ! -e '$tmp/$mode-checkpoint-result' ]"
  # The same already confirmed ref is idempotent. A different commit at
  # that name must never be overwritten, even if an update would fast-forward.
  PATH="$tmp/bin:$PATH" TASK_MODE="$mode" PR_NUMBER=42 COMMENT_ID="$comment_id" ISSUE_NUMBER=17 \
    BRANCH="$BRANCH" BASE_SHA="$BASE1" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
    REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$work" ARTIFACT_DIR="$artifact" \
    PR_CHECKPOINT=true GITHUB_RUN_ID=12345 GITHUB_RUN_ATTEMPT=1 \
    PUBLICATION_RESULT_FILE="$tmp/$mode-checkpoint-repeat-result" bash "$here/publish-pr.sh" >/dev/null
  check "$mode checkpoint replay is idempotent" "[ \"$(git -C "$tmp/remote.git" rev-parse "$checkpoint_ref")\" = '$expected' ]"
  git -C "$tmp/remote.git" update-ref "$checkpoint_ref" "$BASE1"
  if PATH="$tmp/bin:$PATH" TASK_MODE="$mode" PR_NUMBER=42 COMMENT_ID="$comment_id" ISSUE_NUMBER=17 \
    BRANCH="$BRANCH" BASE_SHA="$BASE1" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
    REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$work" ARTIFACT_DIR="$artifact" \
    PR_CHECKPOINT=true GITHUB_RUN_ID=12345 GITHUB_RUN_ATTEMPT=1 \
    PUBLICATION_RESULT_FILE="$tmp/$mode-checkpoint-collision-result" bash "$here/publish-pr.sh" >"$tmp/$mode-collision.log" 2>&1; then
    ko "$mode checkpoint refuses existing different work"
  else
    check "$mode checkpoint refuses existing different work" "grep -q 'isolated checkpoint ref already contains different work' '$tmp/$mode-collision.log' && [ \"$(git -C "$tmp/remote.git" rev-parse "$checkpoint_ref")\" = '$BASE1' ]"
  fi
done

# Simulate a competing creation after ls-remote but before the push. Even a
# fast-forward update would overwrite that checkpoint without the empty lease.
real_git="$(command -v git)"
cat >"$tmp/bin/git" <<'RACE_GIT'
#!/usr/bin/env bash
set -euo pipefail
for arg in "$@"; do
  if [ "$arg" = "--force-with-lease=$RACE_REF:" ]; then
    "$REAL_GIT" --git-dir="$RACE_REMOTE" update-ref "$RACE_REF" "$RACE_HEAD"
    break
  fi
done
exec "$REAL_GIT" "$@"
RACE_GIT
chmod +x "$tmp/bin/git"
race_ref="refs/heads/ai/checkpoint/pr-42/revision/12346-1"
: >"$tmp/race-output"
if PATH="$tmp/bin:$PATH" REAL_GIT="$real_git" RACE_REMOTE="$tmp/remote.git" RACE_REF="$race_ref" RACE_HEAD="$BASE1" \
  TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9001 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$BASE1" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$WORK1" ARTIFACT_DIR="$tmp/first-validated" \
  PR_CHECKPOINT=true GITHUB_RUN_ID=12346 GITHUB_RUN_ATTEMPT=1 GITHUB_OUTPUT="$tmp/race-output" \
  PUBLICATION_RESULT_FILE="$tmp/race-result" bash "$here/publish-pr.sh" >"$tmp/race.log" 2>&1; then
  ko "create-only lease rejects a concurrent checkpoint creation"
else
  check "create-only lease rejects a concurrent checkpoint creation" "grep -q 'isolated checkpoint create rejected' '$tmp/race.log' && [ \"$(git -C "$tmp/remote.git" rev-parse "$race_ref")\" = '$BASE1' ] && [ ! -s '$tmp/race-output' ] && [ ! -e '$tmp/race-result' ]"
fi
rm "$tmp/bin/git"

write_fake_gh "$BASE1"
: >"$tmp/gh.log"
PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9001 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$BASE1" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$WORK1" ARTIFACT_DIR="$tmp/first-validated" \
  PUBLICATION_RESULT_FILE="$tmp/result1" bash "$here/publish-pr.sh" >/dev/null
HEAD1="$(git -C "$tmp/remote.git" rev-parse "refs/heads/$BRANCH")"
check "revision adds a commit to the existing branch" "[ '$HEAD1' != '$BASE1' ]"
check "revision records the resulting commit" "grep -q \"commit_sha=$HEAD1\" '$tmp/result1'"
check "revision updates rather than creating a PR" "! grep -q 'pr create' '$tmp/gh.log'"

# A second comment starts from the first revision head and preserves it.
git clone -q --no-checkout "$tmp/remote.git" "$tmp/trusted2"
git -C "$tmp/trusted2" checkout -q --detach "$HEAD1"
make_commit_artifact "$tmp/trusted2" "$tmp/agent2" "$HEAD1" 9002 second "$tmp/artifact2"
validate_and_apply "$tmp/trusted2" "$HEAD1" 9002 "$tmp/artifact2" second
WORK2="$(sed -n 's/^WORK=//p' "$tmp/second-apply.out")"
write_fake_gh "$HEAD1"
: >"$tmp/gh.log"
PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9002 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$HEAD1" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$WORK2" ARTIFACT_DIR="$tmp/second-validated" \
  PUBLICATION_RESULT_FILE="$tmp/result2" bash "$here/publish-pr.sh" >/dev/null
HEAD2="$(git -C "$tmp/remote.git" rev-parse "refs/heads/$BRANCH")"
check "consecutive revision adds another commit" "[ '$HEAD2' != '$HEAD1' ]"
check "consecutive revision preserves the prior head" "git -C '$tmp/remote.git' merge-base --is-ancestor '$HEAD1' '$HEAD2'"
check "consecutive revision still creates no PR" "! grep -q 'pr create' '$tmp/gh.log'"

# Build a third valid artifact, then move the remote branch before publish.
git clone -q --no-checkout "$tmp/remote.git" "$tmp/trusted3"
git -C "$tmp/trusted3" checkout -q --detach "$HEAD2"
make_commit_artifact "$tmp/trusted3" "$tmp/agent3" "$HEAD2" 9003 third "$tmp/artifact3"
validate_and_apply "$tmp/trusted3" "$HEAD2" 9003 "$tmp/artifact3" third
WORK3="$(sed -n 's/^WORK=//p' "$tmp/third-apply.out")"
git clone -q "$tmp/remote.git" "$tmp/competitor"
git -C "$tmp/competitor" checkout -q "$BRANCH"
git -C "$tmp/competitor" config user.name competitor
git -C "$tmp/competitor" config user.email competitor@example.com
printf 'competing\n' >>"$tmp/competitor/app.txt"
git -C "$tmp/competitor" add app.txt
git -C "$tmp/competitor" commit -q -m 'fix: competing update'
git -C "$tmp/competitor" push -q origin "$BRANCH"
COMPETING_HEAD="$(git -C "$tmp/remote.git" rev-parse "refs/heads/$BRANCH")"
write_fake_gh "$HEAD2"
PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9003 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$HEAD2" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$WORK3" ARTIFACT_DIR="$tmp/third-validated" \
  PUBLICATION_RESULT_FILE="$tmp/result3" bash "$here/publish-pr.sh" >/dev/null 2>"$tmp/compete.err" && RC=0 || RC=$?
check "unexpected remote head rejects the revision" "[ '$RC' -ne 0 ]"
check "competing contributor commit is not overwritten" "[ \"\$(git -C '$tmp/remote.git' rev-parse 'refs/heads/$BRANCH')\" = '$COMPETING_HEAD' ]"
check "head-change rejection is explicit" "grep -q 'remote branch head changed' '$tmp/compete.err'"

# Rebase onto main containing a merge commit, then export, validate, replay
# and publish. Main's protected-path changes are inherited, not AI patches.
git -C "$tmp/competitor" checkout -q -b main "$BASE1"
printf 'main change\n' >"$tmp/competitor/main.txt"
git -C "$tmp/competitor" add main.txt
git -C "$tmp/competitor" commit -qm main
git -C "$tmp/competitor" checkout -q -b main-side "$BASE1"
mkdir -p "$tmp/competitor/.github"
printf 'trusted workflow\n' >"$tmp/competitor/.github/trusted.txt"
git -C "$tmp/competitor" add .github/trusted.txt
git -C "$tmp/competitor" commit -qm side
git -C "$tmp/competitor" checkout -q main
git -C "$tmp/competitor" merge -q --no-ff -m 'merge trusted main change' main-side
git -C "$tmp/competitor" push -q origin main
export TARGET_SHA="$(git -C "$tmp/competitor" rev-parse HEAD)"
git clone -q --no-checkout "$tmp/remote.git" "$tmp/rebase-trusted"
git -C "$tmp/rebase-trusted" checkout -q --detach "$COMPETING_HEAD"
git clone -q "$tmp/rebase-trusted" "$tmp/rebase-agent"
git -C "$tmp/rebase-agent" config user.name agent
git -C "$tmp/rebase-agent" config user.email agent@example.com
git -C "$tmp/rebase-agent" checkout -q -b "$BRANCH" "$COMPETING_HEAD"
git -C "$tmp/rebase-agent" rebase "$TARGET_SHA"
EXPECTED_TREE="$(git -C "$tmp/rebase-agent" rev-parse 'HEAD^{tree}')"
(
  cd "$tmp/rebase-agent"
  TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9004 ISSUE_NUMBER=17 \
    BRANCH="$BRANCH" BASE_SHA="$COMPETING_HEAD" ARTIFACT_DIR="$tmp/rebase-artifact" \
    PR_SUMMARY_FILE="$tmp/summary-9003.md" ISSUE_TITLE_FILE="$tmp/title-9003.txt" \
    bash "$here/export-changes.sh" >/dev/null
)
check "rebase artifact retains original PR head" "grep -q '\"base_sha\": \"$COMPETING_HEAD\"' '$tmp/rebase-artifact/meta.json'"
check "rebase artifact uses independently pinned patch base" "grep -q '\"patch_base_sha\": \"$TARGET_SHA\"' '$tmp/rebase-artifact/meta.json'"
if TARGET_SHA="$BASE1" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9004 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$COMPETING_HEAD" ARTIFACT_DIR="$tmp/rebase-artifact" \
  TRUSTED_REPO="$tmp/rebase-trusted" WORK_DIR="$tmp/rebase-wrong" \
  bash "$here/validate-changes.sh" >"$tmp/rebase-wrong.log" 2>&1; then
  ko "wrong pinned rebase target rejected"
else
  check "wrong pinned rebase target rejected" "grep -q 'artifact patch base does not match pinned target' '$tmp/rebase-wrong.log'"
fi
validate_and_apply "$tmp/rebase-trusted" "$COMPETING_HEAD" 9004 "$tmp/rebase-artifact" rebase
REBASE_WORK="$(sed -n 's/^WORK=//p' "$tmp/rebase-apply.out")"
check "reconstructed rebase tree matches agent tree" "[ \"\$(git -C '$REBASE_WORK' rev-parse 'HEAD^{tree}')\" = '$EXPECTED_TREE' ]"
# Simulate another PR merging into main while the agent was working. The
# validated result remains based on TARGET_SHA and must not be discarded.
git -C "$tmp/competitor" checkout -q main
printf 'another merged PR\n' >"$tmp/competitor/later.txt"
git -C "$tmp/competitor" add later.txt
git -C "$tmp/competitor" commit -qm 'another merged PR'
git -C "$tmp/competitor" push -q origin main
ADVANCED_TARGET="$(git -C "$tmp/competitor" rev-parse HEAD)"

# A rewind is not normal forward movement. Fail closed before changing the
# task branch, even with a valid artifact and the correct PR-head lease.
git -C "$tmp/competitor" push -q --force origin "$BASE1:refs/heads/main"
write_fake_gh "$COMPETING_HEAD"
if PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9004 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$COMPETING_HEAD" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$REBASE_WORK" ARTIFACT_DIR="$tmp/rebase-validated" \
  PUBLICATION_RESULT_FILE="$tmp/rebase-rewind-result" bash "$here/publish-pr.sh" >"$tmp/rebase-rewind.log" 2>&1; then
  ko "rewritten target history is rejected"
else
  check "rewritten target history is rejected" "grep -q 'approved target history was rewritten' '$tmp/rebase-rewind.log'"
fi
check "target rewrite rejection preserves PR head" "[ \"\$(git -C '$tmp/remote.git' rev-parse 'refs/heads/$BRANCH')\" = '$COMPETING_HEAD' ]"

# A deleted target must likewise fail closed.
git --git-dir="$tmp/remote.git" config receive.denyDeleteCurrent ignore
git -C "$tmp/competitor" push -q origin --delete main
if PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9004 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$COMPETING_HEAD" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$REBASE_WORK" ARTIFACT_DIR="$tmp/rebase-validated" \
  PUBLICATION_RESULT_FILE="$tmp/rebase-deleted-result" bash "$here/publish-pr.sh" >"$tmp/rebase-deleted.log" 2>&1; then
  ko "deleted target is rejected"
else
  check "deleted target is rejected" "grep -q 'could not fetch the current approved target' '$tmp/rebase-deleted.log'"
fi
check "deleted target rejection preserves PR head" "[ \"\$(git -C '$tmp/remote.git' rev-parse 'refs/heads/$BRANCH')\" = '$COMPETING_HEAD' ]"

# Reproduce PR #129: main and the PR both append to the same file.
git -C "$tmp/competitor" checkout -q main
printf 'conflicting main change\n' >>"$tmp/competitor/app.txt"
git -C "$tmp/competitor" add app.txt
git -C "$tmp/competitor" commit -qm 'conflicting target advance'
git -C "$tmp/competitor" push -q origin main
: >"$tmp/conflict-output"
if PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9004 ISSUE_NUMBER=17 BRANCH="$BRANCH" BASE_SHA="$COMPETING_HEAD" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$REBASE_WORK" ARTIFACT_DIR="$tmp/rebase-validated" GITHUB_OUTPUT="$tmp/conflict-output" PUBLICATION_RESULT_FILE="$tmp/conflict-result" bash "$here/publish-pr.sh" >"$tmp/conflict.log" 2>&1; then
  ko "conflicting forward target is rejected"
else
  check "conflicting forward target is rejected" "grep -q 'fresh conflict remediation required' '$tmp/conflict.log'"
fi
check "conflict signals bounded recovery" "grep -qx 'target_conflict=true' '$tmp/conflict-output'"
check "conflicting target leaves PR head unchanged" "[ \"\$(git -C '$tmp/remote.git' rev-parse 'refs/heads/$BRANCH')\" = '$COMPETING_HEAD' ]"
check "conflicting target does not record successful publication" "[ ! -e '$tmp/conflict-result' ]"
git -C "$tmp/competitor" push -q --force origin "$ADVANCED_TARGET:refs/heads/main"

# Restore the normally advanced target and publish the same validated artifact.
git -C "$tmp/competitor" push -q origin "$ADVANCED_TARGET:refs/heads/main"
write_fake_gh "$COMPETING_HEAD"
PATH="$tmp/bin:$PATH" TASK_MODE=revision PR_NUMBER=42 COMMENT_ID=9004 ISSUE_NUMBER=17 \
  BRANCH="$BRANCH" BASE_SHA="$COMPETING_HEAD" DEFAULT_BRANCH=main REPOSITORY=r0w4n/example \
  REMOTE_URL="$tmp/remote.git" PUBLISH_WORK="$REBASE_WORK" ARTIFACT_DIR="$tmp/rebase-validated" \
  PUBLICATION_RESULT_FILE="$tmp/rebase-result" bash "$here/publish-pr.sh" >/dev/null
REBASED_HEAD="$(git -C "$tmp/remote.git" rev-parse "refs/heads/$BRANCH")"
check "resolved revision retains original PR head" "git -C '$tmp/remote.git' merge-base --is-ancestor '$COMPETING_HEAD' '$REBASED_HEAD'"
check "resolved revision retains target" "git -C '$tmp/remote.git' merge-base --is-ancestor '$TARGET_SHA' '$REBASED_HEAD'"
check "resolved revision is a normal two-parent merge" "[ \"\$(git -C '$tmp/remote.git' rev-list --parents -n 1 '$REBASED_HEAD')\" = '$REBASED_HEAD $COMPETING_HEAD $TARGET_SHA' ]"
check "published tree retains original PR and target changes" "[ \"\$(git -C '$tmp/remote.git' rev-parse '$REBASED_HEAD^{tree}')\" = '$EXPECTED_TREE' ]"
check "advanced main remains untouched" "[ \"\$(git -C '$tmp/remote.git' rev-parse refs/heads/main)\" = '$ADVANCED_TARGET' ]"
check "publication does not incorporate unvalidated newer target" "! git -C '$tmp/remote.git' merge-base --is-ancestor '$ADVANCED_TARGET' '$REBASED_HEAD'"
unset TARGET_SHA

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
