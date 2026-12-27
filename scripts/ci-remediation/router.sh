#!/usr/bin/env bash
# Generic CI-remediation routing for AI pull requests.
#
# Central-owned deterministic policy: resolve the authorised open AI pull
# request for a completed check-suite commit, re-verify the exact head,
# bounded-quiesce concurrent checks, classify failed check runs and dispatch
# the consumer's AI task workflow in remediation mode. It never runs pull
# request code and never posts a comment; the Central remediation gate owns
# episode accounting, authorisation, agent execution and publication.
#
# The consumer owns the native `workflow_run`/`workflow_dispatch` events, its
# permissions, its application check names and the queued concurrency group.
set -euo pipefail

# Only actionable completion conclusions are routed; the consumer's native
# event gate and this policy agree so a cancelled or skipped run is a no-op.
if [ "${EVENT_NAME}" != workflow_dispatch ]; then
  case "${TRIGGER_CONCLUSION:-}" in
    success | failure | timed_out | startup_failure) ;;
    *)
      echo "::notice::Workflow conclusion '${TRIGGER_CONCLUSION:-}' is not actionable; nothing to do."
      exit 0
      ;;
  esac
fi
auth_pr_for_commit() {
  # Resolve the open AI PR owning a head commit; verifies author,
  # base and same-repository head. Prints the PR JSON, returns 1
  # when no authorised PR matches, and returns 2 when the API
  # request itself failed (never treated as "no PR").
  #
  # Uses the commit-association endpoint because the plain
  # pulls-list endpoint (GET /repos/<owner>/<repo>/pulls) is
  # denied to the repository's own Actions token (HTTP 403
  # "Resource not accessible by integration", observed on
  # workflow_run events), while this one is allowed and binds the
  # PR to the exact commit under evaluation. Candidates are read
  # page-safely as numbers and each is fetched individually:
  # 'gh api --slurp' cannot be combined with --jq.
  local sha="$1" candidates pr_number pr_json
  if ! candidates="$(gh api --paginate "repos/${REPOSITORY}/commits/${sha}/pulls" \
      --jq '.[] | select(.state == "open") | .number')"; then
    echo "::error::PR lookup for commit ${sha:0:12} failed (GET /repos/${REPOSITORY}/commits/<sha>/pulls); no remediation decision can be made from a failed API request." >&2
    return 2
  fi
  [ -n "${candidates}" ] || return 1
  for pr_number in ${candidates}; do
    if ! pr_json="$(gh api "repos/${REPOSITORY}/pulls/${pr_number}")"; then
      echo "::error::Could not read PR #${pr_number} (GET /repos/${REPOSITORY}/pulls/${pr_number})." >&2
      return 2
    fi
    if jq -e --arg author "${AUTOMATION_PR_AUTHOR}" --arg base "${APPROVED_BASE_BRANCH}" \
        --arg repository "${REPOSITORY}" \
        '.user.login == $author and .base.ref == $base
         and .head.repo.full_name == $repository
         and (.head.ref | test("^ai/issue-[1-9][0-9]*$"))
         and ((.body // "") | test("<!-- central-ai-generated-pr -->|Created automatically by OpenCode from issue #[0-9]+"))' \
        <<<"${pr_json}" >/dev/null; then
      printf '%s' "${pr_json}"
      return 0
    fi
  done
  echo "::notice::The pull request on commit ${sha:0:12} is not an authorised AI pull request (author, base, fork, branch or provenance marker mismatch); nothing to do." >&2
  return 1
}

head_of_pr() {
  local pr_number="$1" head
  if ! head="$(gh api "repos/${REPOSITORY}/pulls/${pr_number}" --jq '.head.sha')"; then
    echo "::error::Could not read PR #${pr_number} (GET /repos/${REPOSITORY}/pulls/${pr_number})." >&2
    exit 1
  fi
  printf '%s' "${head}"
}

list_check_runs() {
  # One TSV row per check run of the head; fails loudly so an API
  # error can never be mistaken for "no pending" or "no failing"
  # checks. Job needs 'checks: read' for this endpoint. The output
  # fields let the router distinguish a rate-limited infrastructure
  # failure from a code failure that justifies remediation.
  local sha="$1"
  gh api --paginate "repos/${REPOSITORY}/commits/${sha}/check-runs?per_page=100" \
    --jq '.check_runs[] | [.status, (.conclusion // ""), (.name // ""), (.id // ""), (.details_url // ""), ((.output.title // "") | gsub("[\\t\\r\\n]"; " ")), ((.output.summary // "") | gsub("[\\t\\r\\n]"; " "))] | @tsv' || {
    echo "::error::Could not list check runs for ${sha:0:12} (GET /repos/${REPOSITORY}/commits/<sha>/check-runs); the router needs 'checks: read'." >&2
    return 2
  }
}

quiesce_checks() {
  # Wait until no check run of the head is pending, re-verifying the
  # PR head so a superseded commit never dispatches remediation.
  local sha="$1" pr_number="$2" elapsed=0 rows pending failed
  while :; do
    local current_head
    current_head="$(head_of_pr "${pr_number}")"
    [ "${current_head}" = "${sha}" ] || {
      echo "::notice::PR #${pr_number} head moved during evaluation; dropping stale event."
      exit 0
    }
    # One listing per iteration; count across pages.
    rows="$(list_check_runs "${sha}")" || exit 1
    pending="$(awk -F'\t' '$1 != "completed"' <<<"${rows}" | wc -l | tr -d '[:space:]')"
    [ "${pending}" -eq 0 ] && return 0
    failed="$(awk -F'\t' '$1 == "completed" && ($2 == "failure" || $2 == "timed_out" || $2 == "startup_failure" || $2 == "action_required")' <<<"${rows}" | wc -l | tr -d '[:space:]')"
    if [ "${failed}" -eq 0 ] && [ "${QUIESCE_POLICY:-wait}" = reenter ]; then
      # Re-enter mode: the caller guarantees that every workflow producing a
      # check run on this head is a monitored workflow_run trigger and that
      # its concurrency queue preserves pending runs (queue: max). The final
      # completion therefore wakes this router again, and waiting on a runner
      # adds no information.
      echo "::notice::Pending checks remain but nothing has failed; re-entering on the next monitored completion. No runner time is spent waiting."
      exit 0
    fi
    [ "${elapsed}" -lt "${QUIESCE_TIMEOUT_SECONDS}" ] || {
      # Path-filtered or stuck workflows: proceed with what exists.
      echo "::warning::Checks did not quiesce within ${QUIESCE_TIMEOUT_SECONDS}s; evaluating current results."
      return 0
    }
    sleep "${QUIESCE_POLL_SECONDS}"
    elapsed=$((elapsed + QUIESCE_POLL_SECONDS))
  done
}

dispatch_remediation() {
  local pr_number="$1" event="$2"
  if [ "${DRY_RUN:-}" = true ]; then
    echo "::notice::Dry run: would dispatch ${AI_TASK_WORKFLOW} (task_mode=remediation, pr_number=${pr_number}, remediation_event=${event}, remediation_run_id=${REMEDIATION_RUN_ID:-none})."
    return 0
  fi
  # REST dispatch instead of 'gh workflow run': the latter probes
  # the local Git repository to resolve the workflow file, and this
  # job deliberately has no checkout (it never runs PR code).
  if ! jq -n --arg ref "${APPROVED_BASE_BRANCH}" \
      --arg mode remediation \
      --arg pr "${pr_number}" \
      --arg event "${event}" \
      --arg max "${REMEDIATION_MAX_ATTEMPTS}" \
      --arg run_id "${REMEDIATION_RUN_ID:-}" \
      '{ref: $ref, inputs: {task_mode: $mode, pr_number: $pr, remediation_event: $event, remediation_max_attempts: $max, remediation_run_id: $run_id, dry_run: "false"}}' |
      gh api "repos/${REPOSITORY}/actions/workflows/${AI_TASK_WORKFLOW}/dispatches" --input -; then
    echo "::error::Dispatching ${AI_TASK_WORKFLOW} failed (POST /repos/${REPOSITORY}/actions/workflows/${AI_TASK_WORKFLOW}/dispatches); the router needs 'actions: write'." >&2
    exit 1
  fi
  echo "::notice::Dispatched ${event} remediation for PR #${pr_number} (trigger run ${REMEDIATION_RUN_ID:-n/a})."
}

redrive_infrastructure() {
  # An interrupted required check (cancelled prerequisite behind a failed
  # aggregate, timeout or startup failure) is an infrastructure failure. Ask
  # for the narrowest native rerun of its exact-head run or affected job;
  # never a coding agent.
  # REDRIVEN_RUNS records runs actually re-driven so a failure is only treated
  # as explained when its rerun really happened.
  local rows="$1" head="$2" run_ids run_id run_json attempt endpoint reason deferred=0
  local cancelled_jobs job_id job_json
  REDRIVEN_RUNS="${REDRIVEN_RUNS:-}"
  run_ids="$(awk -F'\t' '{print $5}' <<<"${rows}" \
    | sed -n 's#.*/actions/runs/\([0-9][0-9]*\).*#\1#p' | sort -u)"
  if [ -z "${run_ids}" ]; then
    echo "::warning::Interrupted checks have no attributable workflow run; nothing is re-driven and no code revision is requested." >&2
    return 0
  fi
  for run_id in ${run_ids}; do
    if ! run_json="$(gh api "repos/${REPOSITORY}/actions/runs/${run_id}")"; then
      echo "::warning::Could not read run ${run_id}; deferred until the next completed check event." >&2
      deferred=1
      continue
    fi
    # A details_url is a hint, not authority: the run must be this repository
    # and exactly this head before any rerun.
    if ! jq -e --arg repo "$REPOSITORY" --arg head "$head" \
        '.repository.full_name == $repo and .head_repository.full_name == $repo and .head_sha == $head and .status == "completed"' \
        >/dev/null <<<"${run_json}"; then
      echo "::warning::Run ${run_id} is not a completed run of this exact head; refusing to re-drive it." >&2
      deferred=1
      continue
    fi
    attempt="$(jq -r '.run_attempt // empty' <<<"${run_json}")"
    if [[ ! "${attempt}" =~ ^[0-9]+$ ]]; then
      echo "::warning::Run ${run_id} reported no valid attempt count; refusing an unbounded re-drive." >&2
      deferred=1
      continue
    fi
    if [ "${attempt}" -ge "${RATE_LIMIT_REDRIVE_MAX_ATTEMPTS:-3}" ]; then
      echo "::warning::Run ${run_id} already has attempt ${attempt}; re-drive is deferred and any remaining failure is handled as code evidence, not as a silent pass." >&2
      deferred=1
      continue
    fi
    cancelled_jobs="$(awk -F'\t' -v rid="${run_id}" '$2 == "cancelled" && index($5, "/actions/runs/" rid "/") {print $5}' <<<"${rows}" \
      | sed -n 's#.*/job/\([0-9][0-9]*\).*#\1#p' | sort -u)"
    if [ -n "${cancelled_jobs}" ]; then
      # One rerun per run per pass is the in-pass reservation bound: a single
      # attempt read must not authorise several writes.
      job_id="$(head -1 <<<"${cancelled_jobs}")"
      if ! job_json="$(gh api "repos/${REPOSITORY}/actions/jobs/${job_id}")"; then
        echo "::warning::Could not read job ${job_id}; deferred until the next completed check event." >&2
        deferred=1
        continue
      fi
      if ! jq -e --arg head "$head" --argjson run "${run_id}" \
          '.run_id == $run and .head_sha == $head
           and .status == "completed" and .conclusion == "cancelled"' \
          >/dev/null <<<"${job_json}"; then
        echo "::warning::Job ${job_id} does not belong to verified run ${run_id} at this head; refusing to re-drive it." >&2
        deferred=1
        continue
      fi
      if ! gh api -X POST "repos/${REPOSITORY}/actions/jobs/${job_id}/rerun" >/dev/null; then
        echo "::warning::Re-driving job ${job_id} of run ${run_id} was rejected; this pass already handles any remaining failure as code evidence and the next completed check event retries once." >&2
        deferred=1
        continue
      fi
      echo "::notice::Requested one bounded native rerun of job ${job_id} in run ${run_id} (cancelled prerequisite; attempt ${attempt}). No code revision is requested."
      REDRIVEN_RUNS="${REDRIVEN_RUNS} ${run_id}"
      continue
    fi
    endpoint="rerun-failed-jobs"
    reason="failed jobs and their dependants"
    if ! gh api -X POST "repos/${REPOSITORY}/actions/runs/${run_id}/${endpoint}" >/dev/null; then
      echo "::warning::Re-driving run ${run_id} was rejected; deferred until the next completed check event without retrying in this pass." >&2
      deferred=1
      continue
    fi
    REDRIVEN_RUNS="${REDRIVEN_RUNS} ${run_id}"
    echo "::notice::Requested one bounded native rerun of run ${run_id} (${endpoint}: ${reason}; attempt ${attempt}). No code revision is requested."
  done
  if [ "${deferred}" -eq 1 ]; then
    echo "::warning::Infrastructure re-drive deferred: see the named run failure above; the next completed check event retries it once, and a spent budget falls through to ordinary failure handling." >&2
  fi
  return 0
}

if [ "${EVENT_NAME}" = workflow_dispatch ]; then
  PR_NUMBER="${INPUT_PR_NUMBER}"
  [[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] || { echo "::error::pr_number must be numeric"; exit 1; }
  if ! PR_JSON="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}")"; then
    echo "::error::Could not read PR #${PR_NUMBER} (GET /repos/${REPOSITORY}/pulls/${PR_NUMBER})." >&2
    exit 1
  fi
  HEAD_SHA="$(jq -r '.head.sha' <<<"${PR_JSON}")"
  HEAD_BRANCH="$(jq -r '.head.ref' <<<"${PR_JSON}")"
  if ! jq -e --arg author "${AUTOMATION_PR_AUTHOR}" --arg base "${APPROVED_BASE_BRANCH}" \
      --arg repository "${REPOSITORY}" \
      '.state == "open" and .user.login == $author and .base.ref == $base
       and .head.repo.full_name == $repository
       and (.head.ref | test("^ai/issue-[1-9][0-9]*$"))
       and ((.body // "") | test("<!-- central-ai-generated-pr -->|Created automatically by OpenCode from issue #[0-9]+"))' \
      <<<"${PR_JSON}" >/dev/null; then
    echo "::notice::PR #${PR_NUMBER} is not an open AI pull request; nothing to recover."
    exit 0
  fi
  echo "::notice::Recovering AI PR #${PR_NUMBER} from head ${HEAD_SHA:0:12} (router run: ${RUN_URL:-})."
else
  [[ "${TRIGGER_HEAD_BRANCH}" =~ ^ai/issue-[1-9][0-9]*$ ]] || {
    echo "::notice::Head branch is not an AI task branch; nothing to do."
    exit 0
  }
  HEAD_BRANCH="${TRIGGER_HEAD_BRANCH}"
  HEAD_SHA="${TRIGGER_HEAD_SHA}"
  PR_JSON=""
  RC=0
  PR_JSON="$(auth_pr_for_commit "${HEAD_SHA}")" || RC=$?
  if [ "${RC}" -ne 0 ]; then
    [ "${RC}" -eq 1 ] || exit "${RC}"
    echo "::notice::No open authorised AI PR for ${HEAD_BRANCH}; nothing to do."
    exit 0
  fi
  PR_NUMBER="$(jq -r '.number' <<<"${PR_JSON}")"
  [ "$(jq -r '.head.sha' <<<"${PR_JSON}")" = "${HEAD_SHA}" ] || {
    echo "::notice::Event head is not the PR head; dropping stale event."
    exit 0
  }
fi

# --- Deliberate holds stop event-path remediation ------------------------------
# An owner hold (the ai-no-merge label, or the repository owner assigned to
# the pull request or its linked ai-task issue) must stop this dispatch
# exactly as it stops the recovery driver and the liveness projection. The
# PR's labels and assignees come from the pulls projection; the linked issue
# is read from the issues API, which the route job's issues: read scope
# covers. An unreadable hold source fails closed: this event is skipped and
# the next completed check event retries once the read succeeds.
ISSUE_NUMBER=0
# The same positive-integer pattern as recovery_policy.AI_BRANCH: a nonzero
# leading digit followed by any digits. ([1-9]+ alone would reject every
# issue number containing a zero, silently skipping their linked-issue holds.)
if [[ "${HEAD_BRANCH}" =~ ^ai/issue-([1-9][0-9]*)$ ]]; then
  ISSUE_NUMBER="${BASH_REMATCH[1]}"
fi
held_reason() {
  local endpoint row held=""
  for endpoint in "pulls/${PR_NUMBER}" \
                  "$([ "${ISSUE_NUMBER}" != 0 ] && [ "${ISSUE_NUMBER}" != "${PR_NUMBER}" ] \
                      && echo "issues/${ISSUE_NUMBER}")"; do
    [ -n "${endpoint}" ] || continue
    if ! row="$(gh api "repos/${REPOSITORY}/${endpoint}" \
        --jq '{labels: ((.labels // []) | map(.name)), assignees: ((.assignees // []) | map(.login))}')"; then
      echo "::warning::Could not read ${endpoint} (GET /repos/${REPOSITORY}/${endpoint}) to verify holds; treating this event as held." >&2
      echo "hold verification unavailable"
      return 0
    fi
    if jq -e --arg owner "${OWNER:-}" \
        '(.labels | index("ai-no-merge")) != null
         or ($owner != "" and ((.assignees | index($owner)) != null))' \
        <<<"${row}" >/dev/null; then
      held="${held:+${held}, }owner hold on ${endpoint}"
    fi
  done
  printf '%s' "${held}"
}
HELD_REASON="$(held_reason)"
if [ -n "${HELD_REASON}" ]; then
  echo "::notice::PR #${PR_NUMBER} is held (${HELD_REASON}); no remediation is dispatched."
  exit 0
fi

quiesce_checks "${HEAD_SHA}" "${PR_NUMBER}"

# Re-verify the head after quiescing: a push that lands between the
# last poll and this check must not receive remediation for an old
# head. Central revalidates the head authoritatively as well.
[ "$(head_of_pr "${PR_NUMBER}")" = "${HEAD_SHA}" ] || {
  echo "::notice::PR #${PR_NUMBER} head moved after quiesce; dropping stale event."
  exit 0
}

# Re-read the holds after quiescing: a hold applied while checks were
# quiescing must stop the dispatch exactly as one applied before it.
HELD_REASON="$(held_reason)"
if [ -n "${HELD_REASON}" ]; then
  echo "::notice::PR #${PR_NUMBER} is held after quiesce (${HELD_REASON}); no remediation is dispatched."
  exit 0
fi

CHECK_ROWS="$(list_check_runs "${HEAD_SHA}")" || exit 1
# Interrupted jobs (cancelled prerequisite behind a failed aggregate, timeout
# or startup failure) are infrastructure, not a code verdict. They are
# re-driven, but this is NOT preemptive: an unexplained deterministic failure
# still reaches ordinary remediation.
INTERRUPTED_ROWS="$(awk -F'\t' '$1 == "completed" && ($2 == "cancelled" || $2 == "timed_out" || $2 == "startup_failure") {print}' <<<"${CHECK_ROWS}")"
ACTION_ROWS="$(awk -F'\t' '$1 == "completed" && $2 == "action_required" {print}' <<<"${CHECK_ROWS}")"
if [ -n "${INTERRUPTED_ROWS}" ]; then
  echo "::notice::Interrupted checks on ${HEAD_SHA:0:12}: $(cut -f3 <<<"${INTERRUPTED_ROWS}" | sort -u | paste -sd', ' -); re-driving before any code decision."
  redrive_infrastructure "${INTERRUPTED_ROWS}" "${HEAD_SHA}" || exit $?
fi
if [ -n "${ACTION_ROWS}" ]; then
  # A permission/approval gate is neither a rerun nor a code defect.
  echo "::warning::Checks awaiting approval or permission on ${HEAD_SHA:0:12}: $(cut -f3 <<<"${ACTION_ROWS}" | sort -u | paste -sd', ' -); no rerun and no code revision is requested." >&2
fi
EXPLAINED_RUNS="$(tr ' ' '\n' <<<"${REDRIVEN_RUNS:-}" | sed '/^$/d' | sort -u | paste -sd'|' -)"
FAILED_ROWS="$(awk -F'\t' '$1 == "completed" && $2 == "failure" {print}' <<<"${CHECK_ROWS}")"
if [ -n "${EXPLAINED_RUNS}" ]; then
  # A failed aggregate in the same run as its interrupted prerequisite is
  # explained by it; a failure in another run is independent evidence.
  FAILED_ROWS="$(awk -F'\t' -v runs="${EXPLAINED_RUNS}" 'BEGIN {n = split(runs, a, "|"); for (i = 1; i <= n; i++) skip[a[i]] = 1}
    { rid = $5; sub(/.*\/actions\/runs\//, "", rid); sub(/\/.*/, "", rid); if (!(rid in skip)) print }' <<<"${FAILED_ROWS}")"
fi
FAILED_CHECKS="$(cut -f3 <<<"${FAILED_ROWS}" | sort -u)"
FAILED_COUNT="$(printf '%s\n' "${FAILED_CHECKS}" | sed '/^$/d' | wc -l | tr -d '[:space:]')"

if [ "${FAILED_COUNT}" -gt 0 ]; then
  RATE_LIMITED_ROWS="$(awk -F'\t' 'tolower($6 " " $7) ~ /rate limit|secondary rate|abuse detection/ {print}' <<<"${FAILED_ROWS}")"
  if [ -n "${RATE_LIMITED_ROWS}" ] && \
      [ "$(cut -f3 <<<"${FAILED_ROWS}" | sort -u)" = "$(cut -f3 <<<"${RATE_LIMITED_ROWS}" | sort -u)" ]; then
    echo "::notice::Failing checks on ${HEAD_SHA:0:12} are rate-limit infrastructure failures: $(cut -f3 <<<"${RATE_LIMITED_ROWS}" | sort -u | paste -sd', ' -); re-driving instead of dispatching remediation."
    redrive_infrastructure "${RATE_LIMITED_ROWS}" "${HEAD_SHA}" || exit $?
    exit 0
  fi
  echo "::notice::Failing checks on ${HEAD_SHA:0:12}: $(printf '%s\n' "${FAILED_CHECKS}" | sed '/^$/d' | paste -sd', ' -); dispatching remediation."
  dispatch_remediation "${PR_NUMBER}" checks-failed
  exit 0
fi
if [ -n "${INTERRUPTED_ROWS}" ] || [ -n "${ACTION_ROWS}" ]; then
  echo "::notice::No unexplained code failure on ${HEAD_SHA:0:12}; infrastructure handling above is the whole action."
  exit 0
fi

if [ "${EVENT_NAME}" = workflow_dispatch ] || [ "${TRIGGER_CONCLUSION:-}" != success ]; then
  echo "::notice::No failing checks found for ${HEAD_SHA:0:12}; nothing to dispatch."
  exit 0
fi

if [ "${DRY_RUN:-}" = true ]; then
  echo "::notice::Dry run: would evaluate episode closure for PR #${PR_NUMBER}."
  exit 0
fi

# A deferred early implementation draft has skipped application checks; its
# eligibility gate is not validation evidence. Never queue an episode-closure
# handover for it: Central's gate would reject the handover anyway, at the cost
# of a needless run.
PR_DRAFT="$(jq -r '.draft // false' <<<"${PR_JSON}")"
PR_BODY_HAS_MARKER=false
if grep -Fq '<!-- central-ai-implementation-pending -->' <<<"$(jq -r '.body // ""' <<<"${PR_JSON}")"; then
  PR_BODY_HAS_MARKER=true
fi
if [ "${PR_DRAFT}" = true ] && [ "${PR_BODY_HAS_MARKER}" = true ]; then
  echo "::notice::Early implementation draft has no completed validation evidence; not queueing episode closure."
  exit 0
fi

echo "::notice::All checks green on ${HEAD_SHA:0:12}; evaluating episode closure for PR #${PR_NUMBER}."
echo "green_pr=${PR_NUMBER}" >>"${GITHUB_OUTPUT}"

