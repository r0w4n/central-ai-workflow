#!/usr/bin/env bash
# Trusted API adapter for the opt-in Dependabot revision path.
# No writes, no checkout, no agent invocation. An optional complete set of
# expected pins makes this usable again at implementation/publication time.
set -euo pipefail
here="$(dirname "$0")"
deny() { printf 'proceed=false reason=%s acknowledge=%s\n' "$1" "${2:-silent}"; exit 0; }
fail() { printf '::error::%s\n' "$1" >&2; exit 1; }
[ "${DEPENDABOT_REVISION_ENABLED:-false}" = true ] || deny "Dependabot revisions are not enabled for this caller"
REPOSITORY="${REPOSITORY:?}"
PR_NUMBER="${PR_NUMBER:?}"
COMMENT_ID="${COMMENT_ID:?}"
REQUIRED_AUTHOR="${REQUIRED_AUTHOR:?}"
TRIGGER_ACTOR="${TRIGGER_ACTOR:?}"
APPROVED_BASE_BRANCH="${APPROVED_BASE_BRANCH:?}"
API_URL="${GITHUB_API_URL:-https://api.github.com}"
[[ "$PR_NUMBER" =~ ^[1-9][0-9]*$ && "$COMMENT_ID" =~ ^[1-9][0-9]*$ ]] || fail "invalid PR or comment number"
git check-ref-format "refs/heads/$APPROVED_BASE_BRANCH" || fail "invalid approved base branch"
# The approved target is the live branch tip, not the pull request's base
# metadata. GitHub can report a stale base SHA for a behind but mergeable PR,
# so pin the live ref and prove it did not move during authorisation.
target_first="$(gh api "repos/$REPOSITORY/git/ref/heads/$APPROVED_BASE_BRANCH" --jq '.object.sha')" || fail "could not pin approved base"
[[ "$target_first" =~ ^[0-9a-f]{40}$ ]] || fail "invalid approved base SHA"
pr="$(gh api "repos/$REPOSITORY/pulls/$PR_NUMBER")" || fail "could not fetch PR"
comment="$(gh api "repos/$REPOSITORY/issues/comments/$COMMENT_ID")" || fail "could not fetch comment"
[ "$(jq -er '.number' <<<"$pr")" = "$PR_NUMBER" ] || deny "PR number mismatch"
[ "$(jq -er '.id' <<<"$comment")" = "$COMMENT_ID" ] || deny "comment ID mismatch"
payload="$(jq -cn --argjson pr "$pr" --argjson comment "$comment" \
  --arg repository "$REPOSITORY" --arg approved_base "$APPROVED_BASE_BRANCH" \
  --arg required_author "$REQUIRED_AUTHOR" --arg trigger_actor "$TRIGGER_ACTOR" \
  --arg api_url "$API_URL" \
  '$ARGS.named')"
decision="$(bash "$here/authorise-dependabot-revision.sh" <<<"$payload")"
if ! grep -q '^proceed=true ' <<<"$decision"; then
  # Provenance/authorisation failure: silent for untrusted or malformed input.
  printf '%s acknowledge=silent\n' "$decision"
  exit 0
fi
branch="$(jq -er '.head.ref' <<<"$pr")"
head="$(jq -er '.head.sha' <<<"$pr")"
target="$(gh api "repos/$REPOSITORY/git/ref/heads/$APPROVED_BASE_BRANCH" --jq '.object.sha')" || fail "could not pin approved base"
[[ "$target" =~ ^[0-9a-f]{40}$ ]] || fail "invalid approved base SHA"
[ "$target" = "$target_first" ] || deny "approved base moved during authorisation" public
# Hash the exact JSON string value, including whitespace and trailing newlines.
comment_hash="$(jq -j '.body' <<<"$comment" | sha256sum | cut -d ' ' -f 1)"
if [ -n "${EXPECTED_HEAD_SHA:-}${EXPECTED_TARGET_SHA:-}${EXPECTED_COMMENT_SHA256:-}${EXPECTED_BRANCH:-}" ]; then
  [ -n "${EXPECTED_HEAD_SHA:-}" ] && [ -n "${EXPECTED_TARGET_SHA:-}" ] && \
    [ -n "${EXPECTED_COMMENT_SHA256:-}" ] && [ -n "${EXPECTED_BRANCH:-}" ] || fail "incomplete expected authorisation pins"
  [ "$head" = "$EXPECTED_HEAD_SHA" ] || deny "Dependabot PR head changed" public
  [ "$target" = "$EXPECTED_TARGET_SHA" ] || deny "approved base changed" public
  [ "$comment_hash" = "$EXPECTED_COMMENT_SHA256" ] || deny "authorising comment changed" public
  [ "$branch" = "$EXPECTED_BRANCH" ] || deny "Dependabot branch changed" public
fi
printf '%s\n' "$decision"
printf 'pr_number=%s\ncomment_id=%s\nbranch=%s\nbase_sha=%s\ntarget_sha=%s\ncomment_sha256=%s\n' \
  "$PR_NUMBER" "$COMMENT_ID" "$branch" "$head" "$target" "$comment_hash"
