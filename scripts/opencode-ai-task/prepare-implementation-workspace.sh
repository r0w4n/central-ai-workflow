#!/usr/bin/env bash
# Trusted shared coding-agent setup; never move to a newer main.
set -euo pipefail
: "${BASE_SHA:?}" "${BRANCH:?}"
. "$(dirname "$0")/lib.sh"
case "${TASK_MODE:-implementation}" in implementation|revision|remediation) ;; *) exit 1 ;; esac
case "${PR_KIND:-ai}" in
  ai) [[ "$BRANCH" =~ ^ai/issue-[0-9]+$ ]] ;;
  dependabot) require_dependabot_identity ;;
  *) exit 1 ;;
esac
[ "$(git rev-parse HEAD)" = "$BASE_SHA" ] || {
  echo "::error::Checkout does not match authorised base" >&2
  exit 1
}
[ -z "$(git status --porcelain)" ] || {
  echo "::error::Setup left unexpected tracked or unignored changes" >&2
  exit 1
}
conflict=false
if [ "${TASK_MODE:-implementation}" != implementation ] && [ -n "${TARGET_SHA:-}" ]; then
  [[ "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]]
  rc=0
  git merge-tree --write-tree "$TARGET_SHA" "$BASE_SHA" >/dev/null || rc=$?
  case "$rc" in
    0) ;;
    1) conflict=true ;;
    *) echo "::error::Cannot inspect pinned merge" >&2; exit 1 ;;
  esac
fi
if [ "$conflict" = true ]; then
  [ "${PR_KIND:-ai}" = ai ] || { echo "::error::Dependabot conflicts require native rebase"; exit 1; }
  # Reconstruct the complete PR on the independently authorised target,
  # without exposing Git writes to the model. Only ordinary text conflicts
  # are supported; structural, binary and protected-path conflicts fail closed.
  git merge-base "$TARGET_SHA" "$BASE_SHA" >/dev/null
  ! git merge-base --is-ancestor "$TARGET_SHA" "$BASE_SHA"
  git switch -c "$BRANCH" "$TARGET_SHA"
  rc=0
  git -c core.hooksPath=/dev/null -c rerere.enabled=false -c merge.conflictStyle=merge \
    merge --no-ff --no-commit "$BASE_SHA" || rc=$?
  [ "$rc" -eq 1 ]
  count=0
  while IFS= read -r -d '' path; do
    count=$((count + 1))
    case "$path" in .github/*|.githooks/*|scripts/opencode-ai-task/*) exit 1 ;; esac
    [ -f "$path" ] && [ ! -L "$path" ]
    # Require all three regular-file stages (no add/delete, rename or mode conflicts).
    stages="$(git --literal-pathspecs ls-files -u -- "$path" | awk '{print $1 ":" $3}')"
    case "$stages" in
      
      *) echo "::error::Unsupported structural conflict" >&2; exit 1 ;;
    esac
    case "$(git --literal-pathspecs check-attr conflict-marker-size -- "$path")" in
      *": conflict-marker-size: unspecified"|*": conflict-marker-size: 7") ;;
      *) echo "::error::Unsupported conflict marker size" >&2; exit 1 ;;
    esac
    grep -Iq . "$path" && grep -qE "^<{7}( |$)" "$path" && grep -qE "^>{7}( |$)" "$path" || {
      echo "::error::Unsupported non-text conflict" >&2; exit 1;
    }
  done < <(git diff --name-only --diff-filter=U -z)
  [ "$count" -gt 0 ]
  # Keep the conflict index and working files, but remove merge state so
  # trusted capture will create a linear commit, never a merge commit.
  git merge --quit
  printf "%s\n" "$TARGET_SHA" >"$(git rev-parse --git-path central-conflict-target)"
else
  git switch -c "$BRANCH"
fi
while IFS= read -r remote; do
  [ -z "$remote" ] || git remote remove "$remote"
done < <(git remote)
100644:1\n100644:2\n100644:3'|
      *) echo "::error::Unsupported structural conflict" >&2; exit 1 ;;
    esac
    case "$(git --literal-pathspecs check-attr conflict-marker-size -- "$path")" in
      *": conflict-marker-size: unspecified"|*": conflict-marker-size: 7") ;;
      *) echo "::error::Unsupported conflict marker size" >&2; exit 1 ;;
    esac
    grep -Iq . "$path" && grep -qE "^<{7}( |$)" "$path" && grep -qE "^>{7}( |$)" "$path" || {
      echo "::error::Unsupported non-text conflict" >&2; exit 1;
    }
  done < <(git diff --name-only --diff-filter=U -z)
  [ "$count" -gt 0 ]
  # Keep the conflict index and working files, but remove merge state so
  # trusted capture will create a linear commit, never a merge commit.
  git merge --quit
  printf "%s\n" "$TARGET_SHA" >"$(git rev-parse --git-path central-conflict-target)"
else
  git switch -c "$BRANCH"
fi
while IFS= read -r remote; do
  [ -z "$remote" ] || git remote remove "$remote"
done < <(git remote)
100755:1\n100755:2\n100755:3') ;;
      *) echo "::error::Unsupported structural conflict" >&2; exit 1 ;;
    esac
    case "$(git --literal-pathspecs check-attr conflict-marker-size -- "$path")" in
      *": conflict-marker-size: unspecified"|*": conflict-marker-size: 7") ;;
      *) echo "::error::Unsupported conflict marker size" >&2; exit 1 ;;
    esac
    grep -Iq . "$path" && grep -qE "^<{7}( |$)" "$path" && grep -qE "^>{7}( |$)" "$path" || {
      echo "::error::Unsupported non-text conflict" >&2; exit 1;
    }
  done < <(git diff --name-only --diff-filter=U -z)
  [ "$count" -gt 0 ]
  # Keep the conflict index and working files, but remove merge state so
  # trusted capture will create a linear commit, never a merge commit.
  git merge --quit
  printf "%s\n" "$TARGET_SHA" >"$(git rev-parse --git-path central-conflict-target)"
else
  git switch -c "$BRANCH"
fi
while IFS= read -r remote; do
  [ -z "$remote" ] || git remote remove "$remote"
done < <(git remote)
