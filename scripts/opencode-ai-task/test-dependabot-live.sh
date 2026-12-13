#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=123 ISSUE_NUMBER=0
export TASK_MODE=revision PR_KIND=dependabot BRANCH=dependabot/npm/update
export AUTHORISED_USER=r0w4n GITHUB_ACTOR=r0w4n DEFAULT_BRANCH=main
export REQUIRED_AUTHOR=r0w4n TRIGGER_ACTOR=r0w4n APPROVED_BASE_BRANCH=main
export DEPENDABOT_REVISION_ENABLED=true USING_APP_TOKEN=true GH_TOKEN=dummy
export AUTOMATION_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa COMPLEXITY=medium MODEL=test
export ARTIFACT_DIR="$tmp/artifact" TRUSTED_REPO="$tmp/work" WORK_DIR="$tmp/validated-work"
export VALIDATED_OUT="$tmp/validated" REMOTE_URL="$tmp/remote.git"
export PUBLICATION_RESULT_FILE="$tmp/result" RUNNER_TEMP="$tmp"
export FIXTURES="$tmp" GITHUB_API_URL=https://api.github.com
git init -q -b main "$TRUSTED_REPO"
cd "$TRUSTED_REPO"
git config user.name test
git config user.email test@example.com
printf 'v1\n' >package-lock.json
git add package-lock.json
git commit -qm base
export TARGET_SHA="$(git rev-parse HEAD)"
git switch -qc "$BRANCH"
printf 'v2\n' >package-lock.json
git commit -qam bump
export BASE_SHA="$(git rev-parse HEAD)"
git init -q --bare "$REMOTE_URL"
git push -q "$REMOTE_URL" "refs/heads/main" "refs/heads/$BRANCH"
printf 'fix\n' >compat.txt
git add compat.txt
git commit -qm 'fix compatibility'
export ISSUE_TITLE_FILE="$tmp/title.txt" PR_SUMMARY_FILE="$tmp/summary.md"
printf 'Dependabot compatibility revision\n' >"$ISSUE_TITLE_FILE"
printf 'Compatibility fix validated\n' >"$PR_SUMMARY_FILE"
bash "$here/export-changes.sh"
git switch -q --detach "$BASE_SHA"
bash "$here/validate-changes.sh"
export PUBLISH_WORK="$WORK_DIR" ARTIFACT_DIR="$VALIDATED_OUT"
mkdir "$tmp/bin"
cat >"$tmp/bin/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = api ] || exit 1
case "$2" in
  repos/r0w4n/example/pulls/42)
    case "${4:-}" in
      .user.login|.mergeable) jq -r "$4" "$FIXTURES/pr.json" ;;
      *) cat "$FIXTURES/pr.json" ;;
    esac ;;
  repos/r0w4n/example/issues/comments/123) cat "$FIXTURES/comment.json" ;;
  repos/r0w4n/example/git/ref/heads/main) printf '%s\n' "$TARGET_SHA" ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH"
jq -n --arg head "$BASE_SHA" --arg base "$TARGET_SHA" --arg branch "$BRANCH"   '{number:42,state:"open",merged:false,mergeable:true,mergeable_state:"clean",user:{login:"dependabot[bot]",type:"Bot"},base:{ref:"main",sha:$base,repo:{full_name:"r0w4n/example"}},head:{ref:$branch,sha:$head,repo:{full_name:"r0w4n/example"}}}' >"$tmp/pr.json"
jq -n '{id:123,created_at:"2026-12-01T12:00:00Z",updated_at:"2026-12-01T12:00:00Z",issue_url:"https://api.github.com/repos/r0w4n/example/issues/42",user:{login:"r0w4n",type:"User"},body:"/ai revise Fix CI"}' >"$tmp/comment.json"
out="$(bash "$here/revision-router.sh")"
grep -q '^proceed=true ' <<<"$out"
grep -Fx 'pr_kind=dependabot' <<<"$out"
grep -Fx 'issue_number=0' <<<"$out"
export COMMENT_SHA256="$(sed -n 's/^comment_sha256=//p' <<<"$out")"
bash "$here/recheck-dependabot.sh"
reject() { if "$@"; then echo "Unexpected success: $*" >&2; exit 1; fi; }
reject env DEPENDABOT_REVISION_ENABLED=false bash "$here/publish-pr.sh"
reject env USING_APP_TOKEN=false bash "$here/publish-pr.sh"
if env COMMENT_SHA256=wrong bash "$here/publish-pr.sh" >"$tmp/wrong-pin.log" 2>&1; then
  echo "Unexpected publication with wrong comment pin" >&2; exit 1
fi
grep -F "Dependabot authorisation pins no longer match" "$tmp/wrong-pin.log"
[ "$(git --git-dir="$REMOTE_URL" rev-parse "refs/heads/$BRANCH")" = "$BASE_SHA" ]
cp "$tmp/comment.json" "$tmp/original-comment.json"
jq '.updated_at = "2026-12-02T12:00:00Z"' "$tmp/comment.json" >"$tmp/edited-comment.json"
mv "$tmp/edited-comment.json" "$tmp/comment.json"
reject bash "$here/publish-pr.sh"
[ "$(git --git-dir="$REMOTE_URL" rev-parse "refs/heads/$BRANCH")" = "$BASE_SHA" ]
cp "$tmp/original-comment.json" "$tmp/comment.json"
bash "$here/publish-pr.sh"
new="$(git --git-dir="$REMOTE_URL" rev-parse "refs/heads/$BRANCH")"
[ "$new" != "$BASE_SHA" ]
git --git-dir="$REMOTE_URL" merge-base --is-ancestor "$BASE_SHA" "$new"
[ "$(git --git-dir="$REMOTE_URL" show "$new:package-lock.json")" = v2 ]
[ "$(git --git-dir="$REMOTE_URL" show "$new:compat.txt")" = fix ]
[ "$(git --git-dir="$REMOTE_URL" rev-parse refs/heads/main)" = "$TARGET_SHA" ]
grep -Fx "commit_sha=$new" "$PUBLICATION_RESULT_FILE"
reject bash "$here/publish-pr.sh"
echo 'Dependabot routing and leased publication passed.'
