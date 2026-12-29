#!/usr/bin/env bash
# Safely select an approved model from an issue's machine-readable metadata.
# No issue content is sourced, evaluated, or interpolated into a shell command.

set -euo pipefail

SPEC_FILE="${SPEC_FILE:?SPEC_FILE is required}"
MODEL_CONFIG="${MODEL_CONFIG:?MODEL_CONFIG is required}"
ISSUE_LABELS_FILE="${ISSUE_LABELS_FILE:?ISSUE_LABELS_FILE is required}"

fail() { echo "::error::$1" >&2; exit 1; }

[ -f "${SPEC_FILE}" ] || fail "issue specification is missing"
[ -f "${MODEL_CONFIG}" ] || fail "model configuration is missing"
[ -f "${ISSUE_LABELS_FILE}" ] || fail "issue labels JSON is missing"
jq -e '(.labels | type) == "array"' "${ISSUE_LABELS_FILE}" >/dev/null || fail "issue labels JSON must contain a labels array"

default_complexity=""
simple_model=""
medium_model=""
complex_model=""
allowed_models=""

while IFS='=' read -r key value; do
  case "${key}" in
    ''|'#'*) continue ;;
    default_complexity) default_complexity="${value}" ;;
    simple) simple_model="${value}" ;;
    medium) medium_model="${value}" ;;
    complex) complex_model="${value}" ;;
    allowed_model) allowed_models="${allowed_models}${value}"$'\n' ;;
    *) fail "unknown model configuration key '${key}'" ;;
  esac
done <"${MODEL_CONFIG}"

case "${default_complexity}" in
  simple|medium|complex) ;;
  *) fail "default_complexity must be simple, medium, or complex" ;;
esac

for configured_model in "${simple_model}" "${medium_model}" "${complex_model}"; do
  [ -n "${configured_model}" ] || fail "every complexity must have a model mapping"
done

# Optional issue metadata describes complexity only. Model choice is solely
# controlled by approved issue labels, not editable Markdown or PR comments.
# <!-- ai-task-config
# complexity: medium
# -->
block_count="$(grep -c '^<!--[[:space:]]*ai-task-config[[:space:]]*$' "${SPEC_FILE}" || true)"
[ "${block_count}" -le 1 ] || fail "issue contains multiple ai-task-config blocks"

complexity=""
explicit_model=""
if [ "${block_count}" -eq 1 ]; then
  block="$(awk '
    /^<!--[[:space:]]*ai-task-config[[:space:]]*$/ { inside=1; next }
    inside && /^[[:space:]]*-->[[:space:]]*$/ { closed=1; exit }
    inside { print }
    END { if (inside && !closed) exit 2 }
  ' "${SPEC_FILE}")" || fail "ai-task-config block is not closed"

  while IFS= read -r line; do
    [ -z "${line}" ] && continue
    case "${line}" in
      complexity:\ *)
        [ -z "${complexity}" ] || fail "complexity is specified more than once"
        complexity="${line#complexity: }"
        ;;
      model:\ *)
        [ -z "${explicit_model}" ] || fail "model is specified more than once"
        explicit_model="${line#model: }"
        ;;
      *) fail "invalid ai-task-config line '${line}'" ;;
    esac
  done <<<"${block}"
fi

[ -n "${complexity}" ] || complexity="${default_complexity}"
case "${complexity}" in
  simple|medium|complex) ;;
  *) fail "unsupported complexity '${complexity}'" ;;
esac

# Unlabelled tasks use the same centrally configured default regardless of complexity.
# Reject obsolete model metadata rather than silently overriding the label policy.
[ -z "${explicit_model}" ] || fail "model: issue metadata is no longer supported; choose an ai-model: issue label"
for configured_model in "${simple_model}" "${medium_model}" "${complex_model}"; do
  [ "${configured_model}" = "${medium_model}" ] ||
    fail "complexity mappings must default to the same model; use ai-model: labels for overrides"
  grep -Fxq -- "${configured_model}" <<<"${allowed_models}" ||
    fail "configured default model '${configured_model}' is not in the approved allowlist"
done

selected_model="${medium_model}"
label_count=0
while IFS= read -r model_label; do
  [ -n "${model_label}" ] || continue
  label_count=$((label_count + 1))
  [ "${label_count}" -le 1 ] || fail "multiple ai-model: labels are not permitted"
  case "${model_label}" in
    ai-model:free) selected_model='opencode/deepseek-v4.1-flash-free' ;;
    ai-model:glm-5.3-flash) selected_model='opencode-go/glm-5.3-flash' ;;
    ai-model:glm-5.3) selected_model='opencode-go/glm-5.3' ;;
    ai-model:codex) selected_model='openai/gpt-5.3-codex' ;;
    *) fail "unapproved model selection label '${model_label}'" ;;
  esac
done < <(jq -r '.labels[] | .name | strings | select(startswith("ai-model:"))' "${ISSUE_LABELS_FILE}")

# Central-owned model variable override. An unset variable restores the
# configured default; an invalid value fails closed before any model spend.
if [ -n "${CENTRAL_AI_MODEL:-}" ]; then
  grep -Fxq -- "${CENTRAL_AI_MODEL}" <<<"${allowed_models}" \
    || fail "invalid CENTRAL_AI_MODEL '${CENTRAL_AI_MODEL}': not in the approved allowlist"
  selected_model="${CENTRAL_AI_MODEL}"
fi
# Escalation model is named and read here for a later backlog item, but it
# does not influence implementation model selection.
escalation_status="not-requested"
if [ -n "${CENTRAL_AI_ESCALATION_MODEL:-}" ]; then
  grep -Fxq -- "${CENTRAL_AI_ESCALATION_MODEL}" <<<"${allowed_models}" \
    || fail "invalid CENTRAL_AI_ESCALATION_MODEL '${CENTRAL_AI_ESCALATION_MODEL}': not in the approved allowlist"
fi
if [ "${ESCALATE_WORKHORSE:-false}" = true ]; then
  if [ -n "${CENTRAL_AI_ESCALATION_MODEL:-}" ]; then
    selected_model="${CENTRAL_AI_ESCALATION_MODEL}"
    escalation_status="applied"
  else
    escalation_status="unset"
  fi
fi

if ! grep -Fxq -- "${selected_model}" <<<"${allowed_models}"; then
  fail "selected model '${selected_model}' is not in the approved allowlist"
fi

# Fail closed if a model lacks the explicit high variant. OpenCode must not
# silently downgrade to medium/default reasoning.
printf 'complexity=%s\nmodel=%s\nvariant=high\nescalation=%s\n' "${complexity}" "${selected_model}" "${escalation_status}"
