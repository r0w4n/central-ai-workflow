#!/usr/bin/env bash
# Canonical digest of one inert protected proposal: pinned base, exact
# allowlist and candidate diff. It deliberately excludes the candidate commit
# identity so an independently reconstructed tree can be re-verified.
set -euo pipefail
BASE="${1:?base SHA}"
PATHS="${2:?space-separated allowlist}"
DIFF="${3:?diff file}"
[[ "${BASE}" =~ ^[0-9a-f]{40}$ ]] || exit 1
[ -n "${PATHS}" ] && [ -f "${DIFF}" ] || exit 1
{ printf '%s\0%s\0' "${BASE}" "${PATHS}"; cat "${DIFF}"; } | sha256sum | cut -d' ' -f1
