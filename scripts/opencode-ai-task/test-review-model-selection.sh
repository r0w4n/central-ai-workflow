#!/usr/bin/env bash
# Reviewer labels are a separate, centrally mapped namespace.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
config="$root/config/review-models.conf"

labels() { # $@ label names
  jq -n --argjson labels "$(printf '%s\n' "$@" | jq -R '{name: .}' | jq -s '.')" '{labels: $labels}' >"$tmp/labels.json"
}
run() { ISSUE_LABELS_FILE="$tmp/labels.json" REVIEW_MODEL_CONFIG="${1:-$config}" \
  bash "$here/select-review-model.sh"; }

labels ai-task
OUT="$(run)"
grep -qx 'model=openrouter/@preset/central' <<<"$OUT" && grep -qx 'variant=high' <<<"$OUT" \
  && grep -qx 'reviewer_label=none' <<<"$OUT" \
  && ok "no reviewer label selects the central default" \
  || ko "no reviewer label selects the central default [$OUT]"

labels ai-task
OUT="$(run)"
if grep -q '^fallback=' <<<"$OUT"; then ko "preset owns its request fallbacks"; else
  ok "preset owns its request fallbacks"; fi

labels ai-task reviewer:glm
OUT="$(run)"
grep -qx 'fallback=openrouter/@preset/central' <<<"$OUT" \
  && ok "explicit overrides retain an approved final preset review" \
  || ko "explicit overrides retain an approved final preset review [$OUT]"

printf 'default=opencode-go/muse-ember-1.1-free\nallowed_reviewer=opencode-go/muse-ember-1.1-free\nfallback=opencode-go/not-allowed\n' >"$tmp/bad.conf"
labels ai-task
if run "$tmp/bad.conf" >/dev/null 2>"$tmp/err"; then ko "an unapproved fallback fails closed"; else
  grep -q 'not in the approved reviewer allowlist' "$tmp/err" && ok "an unapproved fallback fails closed" \
    || ko "an unapproved fallback fails closed"
fi

labels ai-task reviewer:glm
OUT="$(run)"
grep -qx 'model=opencode-go/glm-5.3' <<<"$OUT" && grep -qx 'reviewer_label=glm' <<<"$OUT" \
  && ok "a single reviewer alias selects its configured model" \
  || ko "a single reviewer alias selects its configured model [$OUT]"

labels ai-task reviewer:glm reviewer:savant
if run >/dev/null 2>"$tmp/err"; then ko "multiple reviewer labels fail closed"; else
  grep -q 'multiple reviewer' "$tmp/err" && ok "multiple reviewer labels fail closed" \
    || ko "multiple reviewer labels fail closed"
fi

labels ai-task reviewer:unknown
if run >/dev/null 2>"$tmp/err"; then ko "an unapproved reviewer label fails closed"; else
  grep -q 'enabled aliases' "$tmp/err" && ok "an unapproved reviewer label fails closed" \
    || ko "an unapproved reviewer label fails closed"
fi

labels ai-task reviewer:beam
OUT="$(run)"
grep -qx 'model=opencode-go/beam-contributor' <<<"$OUT" && grep -qx 'variant=high' <<<"$OUT" \
  && ok 'Beam Contributor is selectable explicitly at high effort' \
  || ko 'Beam Contributor selection failed'

labels ai-task reviewer:ember
OUT="$(run)"
grep -qx 'model=opencode-go/muse-ember-1.1-free' <<<"$OUT" && grep -qx 'variant=high' <<<"$OUT" \
  && ok "Muse Ember is selectable explicitly at high effort" \
  || ko "Muse Ember is selectable explicitly at high effort [$OUT]"

labels ai-task ai-model:codex
OUT="$(run)"
default_model="$(sed -n 's/^default=//p' "$config")"
grep -qx "model=${default_model}" <<<"$OUT" \
  && ok "implementation model labels do not affect reviewer selection" \
  || ko "implementation model labels do not affect reviewer selection [$OUT]"

labels ai-task reviewer:codex
if run >/dev/null 2>"$tmp/err"; then ko "an unconfigured reviewer model fails the allowlist"; else
  ok "an unconfigured reviewer model fails the allowlist"
fi

printf 'default=not-a-model\n' >"$tmp/bad.conf"
labels ai-task
if run "$tmp/bad.conf" >/dev/null 2>"$tmp/err"; then ko "a reviewer model outside the allowlist fails"; else
  ok "a reviewer model outside the allowlist fails"
fi

printf 'reviewer:glm=opencode-go/glm-5.3\nreviewer:glm=opencode-go/glm-5.3\n' >"$tmp/dup.conf"
if run "$tmp/dup.conf" >/dev/null 2>"$tmp/err"; then ko "duplicate reviewer aliases fail"; else
  grep -q 'duplicate reviewer alias' "$tmp/err" && ok "duplicate reviewer aliases fail" \
    || ko "duplicate reviewer aliases fail"
fi
labels ai-task
if CENTRAL_AI_REVIEW_MODEL= run >/dev/null 2>"$tmp/rr-empty.err"; then
  ok 'unset CENTRAL_AI_REVIEW_MODEL retains the configured default'
else
  ko 'unset CENTRAL_AI_REVIEW_MODEL retains the configured default'
fi

labels ai-task
if CENTRAL_AI_REVIEW_MODEL=opencode-go/beam-contributor run >$tmp/rr.out 2>$tmp/rr.err; then
  OUT="$(cat $tmp/rr.out)"
  grep -qx 'model=opencode-go/beam-contributor' <<<"$OUT" && ok 'CENTRAL_AI_REVIEW_MODEL valid override selects variable model' || ko 'CENTRAL_AI_REVIEW_MODEL valid override selects variable model'
else
  ko 'CENTRAL_AI_REVIEW_MODEL valid override selects variable model'
fi

labels ai-task
if CENTRAL_AI_ESCALATION_MODEL=evil/model run >/dev/null 2>"$tmp/rr4.err"; then
  ko 'invalid CENTRAL_AI_ESCALATION_MODEL fails closed for review'
else
  grep -q 'invalid CENTRAL_AI_ESCALATION_MODEL' "$tmp/rr4.err" \
    && ok 'invalid CENTRAL_AI_ESCALATION_MODEL fails closed for review' \
    || ko 'invalid CENTRAL_AI_ESCALATION_MODEL fails closed for review'
fi

labels ai-task
if CENTRAL_AI_REVIEW_MODEL=evil/model run >/dev/null 2>$tmp/rr2.err; then
  ko 'invalid CENTRAL_AI_REVIEW_MODEL fails closed'
else
  grep -q 'invalid CENTRAL_AI_REVIEW_MODEL' $tmp/rr2.err && ok 'invalid CENTRAL_AI_REVIEW_MODEL fails closed' || ko 'invalid CENTRAL_AI_REVIEW_MODEL fails closed'
fi

labels ai-task
if CENTRAL_AI_ESCALATION_MODEL=opencode-go/glm-5.3 run >$tmp/rr3.out 2>/dev/null; then
  OUT="$(cat $tmp/rr3.out)"
  grep -qx 'model=openrouter/@preset/central' <<<"$OUT" && ok 'escalation variable is read but unused for review' || ko 'escalation variable is read but unused for review'
else
  ko 'escalation variable is read but unused for review'
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
