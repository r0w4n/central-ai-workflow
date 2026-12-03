#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
fixture='{"repository":"r0w4n/Rudiment","approved_base":"main","required_author":"r0w4n","trigger_actor":"r0w4n","api_url":"https://api.github.com","pr":{"number":10,"state":"open","merged":false,"user":{"login":"dependabot[bot]","type":"Bot"},"base":{"ref":"main","repo":{"full_name":"r0w4n/Rudiment"}},"head":{"ref":"dependabot/npm_and_yarn/update","sha":"1111111111111111111111111111111111111111","repo":{"full_name":"r0w4n/Rudiment"}}},"comment":{"id":123,"issue_url":"https://api.github.com/repos/r0w4n/Rudiment/issues/10","user":{"login":"r0w4n","type":"User"},"body":"/ai revise Resolve merge conflicts"}}'
run() { bash "$here/authorise-dependabot-revision.sh"; }
check() { local expected=$1 filter=$2 out; out=$(jq "$filter" <<<"$fixture" | run); if [[ "$out" != "proceed=$expected "* ]]; then echo "FAIL $filter: $out" >&2; exit 1; fi; printf 'PASS %s\n' "$filter"; }
check true '.'
check true '.comment.body = "\n /ai revise\nFix conflicts"'
check false '.comment.user.login = "other"'
check false '.comment.user.type = "Bot"'
check false '.trigger_actor = "other"'
check false '.comment.body = "Please fix conflicts"'
check false '.comment.body = "/ai revise"'
check false '.comment.body = "/ai revisex fix"'
check false '.comment.issue_url = "https://api.github.com/repos/r0w4n/Rudiment/issues/11"'
check false '.comment.issue_url = "https://api.github.com/repos/other/Rudiment/issues/10"'
check false '.pr.user.login = "other[bot]"'
check false '.pr.user.type = "User"'
check false '.pr.head.repo.full_name = "other/Rudiment"'
check false '.pr.base.repo.full_name = "other/Rudiment"'
check false '.pr.base.ref = "dev"'
check false '.pr.state = "closed"'
check false '.pr.merged = true'
check false '.pr.head.ref = "ai/issue-10"'
check false '.pr.head.ref = "dependabot/../main"'
check false '.pr.head.sha = "not-a-sha"'
check false 'del(.comment.id)'
printf 'All Dependabot gate cases passed.\n'
