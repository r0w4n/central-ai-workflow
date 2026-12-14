#!/usr/bin/env bash
# Normalise a live REST issue snapshot for an unclaimed (legacy) AI PR.
#
# The REST issue object reports `comments` as a count. Context building needs
# actual rows, so replace it with the authorised owner's user-authored comments
# from the paginated comments endpoint. The claimed path does not use this
# helper: its frozen contract remains authoritative.
#
# Usage: prepare-legacy-issue-context.sh ISSUE_JSON COMMENTS_JSON AUTHOR
# COMMENTS_JSON is the `gh api --paginate --slurp` shape (an array of pages).
set -euo pipefail

issue="${1:?issue JSON is required}"
comments="${2:?comments JSON is required}"
author="${3:?authorised author is required}"

[ -f "${issue}" ] && [ -f "${comments}" ] || {
  echo "::error::Legacy issue context inputs are missing" >&2
  exit 1
}

# A malformed read fails loudly; it is never treated as "no comments".
jq -e --slurpfile pages "${comments}" --arg author "${author}" '
  .comments = ((($pages[0] // []) | add // [])
    | map(select((.user.login // "") == $author and (.user.type // "") == "User")))
' "${issue}"
