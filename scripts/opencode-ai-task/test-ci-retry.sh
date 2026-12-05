#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export REPOSITORY=r0w4n/example PR_NUMBER=42 BASE_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
export REMEDIATION_RUN_ID=777 EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' DEFAULT_BRANCH=main
export REMEDIATION_EVENT=checks-failed STATUS_COMMENT_ID=888 EPISODE_SHA="$BASE_SHA" ATTEMPT=1
export RUN_ID=999 RUN_URL=https://example.invalid/actions/runs/999 REMEDIATION_MAX_ATTEMPTS=3
export TEST_TMP="$tmp" RUNNER_TEMP="$tmp"
export PATH="$tmp:$PATH"
cat >"$tmp/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" = api ]] || exit 90
shift
case "$*" in
  "repos/$REPOSITORY/pulls/$PR_NUMBER")
    jq -n --arg repo "$REPOSITORY" --arg sha "${TEST_HEAD:-$BASE_SHA}" --arg author "$EXPECTED_PR_AUTHOR" \
      '{state:"open",merged:false,head:{repo:{full_name:$repo},sha:$sha,ref:"ai/issue-17"},base:{ref:"main"},user:{login:$author},body:"<!-- central-ai-generated-pr -->"}' ;;
  "repos/$REPOSITORY/actions/runs/$REMEDIATION_RUN_ID")
    jq -n --arg repo "$REPOSITORY" --arg sha "${TEST_RUN_HEAD:-$BASE_SHA}" --arg pr "$PR_NUMBER" \
      --arg event "${TEST_EVENT:-pull_request}" --arg status "${TEST_STATUS:-completed}" --arg conclusion "${TEST_CONCLUSION:-failure}" \
      --argjson attempt "${TEST_RUN_ATTEMPT:-1}" \
      '{repository:{full_name:$repo},head_repository:{full_name:$repo},head_sha:$sha,event:$event,status:$status,conclusion:$conclusion,run_attempt:$attempt,pull_requests:[{number:($pr|tonumber),head:{sha:$sha},base:{ref:"main"}}]}' ;;
  *"actions/runs/$REMEDIATION_RUN_ID/jobs?"*) printf '12345\n' ;;
  "repos/$REPOSITORY/issues/comments/$STATUS_COMMENT_ID")
    jq -n --arg repo "$REPOSITORY" --arg pr "$PR_NUMBER" --arg author "${TEST_COMMENT_AUTHOR:-github-actions[bot]}" \
      --arg body "$(cat "$TEST_TMP/comment")" '{user:{login:$author,type:"Bot"},issue_url:("https://api.github.com/repos/"+$repo+"/issues/"+$pr),body:$body}' ;;
  "-X PATCH repos/$REPOSITORY/issues/comments/$STATUS_COMMENT_ID -F body=@"*)
    cp "${5#body=@}" "$TEST_TMP/comment" ;;
  "-X POST repos/$REPOSITORY/actions/runs/$REMEDIATION_RUN_ID/rerun-failed-jobs")
    printf 'retry\n' >>"$TEST_TMP/retries" ;;
  *) printf 'Unexpected API request: %s\n' "$*" >&2; exit 91 ;;
esac
MOCK
chmod +x "$tmp/gh"
# Correct the mock PATCH argument position (gh api -X PATCH endpoint -F body=@...).
printf '<!-- central-ai-remediation pr=42 episode=%s attempt=1 max=3 status=in_progress run=999 head=%s -->\n' "$BASE_SHA" "$BASE_SHA" >"$tmp/comment"
reject() {
  if "$@"; then echo "Unexpected authorised retry: $*" >&2; exit 1; fi
  [ ! -s "$tmp/retries" ]
}
reject env TEST_HEAD=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb bash "$here/retry-failed-ci.sh"
reject env TEST_RUN_HEAD=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb bash "$here/retry-failed-ci.sh"
reject env TEST_EVENT=workflow_dispatch bash "$here/retry-failed-ci.sh"
reject env TEST_STATUS=in_progress bash "$here/retry-failed-ci.sh"
reject env TEST_CONCLUSION=success bash "$here/retry-failed-ci.sh"
reject env TEST_RUN_ATTEMPT=2 bash "$here/retry-failed-ci.sh"
reject env TEST_COMMENT_AUTHOR=untrusted-user bash "$here/retry-failed-ci.sh"
bash "$here/retry-failed-ci.sh"
grep -q 'status=ci-retry run=777' "$tmp/comment"
[ "$(wc -l <"$tmp/retries")" -eq 1 ]
if bash "$here/retry-failed-ci.sh"; then
  echo "Duplicate retry was allowed" >&2; exit 1
fi
[ "$(wc -l <"$tmp/retries")" -eq 1 ]
echo 'PASS: exact-head CI retry is reserved once; stale, foreign or previously retried runs rejected'
# Check the new revision status cannot be confused with completion.
STATUS_DRY_RUN=1 STATUS=checkpoint-pending-ci COMMENT_ID=5 COMMIT_SHA="$BASE_SHA" \
  COMMENT_FILE="$tmp/revision.md" bash "$here/revision-status.sh" >/dev/null 2>"$tmp/revision.stderr"
test ! -s "$tmp/revision.stderr"
grep -Fq '[`aaaaaaaaaaaa`]' "$tmp/revision.md"
grep -q 'status=checkpoint-pending-ci' "$tmp/revision.md"
grep -q 'Local validation did not complete successfully' "$tmp/revision.md"
if STATUS_DRY_RUN=1 STATUS=checkpoint-pending-ci COMMENT_ID=5 COMMIT_SHA=invalid \
    COMMENT_FILE="$tmp/revision.md" bash "$here/revision-status.sh"; then
  echo 'Invalid checkpoint accepted' >&2; exit 1
fi
echo 'PASS: a published checkpoint requires a valid commit and is not a completed revision'
