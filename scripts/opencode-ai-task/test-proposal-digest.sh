#!/usr/bin/env bash
# The proposal digest binds base, allowlist and diff, never commit identity.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
base="$(printf 'a%.0s' {1..40})"
printf 'diff --git a/x b/x\n+one\n' >"$tmp/one.diff"
printf 'diff --git a/x b/x\n+two\n' >"$tmp/two.diff"
one="$(bash "$here/proposal-digest.sh" "$base" ".github/workflows/x.yml" "$tmp/one.diff")"
[ "${#one}" -eq 64 ]
[ "$one" = "$(bash "$here/proposal-digest.sh" "$base" ".github/workflows/x.yml" "$tmp/one.diff")" ]
[ "$one" != "$(bash "$here/proposal-digest.sh" "$base" ".github/workflows/y.yml" "$tmp/one.diff")" ]
[ "$one" != "$(bash "$here/proposal-digest.sh" "$base" ".github/workflows/x.yml" "$tmp/two.diff")" ]
[ "$one" != "$(bash "$here/proposal-digest.sh" "$(printf 'b%.0s' {1..40})" ".github/workflows/x.yml" "$tmp/one.diff")" ]
if bash "$here/proposal-digest.sh" not-a-sha ".github/workflows/x.yml" "$tmp/one.diff" >/dev/null 2>&1; then exit 1; fi
if bash "$here/proposal-digest.sh" "$base" "" "$tmp/one.diff" >/dev/null 2>&1; then exit 1; fi
echo "Proposal digest tests passed."
