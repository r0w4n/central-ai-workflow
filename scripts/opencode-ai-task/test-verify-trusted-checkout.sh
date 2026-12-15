#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
git -C "$tmp" init -q
git -C "$tmp" -c user.name=Test -c user.email=test@example.com commit -q --allow-empty -m initial
sha="$(git -C "$tmp" rev-parse HEAD)"
script="$here/verify-trusted-checkout.sh"
export AUTOMATION_REPO="$tmp" AUTOMATION_SHA="$sha"
export WORKFLOW_REF="r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@refs/heads/main"
bash "$script" >/dev/null
WORKFLOW_REF="r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@$sha" bash "$script" >/dev/null
WORKFLOW_REF="r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@refs/tags/known-good/2026-12-15" bash "$script" >/dev/null
if WORKFLOW_REF="r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@refs/tags/other/2026-12-15" bash "$script" >/dev/null 2>&1; then exit 1; fi
if WORKFLOW_REF="attacker/repo/.github/workflows/opencode-ai-task.yml@refs/heads/main" bash "$script" >/dev/null 2>&1; then exit 1; fi
if AUTOMATION_SHA=0000000000000000000000000000000000000000 bash "$script" >/dev/null 2>&1; then exit 1; fi
echo "Trusted checkout verification tests passed."
