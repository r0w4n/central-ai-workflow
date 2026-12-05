#!/usr/bin/env bash
# Trusted notify runner only; no PR code or agent text controls the API target.
set -euo pipefail
: "${REPOSITORY:?}" "${PR_NUMBER:?}" "${BASE_SHA:?}" "${EXPECTED_PR_AUTHOR:?}" "${DEFAULT_BRANCH:?}"
[[ "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$PR_NUMBER" =~ ^[1-9][0-9]*$ &&
   "$BASE_SHA" =~ ^[a-f0-9]{40}$ ]] || exit 1
[ "${REMEDIATION_EVENT:-}" = checks-failed ] || exit 1
here="$(dirname "$0")"
live_pr() {
  PR_REF="$(gh api "repos/$REPOSITORY/pulls/$PR_NUMBER" |
    jq -er --arg repo "$REPOSITORY" --arg sha "$BASE_SHA" --arg author "$EXPECTED_PR_AUTHOR" --arg base "$DEFAULT_BRANCH" \
      'select(.state == "open" and .merged == false and .head.repo.full_name == $repo and
       .head.sha == $sha and .base.ref == $base and .user.login == $author and
       (.head.ref | test("^ai/issue-[1-9][0-9]*$")) and
       ((.body // "") | contains("<!-- central-ai-generated-pr -->"))) | .head.ref')"
}
live_run() {
  gh api "repos/$REPOSITORY/actions/runs/$retry_run" |
    jq -e --arg repo "$REPOSITORY" --arg sha "$BASE_SHA" --arg pr "$PR_NUMBER" --arg base "$DEFAULT_BRANCH" --arg branch "$PR_REF" \
      '.repository.full_name == $repo and .head_repository.full_name == $repo and
       .head_sha == $sha and .head_branch == $branch and .event == "pull_request" and .status == "completed" and
       .conclusion == "failure" and .run_attempt == 1 and
       any(.pull_requests[]?; (.number|tostring) == $pr and .head.sha == $sha and .base.ref == $base)' >/dev/null
}
live_pr || exit 1
# The router's source run is diagnostic only: a successful Performance event
# can observe a failed Quality check. Discover the actual failed run from live
# exact-head metadata, never from agent text or the event that woke the router.
retry_run="$(gh api --paginate --slurp "repos/$REPOSITORY/actions/runs?head_sha=$BASE_SHA&event=pull_request&status=failure&per_page=100" |
  jq -r --arg repo "$REPOSITORY" --arg sha "$BASE_SHA" --arg pr "$PR_NUMBER" --arg base "$DEFAULT_BRANCH" --arg branch "$PR_REF" '
    [.[] | .workflow_runs[] | select(
      .repository.full_name == $repo and .head_repository.full_name == $repo and
      .head_sha == $sha and .head_branch == $branch and .event == "pull_request" and
      .status == "completed" and .conclusion == "failure" and .run_attempt == 1 and
      any(.pull_requests[]?; (.number|tostring) == $pr and .head.sha == $sha and .base.ref == $base))]
    | first | .id // empty')"
[[ "$retry_run" =~ ^[1-9][0-9]*$ ]] || exit 1
live_pr && live_run || exit 1
# The run must still contain failed jobs. The API limits the rerun to those
# jobs (and their dependents), rather than scheduling another model call.
jobs="$(gh api --paginate "repos/$REPOSITORY/actions/runs/$retry_run/jobs?filter=latest&per_page=100" --jq '.jobs[] | select(.status == "completed" and .conclusion == "failure") | .id')"
[ -n "$jobs" ] || exit 1
# Read the existing trusted sticky status; a reservation must not be repeated,
# even if the first dispatch failed or the response was lost.
[[ "${STATUS_COMMENT_ID:-}" =~ ^[1-9][0-9]*$ ]] || exit 1
comment="$(gh api "repos/$REPOSITORY/issues/comments/$STATUS_COMMENT_ID")"
jq -e --arg pr "$PR_NUMBER" --arg episode "$EPISODE_SHA" --arg head "$BASE_SHA" --arg attempt "$ATTEMPT" --arg run "$RUN_ID" \
  '.user.login == "github-actions[bot]" and .user.type == "Bot" and
   (.issue_url | endswith("/issues/" + $pr)) and
   (.body | split("\n")[0] | startswith("<!-- central-ai-remediation pr=" + $pr + " episode=" + $episode + " attempt=" + $attempt + " ") and
     contains(" status=in_progress run=" + $run + " head=" + $head + " -->"))' <<<"$comment" >/dev/null || exit 1
live_pr && live_run || exit 1
STATUS=ci-retry HEAD_SHA="$BASE_SHA" MAX_ATTEMPTS="$REMEDIATION_MAX_ATTEMPTS" \
  RUN_ID="$retry_run" bash "$here/remediation-status.sh" >/dev/null
live_pr && live_run || exit 1
gh api -X POST "repos/$REPOSITORY/actions/runs/$retry_run/rerun-failed-jobs" >/dev/null
echo "::notice::Requested a single failed-job CI retry on the unchanged authorised PR head."
