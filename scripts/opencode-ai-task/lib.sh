#!/usr/bin/env bash
#
# Shared helpers for the OpenCode AI task automation scripts.
# Keep this file POSIX-friendly (must run under bash 3.2 and modern bash).

# sha256_of FILE -> prints the hex digest
sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d' ' -f1
  else
    shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

# sha256_text TEXT -> prints the hex digest without a temporary file
sha256_text() {
  if command -v sha256sum >/dev/null 2>&1; then
    printf '%s' "$1" | sha256sum | cut -d' ' -f1
  else
    printf '%s' "$1" | shasum -a 256 | cut -d' ' -f1
  fi
}

# write_checksums DIR -> writes SHA256SUMS over every regular file in DIR
# except SHA256SUMS itself.
write_checksums() {
  local dir="$1"
  (
    cd "$dir" || exit 1
    find . -type f ! -name SHA256SUMS -print | sed 's|^\./||' | LC_ALL=C sort |
    while IFS= read -r f; do
      if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$f"
      else
        shasum -a 256 "$f"
      fi
    done >SHA256SUMS
  )
}

# verify_checksums DIR -> exits 0 when every recorded checksum matches
verify_checksums() {
  local dir="$1"
  (
    cd "$dir" || exit 1
    [ -f SHA256SUMS ] || exit 1
    if command -v sha256sum >/dev/null 2>&1; then
      sha256sum -c SHA256SUMS
    else
      shasum -a 256 -c SHA256SUMS
    fi >/dev/null 2>&1
  )
}

# require_numeric VALUE -> exits 0 only when VALUE is a non-negative integer
require_numeric() {
  case "${1:-}" in
    '' | *[!0-9]*) return 1 ;;
    *) return 0 ;;
  esac
}

# json_string_value FILE KEY -> prints the value of a simple string field
# ("key": "value") from a single-line JSON object of our own making.
json_string_value() {
  sed -n 's/.*"'"$2"'"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$1" | head -n 1
}

# json_number_value FILE KEY -> prints the value of a simple numeric field
json_number_value() {
  sed -n 's/.*"'"$2"'"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$1" | head -n 1
}


# Dependabot artifacts are issue-less, explicitly requested revisions only.
# Restrict branch spelling to characters supported by the legacy metadata
# reader and GitHub's generated branch names. Git also checks ref syntax.
require_dependabot_identity() {
  [ "${TASK_MODE:-}" = revision ] && [ "${ISSUE_NUMBER:-}" = 0 ] &&
    [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ && "${COMMENT_ID:-}" =~ ^[1-9][0-9]*$ ]] &&
    [[ "${BRANCH:-}" =~ ^dependabot/[A-Za-z0-9._/-]+$ ]] &&
    git check-ref-format "refs/heads/$BRANCH" >/dev/null 2>&1
}

# Return the trusted snapshot ancestry base. The marker lives inside the
# read-only Git directory during agent execution.
snapshot_patch_base() {
  local root="${1:-.}" marker target
  marker="$(git -C "$root" rev-parse --absolute-git-dir)/central-conflict-target"
  if [ ! -f "$marker" ]; then printf "%s\n" "$BASE_SHA"; return; fi
  target="$(cat "$marker")"
  [ "${PR_KIND:-ai}" = ai ] || return 1
  case "${TASK_MODE:-implementation}" in revision|remediation) ;; *) return 1 ;; esac
  [[ "$target" =~ ^[0-9a-f]{40}$ ]] && [ "$target" = "${TARGET_SHA:-}" ] || return 1
  git -C "$root" merge-base "$BASE_SHA" "$target" >/dev/null || return 1
  if git -C "$root" merge-base --is-ancestor "$target" "$BASE_SHA"; then return 1; fi
  printf "%s\n" "$target"
}

# A zero-delta success requires a separately pinned checkpoint with real,
# linear changes ahead of the draft PR. Authority comes from trusted workflow
# outputs, never from the agent artifact. The workflow supplies the resume SHA
# only on the successful implementation path.
require_unchanged_checkpoint() {
  local root="${1:-.}" head merges changed
  [ "${TASK_MODE:-implementation}" = implementation ] &&
    [ "${PR_KIND:-ai}" = ai ] &&
    [ "${PR_CHECKPOINT:-false}" = false ] &&
    [[ "${PR_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] &&
    [[ "${BASE_SHA:-}" =~ ^[0-9a-f]{40}$ && "${PR_HEAD:-}" =~ ^[0-9a-f]{40}$ ]] &&
    [ "${RESUME_CHECKPOINT_SHA:-}" = "$BASE_SHA" ] &&
    [ "$PR_HEAD" != "$BASE_SHA" ] || return 1
  head="$(git -C "$root" rev-parse HEAD)" || return 1
  [ "$head" = "$BASE_SHA" ] || return 1
  git -C "$root" merge-base --is-ancestor "$PR_HEAD" "$BASE_SHA" || return 1
  merges="$(git -C "$root" rev-list --merges "$PR_HEAD..$BASE_SHA")" || return 1
  [ -z "$merges" ] || return 1
  changed="$(git -C "$root" diff --name-only "$PR_HEAD..$BASE_SHA")" || return 1
  [ -n "$changed" ]
}

# Confirm a just-pushed PR commit. The REST projection can lag behind Git.
# Retry only a failed/empty read or the exact pre-push head; any other head
# or closed PR is not ours to acknowledge as complete.
verify_published_head() {
  local expected="$1" previous="$2" current attempt
  [[ "$expected" =~ ^[0-9a-f]{40}$ && "$previous" =~ ^[0-9a-f]{40}$ ]] || return 1
  for attempt in 1 2 3 4; do
    if current="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq 'if .state == "open" then .head.sha else "closed" end' 2>/dev/null)"; then
      [ "$current" = "$expected" ] && return 0
      if [ -n "$current" ] && [ "$current" != "$previous" ]; then
        echo "::warning::PR closed or moved to another head; publication cannot be acknowledged." >&2
        return 1
      fi
    fi
    if [ "$attempt" -lt 4 ]; then
      echo "::notice::Waiting for PR API to observe the published head (attempt $attempt of 4)." >&2
      sleep "$((2 ** attempt))"
    fi
  done
  echo "::warning::Published head not confirmed by PR API after bounded retries." >&2
  return 1
}

# PATCH of the same trusted status comment is idempotent. Never replay POST
# blindly: a response may be lost after GitHub creates the comment.
patch_status_comment() {
  local endpoint="$1" file="$2" attempt detail
  for attempt in 1 2 3; do
    if detail="$(gh api -X PATCH "$endpoint" -F body=@"$file" 2>&1 >/dev/null)"; then
      return 0
    fi
    if [ "$attempt" -eq 3 ] || ! grep -Eiq 'HTTP (429|500|502|503|504)([^0-9]|$)|connection reset|i/o timeout|temporary failure' <<<"$detail"; then
      echo "::warning::Status comment PATCH failed; no further automatic PATCH retries." >&2
      return 1
    fi
    echo "::notice::Retrying transient status comment PATCH failure (attempt $((attempt + 1)) of 3)." >&2
    sleep "$((2 ** attempt))"
  done
  return 1
}
