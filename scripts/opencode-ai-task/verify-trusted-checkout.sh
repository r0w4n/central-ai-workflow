#!/usr/bin/env bash
# Prove that the separately checked-out central scripts match the immutable
# job.workflow_sha of the reusable workflow. GitHub may report workflow_ref
# as either an immutable SHA or a mutable @refs/heads/main reference.

set -euo pipefail

AUTOMATION_REPO="${AUTOMATION_REPO:?AUTOMATION_REPO is required}"
AUTOMATION_SHA="${AUTOMATION_SHA:?AUTOMATION_SHA is required}"
WORKFLOW_REF="${WORKFLOW_REF:?WORKFLOW_REF is required}"

fail() { echo "::error::$1" >&2; exit 1; }

[[ "${AUTOMATION_SHA}" =~ ^[0-9a-f]{40}$ ]] ||
  fail "automation_ref must be a full lowercase 40-character commit SHA"

actual="$(git -C "${AUTOMATION_REPO}" rev-parse HEAD)"
[ "${actual}" = "${AUTOMATION_SHA}" ] ||
  fail "trusted scripts resolved to ${actual}, expected ${AUTOMATION_SHA}"

case "${WORKFLOW_REF}" in
  r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@"${AUTOMATION_SHA}" | r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@refs/heads/main | r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@refs/tags/known-good/*)
    ;;
  *) fail "unrecognised reusable workflow ref (${WORKFLOW_REF})" ;;
esac

echo "Trusted automation checkout verified at ${AUTOMATION_SHA}."
