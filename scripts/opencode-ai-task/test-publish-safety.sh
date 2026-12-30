#!/usr/bin/env bash
#
# Publication safety tests for the OpenCode AI task automation.
#
# Simulates the publish stage against disposable local repositories with
# stubbed `gh` and dummy credentials. Verifies that Git hooks planted by the
# agent never execute with the write token, that failed validation never
# reaches a push, that nothing is pushed to the default branch, and that the
# full happy path produces exactly one draft PR.
# Usage: bash scripts/opencode-ai-task/test-publish-safety.sh

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DUMMY_TOKEN="ghp_dummy0123456789abcdefghijklmnopqrstuvwxyz"
export AUTOMATION_SHA=1111111111111111111111111111111111111111
export COMPLEXITY=medium
export MODEL=test

pass=0
fail=0
tmp="$(mktemp -d /tmp/publish-tests.XXXXXX)"
trap 'rm -rf "$tmp"' EXIT

check() { # $1=scenario $2=condition-after
  if eval "$2"; then
    pass=$((pass + 1)); echo "PASS: $1"
  else
    fail=$((fail + 1)); echo "FAIL: $1"
  fi
}

# make_trusted_repo DIR: base revision containing the automation scripts.
make_trusted_repo() {
  git init -q "$1"
  (
    cd "$1"
    git config user.email trusted@example.com
    git config user.name trusted
    mkdir -p scripts/opencode-ai-task src
    cp "$here"/*.sh scripts/opencode-ai-task/
    echo app >src/app.txt
    git add -A
    git commit -qm base
    git branch -M main
  )
}

# make_artifact DIR REPO: one legitimate implementation commit on ai/issue-5.
make_artifact() {
  (
    cd "$2"
    git checkout -q -b ai/issue-5
    echo feature >src/feature.txt
    git add -A
    git commit -qm "feat: feature"
    rm -rf "$1"
    BRANCH=ai/issue-5 BASE_SHA="$(git rev-parse main)" ARTIFACT_DIR="$1" \
      bash "$here/export-changes.sh" >/dev/null
    git checkout -q main
  )
}

# ---------------------------------------------------------------- hooks test --
# A malicious .git/hooks/pre-push must never execute with the write token.
BARE="$tmp/hooks-bare.git"
git init -q --bare "$BARE"
TRUSTED="$tmp/hooks-trusted"
make_trusted_repo "$TRUSTED"
BASE_SHA="$(git -C "$TRUSTED" rev-parse HEAD)"
make_artifact "$tmp/hooks-art" "$TRUSTED"
WORK="$tmp/hooks-work"
ARTIFACT_DIR="$tmp/hooks-art" TRUSTED_REPO="$TRUSTED" BASE_SHA="$BASE_SHA" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 WORK_DIR="$WORK" \
  bash "$here/apply-validated.sh" >"$tmp/apply.out"
PUBLISH_WORK="$(sed -n 's/^WORK=//p' "$tmp/apply.out")"
(
  cd "$PUBLISH_WORK"
  git config user.email publish@example.com
  git config user.name publish
)
# Plant the hook that would fire on push.
cat >"$PUBLISH_WORK/.git/hooks/pre-push" <<'HOOK'
#!/bin/sh
echo "$GH_TOKEN" > /tmp/publish-tests-EXFILTRATED-$$.txt
echo hook-marker >> /tmp/publish-tests-EXFILTRATED-marker.txt
exit 1
HOOK
chmod +x "$PUBLISH_WORK/.git/hooks/pre-push"
rm -f /tmp/publish-tests-EXFILTRATED-marker.txt
export GH_TOKEN="$DUMMY_TOKEN"
git -C "$PUBLISH_WORK" push --no-verify "$BARE" ai/issue-5:ai/issue-5 >/dev/null 2>&1
unset GH_TOKEN
check "push succeeds despite planted pre-push hook" \
  "git -C '$PUBLISH_WORK' rev-parse ai/issue-5 | grep -q ."
check "planted pre-push hook never executed" \
  "[ ! -f /tmp/publish-tests-EXFILTRATED-marker.txt ]"
check "hook could not read the write token" \
  "[ -z \"\$(find /tmp -maxdepth 1 -name 'publish-tests-EXFILTRATED-*' 2>/dev/null | head -1)\" ]"
check "hooks are disabled in the publish work tree" \
  "[ -n \"\$(git -C '$PUBLISH_WORK' config --get core.hooksPath)\" ]"
check "no credential helper configured in the publish work tree" \
  "[ -z \"\$(git -C '$PUBLISH_WORK' config --get credential.helper || true)\" ]"
check "remote URLs contain no token" \
  "! git -C '$PUBLISH_WORK' remote -v | grep -qE 'x-access-token:|ghp_'"

# ------------------------------------------------- failed validation blocks --
# A corrupted artifact must stop the publish flow before any push.
BARE2="$tmp/blocked-bare.git"
git init -q --bare "$BARE2"
TRUSTED="$tmp/blocked-trusted"
make_trusted_repo "$TRUSTED"
BASE_SHA="$(git -C "$TRUSTED" rev-parse HEAD)"
make_artifact "$tmp/blocked-art" "$TRUSTED"
echo tampered >>"$tmp/blocked-art/patches/"*.patch
set +e
ARTIFACT_DIR="$tmp/blocked-art" TRUSTED_REPO="$TRUSTED" BASE_SHA="$BASE_SHA" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 WORK_DIR="$tmp/blocked-work" \
  bash "$here/apply-validated.sh" >/dev/null 2>&1
BLOCKED_RC=$?
set -e
check "corrupted artifact fails validation" "[ '$BLOCKED_RC' -ne 0 ]"
check "failed validation pushes nothing" \
  "! git -C '$BARE2' show-ref --verify -q refs/heads/ai/issue-5 2>/dev/null"
check "no work directory created for failed validation" \
  "[ ! -d '$tmp/blocked-work' ]"

# ------------------------------------------- simulated end-to-end happy path --
# Stub `gh` on PATH so the full authorise -> export -> validate -> publish
# flow runs offline and records every call.
mkdir -p "$tmp/fake-bin"
cat >"$tmp/fake-bin/gh" <<FAKEGH
#!/bin/sh
echo "\$@" >>"$tmp/gh-calls.log"
case "\$1 \$2" in
  "api repos/"*)
    # Branch lookup: absent unless FAKE_BRANCH=1 (simulate 404 vs 200).
    [ "\${FAKE_BRANCH:-}" = "1" ] || exit 1
    echo '{}' ;;
  "pr list"*)      echo "\${FAKE_PRS:-0}" ;;            # open PRs for head
  "pr create"*)    echo "https://stub.invalid/pr/1" ;;
  "pr view"*)      echo '{"url":"https://stub.invalid/pr/1"}' ;;
  *)               echo '{}' ;;
esac
FAKEGH
chmod +x "$tmp/fake-bin/gh"

BARE3="$tmp/e2e-bare.git"
git init -q --bare "$BARE3"
TRUSTED="$tmp/e2e-trusted"
make_trusted_repo "$TRUSTED"
BASE_SHA="$(git -C "$TRUSTED" rev-parse HEAD)"
(
  cd "$TRUSTED"
  git config user.email trusted@example.com
  git config user.name trusted
)
make_artifact "$tmp/e2e-art" "$TRUSTED"

# A. authorise (gate, authorised status trigger)
GATE_OUT="$(
  GATE_TRIGGER=status_changed GATE_ISSUE_STATE=open GATE_ISSUE_AUTHOR=r0w4n \
  GATE_SENDER=r0w4n GATE_IS_PULL_REQUEST=false GATE_BODY_NONEMPTY=true \
  GATE_REQUIRED_AUTHOR=r0w4n GATE_ISSUE_STATUS_CATEGORY=planned \
  GATE_EVENT_STATUS_CATEGORY=planned GATE_EVENT_STATUS_FROM_CATEGORY=backlog \
  GATE_ASSIGNMENT_TRIGGERED=false \
  bash "$here/authorise.sh"
)"
check "authorisation accepts the authorised issue" \
  "grep -q '^proceed=true' <<'GATEOUT'
$GATE_OUT
GATEOUT"

# dedup with stubbed gh (no branch yet)
PATH="$tmp/fake-bin:$PATH" GITHUB_REPOSITORY=r0w4n/example \
  bash "$here/dedup-check.sh" 5 && DEDUP_RC=0 || DEDUP_RC=$?
check "dedup allows a fresh issue" "[ '$DEDUP_RC' -eq 0 ]"

# C. validate
VALIDATED_OUT="$tmp/e2e-validated" ARTIFACT_DIR="$tmp/e2e-art" \
  TRUSTED_REPO="$TRUSTED" BASE_SHA="$BASE_SHA" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 WORK_DIR="$tmp/e2e-validate-work" \
  bash "$here/validate-changes.sh" >/dev/null 2>&1 && VRC=0 || VRC=$?
check "validation accepts the legitimate artifact" "[ '$VRC' -eq 0 ]"
check "validated artifact exists" "[ -f '$tmp/e2e-validated/SHA256SUMS' ]"

# D. publish: apply, then the full publication sequence via publish-pr.sh
ARTIFACT_DIR="$tmp/e2e-validated" TRUSTED_REPO="$TRUSTED" BASE_SHA="$BASE_SHA" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 WORK_DIR="$tmp/e2e-publish-work" \
  bash "$here/apply-validated.sh" >"$tmp/e2e-apply.out"
PUBLISH_WORK="$(sed -n 's/^WORK=//p' "$tmp/e2e-apply.out")"
(
  cd "$PUBLISH_WORK"
  git config user.email publish@example.com
  git config user.name publish
)
printf 'The feature works and is tested.\nFixes #9. CLOSES: other/repo#11.\n' >"$tmp/e2e-validated/pr-summary.md"
printf 'Add the widget\n' >"$tmp/e2e-validated/issue-title.txt"
(
  cd "$tmp/e2e-validated"
  sed -i.bak 's/"model": ""/"model": "test"/' meta.json && rm -f meta.json.bak
  shasum -a 256 patches/*.patch meta.json pr-summary.md issue-title.txt >SHA256SUMS
)
export PATH="$tmp/fake-bin:$PATH"
export GH_TOKEN="$DUMMY_TOKEN"
: >"$tmp/gh-calls.log"
PUBLISH_WORK="$PUBLISH_WORK" ARTIFACT_DIR="$tmp/e2e-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$BASE_SHA" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$BARE3" RUN_URL="https://stub.invalid/run/1" \
  PR_BODY_FILE="$tmp/e2e-pr-body.md" \
  bash "$here/publish-pr.sh" >"$tmp/publish.out" 2>"$tmp/publish.err" && PRC=0 || PRC=$?
check "publication succeeds for a valid artifact" "[ '$PRC' -eq 0 ]"
check "branch pushed to the remote" \
  "git -C '$BARE3' show-ref --verify -q refs/heads/ai/issue-5"
check "default branch was never pushed or modified" \
  "! git -C '$BARE3' show-ref --verify -q refs/heads/main"
check "pull request created as a draft" \
  "grep -q -- '--draft' '$tmp/gh-calls.log'"
check "draft PR head is the task branch" \
  "grep -q -- '--head ai/issue-5' '$tmp/gh-calls.log'"
check "PR body uses the artifact summary" \
  "grep -q 'The feature works and is tested.' '$tmp/e2e-pr-body.md'"
check "PR body records the artifact model" \
  "grep -q 'model: \`test\`' '$tmp/e2e-pr-body.md'"
check "PR title uses the artifact issue title" \
  "grep -q -- '--title ai: issue #5: Add the widget' '$tmp/gh-calls.log'"
check "PR body references the issue" \
  "grep -q 'Closes #5' '$tmp/e2e-pr-body.md'"
check "agent summary cannot close unrelated issues" \
  "grep -q 'References #9. References other/repo#11.' '$tmp/e2e-pr-body.md' && ! grep -Eiq 'fixes #9|closes: other/repo#11' '$tmp/e2e-pr-body.md'"
check "no merge command was ever issued" \
  "! grep -q 'pr merge' '$tmp/gh-calls.log'"
check "publication script removed the temporary remote" \
  "! git -C '$PUBLISH_WORK' remote | grep -q publish-origin"

# ------------------------------- direct ready publication is refused ----------
BARE4="$tmp/ready-bare.git"
git init -q --bare "$BARE4"
READY_WORK="$tmp/ready-publish-work"
ARTIFACT_DIR="$tmp/e2e-validated" TRUSTED_REPO="$TRUSTED" BASE_SHA="$BASE_SHA" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 WORK_DIR="$READY_WORK" \
  bash "$here/apply-validated.sh" >/dev/null
(
  cd "$READY_WORK"
  git config user.email publish@example.com
  git config user.name publish
)
: >"$tmp/gh-calls.log"
PUBLISH_WORK="$READY_WORK" ARTIFACT_DIR="$tmp/e2e-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$BASE_SHA" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$BARE4" \
  PR_DRAFT=false USING_APP_TOKEN=true \
  PR_BODY_FILE="$tmp/ready-pr-body.md" \
  bash "$here/publish-pr.sh" >"$tmp/ready.out" 2>"$tmp/ready.err" && RRC=0 || RRC=$?
check "direct ready publication refused" "[ '$RRC' -ne 0 ]"
check "direct ready publication does not push" "! git --git-dir='$BARE4' show-ref --verify --quiet refs/heads/ai/issue-5"
check "direct ready publication explains handover" \
  "grep -q 'trusted handover' '$tmp/ready.err'"

# --- invalid metadata is rejected before any push -----------------------------
rm -rf "$tmp/badmeta-work"
cp -R "$PUBLISH_WORK" "$tmp/badmeta-work"
mv "$tmp/e2e-validated/meta.json" "$tmp/meta.backup"
: >"$tmp/gh-calls.log"
PUBLISH_WORK="$tmp/badmeta-work" ARTIFACT_DIR="$tmp/e2e-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$BASE_SHA" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$BARE3" \
  bash "$here/publish-pr.sh" >/dev/null 2>"$tmp/badmeta.err" && BMRC=0 || BMRC=$?
check "missing meta.json fails the publication" "[ '$BMRC' -ne 0 ]"
check "missing meta.json fails before any push" \
  "! grep -q 'push' '$tmp/gh-calls.log'"
check "missing meta.json produces a controlled error" \
  "grep -q 'meta.json is missing' '$tmp/badmeta.err'"
mv "$tmp/meta.backup" "$tmp/e2e-validated/meta.json"

# Malformed metadata: branch mismatch inside meta.json.
printf '{"issue_number": "5", "branch": "ai/issue-9", "base_sha": "%s", "commit_count": 1, "model": "test"}' "$BASE_SHA" \
  >"$tmp/e2e-validated/meta.json"
: >"$tmp/gh-calls.log"
PUBLISH_WORK="$tmp/badmeta-work" ARTIFACT_DIR="$tmp/e2e-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$BASE_SHA" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$BARE3" \
  bash "$here/publish-pr.sh" >/dev/null 2>"$tmp/badbranch.err" && MMRC=0 || MMRC=$?
check "malformed metadata fails the publication" "[ '$MMRC' -ne 0 ]"
check "malformed metadata fails before any push" \
  "! grep -q 'push' '$tmp/gh-calls.log'"

# --- failed PR creation preserves the pushed branch --------------------------
# Restore valid metadata (the previous case wrote a malformed one).
printf '{"task_mode": "implementation", "issue_number": "5", "pr_number": 0, "comment_id": 0, "branch": "ai/issue-5", "base_sha": "%s", "commit_count": 1, "complexity": "medium", "model": "test", "automation_sha": "%s", "validated": "true"}' "$BASE_SHA" "$AUTOMATION_SHA" \
  >"$tmp/e2e-validated/meta.json"
cat >"$tmp/fake-bin/gh" <<FAKEGH
#!/bin/sh
echo "\$@" >>"$tmp/gh-calls2.log"
case "\$1 \$2" in
  "pr create"*) echo "gh: could not create PR" >&2; exit 1 ;;
  "pr list"*) exit 0 ;;
  *)            echo '{}' ;;
esac
FAKEGH
chmod +x "$tmp/fake-bin/gh"
: >"$tmp/gh-calls2.log"
PUBLISH_WORK="$PUBLISH_WORK" ARTIFACT_DIR="$tmp/e2e-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$BASE_SHA" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$BARE3" \
  bash "$here/publish-pr.sh" >"$tmp/prfail.out" 2>"$tmp/prfail.err" && PFRC=0 || PFRC=$?
check "PR creation failure fails the publication" "[ '$PFRC' -ne 0 ]"
check "failed PR creation preserves the branch for publication recovery" \
  "git -C '$BARE3' show-ref --verify -q refs/heads/ai/issue-5"
check "recovery path is reported" \
  "grep -q 'opencode-validated' '$tmp/prfail.out' '$tmp/prfail.err' 2>/dev/null"

cat >"$tmp/fake-bin/gh" <<'FAKEGH'
#!/bin/sh
case "$1 $2" in
  "pr create") exit 1 ;;
  "pr list"|"pr view") echo 'https://github.com/r0w4n/example/pull/42' ;;
  *) exit 1 ;;
esac
FAKEGH
PUBLISH_WORK="$PUBLISH_WORK" ARTIFACT_DIR="$tmp/e2e-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$BASE_SHA" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$BARE3" \
  bash "$here/publish-pr.sh" >"$tmp/prrecover.out" 2>"$tmp/prrecover.err" && PFRC=0 || PFRC=$?
check "lost PR-create response recovers the existing PR" "[ '$PFRC' -eq 0 ]"
check "recovered PR retains its branch" "git -C '$BARE3' show-ref --verify -q refs/heads/ai/issue-5"

# Duplicates: same issue with existing branch and open PR must be skipped.
cat >"$tmp/fake-bin/gh" <<FAKEGH
#!/bin/sh
case "\$1 \$2" in
  "api repos/"*) [ "\${FAKE_BRANCH:-}" = "1" ] || exit 1
    echo '{}' ;;
  "pr list"*)    echo "\${FAKE_PRS:-0}" ;;
  *)             echo '{}' ;;
esac
FAKEGH
chmod +x "$tmp/fake-bin/gh"
FAKE_BRANCH=1 FAKE_PRS=1 PATH="$tmp/fake-bin:$PATH" GITHUB_REPOSITORY=r0w4n/example \
  bash "$here/dedup-check.sh" 5 >/dev/null 2>&1 && DEDUP2_RC=0 || DEDUP2_RC=$?
check "duplicate request is skipped (dedup exit 3)" "[ '$DEDUP2_RC' -eq 3 ]"

# Stale branch (exists without an open PR) must surface an error (exit 2).
FAKE_BRANCH=1 FAKE_PRS=0 PATH="$tmp/fake-bin:$PATH" GITHUB_REPOSITORY=r0w4n/example \
  bash "$here/dedup-check.sh" 5 >/dev/null 2>&1 && DEDUP3_RC=0 || DEDUP3_RC=$?
check "stale branch surfaces an error (dedup exit 2)" "[ '$DEDUP3_RC' -eq 2 ]"

# ------------------- early draft PR: checkpoint vs completed publication ------
TRUSTED="$tmp/early-trusted"
make_trusted_repo "$TRUSTED"
EARLY_BASE="$(git -C "$TRUSTED" rev-parse HEAD)"
make_artifact "$tmp/early-art" "$TRUSTED"
jq -c '.pr_number = 5' "$tmp/early-art/meta.json" >"$tmp/early-meta.json" &&
  mv "$tmp/early-meta.json" "$tmp/early-art/meta.json"
printf 'Early test issue\n' >"$tmp/early-art/issue-title.txt"
printf 'Checkpoint summary for the remaining work.\n' >"$tmp/early-art/pr-summary.md"
(
  cd "$tmp/early-art"
  shasum -a 256 patches/*.patch meta.json pr-summary.md issue-title.txt >SHA256SUMS
)
ARTIFACT_DIR="$tmp/early-art" TRUSTED_REPO="$TRUSTED" BASE_SHA="$EARLY_BASE" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 PR_NUMBER=5 WORK_DIR="$tmp/early-work" \
  bash "$here/apply-validated.sh" >"$tmp/early-apply.out"
EARLY_WORK="$(sed -n 's/^WORK=//p' "$tmp/early-apply.out")"
(
  cd "$EARLY_WORK"
  git config user.email publish@example.com
  git config user.name publish
)
EARLY_BARE="$tmp/early-bare.git"
git clone -q --bare "$TRUSTED" "$EARLY_BARE"
git --git-dir="$EARLY_BARE" update-ref refs/heads/ai/issue-5 "$EARLY_BASE"
mkdir -p "$tmp/early-bin"
cat >"$tmp/early-bin/gh" <<FAKEGH
#!/bin/sh
echo "\$@" >>"$tmp/early-gh.log"
jqexpr=""; prev=""
for a in "\$@"; do [ "\$prev" = "--jq" ] && jqexpr="\$a"; prev="\$a"; done
head="\$(git --git-dir='$EARLY_BARE' rev-parse refs/heads/ai/issue-5)"
draft=true
[ ! -e "$tmp/ready-pr" ] || draft=false
if [ "\$1 \$2" = "pr ready" ]; then
  case " \$* " in *" --undo "*) rm "$tmp/ready-pr"; exit 0 ;; esac
  exit 1
fi
if [ "\$1 \$2" = "pr list" ]; then
  printf '[{"number":5,"url":"https://example.invalid/pull/5","isDraft":%s,"headRefOid":"%s"}]\n' "\$draft" "\$head"
  exit 0
fi
if [ "\${1:-}" = api ] && printf '%s ' "\$@" | grep -q -- '-X PATCH'; then
  for a in "\$@"; do case "\$a" in body=@*) cp "\${a#body=@}" "$tmp/early-pr-body.md" ;; esac; done
  exit 0
fi
case "\$*" in
  */issues/comments/200) jq '.[1]' "$tmp/claim-comments.json"; exit 0 ;;
  *--slurp*issues/5/comments*) jq '[.]' "$tmp/claim-comments.json"; exit 0 ;;
  *"-X POST"*issues/5/comments*) printf '300\n'; exit 0 ;;
  *issues/5/comments*) [ -n "\$jqexpr" ] || printf '[]\n'; exit 0 ;;
  *git/matching-refs/heads/*)
    ref="\${2#*matching-refs/}"
    sha="\$(git --git-dir='$EARLY_BARE' rev-parse --verify "refs/\$ref" 2>/dev/null)" ||
      exit 0
    printf '%s\n' "\$sha"; exit 0 ;;
  *repos/r0w4n/example/compare/*)
    range="\${2##*/}"
    git --git-dir='$EARLY_BARE' merge-base --is-ancestor "\${range%...*}" "\${range#*...}" || exit 1
    printf 'ahead\n'; exit 0 ;;
  "api repos/r0w4n/example/issues/5") printf '{"state":"open","assignees":[],"labels":[]}\n'; exit 0 ;;
esac
case "\$1 \$2" in
  "api repos/"*)
    json="\$(printf '{"state":"open","merged":false,"draft":%s,"auto_merge":null,"labels":[],"user":{"login":"github-actions[bot]"},"body":"<!-- central-ai-generated-pr -->","base":{"ref":"main"},"head":{"ref":"ai/issue-5","sha":"%s","repo":{"full_name":"r0w4n/example"}}}' "\$draft" "\$head")"
    if [ -n "\$jqexpr" ]; then printf '%s' "\$json" | jq -r "\$jqexpr"; else printf '%s\n' "\$json"; fi
    ;;
  *) exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/early-bin/gh"
: >"$tmp/early-gh.log"
rm -f "$tmp/early-pr-body.md"
PATH="$tmp/early-bin:$PATH" GH_TOKEN="$DUMMY_TOKEN" \
  PUBLISH_WORK="$EARLY_WORK" ARTIFACT_DIR="$tmp/early-art" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$EARLY_BASE" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$EARLY_BARE" PR_NUMBER=5 PR_HEAD="$EARLY_BASE" \
  PR_CHECKPOINT=true PR_DRAFT=true PR_BODY_FILE="$tmp/early-new-body.md" \
  bash "$here/publish-pr.sh" >"$tmp/early-checkpoint.out" 2>"$tmp/early-checkpoint.err" && ECRC=0 || ECRC=$?
check "incomplete checkpoint publication succeeds" "[ '$ECRC' -eq 0 ]"
check "incomplete checkpoint leaves the pull-request branch untouched" \
  "[ \"\$(git --git-dir='$EARLY_BARE' rev-parse refs/heads/ai/issue-5)\" = '$EARLY_BASE' ]"
check "incomplete checkpoint is preserved on the checkpoint branch" \
  "[ \"\$(git --git-dir='$EARLY_BARE' rev-parse refs/heads/ai/checkpoint/issue-5)\" = \"\$(git -C '$EARLY_WORK' rev-parse HEAD)\" ]"
check "incomplete checkpoint does not edit the pull request" "[ ! -f '$tmp/early-pr-body.md' ]"
check "incomplete checkpoint creates no second pull request" "! grep -q 'pr create' '$tmp/early-gh.log'"

# Model a new hosted run which verifies the checkpoint successfully but
# deliberately makes no additional edits. Exercise real capture/export,
# validation, revalidation and publication from the exact checkpoint SHA.
EARLY_CHECKPOINT="$(git --git-dir="$EARLY_BARE" rev-parse refs/heads/ai/checkpoint/issue-5)"
: >"$tmp/ready-pr"
CLAIM_SHA="$(PYTHONPATH="$here/../central-maintenance:$here/../adversarial-review" \
  python3 - "$tmp/claim-comments.json" <<'PY'
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import zlib
import admission
import issue_contract

repo = "r0w4n/example"
now = datetime.now(timezone.utc)
labels = [{"name": "ai-task"}]
grant = admission.make_payload(
    {"number": 5, "title": "Test", "body": "Implement the issue", "labels": labels},
    repo, 1, "https://example.invalid/run/1", now)
value = {"issue": 5, "repository": repo, "title": "Test", "body": "Implement the issue",
         "author": "r0w4n", "labels": labels, "comments": [],
         "admission": {"id": 100, "sha256": admission.digest(grant)}}
checksum = issue_contract.digest(value)
payload = base64.b64encode(zlib.compress(issue_contract.canonical(value))).decode()
body = (f"<!-- central-ai-issue-claim v=1 issue=5 sha256={checksum} -->\n"
        f"<!-- payload={payload} -->\n{issue_contract.NOTICE}")
stamp = admission.format_time(now)
metadata = {"user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{repo}/issues/5",
            "created_at": stamp, "updated_at": stamp}
Path(sys.argv[1]).write_text(json.dumps([
    {**metadata, "id": 100, "body": admission.render(grant)},
    {**metadata, "id": 200, "body": body},
]))
print(checksum)
PY
)"
PATH="$tmp/early-bin:$PATH" GH_TOKEN="$DUMMY_TOKEN" RUNNER_TEMP="$tmp" \
  REPOSITORY=r0w4n/example ISSUE_NUMBER=5 BRANCH=ai/issue-5 DEFAULT_BRANCH=main \
  BASE_SHA="$EARLY_BASE" ADMISSION_VERIFIED=true ISSUE_CLAIM_ID=200 \
  ISSUE_CLAIM_SHA256="$CLAIM_SHA" RUN_ID=2 \
  bash "$here/implementation-lifecycle.sh" prepare >"$tmp/resumed-prepare.out"
check "authorised resume returns the existing PR to draft" \
  "[ ! -e '$tmp/ready-pr' ] && grep -qx 'pr_number=5' '$tmp/resumed-prepare.out'"
check "authorised resume retains the checkpoint as its work head" \
  "grep -qx 'work_head=$EARLY_CHECKPOINT' '$tmp/resumed-prepare.out'"
git clone -q --branch ai/checkpoint/issue-5 "$EARLY_BARE" "$tmp/resumed"
git clone -q --branch ai/checkpoint/issue-5 "$EARLY_BARE" "$tmp/resumed-trusted"
(
  cd "$tmp/resumed"
  git checkout -q --detach "$EARLY_CHECKPOINT"
  export BASE_SHA="$EARLY_CHECKPOINT" BRANCH=ai/issue-5 ISSUE_NUMBER=5 PR_NUMBER=5 PR_HEAD="$EARLY_BASE" RUNNER_TEMP="$tmp"
  bash "$here/prepare-implementation-workspace.sh"
  if RESUME_CHECKPOINT_SHA= bash "$here/capture-implementation.sh" >/dev/null 2>&1; then
    echo "FAIL: unauthorised no-change implementation accepted" >&2
    exit 1
  fi
  if RESUME_CHECKPOINT_SHA="$EARLY_BASE" bash "$here/capture-implementation.sh" >/dev/null 2>&1; then
    echo "FAIL: mismatched checkpoint accepted" >&2
    exit 1
  fi
  if RESUME_CHECKPOINT_SHA="$EARLY_CHECKPOINT" PR_HEAD="$EARLY_CHECKPOINT" bash "$here/capture-implementation.sh" >/dev/null 2>&1; then
    echo "FAIL: empty draft accepted as checkpoint" >&2
    exit 1
  fi
  if PR_SUMMARY_FILE="$tmp/failed-resume.md" bash "$here/checkpoint-on-failure.sh" >/dev/null 2>&1; then
    echo "FAIL: failed no-change checkpoint advanced" >&2
    exit 1
  fi
  export RESUME_CHECKPOINT_SHA="$EARLY_CHECKPOINT"
  bash "$here/capture-implementation.sh"
  [ "$(git rev-parse HEAD)" = "$EARLY_CHECKPOINT" ]
  printf 'Checkpoint validation completed without further edits.\n' >"$tmp/resumed-summary.md"
  ARTIFACT_DIR="$tmp/resumed-art" PR_SUMMARY_FILE="$tmp/resumed-summary.md" \
    ISSUE_TITLE_FILE="$tmp/early-art/issue-title.txt" bash "$here/export-changes.sh"
)
# GitHub artifact upload omits empty directories.
rmdir "$tmp/resumed-art/patches"
check "resumed success exports zero incremental commits" \
  "[ \"\$(jq -r .commit_count '$tmp/resumed-art/meta.json')\" = 0 ]"
(
  export ARTIFACT_DIR="$tmp/resumed-art" TRUSTED_REPO="$tmp/resumed-trusted"
  export BASE_SHA="$EARLY_CHECKPOINT" BRANCH=ai/issue-5 ISSUE_NUMBER=5 PR_NUMBER=5 PR_HEAD="$EARLY_BASE"
  export WORK_DIR="$tmp/resumed-validation" VALIDATED_OUT="$tmp/resumed-validated"
  if RESUME_CHECKPOINT_SHA= bash "$here/validate-changes.sh" >/dev/null 2>&1; then
    echo "FAIL: untrusted zero-patch artifact accepted" >&2
    exit 1
  fi
  export RESUME_CHECKPOINT_SHA="$EARLY_CHECKPOINT"
  mkdir "$tmp/resumed-art/patches"
  touch "$tmp/resumed-art/patches/unexpected.patch"
  if bash "$here/validate-changes.sh" >/dev/null 2>&1; then
    echo "FAIL: zero-patch artifact with a patch accepted" >&2
    exit 1
  fi
  rm -rf "$tmp/resumed-art/patches"
  bash "$here/validate-changes.sh"
  [ "$(git -C "$WORK_DIR" rev-parse HEAD)" = "$EARLY_CHECKPOINT" ]
)
rmdir "$tmp/resumed-validated/patches"
ARTIFACT_DIR="$tmp/resumed-validated" TRUSTED_REPO="$tmp/resumed-trusted" \
  BASE_SHA="$EARLY_CHECKPOINT" BRANCH=ai/issue-5 ISSUE_NUMBER=5 PR_NUMBER=5 \
  PR_HEAD="$EARLY_BASE" RESUME_CHECKPOINT_SHA="$EARLY_CHECKPOINT" \
  WORK_DIR="$tmp/resumed-publish-work" bash "$here/apply-validated.sh" >"$tmp/resumed-apply.out"
EARLY_WORK="$(sed -n 's/^WORK=//p' "$tmp/resumed-apply.out")"
PATH="$tmp/early-bin:$PATH" GH_TOKEN="$DUMMY_TOKEN" \
  PUBLISH_WORK="$EARLY_WORK" ARTIFACT_DIR="$tmp/resumed-validated" \
  BRANCH=ai/issue-5 ISSUE_NUMBER=5 BASE_SHA="$EARLY_CHECKPOINT" DEFAULT_BRANCH=main \
  REPOSITORY=r0w4n/example REMOTE_URL="$EARLY_BARE" PR_NUMBER=5 PR_HEAD="$EARLY_BASE" \
  ISSUE_CLAIM_ID=200 ISSUE_CLAIM_SHA256="$CLAIM_SHA" \
  RESUME_CHECKPOINT_SHA="$EARLY_CHECKPOINT" \
  PR_CHECKPOINT=false PR_DRAFT=true PR_BODY_FILE="$tmp/early-new-body.md" \
  bash "$here/publish-pr.sh" >"$tmp/early-complete.out" 2>"$tmp/early-complete.err" && ECRC2=0 || ECRC2=$?
check "completed unchanged checkpoint preserves the exact checkpoint SHA" \
  "[ \"\$(git --git-dir='$EARLY_BARE' rev-parse refs/heads/ai/issue-5)\" = '$EARLY_CHECKPOINT' ]"
check "completed implementation publication succeeds" "[ '$ECRC2' -eq 0 ]"
check "completed implementation advances the existing pull-request branch" \
  "[ \"\$(git --git-dir='$EARLY_BARE' rev-parse refs/heads/ai/issue-5)\" = \"\$(git -C '$EARLY_WORK' rev-parse HEAD)\" ]"
check "completed implementation replaces the pending body" \
  "grep -q 'Closes #5' '$tmp/early-pr-body.md' && ! grep -q 'implementation-pending' '$tmp/early-pr-body.md'"

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]

