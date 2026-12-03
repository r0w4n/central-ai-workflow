#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export FIXTURES="$tmp"
cat >"$tmp/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = api ] || exit 1
case "$2" in
  repos/r0w4n/Rudiment/pulls/84) cat "$FIXTURES/pr.json" ;;
  repos/r0w4n/Rudiment/issues/comments/123) cat "$FIXTURES/comment.json" ;;
  repos/r0w4n/Rudiment/git/ref/heads/main) cat "$FIXTURES/target" ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$tmp/gh"
export PATH="$tmp:$PATH"
export REPOSITORY=r0w4n/Rudiment PR_NUMBER=84 COMMENT_ID=123 REQUIRED_AUTHOR=r0w4n TRIGGER_ACTOR=r0w4n APPROVED_BASE_BRANCH=main
export GITHUB_API_URL=https://api.github.com
unset EXPECTED_HEAD_SHA EXPECTED_TARGET_SHA EXPECTED_COMMENT_SHA256 EXPECTED_BRANCH
head=1111111111111111111111111111111111111111
base=2222222222222222222222222222222222222222
branch=dependabot/cargo/sha2
fixture_pr='{"number":84,"state":"open","merged":false,"user":{"login":"dependabot[bot]","type":"Bot"},"base":{"ref":"main","repo":{"full_name":"r0w4n/Rudiment"},"sha":"2222222222222222222222222222222222222222"},"head":{"ref":"dependabot/cargo/sha2","sha":"1111111111111111111111111111111111111111","repo":{"full_name":"r0w4n/Rudiment"}}}'
fixture_comment='{"id":123,"issue_url":"https://api.github.com/repos/r0w4n/Rudiment/issues/84","user":{"login":"r0w4n","type":"User"},"body":"/ai revise Fix failing checks\n"}'
reset() {
  printf '%s\n' "$fixture_pr" >"$tmp/pr.json"
  printf '%s\n' "$fixture_comment" >"$tmp/comment.json"
  printf '%s\n' "$base" >"$tmp/target"
}
run() { bash "$here/dependabot-revision-gate.sh"; }
check() {
  local expected="$1" out
  out="$(run)"
  grep -q "^proceed=$expected " <<<"$out" || { printf 'FAIL expected %s: %s\n' "$expected" "$out" >&2; exit 1; }
  printf '%s\n' "$out"
}
reset
export DEPENDABOT_REVISION_ENABLED=false
check false
export DEPENDABOT_REVISION_ENABLED=true
out="$(check true)"
grep -Fx "branch=$branch" <<<"$out"
grep -Fx "base_sha=$head" <<<"$out"
grep -Fx "target_sha=$base" <<<"$out"
export EXPECTED_HEAD_SHA="$head" EXPECTED_TARGET_SHA="$base" EXPECTED_BRANCH="$branch"
EXPECTED_COMMENT_SHA256="$(sed -n 's/^comment_sha256=//p' <<<"$out")"
export EXPECTED_COMMENT_SHA256
[[ "$EXPECTED_COMMENT_SHA256" =~ ^[0-9a-f]{64}$ ]]
check true
jq '.body += " "' <<<"$fixture_comment" >"$tmp/comment.json"
check false
reset
jq '.head.sha = "3333333333333333333333333333333333333333"' <<<"$fixture_pr" >"$tmp/pr.json"
check false
reset
jq '.head.ref = "dependabot/cargo/other"' <<<"$fixture_pr" >"$tmp/pr.json"
check false
reset
jq '.base.sha = "3333333333333333333333333333333333333333"' <<<"$fixture_pr" >"$tmp/pr.json"
printf '%s\n' 3333333333333333333333333333333333333333 >"$tmp/target"
check false
reset
printf '%s\n' 3333333333333333333333333333333333333333 >"$tmp/target"
check false
reset
jq '.id = 124' <<<"$fixture_comment" >"$tmp/comment.json"
check false
reset
jq '.number = 85' <<<"$fixture_pr" >"$tmp/pr.json"
check false
reset
jq '.user.login = "another-user"' <<<"$fixture_comment" >"$tmp/comment.json"
check false
reset
unset EXPECTED_BRANCH
if run; then echo "FAIL partial pins accepted" >&2; exit 1; fi
unset EXPECTED_HEAD_SHA EXPECTED_TARGET_SHA EXPECTED_COMMENT_SHA256
rm "$tmp/comment.json"
if run; then echo "FAIL API error accepted" >&2; exit 1; fi
printf 'All API-backed Dependabot authorisation tests passed.\n'
