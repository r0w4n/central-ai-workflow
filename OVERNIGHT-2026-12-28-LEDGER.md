# Overnight ledger — 2026-12-28

Goal: a stalled delivery either heals itself or explains itself on the PR.

Worktree: `overnight-20261228` (branches per slice from `origin/main`).

## Slice 1 — Legibility (#691) — DONE (PR opened)

- `read-central-model-variables.py`: when no App credentials are supplied, it
  now emits `central_models_status=unavailable` and a visible
  `central_models_warning` naming the missing secrets and variables, plus an
  Actions warning. No silent fallback remains.
- `adversarial-review.yml` + `review.py`: the model-variable read status and
  warning flow to authorise and publication. Every finished review comment
  names the model that actually ran (including a fallback model) and prints
  the wiring warning when the variable read was skipped.
- `failure-evidence.py` + review/revision workflows: failed review and revision
  attempts record and publish typed failure evidence (model, outcome, exit
  reason/code, error events, stream completeness, step counts) instead of
  "no typed failure evidence". Recovery policy parses the typed line.
- `opencode-ai-task.yml`: the task authorise job fails loudly with the missing
  secret names when the variable read was skipped; revision failure comments
  include model and typed evidence.
- Tests run: `tests/test_central_model_variables.py`,
  `tests/test_failure_evidence.py`, `tests/test_adversarial_review.py`,
  `tests/test_adversarial_review_recovery.py`, `tests/test_policy_recovery.py`,
  `scripts/opencode-ai-task/test-revision.sh`,
  `scripts/opencode-ai-task/test-review-model-selection.sh`,
  `scripts/opencode-ai-task/test-workflow.sh` (all green); `bash -n` and
  `py_compile` green.
- Not verified: live hosted review/runtime behaviour (checkout tests only);
  consumer-side secret wiring is out of scope (#684).

## Slice 2 — Redrive (#681) — DONE (PR opened)

- `redrive.py`: one deterministic policy for `/ai redrive`, durable attempt
  ledger keyed by PR head/base (max 3), failure-history collection, explicit
  refusal of non-Central work, and idempotent re-recording of the same trigger.
- `/ai redrive` owner command routed through `feedback-classify.sh`,
  `authorise-revision.sh` and `revision-gate.sh`; edited comments, non-owners
  and arguments are refused; non-owned PRs get a public refusal.
- The owner redrive record carries bounded trusted failure history, and the
  revision spec includes it plus an explicit no-new-feedback continuation note.
- Failed revisions auto-redrive inside the trusted revision job, bounded at 3
  attempts, checkpointing between attempts and carrying typed failure evidence
  into the next attempt prompt. Exhaustion reports the reason on the PR.
- Tests run: `tests/test_redrive.py`, `tests/test_failure_evidence.py`,
  `scripts/opencode-ai-task/test-revision.sh`,
  `scripts/opencode-ai-task/test-workflow.sh` (all green); `bash -n`,
  `py_compile`, `git diff --check` green.
- Not verified: live hosted revision retry / `/ai redrive` runtime (checkout
  tests only).

## Slice 3 — Checkpoint validation and resume (#598, #616) — DONE (stacked PR)

- `checkpoint-on-failure.sh` now validates every interrupted checkpoint before
  it can be published or offered for resume: it rejects protected paths
  (`.github`, `.githooks`, `scripts/opencode-ai-task`, `scripts/delivery-report`),
  symlinks/submodules and unresolved conflict markers, and writes an explicit
  `Checkpoint validation: passed|failed` line. Validation failures post no
  resumable checkpoint summary.
- The revision failure status carries that validation line on the PR, and the
  recovery driver refuses to resume an invalid checkpoint (escalates
  `checkpoint-invalid`); validated failed revisions resume with
  `validated-checkpoint-resume` inside a three-attempt bound, then escalate
  `revision-exhausted` with the failure evidence on the PR.
- Tests: `tests/test_checkpoint_resume.py`, `test-checkpoint.sh`,
  `test_recovery_driver.py`.
- Not verified: live hosted checkpoint/resume cycle (checkout tests only).

## Slice 4 — Exhausted-chain handoff (#601) — DONE (stacked PR with slice 3)

- Automatic revision dispatch now writes the trusted durable recovery episode
  comment before dispatch and uses its immutable ID as an authenticated
  continuation handoff (`continuation_handoff_id`) and feedback record.
- The revision gate verifies that live comment (trusted bot, immutable,
  exact PR, `class=revision`, `outcome=dispatched`, exact head/base) before
  setting the auto-handoff verified flag; caller-supplied inputs alone never
  authorise a revision. Owner-driven revisions keep owner evidence.
- Workflow inputs forwarded through `central-ai-task.yml` -> `opencode-ai-task.yml`;
  `watchdog.driver_inputs` forwards and validates the numeric handoff IDs.
- Tests: `tests/test_checkpoint_resume.py`, `test_recovery_driver.py`,
  `test-workflow.sh`.
- Not verified: live `workflow_dispatch` continuation from the recovery sweep
  (static/checkout tests only).

## Slice 5 — Escalation model (#682) — DONE (stacked PR)

- `select-model.sh` accepts an explicit `ESCALATE_WORKHORSE=true` policy input:
  it validates `CENTRAL_AI_ESCALATION_MODEL` against the allowlist and selects
  it, or reports `escalation=unset` without silently changing the model.
- Revision redrive runs three bounded workhorse attempts, then one escalation
  attempt on `CENTRAL_AI_ESCALATION_MODEL` with the same checkpoint and failure
  history handoff. Provider credentials are re-prepared for the escalation model.
- When the variable is unset, the workflow warns and the failed-revision status
  on the PR states plainly that no escalation model was attempted because
  `CENTRAL_AI_ESCALATION_MODEL` is unset.
- Tests: `tests/test_escalation_model.py`, `test-model-selection.sh`,
  `test-workflow.sh`, `test-revision.sh`.
- Scope note: escalation is wired for revision/redrive paths; the implementation
  retry loop still uses the workhorse model.
- Not verified: live provider submission on the escalation model (checkout tests only).

## Slice 6 — Review-loop cost cap (#683) — DONE (stacked PR)

- The bounded review chain already capped rounds at three; this slice pins that
  contract with an explicit `MAX_REVIEW_ROUNDS = 3` constant used by
  `chain_decision`, plus regression tests for round-3 escalation, the single
  bounded chain in `bounded-review.yml`, and recovery-policy attempt caps.
- Tests: `tests/test_review_loop_cost_cap.py` (no behaviour change beyond the
  named constant; existing review/recovery suites still pass).
- Not verified: live multi-round review cost (checkout tests only).

## Slice 7 — Model-ID telemetry (#687) — DONE (stacked PR)

- `observe-events.py` now accepts `@`, `:` and `,` in model identifiers so
  provider-preset IDs such as `openrouter/@preset/central:free#high` and
  `openrouter/@preset/central,:free` are reported intact instead of `null`.
- `review.py` `MODEL_ID` accepts the same preset identifiers; unsafe values
  (spaces, control characters, punctuation outside the identifier alphabet)
  are still dropped.
- Tests: `tests/test_model_telemetry.py` (metrics preservation, unsafe drop,
  review MODEL_ID, diagnostic-session forwarding).
- Not verified: live provider submission telemetry (local fixtures only).

## Slice 8 — Spend guardrails (#685) — DONE (stacked PR, partial scope)

- New `spend-guard.py` reads trusted `CENTRAL_AGENT_METRICS` records and
  enforces a per-run reported-cost ceiling (default $5, overridable with
  `CENTRAL_RUN_COST_CEILING_USD`, invalid values fail closed) and a
  no-progress stop on two consecutive attempts with identical usage/tool
  telemetry. Missing cost telemetry reports `unknown`, never zero spend.
- Enforced in both retry loops: initial-implementation continuation
  (`run-implementation-with-retries.sh`) and revision redrive in
  `opencode-ai-task.yml`; the stop reason is recorded on the PR through
  `revision-status.sh` (`Spend guard: ...`).
- Tests: `tests/test_spend_guard.py`, `test-workflow.sh`, `test-revision.sh`,
  `test-checkpoint.sh`.
- Limitation: guard runs between attempts (not mid-attempt kill); telemetry
  with no reported cost stays `unknown` and does not block. Not verified live.

## Slice 9 — Link the workflow run from review placeholders — DONE (PR opened)

- `review.py` builds the workflow run URL from trusted GitHub environment
  values (`GITHUB_SERVER_URL`, `GITHUB_REPOSITORY`, `GITHUB_RUN_ID`) and
  validates each part. The URL appears in the "Independent AI review: in
  progress" placeholder body, in every status/verdict comment written by
  `finish()`, and in native manual-review verdict bodies (pass and
  changes-required), without duplicating an existing `Workflow run:` line.
- Tests run: `tests/test_review_run_link.py` (4 OK),
  `tests/test_adversarial_review.py` (OK); `py_compile` and `git diff --check`
  green.
- Base note: slices 9–11 are based on `origin/main` (`21ebf8a`, includes #690
  manual native review); the earlier slice 1–8 branch stack starts before
  #690, so this branch does not include those earlier slice commits.
- Not verified: live hosted review comment rendering on GitHub (local tests
  only); not merged.

## Slice 10 — Advisory review of stacked PRs — DONE (PR opened)

- `review.py` adds `manual_base_allowed()` used only by `check_manual_pr`
  (advisory/manual review): it accepts `APPROVED_BASE` or a base branch that
  is the head of another open PR in the same repository and base repo. The
  lookup is a head-filtered open-PR query and fails closed on invalid names
  or API errors.
- Owned delivery `check_pr` and auto-merge paths are unchanged and still
  require the exact `APPROVED_BASE`.
- Tests run: `tests/test_stacked_base.py` (5 OK — stacked-base accept,
  direct approved base, arbitrary base refusal, closed/foreign/self/other-ref
  refusal, owned `check_pr` refusal), `tests/test_review_run_link.py`,
  `tests/test_adversarial_review.py` (all OK); `py_compile` and
  `git diff --check` green.
- Not verified: live stacked-PR review against Rudiment PR #786 (local API
  fixtures only); not merged.

## Slice 11 — Reviewer approval for armed auto-merge (#694) — PARTIAL (PR opened)

Done in production review code:
- `native_review_event()` now returns `APPROVE` for a `pass` verdict at the
  exact reviewed head, `REQUEST_CHANGES` for `changes_required` (preserving
  inline diff-anchored threads), and `COMMENT` only for `incomplete`.
  `manual_review_record()` expects the matching GitHub states
  (`APPROVED` / `CHANGES_REQUESTED` / `COMMENTED`).
- Stale-head refusal remains before any native review POST; a moved head
  returns false and writes nothing.
- Fixed finding threads are resolved by the next passing review (existing
  planner, now covered by regression test); superseded bot change-requests
  are dismissed on pass.
- Exact `/ai review` on an owner-authored manual PR now routes to the
  advisory path at the current head: `central-ai-review.yml` excludes
  owner-authored PRs from the owned chain job and sends exact `/ai review`
  there to the advisory job; `assert_comment` accepts exact `/ai review` or
  `/ai review <full current head SHA>` for manual PRs, rejecting wrong SHAs.
- Tests run: `tests/test_manual_review_approval.py` (6 OK — approve-on-pass,
  request-changes-with-inline-thread-on-blocking, stale-head refusal,
  fixed-thread resolution, incomplete-not-approved, exact `/ai review`
  routing), `tests/test_adversarial_review.py` (96 OK),
  `tests/test_review_run_link.py`, `tests/test_stacked_base.py`,
  `tests/test_ai_policy.py`, `tests/test_central_maintenance.py`,
  `tests/test_policy_trigger_security.py`, `tests/test_policy_identity.py`,
  `tests/test_reconciliation_sweep.py` (all OK); `py_compile` and YAML parse
  green.

Not done (stopped per trust-boundary rule):
- Automatic re-review of a new head for a manual PR that opted into review.
  Event-driven push handling would require adding `pull_request_target` (or
  `pull_request`) to a trusted caller; the repository's trigger-security guard
  rejects any such trigger in workflows/examples/integration, and AGENTS.md
  records that public callers must not rely on `pull_request_target`. The
  attempted trigger/job change was removed rather than weakening the guard.
  A safe alternative would be a reconciliation-sweep dispatch, not attempted.

Not verified / not merged:
- Canary ruleset verification (bot APPROVE satisfying required review with
  dismiss-stale-approvals and conversation-resolution) was not run live; no
  hosted approval or auto-merge was observed. Code is tested locally only and
  is in an unmerged stacked PR.

## Peer-review fix pass — 2026-12-29

Addressed review findings on the existing slice branches and pushed the
follow-up commits plus forward merges. Focused tests passed after each slice.

- Slice 1 (#692): Central model-variable wiring is now required in the
  authorise job before any decision/model selection; removed the trailing
  zero-width concatenation from failure evidence.
- Slice 2 (#693): Redrive failure history reads only explicit Central status
  markers before model-text fences; exact `/ai redrive` is recognised by the
  recovery driver; the owner comes from `REQUIRED_AUTHOR`; stopped-early status
  reports actual agent attempts.
- Slice 3-4 (#695): Job C re-check receives `CONTINUATION_HANDOFF_ID`;
  checkpoint validation checks only newly introduced symlinks/submodules;
  legacy failed revisions without explicit passed validation escalate; ledger
  wording now names three failed revision dispatches.
- Slice 5 (#696): Escalation telemetry uses the selected escalation model;
  compatibility docs describe escalation; unset escalation status comes from
  the pre-agent task context so a timeout does not hide it.
- Slice 6 (#698): Strengthened round-cap tests; rounds above the cap are
  rejected by the decision function.
- Slice 7 (#697): Added shared `model_id.py` alphabet used by observer, failure
  evidence, review and compare reporting; tests cover both preset IDs in all
  consumers.
- Slice 8 (#699): Spend guard rejects nan/inf, callers fail closed on any
  non-0/3/4 exit, escalation and implementation continuation stop after a
  guard stop, stop reason reaches checkpoint/notify paths, and the metrics
  sink is read-only inside the agent sandbox.
- Slice 9 (#700): Run URLs accept Enterprise host:port/path safely; fenced
  model prose cannot suppress the trusted run link.
- Slice 10 (#701): Advisory stacked base requires the PR base repository to
  match the current repository; docs describe stacked bases.
- Slice 11 (#702): Docs describe native APPROVE/REQUEST_CHANGES/COMMENT and
  exact `/ai review`; legacy COMMENTED pass markers are upgraded to APPROVE;
  conflicting markers still fail closed.
- Operational observation for 11.2: `gh api
  repos/r0w4n/central-ai-workflow/actions/permissions/workflow` returned
  `can_approve_pull_request_reviews=false`; ruleset `Protect main - central
  workflow` has `required_approving_review_count=0`,
  `dismiss_stale_reviews_on_push=true`, and
  `required_review_thread_resolution=true`. No repository setting was changed.
  Hosted approval/auto-merge remains unverified; enable GitHub Actions PR
  approval in the consumer/central repository before relying on bot APPROVE.
