#!/usr/bin/env bash
#
# Stable interface for deterministic delivery reporting.
#
# Usage:
#   delivery-status.sh start <stage>
#   delivery-status.sh stage <stage> <status>
#   delivery-status.sh reconcile <stage>
#
# Reads the native GitHub execution context and publishes to one sticky PR
# comment through report.py. Reporting is observational: a failure is logged
# and never fails the delivery workflow (unless DELIVERY_STRICT=1 is set for a
# test harness).
#
# Inputs (environment):
#   PR_NUMBER           pull request to report on (required; otherwise no-op)
#   GH_TOKEN            trusted workflow token for the PR comment
#   GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT,
#   GITHUB_WORKFLOW, GITHUB_JOB, GITHUB_SERVER_URL
#   MODEL, MODEL_VARIANT, AUTO_REVIEW_ROUND   optional reporting metadata
#   DELIVERY_REASON, DELIVERY_NEXT            optional explicit text
#   DELIVERY_DRY_RUN=1                        render without writing (tests)
#   DELIVERY_STRICT=1                        propagate an unexpected failure
#   DELIVERY_REPORT_SCRIPT                   override for tests

set -euo pipefail

mode="${1:-}"
stage_name="${2:-}"
status_value="${3:-${DELIVERY_STATUS:-}}"

case "${mode}" in
  start) status_value="${status_value:-started}" ;;
  stage) [ -n "${status_value}" ] || { echo "::warning::Delivery stage status is missing." >&2; exit 0; } ;;
  reconcile) ;;
  *) echo "::warning::Unknown delivery reporting mode '${mode}'." >&2; exit 0 ;;
esac
[ -n "${stage_name}" ] || { echo "::warning::Delivery stage name is missing." >&2; exit 0; }

case "${PR_NUMBER:-}" in
  '' | 0)
    echo "::notice::No pull request exists yet; issue-level reporting remains authoritative."
    exit 0
    ;;
esac

repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
server="${GITHUB_SERVER_URL:-https://github.com}"
run_id="${GITHUB_RUN_ID:-0}"
run_url=""
if [ "${run_id}" != 0 ]; then run_url="${server}/${repo}/actions/runs/${run_id}"; fi
report_script="${DELIVERY_REPORT_SCRIPT:-$(dirname "$0")/report.py}"
args=("${mode}" --repo "${repo}" --pr "${PR_NUMBER}" --stage "${stage_name}"
  --run-id "${run_id}" --attempt "${GITHUB_RUN_ATTEMPT:-1}"
  --workflow "${GITHUB_WORKFLOW:-}" --job "${GITHUB_JOB:-}"
  --run-url "${run_url}" --workflow-url "${run_url}"
  --model "${MODEL:-}" --effort "${MODEL_VARIANT:-}"
  --round "${AUTO_REVIEW_ROUND:-0}" --reason "${DELIVERY_REASON:-}"
  --next "${DELIVERY_NEXT:-}")
if [ "${mode}" != reconcile ]; then args+=(--status "${status_value}"); fi
if [ "${DELIVERY_DRY_RUN:-0}" = 1 ]; then args+=(--dry-run); fi

rc=0
python3 "${report_script}" "${args[@]}" || rc=$?
if [ "${rc}" -ne 0 ]; then
  echo "::warning::Delivery reporting failed with exit ${rc}; delivery is unaffected." >&2
  if [ "${DELIVERY_STRICT:-0}" = 1 ]; then exit "${rc}"; fi
fi
exit 0
