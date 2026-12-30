#!/usr/bin/env bash
#
# Durable implementation lifecycle for one AI issue.
#
# The draft pull request exists before the coding agent starts. Incomplete
# agent work is preserved on a separate checkpoint branch so the pull request
# branch (and therefore the consumer's CI, previews and review) only advances
# for a completed implementation. A trusted sticky status comment records the
# phase and the bounded attempt budget.
#
# Subcommands:
#   state    Read-only decision: fresh | resume | duplicate | unsafe.
#   prepare  Create or recover the branch/PR, then record an in-progress run.
#   checkpoint  Record a preserved incomplete checkpoint on the draft PR.
#   completed   Record a completed implementation on the draft PR.
#   blocked     Record a precise blocker and keep the PR draft.
#
# All writes use the trusted workflow token. Branch/PR creation may use a
# narrowly scoped publication App token supplied as PUBLISH_TOKEN.
#
# Inputs are environment variables; see the individual subcommands. Output is
# key=value lines. API failures are never converted into a decision.

set -euo pipefail

. "$(dirname "$0")/lib.sh"

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:-}}"
ISSUE_NUMBER="${ISSUE_NUMBER:-}"
DEFAULT_BRANCH="${DEFAULT_BRANCH:-}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-3}"
BRANCH="${BRANCH:-ai/issue-${ISSUE_NUMBER}}"
CHECKPOINT_BRANCH="${CHECKPOINT_BRANCH:-ai/checkpoint/issue-${ISSUE_NUMBER}}"
STATUS_PREFIX="<!-- central-ai-implementation issue=${ISSUE_NUMBER:-0} "
IMPLEMENTATION_PENDING_MARKER="<!-- central-ai-implementation-pending -->"
EARLY_COMMIT_MESSAGE="chore: start AI implementation for issue #${ISSUE_NUMBER:-0}"

fail() { echo "::error::$1" >&2; exit 1; }
warn() { echo "::warning::$1" >&2; }

require_common() {
  [ -n "${REPOSITORY}" ] || fail "REPOSITORY is required"
  require_numeric "${ISSUE_NUMBER}" || fail "ISSUE_NUMBER must be numeric"
  [ -n "${DEFAULT_BRANCH}" ] || fail "DEFAULT_BRANCH is required"
  case "${MAX_ATTEMPTS}" in '' | *[!0-9]*) fail "MAX_ATTEMPTS must be numeric" ;; esac
  [ "${MAX_ATTEMPTS}" -ge 1 ] || fail "MAX_ATTEMPTS must be at least 1"
}

branch_head() { # $1 = branch; empty when the branch does not exist
  local refs
  refs="$(gh api "repos/${REPOSITORY}/git/matching-refs/heads/$1" --jq '.[0].object.sha // empty')" ||
    fail "could not read branch $1"
  printf '%s' "${refs}"
}

open_pr_json() { # JSON object for the single open PR on BRANCH, or empty
  local rows
  rows="$(gh pr list --repo "${REPOSITORY}" --head "${BRANCH}" --state open \
    --json number,url,isDraft,headRefOid,baseRefName,body --limit 10)" ||
    fail "could not list pull requests for ${BRANCH}"
  [ "$(jq 'length' <<<"${rows}")" -le 1 ] || fail "multiple open pull requests exist for ${BRANCH}"
  jq -c '.[0] // empty' <<<"${rows}"
}

pr_json() { # $1 = PR number
  gh api "repos/${REPOSITORY}/pulls/$1" || fail "could not read pull request #$1"
}

verify_pr() { # $1 = PR JSON
  local body head_ref base_ref head_repo author expected
  [ "$(jq -r '.state // ""' <<<"$1")" = open ] || fail "the existing AI pull request is not open"
  [ "$(jq -r '.merged // false' <<<"$1")" = false ] || fail "the existing AI pull request is already merged"
  body="$(jq -r '.body // ""' <<<"$1")"
  head_ref="$(jq -r '.head.ref // ""' <<<"$1")"
  base_ref="$(jq -r '.base.ref // ""' <<<"$1")"
  head_repo="$(jq -r '.head.repo.full_name // ""' <<<"$1")"
  author="$(jq -r '.user.login // ""' <<<"$1" | tr '[:upper:]' '[:lower:]')"
  expected="$(printf '%s' "${EXPECTED_PR_AUTHOR:-github-actions[bot]}" | tr '[:upper:]' '[:lower:]')"
  case "${author}" in
    'github-actions[bot]' | "${expected}") ;;
    *) fail "pull request author '${author}' is not approved automation" ;;
  esac
  [ "${head_ref}" = "${BRANCH}" ] || fail "pull request head is ${head_ref}, expected ${BRANCH}"
  [ "${base_ref}" = "${DEFAULT_BRANCH}" ] || fail "pull request base is ${base_ref}, expected ${DEFAULT_BRANCH}"
  [ "${head_repo}" = "${REPOSITORY}" ] || fail "pull request head repository is not ${REPOSITORY}"
  grep -Fq '<!-- central-ai-generated-pr -->' <<<"${body}" ||
    fail "pull request lacks Central AI provenance"
}

status_rows() { # $1 = PR number -> "id<TAB>first-line" for trusted bot comments
  gh api --paginate "repos/${REPOSITORY}/issues/$1/comments" --jq \
    '.[] | select(.user.login == "github-actions[bot]" and .user.type == "Bot") |
     [.id, ((.body // "") | split("\n")[0])] | @tsv' ||
    fail "could not list comments on pull request #$1"
}

read_status() { # $1 = PR number; sets STATUS_* globals
  STATUS_COMMENT_ID=""
  STATUS_PHASE=none
  STATUS_ATTEMPT=0
  STATUS_MAX=0
  STATUS_HEAD=""
  STATUS_CHECKPOINT=""
  local id line rows
  rows="$(status_rows "$1")" || return 1
  while IFS=$'\t' read -r id line; do
    [ -n "${id}" ] || continue
    case "${line}" in
      "${STATUS_PREFIX}"*)
        STATUS_COMMENT_ID="${id}"
        STATUS_PHASE="$(sed -n 's/.* phase=\([a-z-]*\).*/\1/p' <<<"${line}")"
        STATUS_ATTEMPT="$(sed -n 's/.* attempt=\([0-9]*\).*/\1/p' <<<"${line}")"
        STATUS_MAX="$(sed -n 's/.* max=\([0-9]*\).*/\1/p' <<<"${line}")"
        STATUS_HEAD="$(sed -n 's/.* head=\([0-9a-f]*\).*/\1/p' <<<"${line}")"
        STATUS_CHECKPOINT="$(sed -n 's/.* checkpoint=\([0-9a-f]*\).*/\1/p' <<<"${line}")"
        ;;
    esac
  done <<<"${rows}"
  case "${STATUS_PHASE}" in
    none | in-progress | checkpoint | completed | blocked) ;;
    *) fail "the implementation status marker is malformed (phase=${STATUS_PHASE})" ;;
  esac
  if [ "${STATUS_PHASE}" != none ]; then
    require_numeric "${STATUS_ATTEMPT}" || fail "the implementation status attempt is malformed"
    require_numeric "${STATUS_MAX}" || fail "the implementation status limit is malformed"
    [ -n "${STATUS_HEAD}" ] || fail "the implementation status head is missing"
  fi
}

latest_lifecycle_status() { # $1 = PR number; sets ACTIVE_LIFECYCLE_REASON
  ACTIVE_LIFECYCLE_REASON=""
  local body first rows
  rows="$(gh api --paginate "repos/${REPOSITORY}/issues/$1/comments" --jq \
    '.[] | select(.user.login == "github-actions[bot]" and .user.type == "Bot") | .body')" ||
    fail "could not read lifecycle comments on pull request #$1"
  while IFS= read -r body; do
    first="$(sed -n '1p' <<<"${body}")"
    case "${first}" in
      "<!-- central-ai-revision "*)
        case "${first}" in
          *status=accepted* | *status=completed* | *status=checkpoint-pending-ci* | *status=published-pending-reconciliation*)
            ACTIVE_LIFECYCLE_REASON="a revision run owns this pull request (${first##*status=})"
            return
            ;;
        esac
        ;;
      "<!-- central-ai-remediation "*)
        case "${first}" in
          *status=in_progress* | *status=ci-retry*)
            ACTIVE_LIFECYCLE_REASON="a remediation episode owns this pull request"
            return
            ;;
        esac
        ;;
      "<!-- central-ai-advisory-review "*)
        if grep -Fq '### Independent AI review: in progress' <<<"${body}"; then
          ACTIVE_LIFECYCLE_REASON="an independent review is in progress"
          return
        fi
        ;;
    esac
  done <<<"${rows}"
}

checkpoint_relation() { # $1 = PR head, $2 = checkpoint head
  local status
  if [ "$1" = "$2" ]; then echo identical; return; fi
  status="$(gh api "repos/${REPOSITORY}/compare/$1...$2" --jq '.status // "diverged"')" ||
    fail "could not compare the pull request head with the checkpoint"
  case "${status}" in ahead | identical | behind) echo "${status}" ;; *) echo diverged ;; esac
}

# ---------------------------------------------------------------------------
# state: decide whether this trigger may start, resume, or must not run.
# ---------------------------------------------------------------------------
cmd_state() {
  require_common
  local pr checkpoint_head relation
  STATE=fresh
  STATE_PR_NUMBER=0
  STATE_PR_URL=""
  STATE_PR_HEAD=""
  STATE_WORK_HEAD=""
  STATE_CHECKPOINT_HEAD=""
  STATE_PHASE=none
  STATE_ATTEMPT=0
  STATE_REASON="no existing task branch or pull request"
  STATE_STATUS_COMMENT_ID=""
  STATE_AUTOMATIC_RESUME=false

  pr="$(open_pr_json)"
  if [ -n "${pr}" ]; then
    local live_pr
    live_pr="$(pr_json "$(jq -r '.number' <<<"${pr}")")"
    verify_pr "${live_pr}"
    STATE_PR_NUMBER="$(jq -r '.number' <<<"${pr}")"
    STATE_PR_URL="$(jq -r '.url' <<<"${pr}")"
    STATE_PR_HEAD="$(jq -r '.headRefOid' <<<"${pr}")"
    [ "$(jq -r '.head.sha // ""' <<<"${live_pr}")" = "${STATE_PR_HEAD}" ] ||
      fail "pull request #${STATE_PR_NUMBER} head changed while it was being read"
    STATE_WORK_HEAD="${STATE_PR_HEAD}"
    read_status "${STATE_PR_NUMBER}"
    STATE_PHASE="${STATUS_PHASE}"
    STATE_ATTEMPT="${STATUS_ATTEMPT}"
    STATE_STATUS_COMMENT_ID="${STATUS_COMMENT_ID}"

    checkpoint_head="$(branch_head "${CHECKPOINT_BRANCH}")"
    if [ -n "${checkpoint_head}" ]; then
      relation="$(checkpoint_relation "${STATE_PR_HEAD}" "${checkpoint_head}")"
      case "${relation}" in
        ahead | identical)
          STATE_CHECKPOINT_HEAD="${checkpoint_head}"
          STATE_WORK_HEAD="${checkpoint_head}"
          ;;
        behind)
          # A completed implementation advanced the PR branch past its
          # historical checkpoint. Any other behind state means another writer
          # owns the branch and must not be overwritten.
          [ "${STATUS_PHASE}" = completed ] ||
            fail "checkpoint ${CHECKPOINT_BRANCH} is behind pull request #${STATE_PR_NUMBER}; refusing to resume"
          ;;
        *) fail "checkpoint ${CHECKPOINT_BRANCH} has diverged from pull request #${STATE_PR_NUMBER}; refusing to resume" ;;
      esac
    fi

    latest_lifecycle_status "${STATE_PR_NUMBER}"
    if [ -n "${ACTIVE_LIFECYCLE_REASON}" ]; then
      STATE=duplicate
      STATE_REASON="${ACTIVE_LIFECYCLE_REASON}"
    elif [ "${STATUS_PHASE}" = completed ]; then
      STATE=duplicate
      STATE_REASON="the implementation is already recorded as complete"
    elif [ "${STATUS_PHASE}" = blocked ]; then
      if [ "${TRIGGER:-}" = dispatch ] && [ "${SENDER:-}" = "${AUTHORISED_USER:-}" ]; then
        STATE=resume
        STATE_REASON="explicit owner dispatch retries the blocked implementation"
      else
        STATE=duplicate
        STATE_REASON="the implementation is blocked; owner attention is required"
      fi
    elif [ "${STATUS_PHASE}" != none ] && [ "${STATUS_ATTEMPT}" -ge "${MAX_ATTEMPTS}" ]; then
      STATE=duplicate
      STATE_REASON="the implementation attempt budget is exhausted"
    elif [ "${STATUS_PHASE}" = none ]; then
      # A legacy checkpoint PR carries the historical incomplete marker. An
      # ordinary legacy PR is already active work and must never be
      # reimplemented by a new trigger.
      PR_BODY="$(jq -r '.body // ""' <<<"${live_pr}")"
      if grep -Fq '<!-- central-ai-checkpoint-pending -->' <<<"${PR_BODY}" ||
         grep -Fq '**Incomplete recovery checkpoint.**' <<<"${PR_BODY}"; then
        STATE=resume
        STATE_REASON="recovering a legacy incomplete checkpoint pull request"
      else
        STATE=duplicate
        STATE_REASON="an active pull request already exists without a recoverable checkpoint"
      fi
    else
      STATE=resume
      STATE_REASON="resuming from the preserved implementation checkpoint"
    fi
    # A draft pull request with an in-progress implementation is the only
    # resumable state. Ready PRs belong to review/handover or an owner hold.
    if [ "${STATE}" = resume ] && [ "$(jq -r '.isDraft' <<<"${pr}")" != true ]; then
      STATE=duplicate
      STATE_REASON="the pull request is not draft; review or owner handover owns it"
    fi
    # Only a published, trusted checkpoint authorises a bot continuation.
    # Other resumable states (legacy PR, interrupted preparation, owner retry)
    # remain available to the owner but are not authority for a bot dispatch.
    if [ "${STATE}" = resume ] && [ "${STATUS_PHASE}" = checkpoint ] &&
       [ -n "${STATUS_COMMENT_ID}" ] && [ "${STATUS_ATTEMPT}" -ge 1 ] &&
       [ "${STATUS_ATTEMPT}" -lt "${STATUS_MAX}" ] &&
       [ "${STATUS_ATTEMPT}" -lt "${MAX_ATTEMPTS}" ] &&
       [[ "${STATE_CHECKPOINT_HEAD}" =~ ^[0-9a-f]{40}$ ]] &&
       [ "${STATE_CHECKPOINT_HEAD}" = "${STATUS_CHECKPOINT}" ] &&
       [ "${STATE_CHECKPOINT_HEAD}" = "${STATUS_HEAD}" ] &&
       [ "${STATE_CHECKPOINT_HEAD}" != "${STATE_PR_HEAD}" ] &&
       grep -Fq "${IMPLEMENTATION_PENDING_MARKER}" <<<"$(jq -r '.body // ""' <<<"${live_pr}")"; then
      STATE_AUTOMATIC_RESUME=true
    fi
  elif [ -n "$(branch_head "${BRANCH}")" ]; then
    local head message
    head="$(branch_head "${BRANCH}")"
    message="$(gh api "repos/${REPOSITORY}/commits/${head}" --jq '.commit.message' | sed -n '1p')" ||
      fail "could not read the existing task branch"
    if [ "${message}" = "${EARLY_COMMIT_MESSAGE}" ]; then
      STATE=resume
      STATE_PR_HEAD="${head}"
      STATE_WORK_HEAD="${head}"
      STATE_REASON="recovering the early task branch before its draft pull request was created"
    elif [ "${ADMISSION_VERIFIED:-false}" = true ]; then
      STATE=resume
      STATE_PR_HEAD="${head}"
      STATE_WORK_HEAD="${head}"
      STATE_REASON="fresh verified admission reuses the preserved task branch"
    else
      STATE=unsafe
      STATE_REASON="branch ${BRANCH} exists without an open pull request; delete it to retrigger"
    fi
  fi

  # A fresh verified admission after a slot release is the single authority
  # that reuses preserved work. It cannot override an active revision/lifecycle
  # writer or a completed implementation, and stale old claims are superseded.
  if [ "${ADMISSION_VERIFIED:-false}" = true ] && [ -n "${pr}" ] &&
     [ "${STATE}" != resume ] && [ -z "${ACTIVE_LIFECYCLE_REASON}" ] &&
     [ "${STATUS_PHASE}" != completed ]; then
    STATE=resume
    STATE_REASON="fresh verified admission resumes preserved work"
  fi

  printf 'state=%s\n' "${STATE}"
  printf 'automatic_resume=%s\n' "${STATE_AUTOMATIC_RESUME}"
  printf 'reason=%s\n' "${STATE_REASON}"
  printf 'pr_number=%s\n' "${STATE_PR_NUMBER}"
  printf 'pr_url=%s\n' "${STATE_PR_URL}"
  printf 'pr_head=%s\n' "${STATE_PR_HEAD}"
  printf 'work_head=%s\n' "${STATE_WORK_HEAD}"
  printf 'checkpoint_head=%s\n' "${STATE_CHECKPOINT_HEAD}"
  printf 'phase=%s\n' "${STATE_PHASE}"
  printf 'attempt=%s\n' "${STATE_ATTEMPT}"
  printf 'max_attempts=%s\n' "${MAX_ATTEMPTS}"
  printf 'status_comment_id=%s\n' "${STATE_STATUS_COMMENT_ID}"
  [ "${STATE}" != unsafe ]
}

# ---------------------------------------------------------------------------
# prepare: create/recover the branch and draft PR, then record the attempt.
# ---------------------------------------------------------------------------
cmd_prepare() {
  require_common
  local base_sha="${BASE_SHA:-}" model="${MODEL:-}" variant="${MODEL_VARIANT:-high}"
  local complexity="${COMPLEXITY:-medium}" run_id="${RUN_ID:-0}" run_url="${RUN_URL:-}"
  local claim_id="${ISSUE_CLAIM_ID:-}" claim_sha="${ISSUE_CLAIM_SHA256:-}"
  local publish_token="${PUBLISH_TOKEN:-${GH_TOKEN:-}}"
  local head pr_number pr_url pr_head attempt previous_checkpoint phase reason
  [[ "${base_sha}" =~ ^[0-9a-f]{40}$ ]] || fail "BASE_SHA is required"
  [ -n "${model}" ] || fail "MODEL is required"
  [ "${variant}" = high ] || fail "high reasoning effort is required"
  [[ "${run_id}" =~ ^[0-9]+$ ]] || fail "RUN_ID is invalid"

  head="$(branch_head "${BRANCH}")"
  if [ -z "${head}" ]; then
    GH_TOKEN="${publish_token}" gh api -X POST "repos/${REPOSITORY}/git/refs" \
      -f ref="refs/heads/${BRANCH}" -f sha="${base_sha}" >/dev/null ||
      fail "could not create branch ${BRANCH}"
    head="${base_sha}"
  fi

  pr_number=0
  pr_url=""
  pr_head=""
  local pr
  pr="$(open_pr_json)"
  if [ -n "${pr}" ]; then
    pr_number="$(jq -r '.number' <<<"${pr}")"
    pr_url="$(jq -r '.url' <<<"${pr}")"
    pr_head="$(jq -r '.headRefOid' <<<"${pr}")"
    local pr_data issue_data
    pr_data="$(pr_json "${pr_number}")"
    verify_pr "${pr_data}"
    [ "$(jq -r '.head.sha // ""' <<<"${pr_data}")" = "${pr_head}" ] ||
      fail "pull request #${pr_number} head changed while it was being read"
    [ "${pr_head}" = "${head}" ] ||
      fail "pull request #${pr_number} head ${pr_head} does not match branch ${head}"
    if [ "$(jq -r '.draft // false' <<<"${pr_data}")" != true ]; then
      [ "${ADMISSION_VERIFIED:-false}" = true ] && [ -n "${claim_id}" ] ||
        fail "pull request #${pr_number} is not draft; an owner handover or review owns it"
      read_status "${pr_number}"
      latest_lifecycle_status "${pr_number}"
      [ -z "${ACTIVE_LIFECYCLE_REASON}" ] && [ "${STATUS_PHASE}" != completed ] ||
        fail "pull request #${pr_number} is active or its implementation is complete"
      jq -e 'has("auto_merge") and .auto_merge == null and
             ([.labels[]?.name] | index("ai-no-merge") == null)' <<<"${pr_data}" >/dev/null ||
        fail "pull request #${pr_number} is held or auto-merge is not confirmed disarmed"
      issue_data="$(gh api "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}")" ||
        fail "could not verify the live issue hold"
      jq -e '.state == "open" and (.assignees | type == "array" and length == 0) and
             ([.labels[]?.name] | index("ai-no-merge") == null)' <<<"${issue_data}" >/dev/null ||
        fail "issue #${ISSUE_NUMBER} is held or unavailable"
      python3 "$(dirname "$0")/../adversarial-review/issue_contract.py" \
        verify-publication "${REPOSITORY}" "${ISSUE_NUMBER}" "${claim_id}" "${claim_sha}" |
        jq -e '.admission.id > 0' >/dev/null ||
        fail "the resumed implementation no longer owns its claim"
      GH_TOKEN="${publish_token}" gh pr ready "${pr_number}" --undo --repo "${REPOSITORY}" >/dev/null ||
        fail "could not return pull request #${pr_number} to draft"
      pr_data="$(pr_json "${pr_number}")"
      verify_pr "${pr_data}"
      jq -e --arg head "${pr_head}" \
        '.draft == true and .head.sha == $head and has("auto_merge") and .auto_merge == null' \
        <<<"${pr_data}" >/dev/null || fail "could not confirm the resumed draft snapshot"
    fi
  else
    # GitHub requires at least one commit between base and head. An empty
    # marker commit is the smallest native way to open the PR before any
    # implementation change exists; it introduces no placeholder application
    # code and disappears into ordinary history.
    local relation
    relation="$(gh api "repos/${REPOSITORY}/compare/${base_sha}...${head}" --jq '.status // "diverged"')" ||
      fail "could not compare ${base_sha} with ${head}"
    if [ "${relation}" = identical ]; then
      local tree new_commit
      tree="$(gh api "repos/${REPOSITORY}/git/commits/${head}" --jq '.tree.sha')" ||
        fail "could not read the base tree"
      new_commit="$(jq -n --arg message "${EARLY_COMMIT_MESSAGE}" --arg tree "${tree}" --arg parent "${head}" \
        '{message:$message, tree:$tree, parents:[$parent]}' |
        GH_TOKEN="${publish_token}" gh api -X POST "repos/${REPOSITORY}/git/commits" --input - --jq '.sha')" ||
        fail "could not create the early task commit"
      [[ "${new_commit}" =~ ^[0-9a-f]{40}$ ]] || fail "the early task commit response was invalid"
      GH_TOKEN="${publish_token}" gh api -X PATCH "repos/${REPOSITORY}/git/refs/heads/${BRANCH}" \
        --input - <<<"$(jq -n --arg sha "${new_commit}" '{sha:$sha, force:false}')" >/dev/null ||
        fail "could not advance ${BRANCH} to the early task commit"
      head="${new_commit}"
    fi

    local title body_file
    title="$(gh api "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}" --jq '.title')" ||
      fail "could not read issue #${ISSUE_NUMBER}"
    body_file="${RUNNER_TEMP:-/tmp}/central-ai-early-pr-body.md"
    {
      echo '<!-- central-ai-generated-pr -->'
      if [ -n "${claim_id}" ]; then
        [[ "${claim_id}" =~ ^[1-9][0-9]*$ && "${claim_sha}" =~ ^[0-9a-f]{64}$ ]] ||
          fail "invalid issue claim provenance"
        echo "<!-- central-ai-issue-claim id=${claim_id} sha256=${claim_sha} -->"
      fi
      echo "${IMPLEMENTATION_PENDING_MARKER}"
      echo
      echo '## Implementation in progress'
      echo
      echo "OpenCode is implementing issue #${ISSUE_NUMBER}. The pull request exists"
      echo 'early for visibility; its branch is not updated with incomplete work.'
      echo
      echo "Related to #${ISSUE_NUMBER}"
    } >"${body_file}"
    local payload
    payload="$(jq -n --arg title "ai: issue #${ISSUE_NUMBER}: ${title}" --arg head "${BRANCH}" \
      --arg base "${DEFAULT_BRANCH}" --arg body "$(cat "${body_file}")" \
      '{title:$title, head:$head, base:$base, draft:true, body:$body}')"
    local created=""
    if ! created="$(GH_TOKEN="${publish_token}" gh api -X POST "repos/${REPOSITORY}/pulls" --input - <<<"${payload}")"; then
      warn "Pull request creation response was unsuccessful; verifying the remote side effect."
      created=""
    fi
    if [ -n "${created}" ] && [ "$(jq -r '.number // 0' <<<"${created}")" -gt 0 ]; then
      pr_number="$(jq -r '.number' <<<"${created}")"
      pr_url="$(jq -r '.html_url' <<<"${created}")"
      pr_head="$(jq -r '.head.sha' <<<"${created}")"
      [ "$(jq -r '.draft // false' <<<"${created}")" = true ] ||
        fail "the created pull request is not draft"
      [ "${pr_head}" = "${head}" ] ||
        fail "the created pull request head does not match ${BRANCH}"
    else
      pr="$(open_pr_json)"
      [ -n "${pr}" ] || fail "the draft pull request was not created; branch ${BRANCH} is preserved"
      pr_number="$(jq -r '.number' <<<"${pr}")"
      pr_url="$(jq -r '.url' <<<"${pr}")"
      pr_head="$(jq -r '.headRefOid' <<<"${pr}")"
      verify_pr "$(pr_json "${pr_number}")"
      echo "::notice::Recovered the existing draft pull request #${pr_number} after an uncertain creation response."
    fi
  fi

  read_status "${pr_number}"
  # A recovered PR (including a legacy checkpoint PR) must carry the pending
  # marker so review and CI remediation cannot treat an unfinished
  # implementation as completed. Completion replaces the body in publication.
  local pr_body body_file
  body_file="${RUNNER_TEMP:-/tmp}/central-ai-implementation-pending.md"
  pr_body="$(gh api "repos/${REPOSITORY}/pulls/${pr_number}" --jq '.body // ""')" ||
    fail "could not read pull request #${pr_number} body"
  if ! grep -Fq "${IMPLEMENTATION_PENDING_MARKER}" <<<"${pr_body}"; then
    printf '%s\n%s\n' "${pr_body}" "${IMPLEMENTATION_PENDING_MARKER}" >"${body_file}"
    gh api -X PATCH "repos/${REPOSITORY}/pulls/${pr_number}" -F body=@"${body_file}" >/dev/null ||
      fail "could not mark pull request #${pr_number} as implementation pending"
  fi
  phase="${STATUS_PHASE}"
  previous_checkpoint="${STATUS_CHECKPOINT}"
  reason="initial implementation"
  if [ "${ADMISSION_VERIFIED:-false}" = true ]; then
    [ "${phase}" != completed ] || fail "the implementation is already complete"
    attempt=1
    reason="fresh verified admission resumes preserved work"
  else
    case "${phase}" in
      none) attempt=1 ;;
      in-progress | checkpoint) attempt=$((STATUS_ATTEMPT + 1)) ;;
      blocked)
        [ "${TRIGGER:-}" = dispatch ] && [ "${SENDER:-}" = "${AUTHORISED_USER:-}" ] ||
          fail "the implementation is blocked; owner attention is required"
        attempt=1
        reason="owner retry after a blocked implementation"
        ;;
      completed) fail "the implementation is already complete" ;;
      *) fail "unexpected implementation phase ${phase}" ;;
    esac
  fi
  [ "${attempt}" -le "${MAX_ATTEMPTS}" ] ||
    fail "the implementation attempt budget is exhausted (${attempt}/${MAX_ATTEMPTS})"

  local work_head="${pr_head}" checkpoint_head relation
  checkpoint_head="$(branch_head "${CHECKPOINT_BRANCH}")"
  if [ -n "${checkpoint_head}" ]; then
    relation="$(checkpoint_relation "${pr_head}" "${checkpoint_head}")"
    case "${relation}" in
      ahead | identical) work_head="${checkpoint_head}" ;;
      *) fail "checkpoint ${CHECKPOINT_BRANCH} has diverged from pull request #${pr_number}" ;;
    esac
  fi

  STATUS=in-progress ATTEMPT="${attempt}" MAX_ATTEMPTS="${MAX_ATTEMPTS}" \
    WORK_HEAD="${work_head}" PREVIOUS_CHECKPOINT="${previous_checkpoint}" \
    MODEL="${model}" MODEL_VARIANT="${variant}" COMPLEXITY="${complexity}" \
    RUN_ID="${run_id}" RUN_URL="${run_url}" REASON="${reason}" \
    STATUS_COMMENT_ID="${STATUS_COMMENT_ID}" PR_NUMBER="${pr_number}" \
    write_status

  printf 'pr_number=%s\n' "${pr_number}"
  printf 'pr_url=%s\n' "${pr_url}"
  printf 'pr_head=%s\n' "${pr_head}"
  printf 'work_head=%s\n' "${work_head}"
  printf 'checkpoint_head=%s\n' "${checkpoint_head}"
  printf 'previous_checkpoint=%s\n' "${previous_checkpoint}"
  printf 'attempt=%s\n' "${attempt}"
  printf 'max_attempts=%s\n' "${MAX_ATTEMPTS}"
  printf 'phase=%s\n' in-progress
}

# ---------------------------------------------------------------------------
# Status comment writer. Internal: _write-status.
# ---------------------------------------------------------------------------
write_status() {
  require_common
  local pr_number="${PR_NUMBER:?PR_NUMBER is required}"
  local status="${STATUS:?STATUS is required}"
  local attempt="${ATTEMPT:-0}" max="${MAX_ATTEMPTS}" head="${WORK_HEAD:-}"
  local checkpoint="${CHECKPOINT_HEAD:-${PREVIOUS_CHECKPOINT:-}}"
  local model="${MODEL:-unknown}" variant="${MODEL_VARIANT:-high}" complexity="${COMPLEXITY:-unknown}"
  local run_id="${RUN_ID:-0}" run_url="${RUN_URL:-}" reason="${REASON:-}"
  local comment_id="${STATUS_COMMENT_ID:-}" file="${RUNNER_TEMP:-/tmp}/central-ai-implementation-status.md"
  case "${status}" in in-progress | checkpoint | completed | blocked) ;; *) fail "invalid status ${status}" ;; esac
  require_numeric "${attempt}" && require_numeric "${max}" && require_numeric "${run_id}" ||
    fail "invalid status counters"
  [[ "${head}" =~ ^[0-9a-f]{40}$ ]] || fail "status head is missing"
  case "${checkpoint}" in
    '' | none) checkpoint=none ;;
    *) [[ "${checkpoint}" =~ ^[0-9a-f]{40}$ ]] || fail "status checkpoint is invalid" ;;
  esac

  {
    echo "<!-- central-ai-implementation issue=${ISSUE_NUMBER} phase=${status} attempt=${attempt} max=${max} head=${head} checkpoint=${checkpoint} run=${run_id} -->"
    echo '### Central AI implementation status'
    echo
    case "${status}" in
      in-progress)
        echo 'The implementation agent is running. This draft pull request exists before'
        echo 'the agent starts; its branch is not updated with incomplete work.'
        ;;
      checkpoint)
        echo '**Incomplete implementation checkpoint preserved.** The agent stopped before'
        echo 'completing its validation. The checkpoint is kept off the pull-request branch,'
        echo 'so consumer CI, previews and independent review do not run for it.'
        if [ -n "${checkpoint}" ] && [ "${checkpoint}" != none ]; then
          echo
          echo "Checkpoint branch: \`${CHECKPOINT_BRANCH}\` at \`${checkpoint}\`."
        fi
        ;;
      completed)
        echo '**Implementation complete.** The pull-request branch now contains the'
        echo 'validated change. Consumer CI and independent review apply to this head.'
        ;;
      blocked)
        echo '**Implementation blocked.** Automatic continuation stopped and the draft'
        echo 'pull request was left unchanged. Owner attention is required.'
        ;;
    esac
    if [ -n "${reason}" ]; then
      echo
      echo "Reason: ${reason}"
    fi
    if [ "${status}" = checkpoint ] && [ -n "${SUMMARY_FILE:-}" ] && [ -f "${SUMMARY_FILE}" ]; then
      echo
      echo 'Remaining work reported by the agent:'
      echo
      head -c 4000 "${SUMMARY_FILE}"
      echo
    fi
    echo
    echo "| Field | Value |"
    echo '| --- | --- |'
    echo "| Model and effort | \`${model}#${variant}\` |"
    echo "| Complexity | \`${complexity}\` |"
    echo "| Attempt | ${attempt} of ${max} |"
    echo "| Head | \`${head}\` |"
    if [ -n "${run_url}" ]; then
      echo "| Workflow run | ${run_url} |"
    fi
    echo
    echo "Timeout: 335 minutes for an implementation run; each agent attempt is limited"
    echo "to 60 minutes, with up to five local agent attempts per run. Retry policy: up to ${max} bounded implementation runs resume"
    echo "automatically from the preserved checkpoint without waiting for CI."
    if [ "${status}" = blocked ]; then
      echo
      echo 'No consumer CI, independent review, CI remediation or merge is requested for'
      echo 'an incomplete checkpoint. The smallest next step is a manual implementation'
      echo 'dispatch by the owner after inspecting the evidence above.'
    fi
  } >"${file}"

  if [ -n "${comment_id}" ]; then
    require_numeric "${comment_id}" || fail "invalid status comment ID"
    patch_status_comment "repos/${REPOSITORY}/issues/comments/${comment_id}" "${file}" ||
      fail "could not update the implementation status comment"
  else
    comment_id="$(gh api -X POST "repos/${REPOSITORY}/issues/${pr_number}/comments" \
      -F body=@"${file}" --jq '.id')" ||
      fail "could not create the implementation status comment"
    require_numeric "${comment_id}" || fail "invalid created status comment ID"
  fi
  printf 'status_comment_id=%s\n' "${comment_id}"
}

# ---------------------------------------------------------------------------
# checkpoint / completed / blocked: update the sticky status comment.
# ---------------------------------------------------------------------------
ensure_status_context() {
  if [ -n "${STATUS_COMMENT_ID:-}" ]; then return 0; fi
  read_status "${PR_NUMBER:?PR_NUMBER is required}"
  : "${ATTEMPT:=${STATUS_ATTEMPT}}"
  : "${MAX_ATTEMPTS:=${STATUS_MAX}}"
}

cmd_checkpoint() {
  require_common
  ensure_status_context
  local head="${CHECKPOINT_HEAD:-}"
  [[ "${head}" =~ ^[0-9a-f]{40}$ ]] || fail "CHECKPOINT_HEAD is required"
  STATUS=checkpoint WORK_HEAD="${head}" CHECKPOINT_HEAD="${head}" write_status
}

cmd_completed() {
  require_common
  ensure_status_context
  local head="${COMPLETED_HEAD:-}"
  [[ "${head}" =~ ^[0-9a-f]{40}$ ]] || fail "COMPLETED_HEAD is required"
  STATUS=completed WORK_HEAD="${head}" CHECKPOINT_HEAD=none \
    REASON="${REASON:-all implementation requirements are recorded as complete}" write_status
}

cmd_blocked() {
  require_common
  local pr="${PR_NUMBER:?PR_NUMBER is required}"
  read_status "${pr}"
  if [ "${STATUS_PHASE}" = completed ]; then
    echo "::notice::Implementation is already complete; the blocker was not recorded."
    return 0
  fi
  : "${ATTEMPT:=${STATUS_ATTEMPT}}"
  : "${MAX_ATTEMPTS:=${STATUS_MAX}}"
  local head="${WORK_HEAD:-${PR_HEAD:-}}"
  [[ "${head}" =~ ^[0-9a-f]{40}$ ]] || head="$(branch_head "${BRANCH}")"
  [[ "${head}" =~ ^[0-9a-f]{40}$ ]] || fail "WORK_HEAD is required to record a blocker"
  STATUS=blocked WORK_HEAD="${head}" REASON="${REASON:?REASON is required}" write_status
}

cmd_phase() {
  require_common
  read_status "${PR_NUMBER:?PR_NUMBER is required}"
  printf 'phase=%s\n' "${STATUS_PHASE}"
  printf 'attempt=%s\n' "${STATUS_ATTEMPT}"
  printf 'max_attempts=%s\n' "${STATUS_MAX}"
}

case "${1:-}" in
  state) cmd_state ;;
  prepare) cmd_prepare ;;
  checkpoint) cmd_checkpoint ;;
  completed) cmd_completed ;;
  blocked) cmd_blocked ;;
  phase) cmd_phase ;;
  _write-status) write_status ;;
  *) fail "usage: implementation-lifecycle.sh state|prepare|checkpoint|completed|blocked|phase" ;;
esac
