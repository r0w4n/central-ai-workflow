#!/usr/bin/env bash
# No history rewrite or dependency-delta alteration in the first live release.
set -euo pipefail
work="${1:?}"
: "${BASE_SHA:?}" "${TARGET_SHA:?}"
git -C "$work" merge-base --is-ancestor "$BASE_SHA" HEAD
merge_base="$(git -C "$work" merge-base "$TARGET_SHA" "$BASE_SHA")"
paths="$(mktemp)"
trap 'rm -f "$paths"' EXIT
git -C "$work" diff --no-renames --name-only -z "$merge_base" "$BASE_SHA" >"$paths"
while IFS= read -r -d '' path; do
  git -C "$work" diff --quiet "$BASE_SHA" HEAD -- ":(literal)$path" ||
    { echo "::error::Revision changed a path in the original Dependabot delta"; exit 1; }
done <"$paths"
git -C "$work" diff --no-renames --name-only -z "$BASE_SHA" HEAD >"$paths"
while IFS= read -r -d '' path; do
  case "${path##*/}" in
    package.json|package-lock.json|npm-shrinkwrap.json|pnpm-lock.yaml|yarn.lock|.npmrc|Cargo.toml|Cargo.lock|rust-toolchain*|requirements*.txt|pyproject.toml|poetry.lock|uv.lock|Pipfile*|go.mod|go.sum|Gemfile*|composer.json|composer.lock)
      echo "::error::Dependabot compatibility revision changed dependency configuration"; exit 1 ;;
  esac
done <"$paths"
