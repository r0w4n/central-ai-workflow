#!/usr/bin/env bash
# Live model labels are operational policy; retrieval fails closed.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
mkdir -p "$tmp/bin"

run() {
  env REPOSITORY=r0w4n/example ISSUE_NUMBER="$1" OUTPUT_FILE="$tmp/out.json" \
    PATH="$tmp/bin:$PATH" bash "$here/live-issue-labels.sh"
}

cat >"$tmp/bin/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = api ] || exit 1
case "$2" in
  repos/r0w4n/example/issues/7)
    [ "${MOCK_MODE:-ok}" = fail ] && exit 1
    if [ "${MOCK_MODE:-ok}" = malformed ]; then
      printf '{"labels":"not-an-array"}\n'
    else
      printf '{"labels":[{"name":"ai-task"},{"name":"ai-model:glm-5.3"}]}\n'
    fi ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$tmp/bin/gh"

run 7 >/dev/null
[ "$(jq -r '.labels[].name' "$tmp/out.json" | paste -sd, -)" = 'ai-task,ai-model:glm-5.3' ] \
  && ok "live labels are captured in the selector shape" \
  || ko "live labels are captured in the selector shape"

run 0 >/dev/null
[ "$(jq -c . "$tmp/out.json")" = '{"labels":[]}' ] \
  && ok "no linked issue keeps trusted defaults" \
  || ko "no linked issue keeps trusted defaults"

if MOCK_MODE=fail run 7 >/dev/null 2>"$tmp/err"; then
  ko "an API failure fails closed"
else
  grep -q 'model selection fails closed' "$tmp/err" && ok "an API failure fails closed" \
    || ko "an API failure fails closed"
fi
if MOCK_MODE=malformed run 7 >/dev/null 2>"$tmp/err"; then
  ko "malformed labels fail closed"
else
  ok "malformed labels fail closed"
fi
if env REPOSITORY=r0w4n/example ISSUE_NUMBER=abc OUTPUT_FILE="$tmp/out.json" PATH="$tmp/bin:$PATH" \
    bash "$here/live-issue-labels.sh" >/dev/null 2>&1; then
  ko "an invalid issue number fails closed"
else
  ok "an invalid issue number fails closed"
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
