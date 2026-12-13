#!/usr/bin/env bash
# Regression: a legacy unclaimed PR must build context from real comment rows.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

cat >"$tmp/issue.json" <<'JSON'
{"number":347,"title":"Investigation","body":"Do the work","comments":2,
 "labels":[{"name":"ai-task"}],"user":{"login":"r0w4n","type":"User"}}
JSON
cat >"$tmp/comments.json" <<'JSON'
[[{"id":11,"body":"owner clarification","user":{"login":"r0w4n","type":"User"}},
  {"id":12,"body":"bot status","user":{"login":"github-actions[bot]","type":"Bot"}}],
 [{"id":13,"body":"another owner note","user":{"login":"r0w4n","type":"User"}},
  {"id":14,"body":"stranger","user":{"login":"mallory","type":"User"}}]]
JSON
OUT="$(bash "$here/prepare-legacy-issue-context.sh" "$tmp/issue.json" "$tmp/comments.json" r0w4n)"
check "the numeric REST count is replaced by rows" "jq -e '.comments | type == \"array\"' <<<\"\$OUT\" >/dev/null"
check "only authorised owner comments are retained" \
  "jq -e '[.comments[].id] == [11,13]' <<<\"\$OUT\" >/dev/null"
check "owner comment bodies are preserved" \
  "jq -e '.comments[0].body == \"owner clarification\"' <<<\"\$OUT\" >/dev/null"
check "unrelated issue fields are unchanged" \
  "jq -e '.title == \"Investigation\" and .number == 347' <<<\"\$OUT\" >/dev/null"

printf '[]\n' >"$tmp/empty.json"
OUT="$(bash "$here/prepare-legacy-issue-context.sh" "$tmp/issue.json" "$tmp/empty.json" r0w4n)"
check "no comments yields an empty array" "jq -e '.comments == []' <<<\"\$OUT\" >/dev/null"

printf '[[{"id":1,"body":"x","user":{"login":"r0w4n","type":"User"}}]]\n' >"$tmp/one.json"
OUT="$(bash "$here/prepare-legacy-issue-context.sh" "$tmp/issue.json" "$tmp/one.json" someone-else)"
check "a different authorised author excludes the rows" "jq -e '.comments == []' <<<\"\$OUT\" >/dev/null"

printf 'not json\n' >"$tmp/bad.json"
if bash "$here/prepare-legacy-issue-context.sh" "$tmp/issue.json" "$tmp/bad.json" r0w4n >/dev/null 2>&1; then
  ko "a malformed comments read fails loudly"
else
  ok "a malformed comments read fails loudly"
fi
if bash "$here/prepare-legacy-issue-context.sh" "$tmp/missing.json" "$tmp/empty.json" r0w4n >/dev/null 2>&1; then
  ko "missing inputs fail loudly"
else
  ok "missing inputs fail loudly"
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
