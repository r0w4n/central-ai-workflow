#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/lib.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export REPOSITORY=r0w4n/example PR_NUMBER=42
export OLD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
export NEW=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
export COUNT="$tmp/count"
sleep() { :; }
gh() {
  local n=0
  [ ! -f "$COUNT" ] || n="$(cat "$COUNT")"
  n=$((n+1))
  echo "$n" >"$COUNT"
  case "$SCENARIO" in
    lag) if [ "$n" -lt 3 ]; then echo "$OLD"; else echo "$NEW"; fi ;;
    moved) echo cccccccccccccccccccccccccccccccccccccccc ;;
    closed) echo closed ;;
    unreadable) return 1 ;;
    transient) if [ "$n" -eq 1 ]; then echo 'HTTP 503 PRIVATE' >&2; return 1; fi ;;
    permanent) echo 'HTTP 403 PRIVATE' >&2; return 1 ;;
    exhausted) echo 'HTTP 429 PRIVATE' >&2; return 1 ;;
  esac
}
export -f gh sleep
export SCENARIO=lag
verify_published_head "$NEW" "$OLD"
test "$(cat "$COUNT")" = 3
for scenario in moved closed unreadable; do
  rm -f "$COUNT"
  export SCENARIO="$scenario"
  if verify_published_head "$NEW" "$OLD"; then exit 1; fi
  if [ "$scenario" = unreadable ]; then
    test "$(cat "$COUNT")" = 4
  else
    test "$(cat "$COUNT")" = 1
  fi
done
printf 'status\n' >"$tmp/status"
rm -f "$COUNT"
export SCENARIO=transient
patch_status_comment 'repos/r0w4n/example/issues/comments/123' "$tmp/status"
test "$(cat "$COUNT")" = 2
for scenario in permanent exhausted; do
  rm -f "$COUNT"
  export SCENARIO="$scenario"
  if patch_status_comment 'repos/r0w4n/example/issues/comments/123' "$tmp/status" 2>"$tmp/log"; then exit 1; fi
  ! grep -q PRIVATE "$tmp/log"
  if [ "$scenario" = permanent ]; then
    test "$(cat "$COUNT")" = 1
  else
    test "$(cat "$COUNT")" = 3
  fi
done
STATUS_DRY_RUN=1 STATUS=published-pending-reconciliation COMMENT_ID=12 COMMIT_SHA="$NEW" COMMENT_FILE="$tmp/revision" bash "$here/revision-status.sh"
grep -q 'status=published-pending-reconciliation' "$tmp/revision"
grep -q 'Do not replay this revision automatically' "$tmp/revision"
echo "Publication recovery tests passed"
