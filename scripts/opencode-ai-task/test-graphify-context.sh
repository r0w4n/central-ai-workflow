#!/usr/bin/env bash
# Exercise the fresh-graph contract using a fixture CLI inside the actual
# extraction sandbox. The fixture makes no network calls or model requests.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$here/graphify-context.sh"
tmp="$(mktemp -d /var/tmp/central-graphify-test.XXXXXX)"
trap 'rm -rf "$tmp"' EXIT
export GITHUB_WORKSPACE="$tmp/target" RUNNER_TEMP="$tmp/runner" TRUSTED_SCRIPTS="$here"
export CENTRAL_GRAPHIFY_ENABLED=true
mkdir -p "$GITHUB_WORKSPACE" "$RUNNER_TEMP"
# Exercise the exact label policy used by the workflow before setup.
issue="$tmp/issue.json"
printf '%s\n' '{"labels":[]}' >"$issue"
[ "$(bash "$script" resolve true "$issue")" = git init -q
git config user.email test@example.invalid
git config user.name Test
printf 'def f():\n    return 1\n' > app.py
git add app.py
git commit -qm initial
root="$RUNNER_TEMP/central-graphify"
mkdir -p "$root/venv/bin" "$root/home"
cat >"$root/venv/bin/graphify" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${OPENCODE_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${GH_TOKEN:-}" ]
[ "$GRAPHIFY_BACKEND" = none ] && [ "$GRAPHIFY_NO_AUTO_REFRESH" = 1 ] && [ "$GRAPHIFY_QUERY_LOG_DISABLE" = 1 ]
case "$1" in
  extract)
    [ "$2" = . ] && [ "$3" = --code-only ] && [ "$4" = --out ] && [ "$5" = "$GRAPHIFY_OUT" ]
    if touch must-not-write 2>/dev/null; then exit 9; fi
    if grep -q 'return 99' app.py; then exit 1; fi
    printf '{"nodes":[{"id":"f"}],"links":[]}\n' >"$GRAPHIFY_OUT/graph.json"
    ;;
  query)
    [ "$3" = --graph ] && [ "$4" = "$GRAPHIFY_OUT/graph.json" ]
    [ "$5" = --budget ] && [ "$6" = 1000 ] && [ "$7" = --depth ] && [ "$8" = 2 ]
    if [ "$2" = unknown ]; then exit 4; fi
    echo 'fixture answer'
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$root/venv/bin/graphify"
export OPENCODE_API_KEY=fake OPENAI_API_KEY=fake GH_TOKEN=fake
[ -z "$(CENTRAL_GRAPHIFY_ENABLED=false bash "$script" prompt)" ]
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
[ -z "$(git status --porcelain)" ]
bash "$script" prompt | grep -q 'For simple changes'
[ "$(bash "$script" query 'where is f')" = 'fixture answer' ]
bash "$script" query unknown | grep -q 'no usable answer'
[ "$(cat "$RUNNER_TEMP/central-graphify-query-count")" = $'0\n4' ]
# A dirty tree must never be queried, even though HEAD has not changed.
printf 'def f():\n    return 2\n' > app.py
[ -z "$(bash "$script" prompt)" ]
bash "$script" query 'where is f' | grep -q 'source has changed'
git add app.py
git commit -qm checkpoint
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
bash "$script" prompt | grep -q 'fresh code-only Graphify'
# A failed rebuild must invalidate the previous graph.
printf 'def f():\n    return 99\n' > app.py
git add app.py
git commit -qm failing
bash "$script" build
[ ! -e "$root/commit" ]
[ -z "$(bash "$script" prompt)" ]
[ -z "$(git status --porcelain)" ]
echo 'Graphify context regression tests passed'
enabled=true\nreason=caller-enabled' ]
[ "$(bash "$script" resolve false "$issue")" = git init -q
git config user.email test@example.invalid
git config user.name Test
printf 'def f():\n    return 1\n' > app.py
git add app.py
git commit -qm initial
root="$RUNNER_TEMP/central-graphify"
mkdir -p "$root/venv/bin" "$root/home"
cat >"$root/venv/bin/graphify" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${OPENCODE_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${GH_TOKEN:-}" ]
[ "$GRAPHIFY_BACKEND" = none ] && [ "$GRAPHIFY_NO_AUTO_REFRESH" = 1 ] && [ "$GRAPHIFY_QUERY_LOG_DISABLE" = 1 ]
case "$1" in
  extract)
    [ "$2" = . ] && [ "$3" = --code-only ] && [ "$4" = --out ] && [ "$5" = "$GRAPHIFY_OUT" ]
    if touch must-not-write 2>/dev/null; then exit 9; fi
    if grep -q 'return 99' app.py; then exit 1; fi
    printf '{"nodes":[{"id":"f"}],"links":[]}\n' >"$GRAPHIFY_OUT/graph.json"
    ;;
  query)
    [ "$3" = --graph ] && [ "$4" = "$GRAPHIFY_OUT/graph.json" ]
    [ "$5" = --budget ] && [ "$6" = 1000 ] && [ "$7" = --depth ] && [ "$8" = 2 ]
    if [ "$2" = unknown ]; then exit 4; fi
    echo 'fixture answer'
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$root/venv/bin/graphify"
export OPENCODE_API_KEY=fake OPENAI_API_KEY=fake GH_TOKEN=fake
[ -z "$(CENTRAL_GRAPHIFY_ENABLED=false bash "$script" prompt)" ]
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
[ -z "$(git status --porcelain)" ]
bash "$script" prompt | grep -q 'For simple changes'
[ "$(bash "$script" query 'where is f')" = 'fixture answer' ]
bash "$script" query unknown | grep -q 'no usable answer'
[ "$(cat "$RUNNER_TEMP/central-graphify-query-count")" = $'0\n4' ]
# A dirty tree must never be queried, even though HEAD has not changed.
printf 'def f():\n    return 2\n' > app.py
[ -z "$(bash "$script" prompt)" ]
bash "$script" query 'where is f' | grep -q 'source has changed'
git add app.py
git commit -qm checkpoint
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
bash "$script" prompt | grep -q 'fresh code-only Graphify'
# A failed rebuild must invalidate the previous graph.
printf 'def f():\n    return 99\n' > app.py
git add app.py
git commit -qm failing
bash "$script" build
[ ! -e "$root/commit" ]
[ -z "$(bash "$script" prompt)" ]
[ -z "$(git status --porcelain)" ]
echo 'Graphify context regression tests passed'
enabled=false\nreason=caller-disabled' ]
printf '%s\n' '{"labels":[{"name":"ai-task"},{"name":"no-graphify"}]}' >"$issue"
[ "$(bash "$script" resolve true "$issue")" = git init -q
git config user.email test@example.invalid
git config user.name Test
printf 'def f():\n    return 1\n' > app.py
git add app.py
git commit -qm initial
root="$RUNNER_TEMP/central-graphify"
mkdir -p "$root/venv/bin" "$root/home"
cat >"$root/venv/bin/graphify" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${OPENCODE_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${GH_TOKEN:-}" ]
[ "$GRAPHIFY_BACKEND" = none ] && [ "$GRAPHIFY_NO_AUTO_REFRESH" = 1 ] && [ "$GRAPHIFY_QUERY_LOG_DISABLE" = 1 ]
case "$1" in
  extract)
    [ "$2" = . ] && [ "$3" = --code-only ] && [ "$4" = --out ] && [ "$5" = "$GRAPHIFY_OUT" ]
    if touch must-not-write 2>/dev/null; then exit 9; fi
    if grep -q 'return 99' app.py; then exit 1; fi
    printf '{"nodes":[{"id":"f"}],"links":[]}\n' >"$GRAPHIFY_OUT/graph.json"
    ;;
  query)
    [ "$3" = --graph ] && [ "$4" = "$GRAPHIFY_OUT/graph.json" ]
    [ "$5" = --budget ] && [ "$6" = 1000 ] && [ "$7" = --depth ] && [ "$8" = 2 ]
    if [ "$2" = unknown ]; then exit 4; fi
    echo 'fixture answer'
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$root/venv/bin/graphify"
export OPENCODE_API_KEY=fake OPENAI_API_KEY=fake GH_TOKEN=fake
[ -z "$(CENTRAL_GRAPHIFY_ENABLED=false bash "$script" prompt)" ]
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
[ -z "$(git status --porcelain)" ]
bash "$script" prompt | grep -q 'For simple changes'
[ "$(bash "$script" query 'where is f')" = 'fixture answer' ]
bash "$script" query unknown | grep -q 'no usable answer'
[ "$(cat "$RUNNER_TEMP/central-graphify-query-count")" = $'0\n4' ]
# A dirty tree must never be queried, even though HEAD has not changed.
printf 'def f():\n    return 2\n' > app.py
[ -z "$(bash "$script" prompt)" ]
bash "$script" query 'where is f' | grep -q 'source has changed'
git add app.py
git commit -qm checkpoint
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
bash "$script" prompt | grep -q 'fresh code-only Graphify'
# A failed rebuild must invalidate the previous graph.
printf 'def f():\n    return 99\n' > app.py
git add app.py
git commit -qm failing
bash "$script" build
[ ! -e "$root/commit" ]
[ -z "$(bash "$script" prompt)" ]
[ -z "$(git status --porcelain)" ]
echo 'Graphify context regression tests passed'
enabled=false\nreason=no-graphify' ]
[ "$(bash "$script" resolve false "$issue")" = git init -q
git config user.email test@example.invalid
git config user.name Test
printf 'def f():\n    return 1\n' > app.py
git add app.py
git commit -qm initial
root="$RUNNER_TEMP/central-graphify"
mkdir -p "$root/venv/bin" "$root/home"
cat >"$root/venv/bin/graphify" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${OPENCODE_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${GH_TOKEN:-}" ]
[ "$GRAPHIFY_BACKEND" = none ] && [ "$GRAPHIFY_NO_AUTO_REFRESH" = 1 ] && [ "$GRAPHIFY_QUERY_LOG_DISABLE" = 1 ]
case "$1" in
  extract)
    [ "$2" = . ] && [ "$3" = --code-only ] && [ "$4" = --out ] && [ "$5" = "$GRAPHIFY_OUT" ]
    if touch must-not-write 2>/dev/null; then exit 9; fi
    if grep -q 'return 99' app.py; then exit 1; fi
    printf '{"nodes":[{"id":"f"}],"links":[]}\n' >"$GRAPHIFY_OUT/graph.json"
    ;;
  query)
    [ "$3" = --graph ] && [ "$4" = "$GRAPHIFY_OUT/graph.json" ]
    [ "$5" = --budget ] && [ "$6" = 1000 ] && [ "$7" = --depth ] && [ "$8" = 2 ]
    if [ "$2" = unknown ]; then exit 4; fi
    echo 'fixture answer'
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$root/venv/bin/graphify"
export OPENCODE_API_KEY=fake OPENAI_API_KEY=fake GH_TOKEN=fake
[ -z "$(CENTRAL_GRAPHIFY_ENABLED=false bash "$script" prompt)" ]
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
[ -z "$(git status --porcelain)" ]
bash "$script" prompt | grep -q 'For simple changes'
[ "$(bash "$script" query 'where is f')" = 'fixture answer' ]
bash "$script" query unknown | grep -q 'no usable answer'
[ "$(cat "$RUNNER_TEMP/central-graphify-query-count")" = $'0\n4' ]
# A dirty tree must never be queried, even though HEAD has not changed.
printf 'def f():\n    return 2\n' > app.py
[ -z "$(bash "$script" prompt)" ]
bash "$script" query 'where is f' | grep -q 'source has changed'
git add app.py
git commit -qm checkpoint
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
bash "$script" prompt | grep -q 'fresh code-only Graphify'
# A failed rebuild must invalidate the previous graph.
printf 'def f():\n    return 99\n' > app.py
git add app.py
git commit -qm failing
bash "$script" build
[ ! -e "$root/commit" ]
[ -z "$(bash "$script" prompt)" ]
[ -z "$(git status --porcelain)" ]
echo 'Graphify context regression tests passed'
enabled=false\nreason=caller-disabled' ]
printf '%s\n' '{"labels":[{"name":"no-graphify-test"}],"body":"no-graphify"}' >"$issue"
[ "$(bash "$script" resolve true "$issue")" = git init -q
git config user.email test@example.invalid
git config user.name Test
printf 'def f():\n    return 1\n' > app.py
git add app.py
git commit -qm initial
root="$RUNNER_TEMP/central-graphify"
mkdir -p "$root/venv/bin" "$root/home"
cat >"$root/venv/bin/graphify" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${OPENCODE_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${GH_TOKEN:-}" ]
[ "$GRAPHIFY_BACKEND" = none ] && [ "$GRAPHIFY_NO_AUTO_REFRESH" = 1 ] && [ "$GRAPHIFY_QUERY_LOG_DISABLE" = 1 ]
case "$1" in
  extract)
    [ "$2" = . ] && [ "$3" = --code-only ] && [ "$4" = --out ] && [ "$5" = "$GRAPHIFY_OUT" ]
    if touch must-not-write 2>/dev/null; then exit 9; fi
    if grep -q 'return 99' app.py; then exit 1; fi
    printf '{"nodes":[{"id":"f"}],"links":[]}\n' >"$GRAPHIFY_OUT/graph.json"
    ;;
  query)
    [ "$3" = --graph ] && [ "$4" = "$GRAPHIFY_OUT/graph.json" ]
    [ "$5" = --budget ] && [ "$6" = 1000 ] && [ "$7" = --depth ] && [ "$8" = 2 ]
    if [ "$2" = unknown ]; then exit 4; fi
    echo 'fixture answer'
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$root/venv/bin/graphify"
export OPENCODE_API_KEY=fake OPENAI_API_KEY=fake GH_TOKEN=fake
[ -z "$(CENTRAL_GRAPHIFY_ENABLED=false bash "$script" prompt)" ]
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
[ -z "$(git status --porcelain)" ]
bash "$script" prompt | grep -q 'For simple changes'
[ "$(bash "$script" query 'where is f')" = 'fixture answer' ]
bash "$script" query unknown | grep -q 'no usable answer'
[ "$(cat "$RUNNER_TEMP/central-graphify-query-count")" = $'0\n4' ]
# A dirty tree must never be queried, even though HEAD has not changed.
printf 'def f():\n    return 2\n' > app.py
[ -z "$(bash "$script" prompt)" ]
bash "$script" query 'where is f' | grep -q 'source has changed'
git add app.py
git commit -qm checkpoint
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
bash "$script" prompt | grep -q 'fresh code-only Graphify'
# A failed rebuild must invalidate the previous graph.
printf 'def f():\n    return 99\n' > app.py
git add app.py
git commit -qm failing
bash "$script" build
[ ! -e "$root/commit" ]
[ -z "$(bash "$script" prompt)" ]
[ -z "$(git status --porcelain)" ]
echo 'Graphify context regression tests passed'
enabled=true\nreason=caller-enabled' ]
printf '%s\n' '{"labels":null}' >"$issue"
if bash "$script" resolve true "$issue"; then exit 1; fi
cd "$GITHUB_WORKSPACE"
git init -q
git config user.email test@example.invalid
git config user.name Test
printf 'def f():\n    return 1\n' > app.py
git add app.py
git commit -qm initial
root="$RUNNER_TEMP/central-graphify"
mkdir -p "$root/venv/bin" "$root/home"
cat >"$root/venv/bin/graphify" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[ -z "${OPENCODE_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${GH_TOKEN:-}" ]
[ "$GRAPHIFY_BACKEND" = none ] && [ "$GRAPHIFY_NO_AUTO_REFRESH" = 1 ] && [ "$GRAPHIFY_QUERY_LOG_DISABLE" = 1 ]
case "$1" in
  extract)
    [ "$2" = . ] && [ "$3" = --code-only ] && [ "$4" = --out ] && [ "$5" = "$GRAPHIFY_OUT" ]
    if touch must-not-write 2>/dev/null; then exit 9; fi
    if grep -q 'return 99' app.py; then exit 1; fi
    printf '{"nodes":[{"id":"f"}],"links":[]}\n' >"$GRAPHIFY_OUT/graph.json"
    ;;
  query)
    [ "$3" = --graph ] && [ "$4" = "$GRAPHIFY_OUT/graph.json" ]
    [ "$5" = --budget ] && [ "$6" = 1000 ] && [ "$7" = --depth ] && [ "$8" = 2 ]
    if [ "$2" = unknown ]; then exit 4; fi
    echo 'fixture answer'
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$root/venv/bin/graphify"
export OPENCODE_API_KEY=fake OPENAI_API_KEY=fake GH_TOKEN=fake
[ -z "$(CENTRAL_GRAPHIFY_ENABLED=false bash "$script" prompt)" ]
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
[ -z "$(git status --porcelain)" ]
bash "$script" prompt | grep -q 'For simple changes'
[ "$(bash "$script" query 'where is f')" = 'fixture answer' ]
bash "$script" query unknown | grep -q 'no usable answer'
[ "$(cat "$RUNNER_TEMP/central-graphify-query-count")" = $'0\n4' ]
# A dirty tree must never be queried, even though HEAD has not changed.
printf 'def f():\n    return 2\n' > app.py
[ -z "$(bash "$script" prompt)" ]
bash "$script" query 'where is f' | grep -q 'source has changed'
git add app.py
git commit -qm checkpoint
[ -z "$(bash "$script" prompt)" ]
bash "$script" build
[ "$(cat "$root/commit")" = "$(git rev-parse HEAD)" ]
bash "$script" prompt | grep -q 'fresh code-only Graphify'
# A failed rebuild must invalidate the previous graph.
printf 'def f():\n    return 99\n' > app.py
git add app.py
git commit -qm failing
bash "$script" build
[ ! -e "$root/commit" ]
[ -z "$(bash "$script" prompt)" ]
[ -z "$(git status --porcelain)" ]
echo 'Graphify context regression tests passed'
