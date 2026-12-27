#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
selector="$here/select-model.sh"
config="$root/config/models.conf"
tmp="$(mktemp -d /tmp/model-selection.XXXXXX)"
trap 'rm -rf "$tmp"' EXIT

pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
run_selection() {
  SPEC_FILE="$1" ISSUE_LABELS_FILE="$2" MODEL_CONFIG="${3:-$config}" bash "$selector" >"$tmp/out" 2>"$tmp/err"
}
make_labels() {
  local dest="$1"
  shift
  jq -n --argjson labels "$(printf '%s\n' "$@" | jq -R '{name: .}' | jq -s '.')" '{labels: $labels}' >"$dest"
}
echo 'ordinary issue body' >"$tmp/default.md"
make_labels "$tmp/empty.json" ai-task
if run_selection "$tmp/default.md" "$tmp/empty.json" &&
   grep -qx 'complexity=medium' "$tmp/out" &&
   grep -qx 'model=openrouter/@preset/central' "$tmp/out" &&
   grep -qx 'variant=high' "$tmp/out"; then
  ok 'ai-task without model label selects OpenRouter preset at high'
else
  ko 'ai-task without model label selects OpenRouter preset at high'
fi

for complexity in simple medium complex; do
  printf '<!-- ai-task-config\ncomplexity: %s\n-->\n' "$complexity" >"$tmp/$complexity.md"
  if run_selection "$tmp/$complexity.md" "$tmp/empty.json" &&
     grep -qx "complexity=$complexity" "$tmp/out" &&
     grep -qx 'model=openrouter/@preset/central' "$tmp/out"; then
    ok "unlabelled $complexity task uses OpenRouter preset"
  else
    ko "unlabelled $complexity task uses OpenRouter preset"
  fi
done

for entry in 'free opencode/deepseek-v4.1-flash-free' 'glm-5.3-flash opencode-go/glm-5.3-flash' 'glm-5.3 opencode-go/glm-5.3' 'codex openai/gpt-5.3-codex'; do
  read -r label model <<<"$entry"
  make_labels "$tmp/$label.json" ai-task "ai-model:$label"
  if run_selection "$tmp/default.md" "$tmp/$label.json" &&
     grep -qx "model=$model" "$tmp/out" &&
     grep -qx 'variant=high' "$tmp/out"; then
    ok "ai-model:$label selects $model at high"
  else
    ko "ai-model:$label selects $model at high"
  fi
done

make_labels "$tmp/reviewer.json" ai-task reviewer:glm reviewer:ember
if run_selection "$tmp/default.md" "$tmp/reviewer.json" && grep -qx 'model=openrouter/@preset/central' "$tmp/out"; then
  ok 'reviewer labels do not affect implementation model selection'
else
  ko 'reviewer labels do not affect implementation model selection'
fi

make_labels "$tmp/multiple.json" ai-task ai-model:glm-5.3 ai-model:codex
if ! run_selection "$tmp/default.md" "$tmp/multiple.json" && grep -q 'multiple ai-model:' "$tmp/err"; then
  ok 'conflicting model labels fail closed'
else
  ko 'conflicting model labels fail closed'
fi

make_labels "$tmp/unknown.json" ai-task ai-model:untrusted
if ! run_selection "$tmp/default.md" "$tmp/unknown.json" && grep -q 'unapproved model selection' "$tmp/err"; then
  ok 'unapproved model label fails closed'
else
  ko 'unapproved model label fails closed'
fi

cat >"$tmp/legacy.md" <<'EOF'
<!-- ai-task-config
model: opencode-go/glm-5.3-flash
-->
EOF
if ! run_selection "$tmp/legacy.md" "$tmp/empty.json" && grep -q 'no longer supported' "$tmp/err"; then
  ok 'legacy metadata cannot silently select a paid model'
else
  ko 'legacy metadata cannot silently select a paid model'
fi

cat >"$tmp/unclosed.md" <<'EOF'
<!-- ai-task-config
complexity: medium
EOF
if ! run_selection "$tmp/unclosed.md" "$tmp/empty.json" && grep -q 'not closed' "$tmp/err"; then
  ok 'unclosed metadata fails closed'
else
  ko 'unclosed metadata fails closed'
fi

cat >"$tmp/bad.conf" <<'EOF'
default_complexity=medium
simple=opencode-go/glm-5.3-flash
medium=opencode-go/glm-5.3-flash
complex=opencode-go/glm-5.3-flash
allowed_model=opencode-go/glm-5.3-flash
EOF
if ! run_selection "$tmp/default.md" "$tmp/codex.json" "$tmp/bad.conf" && grep -q 'not in the approved allowlist' "$tmp/err"; then
  ok 'missing allowlist entry rejects paid label'
else
  ko 'missing allowlist entry rejects paid label'
fi

sed 's|complex=openrouter/@preset/central|complex=opencode-go/glm-5.3-flash|' "$config" >"$tmp/free-default.conf"
if ! run_selection "$tmp/default.md" "$tmp/empty.json" "$tmp/free-default.conf" && grep -q 'complexity mappings must default' "$tmp/err"; then
  ok 'default cannot silently change for complex tasks'
else
  ko 'default cannot silently change for complex tasks'
fi

sed '\|^allowed_model=openrouter/@preset/central$|d' "$config" >"$tmp/missing-default.conf"
if ! run_selection "$tmp/default.md" "$tmp/empty.json" "$tmp/missing-default.conf" && grep -q 'not in the approved allowlist' "$tmp/err"; then
  ok 'unapproved configured default fails closed'
else
  ko 'unapproved configured default fails closed'
fi

printf '[]\n' >"$tmp/bad-labels.json"
if ! run_selection "$tmp/default.md" "$tmp/bad-labels.json" && grep -q 'labels array' "$tmp/err"; then
  ok 'malformed issue label data fails closed'
else
  ko 'malformed issue label data fails closed'
fi

cat >"$tmp/injection.md" <<'EOF'
<!-- ai-task-config
complexity: medium; touch /tmp/model-selector-should-not-exist
-->
EOF
if ! run_selection "$tmp/injection.md" "$tmp/empty.json" && [ ! -e /tmp/model-selector-should-not-exist ]; then
  ok 'issue metadata is data, not executable shell'
else
  ko 'issue metadata is data, not executable shell'
fi


# Central model variable override coverage.
if CENTRAL_AI_MODEL= run_selection "$tmp/default.md" "$tmp/empty.json" &&
   grep -qx 'model=openrouter/@preset/central' "$tmp/out"; then
  ok 'unset CENTRAL_AI_MODEL retains the configured default'
else
  ko 'unset CENTRAL_AI_MODEL retains the configured default'
fi

if CENTRAL_AI_MODEL=opencode-go/beam-contributor run_selection "$tmp/default.md" "$tmp/empty.json" &&
   grep -qx 'model=opencode-go/beam-contributor' "$tmp/out"; then
  ok 'CENTRAL_AI_MODEL valid override selects the variable model'
else
  ko 'CENTRAL_AI_MODEL valid override selects the variable model'
fi

if ! CENTRAL_AI_MODEL=evil/model run_selection "$tmp/default.md" "$tmp/empty.json" 2>"$tmp/err" && grep -q 'invalid CENTRAL_AI_MODEL' "$tmp/err"; then
  ok 'invalid CENTRAL_AI_MODEL fails closed'
else
  ko 'invalid CENTRAL_AI_MODEL fails closed'
fi

if ! CENTRAL_AI_ESCALATION_MODEL=evil/model run_selection "$tmp/default.md" "$tmp/empty.json" 2>"$tmp/err" &&
   grep -q 'invalid CENTRAL_AI_ESCALATION_MODEL' "$tmp/err"; then
  ok 'invalid CENTRAL_AI_ESCALATION_MODEL fails closed'
else
  ko 'invalid CENTRAL_AI_ESCALATION_MODEL fails closed'
fi

if CENTRAL_AI_ESCALATION_MODEL=opencode-go/glm-5.3 run_selection "$tmp/default.md" "$tmp/empty.json" &&
   grep -qx 'model=openrouter/@preset/central' "$tmp/out"; then
  ok 'escalation variable is read but unused'
else
  ko 'escalation variable is read but unused'
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
