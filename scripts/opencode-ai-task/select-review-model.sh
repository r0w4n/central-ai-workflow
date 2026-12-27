#!/usr/bin/env bash
# Select an approved independent-review model from reviewer:<alias> issue labels.
#
# Reviewer selection is separate from implementation model selection. Only the
# central review-models configuration maps a short alias to a complete model
# ID; labels never carry provider IDs or reasoning syntax. Exactly zero or one
# reviewer label is accepted. PR labels and comments cannot supply this policy.
#
# Inputs: ISSUE_LABELS_FILE (JSON with a labels array), REVIEW_MODEL_CONFIG.
# Output: model=..., variant=high, reviewer_label=<alias|none>.
set -euo pipefail

ISSUE_LABELS_FILE="${ISSUE_LABELS_FILE:?ISSUE_LABELS_FILE is required}"
REVIEW_MODEL_CONFIG="${REVIEW_MODEL_CONFIG:?REVIEW_MODEL_CONFIG is required}"

fail() { echo "::error::$1" >&2; exit 1; }

[ -f "${REVIEW_MODEL_CONFIG}" ] || fail "review model configuration is missing"
[ -f "${ISSUE_LABELS_FILE}" ] || fail "issue labels JSON is missing"
jq -e '(.labels | type) == "array"' "${ISSUE_LABELS_FILE}" >/dev/null \
  || fail "issue labels JSON must contain a labels array"

default_model=""
fallback_model=""
alias_rows=""
disabled_rows=""
allowed_rows=""
while IFS='=' read -r key value; do
  case "${key}" in
    ''|'#'*) continue ;;
    default) default_model="${value}" ;;
    fallback) fallback_model="${value}" ;;
    allowed_reviewer) allowed_rows+="${value}"$'\n' ;;
    reviewer:*)
      alias="${key#reviewer:}"
      [[ "${alias}" =~ ^[a-z0-9-]+$ ]] || fail "invalid reviewer alias '${alias}'"
      grep -q "^${alias}=" <<<"${alias_rows}" && fail "duplicate reviewer alias '${alias}'"
      alias_rows+="${alias}=${value}"$'\n'
      ;;
    disabled_reviewer:*)
      alias="${key#disabled_reviewer:}"
      [[ "${alias}" =~ ^[a-z0-9-]+$ ]] || fail "invalid reviewer alias '${alias}'"
      disabled_rows+="${alias}=${value}"$'\n'
      ;;
    *) fail "unknown review model configuration key '${key}'" ;;
  esac
done <"${REVIEW_MODEL_CONFIG}"

[ -n "${default_model}" ] || fail "review model configuration has no default"
lookup() { sed -n "s/^$2=//p" <<<"$1" | head -n 1; }
enabled="$(cut -d= -f1 <<<"${alias_rows}" | sed '/^$/d' | paste -sd, -)"
grep -Fxq -- "${default_model}" <<<"${allowed_rows}" \
  || fail "default reviewer model '${default_model}' is not in the approved reviewer allowlist"
while IFS='=' read -r alias model; do
  [ -n "${alias}" ] || continue
  grep -Fxq -- "${model}" <<<"${allowed_rows}" \
    || fail "reviewer alias '${alias}' maps to an unapproved model"
done <<<"${alias_rows}"

rows="$(jq -r '.labels[] | if type == "string" then . else .name end | strings | select(startswith("reviewer:"))' "${ISSUE_LABELS_FILE}")"
count="$(grep -c . <<<"${rows}" || true)"
[ "${count}" -le 1 ] || fail "multiple reviewer: labels are not permitted"

selected="${default_model}"
label="none"
if [ "${count}" -eq 1 ]; then
  label="${rows#reviewer:}"
  disabled="$(lookup "${disabled_rows}" "${label}")"
  [ -z "${disabled}" ] || fail "${disabled}"
  selected="$(lookup "${alias_rows}" "${label}")"
  [ -n "${selected}" ] || fail "unapproved reviewer label 'reviewer:${label}'; enabled aliases: ${enabled}"
fi

# Central-owned reviewer model variable override. Unset restores the default.
if [ -n "${CENTRAL_AI_REVIEW_MODEL:-}" ]; then
  grep -Fxq -- "${CENTRAL_AI_REVIEW_MODEL}" <<<"${allowed_rows}" \
    || fail "invalid CENTRAL_AI_REVIEW_MODEL '${CENTRAL_AI_REVIEW_MODEL}': not in the approved reviewer allowlist"
  selected="${CENTRAL_AI_REVIEW_MODEL}"
fi
# Escalation model is named and read here for a later backlog item, but it
# does not influence reviewer selection.
if [ -n "${CENTRAL_AI_ESCALATION_MODEL:-}" ]; then
  grep -Fxq -- "${CENTRAL_AI_ESCALATION_MODEL}" <<<"${allowed_rows}" \
    || fail "invalid CENTRAL_AI_ESCALATION_MODEL '${CENTRAL_AI_ESCALATION_MODEL}': not in the approved reviewer allowlist"
fi

[ -n "${selected}" ] || fail "no reviewer model is configured"
grep -Fxq -- "${selected}" <<<"${allowed_rows}" \
  || fail "configured reviewer model '${selected}' is not in the approved reviewer allowlist"

# The review contract requires an explicit high reasoning variant. Never
# silently downgrade if the model does not support it.
printf 'model=%s\nvariant=high\nreviewer_label=%s\n' "${selected}" "${label}"
if [ -n "${fallback_model}" ] && [ "${fallback_model}" != "${selected}" ]; then
  grep -Fxq -- "${fallback_model}" <<<"${allowed_rows}" \
    || fail "fallback reviewer model '${fallback_model}' is not in the approved reviewer allowlist"
  printf 'fallback=%s\n' "${fallback_model}"
fi
