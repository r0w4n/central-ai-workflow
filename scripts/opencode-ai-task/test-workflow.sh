#!/usr/bin/env bash
#
# Static security and regression checks for the OpenCode AI task workflow.
#
# Complements the behavioural tests by asserting invariants of the committed
# workflow file and gate scripts: staged isolation, credential isolation,
# trusted-script ordering, artifact-only data flow, authorisation gating,
# draft-only pull requests and the Markdown code-fence regression.
# Usage: bash scripts/opencode-ai-task/test-workflow.sh

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
workflow="$root/.github/workflows/opencode-ai-task.yml"

pass=0
fail=0

ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }

assert_in() { # $1 = file, $2 = scenario, $3 = pattern
  if grep -qE -- "$3" "$1"; then ok "$2"; else ko "$2 (missing: $3)"; fi
}

assert_not_in() { # $1 = file, $2 = scenario, $3 = pattern
  if grep -qE -- "$3" "$1"; then ko "$2 (found: $3)"; else ok "$2"; fi
}

job_block() { # echoes "start end" lines of the named job
  local name="$1" start end total
  start="$(grep -nE "^  ${name}:" "$workflow" | head -1 | cut -d: -f1)"
  if [ -z "$start" ]; then echo "0 0"; return; fi
  total="$(wc -l <"$workflow")"
  end="$(awk -v s="$((start + 1))" 'NR >= s && /^  [a-z]+:/{print NR; exit}' "$workflow")"
  [ -n "$end" ] || end="$total"
  echo "$start $end"
}

step_range() { # echoes "start end" of the named step inside the workflow
  local name="$1" start end total
  start="$(grep -nE -- "^      - name: ${name}\$" "$workflow" | head -1 | cut -d: -f1)"
  if [ -z "$start" ]; then echo "0 0"; return; fi
  total="$(wc -l <"$workflow")"
  end="$(awk -v s="$((start + 1))" 'NR >= s && /^      - name:/{print NR; exit}' "$workflow")"
  [ -n "$end" ] || end="$total"
  echo "$start $end"
}

# --- Stages exist --------------------------------------------------------------
for job in authorise prepare implement validate publish notify; do
  job_block "$job" | grep -qv '^0 0$' && ok "stage job present: $job" \
    || ko "stage job present: $job"
done

# --- Markdown code-fence regression -------------------------------------------
# A bare code-fence line is a shell command and fails the step under set -e.
FENCE='```'
if grep -qE -- "^[[:space:]]*'${FENCE}'[[:space:]]*\$" "$workflow" \
  "$here/export-changes.sh" "$here/validate-changes.sh"; then
  ko "no bare code-fence commands (bare fence line found)"
else
  ok "no bare code-fence commands"
fi

# --- Authorisation gating ------------------------------------------------------
assert_in "$workflow" "implement job gated on authorisation output" \
  "needs\.authorise\.outputs\.proceed == 'true'"
[ "$(grep -c "needs.authorise.outputs.proceed == 'true'" "$workflow")" -ge 3 ] &&
  ok "all model-touching stages gated on authorisation" ||
  ko "all model-touching stages gated on authorisation"
assert_in "$workflow" "issue author gate present" \
  "github\.event\.issue\.user\.login"
assert_in "$workflow" "status-change sender gate present" \
  "github\.event\.sender\.login"
assert_in "$workflow" "implementation starts on labeled events" \
  "github\\.event\\.action == 'labeled'"
assert_in "$workflow" "implementation requires the ai-task label" \
  "github\\.event\\.label\\.name == 'ai-task'"
# Trigger authorization happens once before the claim. The agent job checks
# the immutable claim and live open state without reinterpreting issue edits.
[ "$(grep -Fc 'GATE_EVENT_LABEL: ${{ github.event.label.name }}' "$workflow")" -eq 1 ] &&
  ok "initial authorization receives the event label" ||
  ko "initial authorization receives the event label"
[ "$(grep -Fc 'EVENT_LABEL="${GATE_EVENT_LABEL}"' "$workflow")" -eq 1 ] &&
  ok "initial authorization forwards the event label" ||
  ko "initial authorization forwards the event label"
assert_in "$workflow" "agent verifies the durable claim" \
  'issue_contract.py" read "\$\{GITHUB_REPOSITORY\}" "\$\{ISSUE_NUMBER\}"'
assert_in "$workflow" "authorization records the claim before the agent starts" \
  'issue_contract.py claim "\$\{GITHUB_REPOSITORY\}" "\$\{ISSUE_NUMBER\}"'
assert_in "$workflow" "authorization binds the claim to the verified admission" \
  'admitted "\$\{INPUT_ADMISSION_COMMENT_ID\}"'
assert_in "$workflow" "publisher receives the claim digest" \
  'ISSUE_CLAIM_SHA256: \$\{\{ needs.authorise.outputs.issue_claim_sha256 \}\}'
assert_in "$here/publish-pr.sh" "new PR carries the claim ID and digest" \
  'central-ai-issue-claim id=\$\{ISSUE_CLAIM_ID\} sha256=\$\{ISSUE_CLAIM_SHA256\}'
assert_in "$here/authorise.sh" "label policy checks event label" \
  'GATE_EVENT_LABEL'
assert_in "$here/authorise.sh" "label policy checks current label" \
  'GATE_HAS_AI_LABEL'
assert_in "$here/implementation-gate.sh" "live issue label is verified" \
  'live_has_ai_label='
assert_in "$here/authorise.sh" "assignment-driven transitions are refused by the policy" \
  "coincided with an assignment"
assert_in "$here/implementation-gate.sh" "the gate script delegates to the pure policy" \
  'authorise\.sh'
[ "$(grep -c "implementation-gate.sh" "$workflow")" -ge 2 ] &&
  ok "implementation gate used in authorise and implement jobs" ||
  ko "implementation gate used in authorise and implement jobs"
assert_in "$workflow" "an accepted implementation records the lifecycle status" \
  'set-issue-status\.sh'
assert_in "$workflow" "dry-run dispatch mode preserved" \
  "inputs\.dry_run"
assert_in "$workflow" "consumer setup interface is declared" \
  "^[[:space:]]+setup:"
assert_in "$workflow" "consumer setup is explicitly opt-in" \
  "if: inputs\.setup"
assert_in "$workflow" "consumer setup is fetched from the immutable caller revision" \
  'ref: \$\{\{ github.sha \}\}'
assert_in "$workflow" "consumer setup checkout stays separate from the agent workspace" \
  'path: \.consumer-setup'
assert_in "$workflow" "consumer setup actions are staged by a trusted script" \
  'consumer-setup-actions.sh" stage'
assert_in "$workflow" "consumer setup actions are restored even after setup failure" \
  'consumer-setup-actions.sh" restore'
assert_in "$workflow" "revision mode is an explicit reusable interface" \
  "task_mode:"
assert_in "$workflow" "PR and immutable comment inputs are declared" \
  "comment_id:"
assert_in "$workflow" "all PR comments reach the classifier gate" \
  "github\.event_name == 'issue_comment' &&"
assert_in "$workflow" "revision authorisation stays script-side" \
  'TRUSTED_SCRIPTS\}/revision-gate\.sh'
assert_in "$workflow" "a rejected handoff reason is exported from the recheck step" \
  'handoff_failure: \$\{\{ steps\.recheck\.outputs\.handoff_failure \}\}'
assert_in "$workflow" "a rejected handoff reason reaches the durable revision status" \
  'FAILURE_REASON: \$\{\{ needs\.implement\.outputs\.handoff_failure \}\}'
assert_in "$workflow" "silently ignored feedback is never answered" \
  '"\$\{ACK\}" = public \]'
assert_in "$workflow" "remediation mode is gated to router events" \
  "github\.event_name == 'workflow_run'"
assert_in "$workflow" "remediation episode transitions run from the decision script" \
  'remediation-decision\.sh'
assert_not_in "$workflow" "close-episode handling is not re-implemented inline in YAML" \
  'PROCEED." != true . && .\$\{ACTION\}. = close-episode'
assert_in "$workflow" "comments cannot select the model" \
  'SPEC_FILE="\$\{ISSUE_SPEC_FILE\}"'
assert_in "$workflow" "the complete unmodified comment reaches the revision agent spec" \
  'jq -r ..body. "\$\{COMMENT_DATA_FILE\}"'
assert_in "$here/remediation-gate.sh" "the gate verifies mergeability from the pull request" \
  'GATE_PR_MERGEABLE'
assert_in "$here/remediation-authorise.sh" "unknown mergeability is pending verification, never success" \
  'mergeability is not verified yet'
assert_in "$here/remediation-authorise.sh" "merge conflicts block a ready-for-review declaration" \
  'merge conflicts that must be resolved'
assert_in "$here/remediation-gate.sh" "the gate re-verifies the head after listing check runs" \
  'head changed while check runs were being evaluated'
assert_in "$workflow" "per-PR concurrency preserves running work" \
  "cancel-in-progress: false"
assert_in "$workflow" "per-PR concurrency queues pending feedback explicitly" \
  "queue: max"
assert_in "$workflow" "remediation authorisations share one concurrency group" \
  'central-ai-authorise-.*shared'

assert_in "$here/remediation-gate.sh" "the gate derives a structured failure signature" \
  'failure-signature\.py'
assert_in "$here/remediation-gate.sh" "the gate correlates an identical active signature" \
  'remediation-correlate\.py'
assert_in "$here/remediation-gate.sh" "the gate forwards the shared source to bounded policy" \
  'GATE_SHARED_SOURCE='
assert_in "$here/remediation-authorise.sh" "a shared active signature defers without consuming an attempt" \
  'already being remediated on PR'

# --- Job permissions -----------------------------------------------------------
block_contains() { # $1 = job name, $2 = pattern; reads the whole block
                   # first to avoid the sed|grep -q SIGPIPE race under
                   # pipefail.
  local range block
  range="$(job_block "$1")"
  block="$(sed -n "${range%% *},${range##* }p" "$workflow")"
  grep -q "$2" <<<"$block"
}
tb="$(job_block authorise)"; t_start=${tb%% *}; t_end=${tb##* }
if block_contains authorise "contents: write"; then
  ko "authorise job has no write permissions"
else
  ok "authorise job has no write permissions"
fi
if block_contains authorise "pull-requests: write" && block_contains authorise "issues: write"; then
  ok "trusted authorise job can acknowledge revisions and record the lifecycle status"
else
  ko "trusted authorise job can acknowledge revisions and record the lifecycle status"
fi
pb="$(job_block implement)"
if block_contains implement "contents: write"; then
  ko "implement job has no write permissions"
else
  ok "implement job has no write permissions"
fi
if block_contains implement "actions: read"; then
  ok "implement job can read failing-check runs and logs"
else
  ko "implement job can read failing-check runs and logs"
fi
if block_contains authorise "checks: read" && block_contains authorise "actions: read"; then
  ok "authorise job can verify failing checks through the Checks API"
else
  ko "authorise job can verify failing checks through the Checks API"
fi
if block_contains implement "checks: read"; then
  ok "implement job can recheck failing checks through the Checks API"
else
  ko "implement job can recheck failing checks through the Checks API"
fi
vb="$(job_block validate)"
if block_contains validate "contents: write|pull-requests: write"; then
  ko "validate job has write permissions"
else
  ok "validate job has write permissions"
fi
if block_contains publish "contents: write"; then
  ok "publish job holds the write permissions"
else
  ko "publish job holds the write permissions"
fi
if block_contains publish "issues: write"; then
  ok "publish job may update the trusted revision audit comment"
else
  ko "publish job may update the trusted revision audit comment"
fi
if block_contains notify "pull-requests: write" && block_contains notify "actions: write"; then
  ok "trusted notify job can update PR status and dispatch retries"
else
  ko "trusted notify job can update PR status and dispatch retries"
fi
assert_in "$workflow" "top-level permissions declare the required caller grants" \
  "^permissions:\$"
[ "$(grep -c "^  contents: write" "$workflow")" -ge 1 ] &&
  [ "$(grep -c "^  pull-requests: write" "$workflow")" -ge 1 ] &&
  [ "$(grep -c "^  issues: write" "$workflow")" -ge 1 ] &&
  [ "$(grep -c "^  checks: read" "$workflow")" -ge 1 ] &&
  ok "top-level permissions include contents, pull-requests, and issues write plus checks read" ||
  ko "top-level permissions include contents, pull-requests, and issues write plus checks read"
assert_in "$here/check-publish-permissions.sh" \
  "permission preflight explains the manual repository setting" \
  "Allow GitHub Actions to create and approve pull requests"

# --- Preflight gates before implementation ------------------------------------
assert_in "$workflow" "authorise preflights publication permissions" \
  "check-publish-permissions.sh"
assert_in "$workflow" "implementation preflights the environment from trusted scripts" \
  'TRUSTED_SCRIPTS\}/preflight\.sh'
assert_in "$here/preflight.sh" "preflight requires the Git root to be GITHUB_WORKSPACE" \
  'git rev-parse --show-toplevel resolved to'
assert_in "$here/preflight.sh" "preflight fails closed on missing tools" \
  "is not available before implementation"
ps="$(step_range "Preflight workspace and tools")"; preflight_start=${ps%% *}
ie="$(step_range "Implement the task")"; impl_start=${ie%% *}
if [ "$preflight_start" -gt 0 ] && [ "$preflight_start" -lt "$impl_start" ]; then
  ok "preflight runs before the agent starts"
else
  ko "preflight runs before the agent starts"
fi
cs="$(step_range "Check out caller setup actions")"; cs_start=${cs%% *}; cs_end=${cs##* }
st="$(step_range "Stage caller setup actions")"; st_start=${st%% *}
su="$(step_range "Set up consumer environment")"; su_start=${su%% *}
rs="$(step_range "Restore target actions and remove setup checkout")"; rs_start=${rs%% *}
if [ "$cs_start" -gt 0 ] && [ "$cs_start" -lt "$st_start" ] &&
  [ "$st_start" -lt "$su_start" ] && [ "$su_start" -lt "$rs_start" ] &&
  [ "$rs_start" -lt "$preflight_start" ]; then
  ok "reviewed setup is staged and restored before agent preflight"
else
  ko "reviewed setup is staged and restored before agent preflight"
fi
if sed -n "${cs_start},${cs_end}p" "$workflow" | grep -q 'persist-credentials: false'; then
  ok "caller setup checkout drops persisted credentials"
else
  ko "caller setup checkout drops persisted credentials"
fi

# --- Early draft PR and implementation recovery --------------------------------
assert_in "$workflow" "implementation state is resolved before the trigger gate" \
  'implementation-lifecycle\.sh state'
assert_in "$workflow" "a failed lifecycle state read is surfaced before exit" \
  'Could not resolve the implementation lifecycle state'
assert_in "$workflow" "the early draft PR is prepared before implementation" \
  'implementation-lifecycle\.sh prepare'
assert_in "$workflow" "a bot dispatch is authorised only for a verified resume" \
  'TRUSTED_RESUME="\$\{TRUSTED_RESUME\}" AUTOMATION_ACTOR="github-actions\[bot\]"'
assert_in "$workflow" "bot recovery uses trusted checkpoint eligibility" \
  'automatic_resume=true'
assert_in "$workflow" "bot recovery requires the approved caller branch" \
  'refs/heads/\$\{APPROVED_BASE_BRANCH\}'
assert_in "$here/authorise.sh" "trusted resume is limited to dispatch" \
  '\[ "\$\{trigger\}" != dispatch \]'
assert_in "$workflow" "incomplete implementation dispatches a bounded continuation" \
  'Reconcile incomplete implementation'
assert_in "$workflow" "continuation is dispatched through the caller workflow" \
  'actions/workflows/\$\{CALLER_WORKFLOW\}/dispatches'
assert_in "$workflow" "legacy issue comment rows are normalised before iteration" \
  'prepare-legacy-issue-context\.sh'
assert_in "$workflow" "continuation stops when the checkpoint did not advance" \
  'continuing would repeat unchanged work'
assert_in "$workflow" "continuation stops when the attempt budget is exhausted" \
  'bounded implementation attempt budget is exhausted'
assert_in "$here/publish-pr.sh" "incomplete work never reaches the pull-request branch" \
  'Incomplete work never reaches the PR branch'
assert_in "$here/publish-pr.sh" "completed work updates the existing early pull request" \
  'Completed implementation published to draft pull request'
assert_in "$here/implementation-lifecycle.sh" "the early PR is a draft marker commit, not placeholder code" \
  'placeholder application'
assert_in "$here/implementation-lifecycle.sh" "the initial status records model and effort" \
  'Model and effort'
assert_in "$here/implementation-lifecycle.sh" "the initial status records timeout and retry policy" \
  'Retry policy'
pb="$(job_block prepare)"; ib="$(job_block implement)"
if [ "${pb%% *}" -gt 0 ] && [ "${pb%% *}" -lt "${ib%% *}" ]; then
  ok "the draft PR job runs before the implementation job"
else
  ko "the draft PR job runs before the implementation job"
fi
prepare_block="$(sed -n "${pb%% *},${pb##* }p" "$workflow")"
if grep -q 'contents: write' <<<"${prepare_block}"; then
  ok "the early PR job can create the task branch"
else
  ko "the early PR job can create the task branch"
fi
implement_block="$(sed -n "${ib%% *},${ib##* }p" "$workflow")"
if grep -q 'contents: write' <<<"${implement_block}"; then
  ko "the implementation job still has no write permissions"
else
  ok "the implementation job still has no write permissions"
fi

# --- Deterministic delivery reporting ------------------------------------------
report_action="$root/.github/actions/delivery-status/action.yml"
if [ -f "$report_action" ] && grep -q 'using: composite' "$report_action"; then
  ok "the reusable delivery reporter is a composite action"
else
  ko "the reusable delivery reporter is a composite action"
fi
assert_not_in "$report_action" "reporting never receives a model credential" \
  'OPENCODE_API_KEY|OPENAI_API_KEY'
assert_in "$workflow" "early implementation start is reported" \
  'stage: implementation'
assert_in "$workflow" "artifact validation is reported" \
  'stage: artifact-validation'
assert_in "$workflow" "publication is reported" \
  'stage: publication'
assert_in "$workflow" "a final trusted job reconciles reporting" \
  'Reconcile final task execution evidence'
assert_in "$workflow" "reporting runs in a dedicated trusted job" \
  '^  report:'
tb="$(job_block implement)"
if sed -n "${tb%% *},${tb##* }p" "$workflow" | grep -q 'delivery-status'; then
  ko "the untrusted implementation job never writes delivery status"
else
  ok "the untrusted implementation job never writes delivery status"
fi
assert_in "$root/.github/workflows/bounded-review.yml" "bounded review reports review and handover" \
  'stage: independent-review'
assert_in "$root/.github/workflows/bounded-review.yml" "bounded review reports merge" \
  'stage: merge'
assert_in "$root/.github/workflows/adversarial-review.yml" \
  "the final fresh review can use the approved fallback model" "fallback-model.txt"
assert_in "$workflow" "applying a proposal requires an owner dispatch" \
  "proposal application requires an owner workflow dispatch"
assert_in "$workflow" "apply fails closed when the proposal base is stale" \
  "the proposal base is no longer the current trusted revision"
assert_in "$workflow" "apply reuses the placeholder PR" \
  "placeholder PR instead of starting a second worker"
assert_in "$workflow" "protected proposals require an owner dispatch" \
  "proposal mode requires an owner workflow dispatch"
assert_in "$workflow" "protected proposals run trusted default-branch code" \
  "proposal mode must run trusted default-branch code"
assert_in "$workflow" "protected proposals cannot use admission" \
  "proposal mode cannot combine with an admission claim"
assert_in "$workflow" "protected proposals use the offline inspection allowlist" \
  "--inspect-protected-proposal"
assert_in "$workflow" "protected proposals are presented instead of published" \
  "opencode-protected-proposal"
assert_in "$workflow" "protected proposals have an inert presentation job" \
  "Present protected proposal for owner review"
assert_in "$workflow" "ordinary publication is skipped for proposals" \
  "needs.authorise.outputs.proposal != 'true'"
assert_in "$root/.github/workflows/adversarial-review.yml" "the review worker reconciles its execution" \
  'Reconcile independent review worker execution'
# --- Delivery liveness watchdog ------------------------------------------------
for wf in delivery-watchdog.yml delivery-watchdog-recovery.yml delivery-watchdog-observer.yml; do
  assert_not_in "$root/.github/workflows/$wf" "$wf never trusts PR event payloads" \
    'pull_request_target|github\.event\.pull_request'
done
assert_in "$root/.github/workflows/delivery-watchdog.yml" "the audit workflow is read-only" \
  'issues: read'
assert_in "$root/.github/workflows/delivery-watchdog-recovery.yml" "recovery requires explicit confirmation" \
  '--confirm'
assert_in "$root/.github/workflows/delivery-watchdog-recovery.yml" "recovery serialises writes per repository" \
  'group: delivery-watchdog-writes-'
assert_in "$root/.github/workflows/delivery-watchdog-observer.yml" "the observer can write only its alert issue" \
  'issues: write'
assert_in "$root/.github/workflows/delivery-watchdog-observer.yml" "the observer creates alerts with an explicit repository" \
  'gh issue create --repo'
assert_in "$root/.github/workflows/delivery-watchdog-observer.yml" "the watchdog heartbeat has its own threshold" \
  'watchdog_heartbeat_seconds'
assert_in "$root/examples/delivery-watchdog.yml" "the audit cadence matches its heartbeat threshold" \
  "cron: '\*/30"
assert_not_in "$root/examples/delivery-watchdog-observer.yml" "the observer example passes only declared inputs" \
  'stale_seconds: 1200'
assert_in "$root/examples/delivery-watchdog-observer.yml" "the observer thresholds exceed their cadences" \
  'reconciler_stale_seconds: 3900'
assert_in "$root/.github/workflows/delivery-watchdog.yml" "the audit workflow accepts caller heartbeat names" \
  'reconciler_workflow:'
assert_not_in "$root/.github/workflows/delivery-watchdog-observer.yml" "the observer cannot write contents" \
  'contents: write'
assert_in "$root/.github/workflows/adversarial-review.yml" "rejected review output is preserved only on failure" \
  'if: failure\(\)'
assert_in "$root/.github/workflows/adversarial-review.yml" "rejected review output is short-lived" \
  'name: adversarial-rejected-\$\{\{ github.run_id \}\}'
assert_in "$root/.github/workflows/adversarial-review.yml" "rejected review output excludes the review context" \
  'review-output/result\.json'
assert_in "$root/.github/workflows/adversarial-review.yml" "rejected review output keeps one-day retention" \
  'retention-days: 1'
assert_in "$root/.github/workflows/sync-ready-prs.yml" "branch synchronisation reports meaningful outcomes" \
  'Report branch synchronisation outcome'
assert_in "$root/.github/workflows/reconcile-review.yml" "recovery reports reconciliation and merge" \
  'stage: reconciliation'
assert_in "$here/../branch-sync/sync.py" "branch synchronisation exposes its outcome" \
  'out.write\(f"action='
assert_in "$here/../delivery-report/delivery-status.sh" "reporting without a PR is a no-op" \
  'issue-level reporting remains authoritative'
assert_not_in "$here/../delivery-report/report.py" "reporting never merges or dispatches work" \
  'gh pr merge|workflow.*dispatch'

# --- Agent working directory ----------------------------------------------------
assert_in "$workflow" "target checkout is the runner workspace root" \
  'path: \.$'
assert_in "$workflow" "agent step pins the working directory to the workspace" \
  'working-directory: \$\{\{ github.workspace \}\}'
assert_in "$workflow" "implement steps cd to GITHUB_WORKSPACE explicitly" \
  'cd "\$\{GITHUB_WORKSPACE\}"'
assert_in "$workflow" "automation checkout is removed before the agent runs" \
  'rm -rf "\$\{GITHUB_WORKSPACE\}/automation"'
assert_in "$workflow" "agent logs the resolved repository root" \
  'git rev-parse --show-toplevel'

# --- Credential isolation ------------------------------------------------------
[ "$(grep -c "persist-credentials: false" "$workflow")" -ge 3 ] &&
  ok "every checkout drops persisted credentials" ||
  ko "every checkout drops persisted credentials"
[ "$(grep -c 'ref: ${{ needs.prepare.outputs.work_head || needs.authorise.outputs.base_sha }}' "$workflow")" -eq 3 ] &&
  ok "implement/validate/publish check out the pinned work head" ||
  ko "implement/validate/publish check out the pinned work head"

os="$(step_range "Implement the task")"; o_start=${os%% *}; o_end=${os##* }
if sed -n "${o_start},${o_end}p" "$workflow" | grep -qE "GH_TOKEN|github\.token|GITHUB_TOKEN"; then
  ko "OpenCode step receives no GitHub token"
else
  ok "OpenCode step receives no GitHub token"
fi
if [ "$(grep -Ec "^[[:space:]]+OPENCODE_API_KEY: " "$workflow")" -eq 3 ] &&
   [ "$(grep -Ec "^[[:space:]]+OPENAI_API_KEY: " "$workflow")" -eq 3 ]; then
  ok "provider API keys appear only in agent, diagnosis-redaction and failure-diagnostics environments"
else
  ko "provider API keys appear only in agent, diagnosis-redaction and failure-diagnostics environments"
fi

# --- Trusted script ordering ---------------------------------------------------
ss="$(step_range "Verify and snapshot trusted automation")"; s_start=${ss%% *}; s_end=${ss##* }
ie="$(step_range "Implement the task")"; i_start=${ie%% *}
if [ "$s_start" -gt 0 ] && [ "$s_end" -le "$i_start" ]; then
  ok "trusted scripts snapshotted before the agent runs"
else
  ko "trusted scripts snapshotted before the agent runs"
fi
assert_in "$workflow" "capture receives the pinned checkpoint after agent success" \
  'RESUME_CHECKPOINT_SHA: \$\{\{ needs.prepare.outputs.checkpoint_head \}\}'
assert_in "$workflow" "export authorises unchanged checkpoint only after successful capture" \
  'RESUME_CHECKPOINT_SHA: \$\{\{ steps.capture.outcome == .success. && needs.prepare.outputs.checkpoint_head'
[ "$(grep -Fc "RESUME_CHECKPOINT_SHA: \${{ needs.implement.result == 'success' && needs.prepare.outputs.checkpoint_head || '' }}" "$workflow")" -eq 2 ] &&
  ok "fresh validation and publication receive checkpoint authority only on success" ||
  ko "fresh validation and publication receive checkpoint authority only on success"
assert_in "$workflow" "export runs from the trusted snapshot" \
  'bash "\$\{TRUSTED_SCRIPTS\}/export-changes.sh"'
assert_in "$workflow" "failed agent work is checkpointed from the trusted snapshot" \
  'bash "\$\{TRUSTED_SCRIPTS\}/checkpoint-on-failure.sh"'
assert_in "$workflow" "agent execution leaves recovery time" \
  "inputs.task_mode == 'implementation' && 305 \\|\\| 60"
assert_in "$workflow" "initial implementation job leaves time for final recovery" \
  "inputs.task_mode == 'implementation' && 335 \\|\\| 85"
assert_in "$workflow" "initial implementations use trusted continuation" \
  'bash "\$\{TRUSTED_SCRIPTS\}/run-implementation-with-retries.sh"'
assert_in "$here/run-implementation-with-retries.sh" "continuation has a maximum of five attempts" \
  'for attempt in 1 2 3 4 5; do'
assert_in "$here/run-implementation-with-retries.sh" "each attempt has an actual execution deadline" \
  'timeout --kill-after=10s 60m bash .*run-snapshot-agent.sh'
assert_in "$workflow" "checkpoint runs after a failed agent step" \
  "steps.agent.outcome == 'failure'"
assert_in "$workflow" "artifact upload also runs after a checkpoint" \
  "steps.checkpoint.outcome == 'success'"
assert_in "$workflow" "validation requires an uploaded artifact" \
  "needs.implement.outputs.artifact_ready == 'true'"
assert_in "$workflow" "publication requires fresh-runner validation" \
  "needs.validate.result == 'success'"
assert_in "$workflow" "interrupted implementations publish only as drafts" \
  "needs.implement.result != 'success' && 'true'"
assert_in "$workflow" "diagnostics redacted from the trusted snapshot" \
  'bash "\$\{TRUSTED_SCRIPTS\}/redact.sh"'
assert_in "$workflow" "validation runs from the trusted checkout" \
  "bash automation/scripts/opencode-ai-task/validate-changes.sh"

# --- Publication sequence -----------------------------------------------------
assert_in "$workflow" "publication runs the trusted publish script" \
  "bash automation/scripts/opencode-ai-task/publish-pr.sh"
assert_in "$workflow" "publication reads the validated artifact" \
  'ARTIFACT_DIR: \$\{\{ runner.temp \}\}/opencode-validated'
assert_not_in "$workflow" "publication step does not read artifact files from the work clone" \
  'cat issue-title.txt'
assert_in "$here/publish-pr.sh" "publication validates metadata before pushing" \
  "is missing from the validated artifact"
assert_in "$here/publish-pr.sh" "uncertain publication preserves the validated candidate" \
  "pending reconciliation"
assert_not_in "$here/publish-pr.sh" "uncertain PR creation cannot delete published work" \
  'publish-origin --delete'
assert_not_in "$here/publish-pr.sh" "publish script keeps no token in remote URLs" \
  "x-access-token:.*@github"

# --- Failure notification -----------------------------------------------------
assert_in "$workflow" "notification passes stage results via environment" \
  'IMPLEMENT_RESULT: \$\{\{ needs.implement.result \}\}'
if grep -qE '\$\{needs\.[a-z]+\.result\}' "$workflow"; then
  ko "no GitHub expressions interpolated into Bash (\${needs.*})"
else
  ok "no GitHub expressions interpolated into Bash (\${needs.*})"
fi
assert_in "$workflow" "notification marked continue-on-error" \
  "continue-on-error: true"
assert_in "$workflow" "notification script exists and is executable" \
  "notify-failure.sh"

# --- Redaction is fail closed -------------------------------------------------
assert_not_in "$workflow" "redaction failures are not suppressed" \
  'redact.sh" "\$\{DIAG\}" 2>/dev/null \|\| true'
assert_not_in "$workflow" "redaction failures are not suppressed (bare)" \
  '\|\| true$.*redact|redact.*\|\| true'
assert_in "$workflow" "diagnostics upload gated on successful redaction" \
  "steps.diagnostics.outcome == 'success'"
assert_in "$here/redact.sh" "redaction verifies its own output" \
  "verify_clean"
assert_in "$workflow" "diagnostics use a log tail, not raw agent logs" \
  "opencode-log-tail.txt"

# --- Diagnostic secret safety -------------------------------------------------
diag="$(step_range "Collect and redact failure diagnostics")"; d_start=${diag%% *}; d_end=${diag##* }
if [ "$d_start" -gt 0 ] && sed -n "${d_start},${d_end}p" "$workflow" | grep -q -- "OPENCODE_API_KEY:"; then
  ok "diagnostics step receives the API key for redaction"
else
  ko "diagnostics step receives the API key for redaction"
fi
if sed -n "${d_start},${d_end}p" "$workflow" | grep -qE 'diff\.patch|cp -f "\$\{SPEC_FILE\}"|cp -f "\$\{PR_SUMMARY_FILE\}"'; then
  ko "diagnostics are minimal (no raw diff, spec or summary uploads)"
else
  ok "diagnostics are minimal (no raw diff, spec or summary uploads)"
fi
assert_in "$workflow" "diagnostics include only file-name lists" \
  "changed-files.txt"

# --- Dedicated CI regression workflow ----------------------------------------
tests_wf="$root/.github/workflows/opencode-ai-task-tests.yml"
if [ -f "$tests_wf" ]; then
  ok "dedicated security regression workflow exists"
else
  ko "dedicated security regression workflow exists"
fi
if grep -q "pull_request:" "$tests_wf" && grep -q "^on:" "$tests_wf"; then
  ok "regression workflow triggers on pull requests"
else
  ko "regression workflow triggers on pull requests"
fi
assert_not_in "$tests_wf" "regression workflow runs on every pull request (no paths filter)" \
  "^    paths:"
assert_in "$tests_wf" "regression workflow runs every test file" \
  'test-\*\.sh'
assert_in "$tests_wf" "regression workflow fails on any test failure" \
  "exit 1"
assert_in "$tests_wf" "regression workflow has read-only permissions" \
  "contents: read"
assert_in "$tests_wf" "regression workflow drops persisted credentials" \
  "persist-credentials: false"

# --- Remediation diagnosis and bounded retries ---------------------------------
assert_in "$workflow" "no-change remediation is detected in the trusted workflow" \
  "Preserve a no-change remediation diagnosis"
assert_in "$workflow" "no-change diagnoses bypass patch export" \
  "steps.diagnosis.outputs.no_changes != 'true'"
assert_in "$workflow" "no-change diagnosis is delivered through a restricted artifact" \
  "opencode-remediation-diagnosis"
assert_in "$workflow" "no-change diagnosis stops further automatic attempts" \
  "Escalate no-change remediation with agent diagnosis"
assert_in "$workflow" "coding agents receive the out-of-scope reporting contract" \
  'central-ai-agent-out-of-scope'
assert_in "$workflow" "agent-reported findings are recorded by trusted orchestration" \
  'out-of-scope-report\.py'
assert_in "$workflow" "failed remediation status preserves the head SHA" \
  'HEAD_SHA="\$\{BASE_SHA\}"'
assert_in "$here/fetch-remediation-context.sh" "job logs permit ANSI styling without passing escape codes to the agent" \
  '--allow-escape-sequences'
assert_not_in "$here/fetch-remediation-context.sh" "central does not interpret consumer artifact formats" \
  'qa-browser-accessibility|error-context.md|Browser correctness and accessibility'
assert_in "$here/remediation-gate.sh" "legacy missing head markers use the episode origin for comparison" \
  'COMPARE_BASE='

# --- Artifact-only data flow ---------------------------------------------------
assert_in "$workflow" "implement uploads only the artifact directory" \
  'name: opencode-implementation'
assert_in "$workflow" "validate uploads only the validated artifact" \
  'name: opencode-validated'
assert_not_in "$workflow" "no job uploads repository or .git content" \
  "path: \\\$\{\{ github.workspace"
assert_in "$here/lib.sh" "artifact integrity manifest used" "SHA256SUMS"

# --- Hook and credential hygiene in publish -----------------------------------
assert_in "$here/publish-pr.sh" "publish disables hooks before authenticated ops" \
  'git -C "\$\{PUBLISH_WORK\}" config core.hooksPath'
assert_in "$here/publish-pr.sh" "publish supplies the token via GIT_ASKPASS" \
  'GIT_ASKPASS='
assert_not_in "$here/publish-pr.sh" "no token in remote URLs" \
  "x-access-token:.*@"
assert_in "$workflow" "publish revalidates before pushing" \
  "bash automation/scripts/opencode-ai-task/apply-validated.sh"
assert_in "$here/publish-pr.sh" "push uses an explicit branch refspec" \
  'git -C "\$\{PUBLISH_WORK\}" push --no-verify publish-origin "\$\{BRANCH\}:\$\{BRANCH\}"'
assert_in "$here/publish-pr.sh" "publish clears credential helpers" \
  'config credential.helper ""'

# --- Version pinning -----------------------------------------------------------
assert_in "$workflow" "OpenCode CLI version pinned" \
  "OPENCODE_CLI_VERSION: '2"
assert_in "$workflow" "workflow is reusable through workflow_call" \
  "workflow_call:"
assert_in "$workflow" "API key is an explicit reusable-workflow secret" \
  "OPENCODE_GO_API_KEY:"
assert_in "$workflow" "trusted scripts use the reusable workflow repository" \
  'repository: \$\{\{ job\.workflow_repository \}\}'
assert_in "$workflow" "trusted scripts use the reusable workflow commit" \
  'ref: \$\{\{ job\.workflow_sha \}\}'
assert_in "$workflow" "central and target checkouts are isolated" \
  "path: automation"
assert_in "$workflow" "target checkout has its own path" \
  "path: target"
assert_in "$workflow" "model selection runs from trusted scripts" \
  'TRUSTED_SCRIPTS\}/select-model.sh'
assert_in "$workflow" "selected model is always run at high effort" \
  '--model "\$\{MODEL\}#\$\{MODEL_VARIANT\}"'
assert_in "$workflow" "model selection resolves the linked issue's current labels" \
  'ISSUE_LABELS_FILE="\$\{ISSUE_LIVE_LABELS_FILE\}"'
assert_in "$workflow" "model labels are fetched through the trusted live-issue helper" \
  'live-issue-labels.sh'
assert_in "$workflow" "the frozen issue contract still supplies the requirements" \
  'ISSUE_SPEC_FILE'
assert_in "$here/../adversarial-review/review.py" "reviewer selection is separate from implementation" \
  'select-review-model\.sh'
assert_in "$here/../adversarial-review/review.py" "reviewer policy is centrally configured" \
  'config/review-models\.conf'
assert_in "$workflow" "Codex is explicitly provisioned as an optional secret" \
  'OPENAI_API_KEY:'
assert_in "$workflow" "model mapping is centrally owned" \
  'automation/config/models.conf'
assert_not_in "$workflow" "caller repository variables cannot select arbitrary models" \
  'vars\.OPENCODE_AI_TASK_MODEL'
assert_in "$workflow" "generic setup uses the caller workspace local action" \
  'uses: \./\.github/actions/setup-ai-task'

setup_range="$(step_range 'Set up consumer environment')"
implement_range="$(step_range 'Implement the task')"
setup_start=${setup_range%% *}
implement_start=${implement_range%% *}
if [ "${setup_start}" -gt 0 ] && [ "${setup_start}" -lt "${implement_start}" ]; then
  ok "optional consumer setup runs before OpenCode"
else
  ko "optional consumer setup runs before OpenCode"
fi
for privileged_job in validate publish; do
  privileged_range="$(job_block "${privileged_job}")"
  privileged_start=${privileged_range%% *}
  privileged_end=${privileged_range##* }
  if sed -n "${privileged_start},${privileged_end}p" "$workflow" | grep -q 'setup-ai-task'; then
    ko "${privileged_job} never executes consumer setup"
  else
    ok "${privileged_job} never executes consumer setup"
  fi
done
if grep -qiE 'rudiment|wasm32|trunk|cargo|toolchain_profile|npm ci|npm run build' \
  "$workflow" "$here/preflight.sh"; then
  ko "central production automation contains no consumer-specific toolchain or build logic"
else
  ok "central production automation contains no consumer-specific toolchain or build logic"
fi
assert_in "$root/SECURITY.md" "same-runner setup risk is documented" \
  'leave processes running'
assert_in "$root/SECURITY.md" "post-agent cache poisoning risk is documented" \
  'post-job saves of agent-modifiable paths'

# --- Never merge, never force, never deploy -----------------------------------
assert_not_in "$workflow" "no automatic merge" "gh pr merge"
assert_not_in "$workflow" "no marking PR ready for review" "gh pr ready"
assert_not_in "$workflow" "no admin bypass flags" --admin
assert_not_in "$workflow" "no unconstrained force pushes" "git push[^|]*--force([^ -]|[[:space:]])"
# Only the isolated checkpoint's create-only lease is permitted. An empty
# expected object means the ref must not exist, not that it may be overwritten.
# Keep the prohibition on all other force options, including PR branch pushes.
force_options="$(grep -E -- 'force-with-lease|git push[^|]*--force|--force([=[:space:]]|$)' "$here/publish-pr.sh" || true)"
if [ "$force_options" = '        --force-with-lease="$ref:" publish-origin "HEAD:$ref" ||' ]; then
  ok "only the isolated checkpoint create-only lease is permitted"
else
  ko "unexpected force-push option in publisher"
fi
assert_in "$here/publish-pr.sh" "checkpoint lease targets the isolated run-specific namespace" \
  '^    isolated="ai/checkpoint/pr-\$\{PR_NUMBER\}/\$\{TASK_MODE\}/\$\{GITHUB_RUN_ID\}-\$\{GITHUB_RUN_ATTEMPT\}"'
assert_in "$here/publish-pr.sh" "checkpoint lease and destination use the same isolated ref" \
  '^    ref="refs/heads/\$\{isolated\}"'
assert_in "$here/publish-pr.sh" "conflict publication retains both parents" \
  'commit-tree.*resolved_tree'
assert_in "$here/publish-pr.sh" "revision publication preserves ancestry" \
  'merge-base --is-ancestor'
assert_in "$here/publish-pr.sh" "revision mode updates without creating another PR" \
  'Revisions stop here: update the existing PR, never create another'
assert_in "$workflow" "revision mode requires App credentials" \
  'Revision mode requires GitHub App credentials'
assert_in "$workflow" "revision completion is recorded on the existing PR" \
  'Record completed revision on the pull request'
assert_in "$here/publish-pr.sh" "pull requests are drafts by default" "DRAFT_FLAG=\(--draft\)"
assert_in "$here/publish-pr.sh" "ready-for-review requires trusted handover" 'agent PRs must be drafts until trusted handover'
assert_in "$workflow" "draft input defaults to draft" "default: true"
assert_in "$workflow" "optional GitHub App publication token" "create-github-app-token"
assert_not_in "$workflow" "no pushes to the default branch" \
  'git push[^|]*"[[:space:]]*"?\$\{DEFAULT_BRANCH\}'
assert_in "$here/validate-changes.sh" \
  "validation refuses a task branch not matching the issue" \
  "does not match ai/issue"
assert_not_in "$workflow" "no deploy actions" "deploy-pages"


# Execute the actual recovery rejection block with a mocked reporter. This
# exercises the production shell rather than a separately modelled predicate.
(
  set -euo pipefail
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  mkdir -p "$tmp/automation/scripts/delivery-report"
  sed -n '/# An authorised checkpoint obligation is not an unsolicited event\./,/# Lifecycle: the agent is implementing this issue\./p' "$workflow" | sed '$d' >"$tmp/rejection.sh"
  grep -q 'Automatic implementation continuation rejected' "$tmp/rejection.sh" || exit 1
  cat >"$tmp/automation/scripts/delivery-report/delivery-status.sh" <<'MOCK'
#!/usr/bin/env bash
printf '%s|%s|%s|%s\n' "$*" "$PR_NUMBER" "$DELIVERY_REASON" "$DELIVERY_NEXT" >>"$REPORT_LOG"
exit "${MOCK_REPORT_EXIT:-0}"
MOCK
  cd "$tmp"
  export GITHUB_STEP_SUMMARY="$tmp/summary" REPORT_LOG="$tmp/report"
  export ISSUE_NUMBER=305 IMPL_PR_NUMBER=323 REASON='issue status requires owner attention' RUN_URL=https://example.invalid/run/123
  export TRUSTED_RESUME=true GATE_SENDER='github-actions[bot]' DRY_RUN=false PROCEED=false
  rc=0
  bash "$tmp/rejection.sh" >"$tmp/log" 2>&1 || rc=$?
  test "$rc" -eq 1 || exit 1
  grep -Fq '::error::Automatic implementation continuation rejected: issue status requires owner attention' "$tmp/log" || exit 1
  grep -Fq 'https://example.invalid/run/123' "$GITHUB_STEP_SUMMARY" || exit 1
  grep -Fq 'stage implementation blocked|323|Automatic continuation rejected:' "$REPORT_LOG" || exit 1
  # Reporting errors must never turn the rejected continuation green.
  rc=0
  MOCK_REPORT_EXIT=1 bash "$tmp/rejection.sh" >"$tmp/log" 2>&1 || rc=$?
  test "$rc" -eq 1 || exit 1
  : >"$REPORT_LOG"
  TRUSTED_RESUME=false bash "$tmp/rejection.sh" || exit 1
  GATE_SENDER=r0w4n bash "$tmp/rejection.sh" || exit 1
  DRY_RUN=true bash "$tmp/rejection.sh" || exit 1
  PROCEED=true bash "$tmp/rejection.sh" || exit 1
  test ! -s "$REPORT_LOG" || exit 1
) && ok "trusted denied continuation fails and reports; normal no-ops remain unchanged" ||
  ko "trusted denied continuation fails and reports; normal no-ops remain unchanged"

# --- Gate scripts executable ---------------------------------------------------
for s in authorise.sh authorise-revision.sh dedup-check.sh revision-gate.sh revision-status.sh checkpoint-on-failure.sh consumer-setup-actions.sh export-changes.sh validate-changes.sh apply-validated.sh redact.sh select-model.sh verify-trusted-checkout.sh implementation-lifecycle.sh; do
  if [ -x "$here/$s" ]; then ok "gate script executable: $s"; else ko "gate script executable: $s"; fi
done

# --- Central model-variable credential and task-mode wiring -------------------
job_has() { # $1 job, $2 scenario, $3 pattern
  local block start end contents
  block="$(job_block "$1")"
  start="${block%% *}"
  end="${block##* }"
  contents="$(sed -n "${start},${end}p" "$workflow")"
  if [ "$start" -gt 0 ] && grep -E -- "$3" <<<"$contents" >/dev/null; then
    ok "$2"
  else
    ko "$2"
  fi
}
job_has authorise "authorise reads Central variables with the trusted helper" \
  'id: central-vars'
job_has authorise "implementation selection consumes the authorise model output" \
  'CENTRAL_AI_MODEL:.*steps.central-vars.outputs.central_model'
step_has() { # $1 step, $2 scenario, $3 pattern
  local range start end contents
  range="$(step_range "$1")"
  start="${range%% *}"
  end="${range##* }"
  contents="$(sed -n "${start},${end}p" "$workflow")"
  if [ "$start" -gt 0 ] && grep -E -- "$3" <<<"$contents" >/dev/null; then
    ok "$2"
  else
    ko "$2"
  fi
}
step_has "Read Central model variables" "model-variable reader accepts existing publication credentials" \
  'APP_PRIVATE_KEY: \$\{\{ secrets\.APP_PRIVATE_KEY \}\}'
step_has "Read Central model variables" "model-variable reader supports dedicated Central credentials" \
  'CENTRAL_MODEL_APP_PRIVATE_KEY: \$\{\{ secrets\.CENTRAL_MODEL_APP_PRIVATE_KEY \}\}'
job_has implement "revision/remediation reads Central variables in its own job" \
  'id: central-vars'
job_has implement "revision/remediation selection consumes its job-local model output" \
  'CENTRAL_AI_MODEL:.*steps.central-vars.outputs.central_model'
prepare_block="$(job_block prepare)"
prepare_start="${prepare_block%% *}"
prepare_end="${prepare_block##* }"
if sed -n "${prepare_start},${prepare_end}p" "$workflow" | grep -q 'central-vars-token'; then
  ko "prepare does not mint an unused Central-variable token"
else
  ok "prepare does not mint an unused Central-variable token"
fi
assert_in "$root/scripts/opencode-ai-task/read-central-model-variables.py" \
  "Central variable token requests only Variables read" \
  '"permissions": \{"actions_variables": "read"\}'
assert_not_in "$workflow" "no broad central-vars create-github-app-token mint remains" \
  'id: central-vars-token'
review_workflow="$root/.github/workflows/adversarial-review.yml"
assert_in "$review_workflow" "reviewer workflow reads Central variables through the trusted helper" \
  'run: python3 -I automation/scripts/opencode-ai-task/read-central-model-variables.py'
assert_in "$review_workflow" "reviewer selection receives the Central reviewer variable output" \
  'CENTRAL_AI_REVIEW_MODEL: \$\{\{ steps\.central-vars\.outputs\.central_review_model \}\}'
assert_in "$root/.github/workflows/central-ai-review.yml" \
  "Central advisory review passes optional App credentials" \
  'APP_PRIVATE_KEY: \$\{\{ secrets\.APP_PRIVATE_KEY \}\}'
assert_in "$root/examples/adversarial-review.yml" \
  "consumer review example exposes the Central App secret mapping" \
  'CENTRAL_MODEL_APP_PRIVATE_KEY'

echo
echo "Results: $pass passed, $fail failed"

[ "$fail" -eq 0 ]

