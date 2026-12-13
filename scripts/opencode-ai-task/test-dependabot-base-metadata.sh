#!/usr/bin/env bash
# A behind but mergeable Dependabot PR must be revisable even when the REST
# base metadata is stale; a moving target and untrusted comment must not be.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export FIXTURES="$tmp"
mkdir -p "$tmp/bin"
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }

T1=1111111111111111111111111111111111111111
T2=2222222222222222222222222222222222222222
STALE=3333333333333333333333333333333333333333
HEAD=4444444444444444444444444444444444444444
BRANCH=dependabot/npm_and_yarn/update

cat >"$tmp/bin/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = api ] || exit 1
endpoint="$2"; filter="${4:-}"
case "$endpoint" in
  repos/r0w4n/example/pulls/42)
    case "$filter" in
      .user.login) jq -r '.user.login' "$FIXTURES/pr.json" ;;
      .mergeable) jq -r '.mergeable' "$FIXTURES/pr.json" ;;
      '') cat "$FIXTURES/pr.json" ;;
      *) exit 1 ;;
    esac ;;
  repos/r0w4n/example/issues/comments/123) cat "$FIXTURES/comment.json" ;;
  repos/r0w4n/example/git/ref/heads/main)
    n="$(cat "$FIXTURES/target-count" 2>/dev/null || echo 1)"
    line="$(sed -n "${n}p" "$FIXTURES/targets")"
    [ -n "$line" ] || line="$(tail -n 1 "$FIXTURES/targets")"
    printf '%s\n' "$line"
    echo $((n + 1)) >"$FIXTURES/target-count" ;;
  *) echo "unexpected endpoint: $endpoint" >&2; exit 1 ;;
esac
MOCK
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH"

write_pr() { # $1 mergeable $2 state
  jq -n --arg head "$HEAD" --arg base "$STALE" --arg branch "$BRANCH" \
    --argjson mergeable "$1" --arg state "$2" \
    '{number:42,state:"open",merged:false,mergeable:$mergeable,mergeable_state:$state,
      user:{login:"dependabot[bot]",type:"Bot"},
      base:{ref:"main",sha:$base,repo:{full_name:"r0w4n/example"}},
      head:{ref:$branch,sha:$head,repo:{full_name:"r0w4n/example"}}}' >"$tmp/pr.json"
}
write_comment() { # $1 login $2 type
  jq -n --arg login "$1" --arg type "$2" \
    '{id:123,created_at:"2026-12-01T12:00:00Z",updated_at:"2026-12-01T12:00:00Z",
      issue_url:"https://api.github.com/repos/r0w4n/example/issues/42",
      user:{login:$login,type:$type},body:"/ai revise Fix VexFlow compatibility"}' >"$tmp/comment.json"
}

run() { # $1 target lines
  printf '%s\n' "$1" >"$tmp/targets"
  rm -f "$tmp/target-count"
  env REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=123 REQUIRED_AUTHOR=r0w4n \
    TRIGGER_ACTOR=r0w4n APPROVED_BASE_BRANCH=main DEPENDABOT_REVISION_ENABLED=true \
    GITHUB_API_URL=https://api.github.com \
    EXPECTED_HEAD_SHA="${EXPECTED_HEAD_SHA:-}" EXPECTED_TARGET_SHA="${EXPECTED_TARGET_SHA:-}" \
    EXPECTED_COMMENT_SHA256="${EXPECTED_COMMENT_SHA256:-}" EXPECTED_BRANCH="${EXPECTED_BRANCH:-}" \
    bash "$here/revision-router.sh"
}

write_pr true behind
write_comment r0w4n User
OUT="$(run "$T1")"
[[ "$OUT" == proceed=true* ]] && grep -q "^target_sha=${T1}$" <<<"$OUT" \
  && ok "a stale PR base SHA does not block a behind mergeable revision" \
  || ko "a stale PR base SHA does not block a behind mergeable revision [$OUT]"

OUT="$(run "$T1
$T2")"
grep -q '^proceed=false reason=approved base moved during authorisation acknowledge=public$' <<<"$OUT" \
  && ok "a target that actually moves during authorisation is refused publicly" \
  || ko "a target that actually moves during authorisation is refused publicly [$OUT]"

write_comment mallory User
OUT="$(run "$T1")"
grep -q 'acknowledge=silent' <<<"$OUT" \
  && ok "an untrusted comment stays silent" \
  || ko "an untrusted comment stays silent [$OUT]"

write_comment r0w4n User
EXPECTED_HEAD_SHA="$T2" EXPECTED_TARGET_SHA="$T1" EXPECTED_COMMENT_SHA256=x EXPECTED_BRANCH="$BRANCH" \
  OUT="$(run "$T1")"
grep -q 'acknowledge=public' <<<"$OUT" \
  && ok "a verified owner request blocked by changed pins is acknowledged publicly" \
  || ko "a verified owner request blocked by changed pins is acknowledged publicly [$OUT]"
EXPECTED_HEAD_SHA='' EXPECTED_TARGET_SHA='' EXPECTED_COMMENT_SHA256='' EXPECTED_BRANCH=''

write_pr false dirty
OUT="$(run "$T1")"
grep -q '^proceed=false reason=Dependabot PR is conflicting .*acknowledge=public$' <<<"$OUT" \
  && ok "a conflicting Dependabot PR is refused publicly" \
  || ko "a conflicting Dependabot PR is refused publicly [$OUT]"

write_pr true behind
OUT="$(run "$T1")"
OUT2="$(run "$T1")"
[ "$OUT" = "$OUT2" ] && ok "duplicate evaluations are byte-identical" \
  || ko "duplicate evaluations are byte-identical"

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
