#!/usr/bin/env bash
# Resolve the linked issue's CURRENT model-selection labels.
#
# Model choice is mutable operational policy, not a frozen requirement. The
# claim snapshot keeps labels for audit and unrelated policies, but a new agent
# invocation must route on the live label set. This script reads only the
# authorised issue through the trusted API; PR labels, comments and model
# output never supply a model ID.
#
# Inputs: REPOSITORY, ISSUE_NUMBER, OUTPUT_FILE
# Output: a JSON object {"labels":[{"name":"..."}]} compatible with
#         select-model.sh. Fails closed with an explicit diagnostic.
set -euo pipefail

REPOSITORY="${REPOSITORY:?REPOSITORY is required}"
ISSUE_NUMBER="${ISSUE_NUMBER:?ISSUE_NUMBER is required}"
OUTPUT_FILE="${OUTPUT_FILE:?OUTPUT_FILE is required}"

fail() { echo "::error::$1" >&2; exit 1; }

if [ "${ISSUE_NUMBER}" = 0 ]; then
  # Dependabot and other no-linked-issue paths use trusted caller defaults.
  printf '{"labels":[]}\n' >"${OUTPUT_FILE}"
  exit 0
fi
[[ "${ISSUE_NUMBER}" =~ ^[1-9][0-9]*$ ]] || fail "invalid linked issue number"
mkdir -p "$(dirname "${OUTPUT_FILE}")"
if ! gh api "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}" \
    --jq '{labels: [.labels[] | if type == "string" then {name: .} else {name: .name} end]}' \
    >"${OUTPUT_FILE}"; then
  fail "Could not read live labels for issue #${ISSUE_NUMBER} (GET /repos/${REPOSITORY}/issues/${ISSUE_NUMBER}); model selection fails closed"
fi
jq -e '(.labels | type) == "array" and all(.labels[]; (.name | type) == "string")' \
  "${OUTPUT_FILE}" >/dev/null || fail "Live issue labels are malformed; model selection fails closed"
printf 'live_labels_file=%s\n' "${OUTPUT_FILE}"
