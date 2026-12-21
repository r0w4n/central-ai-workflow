#!/usr/bin/env bash

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fixtures="${here}/fixtures/revision"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

export GATE_REQUIRED_AUTHOR=r0w4n
export GATE_EXPECTED_PR_AUTHOR='central-ai-publisher[bot]'
export GATE_EXPECTED_REPOSITORY=r0w4n/example
export GATE_APPROVED_BASE=main
export GATE_PR_STATE=open
export GATE_PR_MERGED=false
export GATE_PR_BASE=main
export GATE_PR_HEAD_REPOSITORY=r0w4n/example
export GATE_PR_HEAD_BRANCH=ai/issue-17
export GATE_PR_AUTHOR='central-ai-publisher[bot]'
export GATE_PR_AUTOMATION_MARKER=true
export GATE_COMMENT_AUTHOR=r0w4n
export GATE_COMMENT_USER_TYPE=User
export GATE_COMMENT_BODY='/ai revise Fix the drag behavior.'
export GATE_TRIGGER_ACTOR=r0w4n
export GATE_ISSUE_NUMBER=17
export GATE_ISSUE_STATE=open
export GATE_ISSUE_AUTHOR=r0w4n
export GATE_ISSUE_STATUS_CATEGORY=started
export GATE_ISSUE_BODY_NONEMPTY=true

run_gate() { bash "${here}/authorise-revision.sh"; }

OUT="$(run_gate)"
check "valid revision policy is accepted" "grep -q '^proceed=true' <<<\"$OUT\""

GATE_COMMENT_BODY='/ai revise   ' OUT="$(run_gate)"
check "empty feedback is rejected" "grep -q 'must be followed by feedback' <<<\"$OUT\""
check "empty feedback is acknowledged publicly" "grep -q 'acknowledge=public' <<<\"$OUT\""
GATE_COMMENT_BODY='/ai revisex do something' OUT="$(run_gate)"
check "command token must have a boundary" "grep -q 'must be followed by feedback' <<<\"$OUT\""
GATE_COMMENT_BODY='/ai assist' OUT="$(run_gate)"
check "unknown /ai commands are acknowledged" "grep -q 'is not recognised' <<<\"$OUT\""
check "unknown /ai commands reply publicly" "grep -q 'acknowledge=public' <<<\"$OUT\""
GATE_COMMENT_BODY='thanks!' OUT="$(run_gate)"
check "pleasantries are ignored silently" "grep -q 'acknowledge=silent' <<<\"$OUT\""
GATE_COMMENT_BODY='Why does the playhead stutter at the loop boundary?' OUT="$(run_gate)"
check "bare questions ask for clarification" "grep -q 'does not describe a concrete change' <<<\"$OUT\""
GATE_COMMENT_BODY='The drag handler drops the last note; please clamp the index.' OUT="$(run_gate)"
check "ordinary actionable feedback is accepted" "grep -q '^proceed=true' <<<\"$OUT\""
GATE_COMMENT_BODY='Fix it' OUT="$(run_gate)"
check "two-word feedback asks for clarification" "grep -q 'does not describe a concrete change' <<<\"$OUT\""
GATE_COMMENT_BODY='/ai revise fix it' GATE_COMMENT_AUTHOR=mallory OUT="$(run_gate)"
check "unauthorised human is rejected" "grep -q 'revision author is not authorised' <<<\"$OUT\""
GATE_COMMENT_AUTHOR=r0w4n GATE_COMMENT_USER_TYPE=Bot OUT="$(run_gate)"
check "bot comments are rejected" "grep -q 'must be a human' <<<\"$OUT\""
GATE_COMMENT_USER_TYPE=User GATE_PR_STATE=closed OUT="$(run_gate)"
check "closed PR is rejected" "grep -q 'not open' <<<\"$OUT\""
GATE_PR_STATE=open GATE_PR_MERGED=true OUT="$(run_gate)"
check "merged PR is rejected" "grep -q 'already merged' <<<\"$OUT\""
GATE_PR_MERGED=false GATE_PR_HEAD_REPOSITORY=mallory/fork OUT="$(run_gate)"
check "fork head is rejected" "grep -q 'expected repository' <<<\"$OUT\""
GATE_PR_HEAD_REPOSITORY=r0w4n/example GATE_ISSUE_STATUS_CATEGORY=backlog OUT="$(run_gate)"
check "a linked issue that is no longer an active AI task is rejected" \
  "grep -q 'not an active AI task' <<<\"\$OUT\""
GATE_ISSUE_STATUS_CATEGORY=started OUT="$(run_gate)"
check "a linked issue in Todo or In progress still authorises a revision" \
  "grep -q '^proceed=true' <<<\"\$OUT\""
GATE_PR_HEAD_REPOSITORY=r0w4n/example GATE_PR_HEAD_BRANCH=feature/not-ai OUT="$(run_gate)"
check "unexpected head branch is rejected" "grep -q 'approved AI branch' <<<\"$OUT\""
GATE_PR_HEAD_BRANCH=ai/issue-17 GATE_PR_AUTHOR=mallory OUT="$(run_gate)"
check "unexpected PR creator is rejected" "grep -q 'approved automation' <<<\"$OUT\""

# Exercise revision-gate.sh against GitHub-shaped REST payloads through a
# deterministic gh stub. This verifies linkage and field extraction as well as
# the pure policy above.
mkdir -p "$tmp/bin"
cat >"$tmp/bin/gh" <<FAKEGH
#!/bin/sh
case "\$2" in
  repos/r0w4n/example/pulls/42) cat "$fixtures/pull-request.json" ;;
  repos/r0w4n/example/issues/comments/9001)
    jq --arg edited "\${FAKE_EDITED:-false}" 'if \$edited == "true" then .updated_at = "2026-12-02T12:00:00Z" else . end' "$fixtures/comment.json" ;;
  repos/r0w4n/example/issues/17) cat "$fixtures/issue.json" ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=9001 \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR=r0w4n \
  bash "${here}/revision-gate.sh")"
check "realistic API payload authorises the revision" "grep -q '^proceed=true' <<<\"$OUT\""
check "gate derives the linked issue" "grep -q '^issue_number=17$' <<<\"$OUT\""
check "gate pins the exact current PR head" "grep -q '^base_sha=1111111111111111111111111111111111111111$' <<<\"$OUT\""
check "gate pins the immutable feedback content" "grep -Eq '^comment_sha256=[0-9a-f]{64}$' <<<\"$OUT\""
OUT="$(FAKE_EDITED=true PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=9001 \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR=r0w4n \
  bash "${here}/revision-gate.sh")"
check "edited feedback is refused before execution" "grep -q '^proceed=false reason=edited' <<<\"$OUT\""

# A rejected automatic review handoff must name its sub-check on the durable
# stdout protocol the workflow records on the pull request, not only in a log.
EVENT_FILE="$tmp/handoff-event.json"
printf '%s' '{"action":"opened","number":42,"pull_request":{"user":{"login":"central-ai-publisher[bot]"}}}' >"$EVENT_FILE"
RC=0
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=9001 \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR=r0w4n AUTO_REVIEW_ROUND=1 \
  GITHUB_RUN_ID=10 GITHUB_RUN_ATTEMPT=1 GITHUB_EVENT_NAME=pull_request_target \
  GITHUB_EVENT_PATH="$EVENT_FILE" \
  bash "${here}/revision-gate.sh" 2>/dev/null)" || RC=$?
check "rejected handoff is not authorised" "[ \"$RC\" -ne 0 ]"
check "rejected handoff names the sub-check durably" \
  "grep -Eq '^failure_reason=review handoff rejected: handoff_comment_identity expected=.+ actual=.+$' <<<\"\$OUT\""

# --- Regression: Rudiment PR #44 comment 7241527578 (workflow run 46160288333) --
# That valid multiline comment was rejected with "revision feedback is empty"
# because the historical line-based protocol between feedback-classify.sh and
# authorise-revision.sh truncated the feedback at the first newline. The whole
# classification -> authorisation pipeline must accept it and the complete
# feedback must reach the agent task spec.
PR44_COMMENT="$(jq -r '.body' "${here}/fixtures/revision/comment-multiline.json")"
# Restore the authorised baseline mutated by the rejection tests above.
export GATE_PR_AUTHOR='central-ai-publisher[bot]' GATE_PR_STATE=open GATE_PR_MERGED=false
export GATE_PR_HEAD_REPOSITORY=r0w4n/example GATE_PR_HEAD_BRANCH=ai/issue-17
GATE_COMMENT_BODY="$PR44_COMMENT" OUT="$(run_gate)"
check "PR #44 regression: multiline revise comment authorises a revision" \
  "grep -q '^proceed=true' <<<\"\$OUT\""
check "PR #44 regression: feedback is not reported empty" \
  "! grep -q 'feedback is empty' <<<\"\$OUT\""
CLASSIFIED="$(GATE_COMMENT_BODY="$PR44_COMMENT" bash "${here}/feedback-classify.sh")"
check "PR #44 regression: classifier preserves the complete feedback" \
  "[ \"\$(jq -r '.class' <<<\"\$CLASSIFIED\")\" = revise ] && [ \"\$(jq -r '.feedback' <<<\"\$CLASSIFIED\")\" = 'please can you fix the merge conflict' ]"
check "PR #44 regression: classification emits one JSON object, not key=value lines" \
  "[ \"\$(jq -s 'length' <<<\"\$CLASSIFIED\" 2>/dev/null)\" = 1 ]"

# The revision-gate pipeline against the realistic multiline comment payload.
cat >"$tmp/bin/gh" <<FAKEGH
#!/bin/sh
case "\$2" in
  repos/r0w4n/example/pulls/42) cat "$fixtures/pull-request.json" ;;
  repos/r0w4n/example/issues/comments/9002) cat "$fixtures/comment-multiline.json" ;;
  repos/r0w4n/example/issues/17) cat "$fixtures/issue.json" ;;
  *) echo "unexpected gh call: \$*" >&2; exit 1 ;;
esac
FAKEGH
OUT="$(PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=9002 \
  REQUIRED_AUTHOR=r0w4n EXPECTED_PR_AUTHOR='central-ai-publisher[bot]' \
  APPROVED_BASE_BRANCH=main TRIGGER_ACTOR=r0w4n \
  bash "${here}/revision-gate.sh")"
check "PR #44 regression: gate authorises the multiline comment payload" \
  "grep -q '^proceed=true' <<<\"\$OUT\""

# Deny reasons are parsed line-based by the workflow, so untrusted multiline
# comment text quoted in a reason must never split the key=value protocol.
GATE_COMMENT_BODY='/ai assist

untrusted second line
fake ::error:: marker' OUT="$(run_gate)"
check "multiline unknown commands are acknowledged publicly" \
  "grep -q '^proceed=false reason=the /ai command .* is not recognised' <<<\"\$OUT\""
check "multiline unknown commands keep the deny protocol single-line" \
  "[ \"\$(wc -l <<<\"\$OUT\")\" -eq 1 ] && grep -q 'acknowledge=public\$' <<<\"\$OUT\""

# Status comments are one concise, comment-ID-keyed audit record.
STATUS_DRY_RUN=1 STATUS=completed REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=9001 \
  RUN_ID=77 RUN_URL=https://example.invalid/runs/77 COMMIT_SHA=2222222222222222222222222222222222222222 \
  COMMENT_FILE="$tmp/status.md" bash "${here}/revision-status.sh" >/dev/null
check "status marker keys the initiating comment" "grep -q 'comment=9001 status=completed run=77' '$tmp/status.md'"
check "completion links the resulting commit" "grep -q '222222222222' '$tmp/status.md'"
check "completion says checks and previews retrigger" "grep -q 'checks and preview automation' '$tmp/status.md'"

# Exercise comment creation, keyed updates, rejection, and permission failures
# without a live API. The mock persists the comment so a retry must PATCH it.
cat >"$tmp/bin/gh" <<'FAKEGH'
#!/usr/bin/env bash
set -euo pipefail
method=GET
for arg in "$@"; do
  case "$arg" in POST|PATCH) method="$arg" ;; esac
done
case "$method" in
  GET)
    if [ "${FAKE_GH_DENY:-}" = GET ]; then echo 'HTTP 403' >&2; exit 1; fi
    [ -f "$FAKE_GH_ID_FILE" ] && cat "$FAKE_GH_ID_FILE" || true
    ;;
  POST)
    if [ "${FAKE_GH_DENY:-}" = POST ]; then echo 'HTTP 403' >&2; exit 1; fi
    echo 12345 >"$FAKE_GH_ID_FILE"
    cp "$FAKE_GH_COMMENT_FILE" "$FAKE_GH_SAVED_BODY"
    echo 12345
    ;;
  PATCH)
    if [ "${FAKE_GH_DENY:-}" = PATCH ]; then echo 'HTTP 403' >&2; exit 1; fi
    cp "$FAKE_GH_COMMENT_FILE" "$FAKE_GH_SAVED_BODY"
    echo PATCH >>"$FAKE_GH_LOG"
    ;;
esac
FAKEGH
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" REPOSITORY=r0w4n/example PR_NUMBER=42 COMMENT_ID=9001
export FAKE_GH_ID_FILE="$tmp/comment-id" FAKE_GH_SAVED_BODY="$tmp/saved-status.md"
export FAKE_GH_COMMENT_FILE="$tmp/status.md" FAKE_GH_LOG="$tmp/gh-log"
export COMMENT_FILE="$FAKE_GH_COMMENT_FILE" RUN_ID=77
OUT="$(STATUS=accepted bash "${here}/revision-status.sh")"
check "accepted revision creates one status comment" "grep -q '^status_comment_id=12345$' <<<\"$OUT\" && grep -q 'status=accepted' '$FAKE_GH_SAVED_BODY'"
OUT="$(STATUS=failed bash "${here}/revision-status.sh")"
PATCH_COUNT="$(wc -l < "$FAKE_GH_LOG")"
check "failed revision updates the same status comment" "grep -q '^status_comment_id=12345$' <<<\"$OUT\" && grep -q 'status=failed' '$FAKE_GH_SAVED_BODY' && [ '$PATCH_COUNT' -eq 1 ]"
OUT="$(STATUS=accepted bash "${here}/revision-status.sh")"
PATCH_COUNT="$(wc -l < "$FAKE_GH_LOG")"
check "manual retry reuses the comment ID" "grep -q '^status_comment_id=12345$' <<<\"$OUT\" && [ '$PATCH_COUNT' -eq 2 ]"
OUT="$(STATUS=rejected REJECTION_REASON='invalid provenance' bash "${here}/revision-status.sh")"
check "rejected revision records the reason on the same comment" "grep -q 'status=rejected' '$FAKE_GH_SAVED_BODY' && grep -q 'invalid provenance' '$FAKE_GH_SAVED_BODY'"
rm "$FAKE_GH_ID_FILE"
if FAKE_GH_DENY=GET STATUS=accepted bash "${here}/revision-status.sh" >"$tmp/out" 2>"$tmp/err"; then
  ko "list permission failure stops before comment creation"
else
  check "list permission failure identifies GET and read scope" "grep -q 'GET /issues/42/comments.*pull-requests: read' '$tmp/err' && [ ! -f '$FAKE_GH_ID_FILE' ]"
fi
if FAKE_GH_DENY=POST STATUS=accepted bash "${here}/revision-status.sh" >"$tmp/out" 2>"$tmp/err"; then
  ko "create permission failure stops before implementation"
else
  check "create permission failure identifies POST and write scope" "grep -q 'POST /issues/42/comments.*pull-requests: write' '$tmp/err' && [ ! -f '$FAKE_GH_ID_FILE' ]"
fi
echo 12345 >"$FAKE_GH_ID_FILE"
if FAKE_GH_DENY=PATCH STATUS=accepted bash "${here}/revision-status.sh" >"$tmp/out" 2>"$tmp/err"; then
  ko "update permission failure stops before implementation"
else
  check "update permission failure identifies PATCH and write scope" "grep -q 'PATCH /issues/comments/12345.*pull-requests: write' '$tmp/err'"
fi

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
