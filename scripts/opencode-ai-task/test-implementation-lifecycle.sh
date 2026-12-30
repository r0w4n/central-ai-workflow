#!/usr/bin/env bash
# Early draft PR and implementation-recovery state transitions, offline.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d /tmp/implementation-lifecycle-tests.XXXXXX)"
trap 'rm -rf "$tmp"' EXIT

pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

mkdir -p "$tmp/bin" "$tmp/capture"
cat >"$tmp/bin/gh" <<'MOCK'
#!/usr/bin/env python3
import json, os, subprocess, sys

args = sys.argv[1:]
capture = os.environ["MOCK_CAPTURE"]

def path(name, default):
    value = os.environ.get(name, "")
    return value if value else default

def emit(value, jqexpr=None):
    text = value if isinstance(value, str) else json.dumps(value)
    if jqexpr:
        result = subprocess.run(["jq", "-r", jqexpr], input=text, text=True,
                                capture_output=True, check=True)
        sys.stdout.write(result.stdout)
    else:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")

def body_input():
    if "--input" in args:
        return sys.stdin.read()
    for i, a in enumerate(args):
        if a in ("-f", "-F") and i + 1 < len(args):
            field = args[i + 1]
            if "=" in field:
                key, value = field.split("=", 1)
                if value.startswith("@"):
                    value = open(value[1:]).read()
                return json.dumps({key: value})
    return ""

jqexpr = None
if "--jq" in args:
    jqexpr = args[args.index("--jq") + 1]

if args[:1] == ["pr"] and args[1:2] == ["list"]:
    pr = path("MOCK_PR", "")
    if not pr or not os.path.exists(pr):
        emit("[]", jqexpr)
    else:
        data = json.load(open(pr))
        emit([{"number": data["number"], "url": data["url"],
               "isDraft": data.get("draft", True),
               "headRefOid": data["head"]["sha"],
               "baseRefName": data["base"]["ref"],
               "body": data.get("body", ""),
               "headRepositoryOwner": {"login": data["head"]["repo"]["full_name"].split("/")[0]}}], jqexpr)
    sys.exit(0)

if args[:1] == ["api"]:
    rest = [a for a in args[1:] if not a.startswith("-") and a not in
            ("GET", "POST", "PATCH", "PUT", "DELETE")]
    # Remove flag values that were not dash-prefixed.
    endpoint = next(a for a in rest if a.startswith("repos/"))
    method = "GET"
    if "-X" in args:
        method = args[args.index("-X") + 1]
    if "git/matching-refs/heads/" in endpoint:
        name = endpoint.split("git/matching-refs/heads/", 1)[1]
        if name.startswith("ai/checkpoint/"):
            sha = path("MOCK_CHECKPOINT_HEAD", "")
        else:
            sha = path("MOCK_BRANCH_HEAD", "")
        emit([{"object": {"sha": sha}}] if sha else [], jqexpr)
    elif endpoint.endswith("/pulls") and method == "POST":
        payload = json.loads(body_input())
        pr = path("MOCK_PR", "")
        data = {}
        data.update({"number": 7, "url": "https://example.invalid/pull/7",
                     "html_url": "https://example.invalid/pull/7",
                     "state": "open", "merged": False, "draft": True,
                     "user": {"login": "github-actions[bot]"},
                     "base": {"ref": payload.get("base", "main")},
                     "head": {"ref": payload.get("head", "ai/issue-7"),
                              "sha": os.environ.get("MOCK_BRANCH_HEAD", ""),
                              "repo": {"full_name": os.environ["MOCK_REPOSITORY"]}},
                     "body": payload.get("body", "")})
        if pr:
            open(pr, "w").write(json.dumps(data))
        emit(data, jqexpr)
    elif "/pulls/" in endpoint and method == "PATCH":
        payload = json.loads(body_input())
        open(os.path.join(capture, "pr-body.md"), "w").write(payload.get("body", ""))
        emit({}, jqexpr)
    elif "/pulls/" in endpoint:
        data = json.load(open(os.environ["MOCK_PR"]))
        data.setdefault("user", {"login": "github-actions[bot]"})
        emit(data, jqexpr)
    elif endpoint.endswith("/comments") and method == "POST":
        payload = json.loads(body_input())
        open(os.path.join(capture, "comment-body.md"), "w").write(payload.get("body", ""))
        emit({"id": 999}, jqexpr)
    elif "/issues/comments/" in endpoint and method == "PATCH":
        payload = json.loads(body_input())
        open(os.path.join(capture, "comment-body.md"), "w").write(payload.get("body", ""))
        emit({}, jqexpr)
    elif endpoint.endswith("/comments"):
        comments = path("MOCK_COMMENTS", "")
        if not comments or not open(comments).read().strip():
            rows = []
        else:
            text = open(comments).read().strip()
            try:
                rows = json.loads(text)
            except json.JSONDecodeError:
                rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            if isinstance(rows, dict):
                rows = [rows]
        for row in rows:
            row.setdefault("user", {"login": "github-actions[bot]", "type": "Bot"})
        emit(rows, jqexpr)
    elif "/compare/" in endpoint:
        pair = endpoint.split("/compare/", 1)[1].split("...")
        status = "identical" if len(pair) == 2 and pair[0] == pair[1] else os.environ.get("MOCK_COMPARE_STATUS", "ahead")
        emit({"status": status}, jqexpr)
    elif "/commits/" in endpoint:
        emit({"commit": {"message": os.environ.get("MOCK_COMMIT_MESSAGE", "")},
              "tree": {"sha": "1111111111111111111111111111111111111111"}}, jqexpr)
    elif "/git/commits" in endpoint and method == "POST":
        emit({"sha": "2222222222222222222222222222222222222222"}, jqexpr)
    elif "/git/refs" in endpoint:
        emit({}, jqexpr)
    elif "/issues/" in endpoint:
        emit({"title": "Test issue"}, jqexpr)
    else:
        emit({}, jqexpr)
    sys.exit(0)

sys.exit(1)
MOCK
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" MOCK_CAPTURE="$tmp/capture" MOCK_REPOSITORY=r0w4n/example
export REPOSITORY=r0w4n/example ISSUE_NUMBER=7 BRANCH=ai/issue-7 DEFAULT_BRANCH=main
export MAX_ATTEMPTS=3 AUTHORISED_USER=r0w4n TRIGGER=dispatch SENDER=r0w4n
export RUNNER_TEMP="$tmp" RUN_ID=123 RUN_URL=https://example.invalid/run/123

printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=in-progress attempt=1 max=3 head=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa checkpoint=none run=1 -->\n### status"}' >"$tmp/comments.json"
printf '%s\n' '{"number":7,"url":"https://example.invalid/pull/7","state":"open","merged":false,"draft":true,"body":"<!-- central-ai-generated-pr -->\n<!-- central-ai-implementation-pending -->\nRelated to #7","head":{"ref":"ai/issue-7","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","repo":{"full_name":"r0w4n/example"}},"base":{"ref":"main","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}' >"$tmp/pr.json"

# 1. Fresh issue: no branch, no PR.
out="$(unset MOCK_PR MOCK_BRANCH_HEAD MOCK_COMMENTS; bash "$here/implementation-lifecycle.sh" state)"
check "fresh issue proceeds" "grep -qx 'state=fresh' <<<'$out'"

# 1b. Prepare recovers an existing early branch, creates the draft PR and
# publishes the initial status comment before any agent starts.
export BASE_SHA=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb GH_TOKEN=dummy
export MOCK_PR="$tmp/prepare-pr.json" MOCK_BRANCH_HEAD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
rm -f "$MOCK_PR"
printf '%s\n' '[]' >"$tmp/comments.json"
export MOCK_COMMENTS="$tmp/comments.json"
export MOCK_COMPARE_STATUS=ahead
out="$(MODEL=opencode-go/subq-savant-1.4-free MODEL_VARIANT=high COMPLEXITY=medium \
  bash "$here/implementation-lifecycle.sh" prepare)"
unset MOCK_COMPARE_STATUS
check "prepare creates the draft pull request" "grep -qx 'pr_number=7' <<<'$out'"
check "prepare records the first attempt" "grep -qx 'attempt=1' <<<'$out'"
check "prepare pins implementation to the existing branch head" \
  "grep -qx 'work_head=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' <<<'$out'"
check "prepare publishes the initial status comment" \
  "grep -qx 'status_comment_id=999' <<<'$out' && grep -q 'subq-savant' '$tmp/capture/comment-body.md'"

# 1c. Legacy PRs without a status marker: an ordinary active PR is not
# reimplemented, while the historical checkpoint marker is recoverable.
printf '%s\n' '[]' >"$tmp/comments.json"
printf '%s\n' '{"number":7,"url":"https://example.invalid/pull/7","state":"open","merged":false,"draft":true,"body":"<!-- central-ai-generated-pr -->","head":{"ref":"ai/issue-7","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","repo":{"full_name":"r0w4n/example"}},"base":{"ref":"main","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}' >"$MOCK_PR"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "an ordinary legacy PR is not reimplemented" "grep -qx 'state=duplicate' <<<'$out'"
printf '%s\n' '{"number":7,"url":"https://example.invalid/pull/7","state":"open","merged":false,"draft":true,"body":"<!-- central-ai-generated-pr -->\n<!-- central-ai-checkpoint-pending -->\n**Incomplete recovery checkpoint.**","head":{"ref":"ai/issue-7","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","repo":{"full_name":"r0w4n/example"}},"base":{"ref":"main","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}' >"$MOCK_PR"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "a legacy checkpoint PR is recoverable" "grep -qx 'state=resume' <<<'$out'"

# 1d. A fresh verified admission reuses preserved work under one authority.
printf '%s\n' '[]' >"$tmp/comments.json"
printf '%s\n' '{"number":7,"url":"https://example.invalid/pull/7","state":"open","merged":false,"draft":true,"body":"<!-- central-ai-generated-pr -->","head":{"ref":"ai/issue-7","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","repo":{"full_name":"r0w4n/example"}},"base":{"ref":"main","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}' >"$MOCK_PR"
export ADMISSION_VERIFIED=true
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "fresh admission resumes a preserved draft PR" "grep -qx 'state=resume' <<<'$out'"
printf '%s\n' '{"number":7,"url":"https://example.invalid/pull/7","state":"open","merged":false,"draft":false,"body":"<!-- central-ai-generated-pr -->","head":{"ref":"ai/issue-7","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","repo":{"full_name":"r0w4n/example"}},"base":{"ref":"main","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}' >"$MOCK_PR"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "fresh admission reuses a preserved ready PR too" "grep -qx 'state=resume' <<<'$out'"
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=completed attempt=1 max=3 head=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa checkpoint=none run=1 -->"}' >"$tmp/comments.json"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "fresh admission never reimplements a completed PR" "grep -qx 'state=duplicate' <<<'$out'"
unset MOCK_PR
export MOCK_COMMIT_MESSAGE='feat: implement issue #7'
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "fresh admission reuses a preserved branch without a PR" "grep -qx 'state=resume' <<<'$out'"
unset ADMISSION_VERIFIED

# 2. Existing early PR with an in-progress status and a checkpoint ahead.
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=in-progress attempt=1 max=3 head=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa checkpoint=none run=1 -->\n### status"}' >"$tmp/comments.json"
export MOCK_PR="$tmp/pr.json" MOCK_BRANCH_HEAD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa MOCK_COMMENTS="$tmp/comments.json"
export MOCK_CHECKPOINT_HEAD=cccccccccccccccccccccccccccccccccccccccc
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "in-progress implementation resumes" "grep -qx 'state=resume' <<<'$out'"
check "resume starts from the checkpoint branch" "grep -qx 'work_head=cccccccccccccccccccccccccccccccccccccccc' <<<'$out'"

# Automatic recovery is narrower than owner recovery. Its authority comes
# from the live trusted checkpoint record, not merely a resumable branch.
check "in-progress state alone is not bot authority" "grep -qx 'automatic_resume=false' <<<'$out'"
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=checkpoint attempt=1 max=3 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=cccccccccccccccccccccccccccccccccccccccc run=1 -->\n### status"}' >"$tmp/comments.json"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "matching trusted checkpoint permits automatic continuation" "grep -qx 'automatic_resume=true' <<<'$out'"
# Simulate a changed checkpoint ref, which must not inherit the old authority.
export MOCK_CHECKPOINT_HEAD=dddddddddddddddddddddddddddddddddddddddd
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "mismatched checkpoint ref denies automatic continuation" "grep -qx 'automatic_resume=false' <<<'$out'"
export MOCK_CHECKPOINT_HEAD=cccccccccccccccccccccccccccccccccccccccc
# Even a matching checkpoint is not authoritative after its recorded budget.
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=checkpoint attempt=1 max=1 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=cccccccccccccccccccccccccccccccccccccccc run=1 -->\n### status"}' >"$tmp/comments.json"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "recorded attempt limit denies automatic continuation" "grep -qx 'automatic_resume=false' <<<'$out'"
# A user-authored lookalike is never a trusted checkpoint.
printf '%s\n' '{"id":10,"user":{"login":"r0w4n","type":"User"},"body":"<!-- central-ai-implementation issue=7 phase=checkpoint attempt=1 max=3 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=cccccccccccccccccccccccccccccccccccccccc run=1 -->\n### status"}' >"$tmp/comments.json"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "user-authored checkpoint marker cannot authorise bot continuation" "grep -qx 'automatic_resume=false' <<<'$out'"

# 3. Exhausted attempt budget does not resume automatically.
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=checkpoint attempt=3 max=3 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=cccccccccccccccccccccccccccccccccccccccc run=1 -->\n### status"}' >"$tmp/comments.json"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "exhausted budget is a duplicate" "grep -qx 'state=duplicate' <<<'$out'"
check "exhausted budget denies automatic continuation" "grep -qx 'automatic_resume=false' <<<'$out'"

# 4. A blocked implementation needs an explicit owner dispatch.
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=blocked attempt=3 max=3 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=cccccccccccccccccccccccccccccccccccccccc run=1 -->\n### status"}' >"$tmp/comments.json"
export SENDER=github-actions[bot]
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "blocked automation dispatch stays stopped" "grep -qx 'state=duplicate' <<<'$out'"
export SENDER=r0w4n
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "owner dispatch retries a blocked implementation" "grep -qx 'state=resume' <<<'$out'"

# 5. An accepted revision owns the PR.
printf '%s\n' \
  '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=checkpoint attempt=1 max=3 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=cccccccccccccccccccccccccccccccccccccccc run=1 -->\n### status"}' \
  '{"id":11,"body":"<!-- central-ai-revision comment=55 status=accepted run=9 -->\n### accepted"}' >"$tmp/comments.json"
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "accepted revision blocks implementation resume" "grep -qx 'state=duplicate' <<<'$out'"

# 6. Branch without PR: only the early marker commit is recoverable.
printf '%s\n' '{"id":10,"body":"x"}' >"$tmp/comments.json"
unset MOCK_PR
export MOCK_COMMIT_MESSAGE='chore: start AI implementation for issue #7'
out="$(bash "$here/implementation-lifecycle.sh" state)"
check "early branch without PR is recovered" "grep -qx 'state=resume' <<<'$out'"
export MOCK_COMMIT_MESSAGE='feat: implement issue #7'
if out="$(bash "$here/implementation-lifecycle.sh" state 2>&1)"; then
  ko "unrecognised branch without PR is refused"
else
  ok "unrecognised branch without PR is refused"
  grep -q 'exists without an open pull request' <<<"$out" &&
    ok "the refused branch reports its exact reason" ||
    ko "the refused branch reports its exact reason"
fi

# 7. The status writer publishes the required initial facts once and patches
# the same comment on later updates.
export MOCK_PR="$tmp/pr.json" MOCK_BRANCH_HEAD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa MOCK_COMMENTS="$tmp/comments.json"
printf '%s\n' '[]' >"$tmp/comments.json"
STATUS=in-progress ATTEMPT=1 MAX_ATTEMPTS=3 WORK_HEAD=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  MODEL=opencode-go/subq-savant-1.4-free MODEL_VARIANT=high COMPLEXITY=medium \
  RUN_URL=https://example.invalid/run/123 REASON="initial implementation" \
  PR_NUMBER=7 bash "$here/implementation-lifecycle.sh" _write-status >/dev/null
grep -q 'subq-savant-1.4-free#high' "$tmp/capture/comment-body.md" &&
  ok "initial status records the model and effort" || ko "initial status records the model and effort"
grep -q 'https://example.invalid/run/123' "$tmp/capture/comment-body.md" &&
  ok "initial status records the run link" || ko "initial status records the run link"
grep -q '335 minutes' "$tmp/capture/comment-body.md" &&
  ok "initial status records the timeout policy" || ko "initial status records the timeout policy"
grep -q 'to 60 minutes, with up to five local agent attempts per run' "$tmp/capture/comment-body.md" &&
  ok "initial status distinguishes local agent retries" || ko "initial status distinguishes local agent retries"
grep -q 'up to 3 bounded implementation runs' "$tmp/capture/comment-body.md" &&
  ok "initial status records the retry policy" || ko "initial status records the retry policy"

printf 'Resume from the preserved checkpoint.\n' >"$tmp/summary.md"
STATUS=checkpoint CHECKPOINT_HEAD=cccccccccccccccccccccccccccccccccccccccc ATTEMPT=1 MAX_ATTEMPTS=3 \
  MODEL=opencode-go/subq-savant-1.4-free MODEL_VARIANT=high COMPLEXITY=medium \
  STATUS_COMMENT_ID=999 SUMMARY_FILE="$tmp/summary.md" REASON="agent budget exhausted" \
  PR_NUMBER=7 bash "$here/implementation-lifecycle.sh" checkpoint >/dev/null
grep -q 'phase=checkpoint' "$tmp/capture/comment-body.md" &&
  ok "checkpoint status records the phase and head" || ko "checkpoint status records the phase and head"
grep -q 'Resume from the preserved checkpoint' "$tmp/capture/comment-body.md" &&
  ok "checkpoint status records the remaining work" || ko "checkpoint status records the remaining work"

# A late blocker from a stale queued run must never regress a completed status.
printf '%s\n' '{"id":10,"body":"<!-- central-ai-implementation issue=7 phase=completed attempt=2 max=3 head=cccccccccccccccccccccccccccccccccccccccc checkpoint=none run=2 -->\n### complete"}' >"$tmp/comments.json"
rm -f "$tmp/capture/comment-body.md"
STATUS_COMMENT_ID=10 ATTEMPT=2 MAX_ATTEMPTS=3 REASON="stale queued run" \
  PR_NUMBER=7 bash "$here/implementation-lifecycle.sh" blocked >/dev/null
[ ! -f "$tmp/capture/comment-body.md" ] &&
  ok "a stale blocker cannot overwrite a completed implementation" ||
  ko "a stale blocker cannot overwrite a completed implementation"

# A completed implementation may legitimately be ahead of its historical
# checkpoint; that is a duplicate, not a diverged unsafe branch.
MOCK_COMPARE_STATUS=behind out="$(bash "$here/implementation-lifecycle.sh" state)"
check "a completed PR ahead of its checkpoint is a duplicate" \
  "grep -qx 'state=duplicate' <<<'$out'"
unset MOCK_COMPARE_STATUS

# 8. Review eligibility: pending implementation is not reviewable; a completed
# status on the exact head is.
python3 - "$here" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent / "adversarial-review"))
import recovery_policy as policy
head = "a" * 40
p = {"number": 7, "head": {"sha": head},
     "base": {"repo": {"full_name": "r0w4n/example"}, "ref": "main", "sha": "b" * 40},
     "body": "<!-- central-ai-generated-pr -->\n<!-- central-ai-implementation-pending -->"}
def comment(cid, phase, sha=head):
    return {"id": cid, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": "https://api.github.com/repos/r0w4n/example/issues/7",
            "body": f"<!-- central-ai-implementation issue=7 phase={phase} attempt=1 max=3 head={sha} checkpoint=none run=1 -->\n### status"}
assert policy.checkpoint_recovered(p, [comment(1, "in-progress")]) is False
assert policy.checkpoint_recovered(p, [comment(1, "checkpoint")]) is False
assert policy.checkpoint_recovered(p, [comment(1, "completed")]) is True
assert policy.checkpoint_recovered(p, [comment(1, "completed", "c" * 40)]) is False
print("PASS: review is released only by a completed status on the exact head")
PY
pass=$((pass + 1))

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
