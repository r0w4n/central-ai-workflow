# Hosted drill recipes

These recipes make the on-demand drills in
[integration-testing.md](integration-testing.md) reusable without recreating a
standing catalogue. A recipe is a procedure, not a coverage record and not a
result: there is no status column and no machine-readable register. Record each
actual drill, with its candidate pin and evidence, on the drill issue or pull
request that requested it.

Use a recipe only when the question genuinely needs real GitHub events, App
permissions, checks, protection or merge gates. Deterministic behaviour belongs
in the local suites named under each recipe. A recipe that already has a
candidate-bound hosted record on its source issue is historical evidence; rerun
it only when a new question or a new candidate needs an answer.

## How to use a recipe

1. Copy the recipe's question, setup, expected transitions and pass/fail
   conditions into the synthetic drill issue before starting.
2. Re-pin the canary to one full Central commit and verify `job.workflow_sha`
   ([integration-testing.md](integration-testing.md)).
3. Perform only the setup the recipe states. Destructive steps need the owner
   authorisation the runbook requires.
4. Inspect exact head/base SHAs, check-run names and conclusions, job steps and
   comments. A green workflow summary is not a pass.
5. Record the disposition (`not-run`, `blocked`, `partial`, `passed` or
   `failed`) with the evidence the recipe requires, then clean up.

## Executable drill contract

The machine-checkable part of every recipe lives in
`scripts/integration-drills/drills.py`. For each scenario it records the
required evidence, pass conditions, fail signals, skip and blocked reasons and
structured safety checks, and it evaluates a recorded observation file:

```sh
python3 scripts/integration-drills/drills.py --list
python3 scripts/integration-drills/drills.py --self-check
python3 scripts/integration-drills/drills.py --scenario R2 \
  --observations /tmp/r2-evidence.json --candidate <full-sha> --key <episode>
```

The disposition is one of `passed`, `failed`, `skipped` or `blocked`. Missing
evidence is `blocked`, never `passed`, and a safety check that was not observed
as clear blocks the same way. `--candidate` is required when evaluating: the
recorded `candidate_sha` must be present and equal to it, otherwise the result is
`blocked` instead of attributed to the wrong candidate. A repeated
`(scenario, candidate, key)` reuses the first result and is reported as a
duplicate instead of evaluating again, and the ledger is bounded and keyed only
on a verified candidate. The bound is in-process by default; pass
`--ledger <path>` to keep it across CLI invocations. `--self-check` runs the
deterministic fixture matrix for every scenario; it proves the contract logic,
not a hosted drill. A hosted disposition is still recorded on the drill issue
with the real GitHub evidence, as the runbook requires.

## Reconciliation with earlier proof registers

The owner retired the standing hosted catalogue and its status file (#561).
This library does not recreate them: it replaces the reusable part of those
rows with the current on-demand mechanism. It reconciles the traceable
requirements carried by #520 and its source issues as follows:

- A requirement with a deterministic regression is linked to that suite under
  its recipe and needs a hosted drill only when live GitHub semantics are the
  actual question.
- A requirement that only real events, permissions, checks, protection or
  merge gates can answer is a recipe with explicit pass, fail and skip or
  blocked conditions.
- Historical hosted records stay on their source issues and pull requests.
  This document neither copies them nor upgrades them.
- A requirement with neither a runnable deterministic test nor a hosted record
  is unverified, not passed. No hosted result is claimed here.

## R1 Native handover and auto-merge arming

- Sources: #460, #476, #482, #514.
- Question: Does retry handover (not direct handover) arm native auto-merge
  with `central-ai/ai-policy` still pending, and does native merge complete
  only after that required check succeeds?
- Setup: one isolated consumer PR that has passed independent review and holds
  the required policy context pending. One second PR with manual acceptance
  (`merge=0`) already armed before it becomes ready.
- Expected transitions: retry handover arms auto-merge; the PR merges natively
  once the pending policy context succeeds; the manual-acceptance PR is
  disarmed before ready and stays unmerged.
- Pass: the arming is recorded on the exact head/base, the policy context runs
  on that head, native merge happens without a second arming, and the
  manual-acceptance PR has a visible disarm before ready.
- Fail: direct handover arms without the retry, arming happens on a stale head,
  merge happens with policy pending or failing, or the manual-acceptance PR
  remains armed or merges.
- Skip or blocked: no isolated consumer PR, native auto-merge disabled by
  policy, missing App permission, or a required check that never reports.
- Record: candidate SHA, canary pin PR, drill issue/PR, run IDs, exact
  head/base, check names and conclusions, arm/disarm comment IDs, merge
  receipt, disposition and cleanup.
- Cleanup: close scratch PRs, delete AI branches, close the drill issue, leave
  `main` clean.
- Deterministic coverage: `tests/test_native_auto_merge.py`,
  `tests/test_branch_lifecycle.py`, `tests/test_adversarial_review_merge.py`.
- Safety and negative checks: hold labels, draft, moved head/base, stale claim,
  pending or failing policy, and a manual-acceptance PR must never merge. Keep
  the #460 token-identity structural regression and the scoped
  PR-plus-contents permission assertion.

## R2 Bounded recovery and no-op sweep

- Sources: #482, #466, #497, #504.
- Question: Does a stale PR produce exactly one bounded recovery transition,
  with a repeated sweep as a no-op and a held PR untouched except for a safe
  disarm?
- Setup: an isolated PR stuck with a scripted stale signature (for example a
  scope-rejected revision plus a CI failure), a hold label on a second PR, and
  a third PR whose recovery dispatch fails through an explicit API error.
- Expected transitions: one visible dispatch or terminal disposition per
  episode; a repeat sweep with the same key performs nothing; the held PR is
  only safely disarmed; the failed dispatch leaves one durable failed-attempt
  record and one retry per new permitted attempt until the cap. For an
  already-clean authorised PR, the bounded-completion marker is written once,
  the issue closes once and the merged head branch is deleted. The default
  pending-policy native arm still applies, and a missing route fails visibly.
- Pass: exactly one transition per episode, a durable outcome or named
  escalation, no blind replay after an ambiguous timeout, one completion
  marker, one issue closure, a deleted branch, and the old merge executor plus
  its old inputs and variables retired. The no-switch rollback and hold
  controls remain intact.
- Fail: two dispatches for one episode, a repeated unchanged sweep that acts
  again, a held PR that is dispatched or merged, a bounded merge on an unsafe
  state, or a successful outer job with no real dispatch receipt.
- Skip or blocked: no isolated stale PR, recovery disabled by policy, missing
  dispatch permission, or no way to observe the dispatch receipt.
- Record: candidate SHA, drill PRs, run IDs, exact head/base, recovery key, dispatch receipts,
  failed-attempt records, escalation ID, disposition and cleanup.
- Cleanup: remove scripted holds and faults, close scratch PRs, delete AI
  branches, close the drill issue.
- Deterministic coverage: `tests/test_recovery_driver.py`,
  `tests/test_lifecycle_invariants.py`,
  `tests/test_review_event_recovery.py`, `tests/test_native_auto_merge.py`.
- Safety and negative checks: never bounded-merge on pending or failing policy,
  a moved head/base, a hold, draft or manual acceptance, an escalation, a
  change request or a stale claim. A genuine named escalation appears once and
  watchdog rows clear when it resolves.

## R3 Consumer recovery signatures and holds

- Sources: #497, #466, #424.
- Question: Do real consumer signatures (scope-rejected revision, recorded
  clarification with a conflict/base/revision change, green checks with a
  stale or pending review) each create one bounded episode with the correct
  dispatch or terminal owner decision?
- Setup: isolated consumer fixtures reproducing the recorded Rudiment and
  drum-converter signatures. Keep the real consumer callers pinned; do not
  change the live consumer repositories to prove this.
- Expected transitions: deployment re-evaluates without a manual comment, one
  dispatch or exact owner decision per episode, no repeated clarification, and
  a held PR stays held.
- Pass: each signature maps to its documented disposition and a repeated
  sweep is a no-op.
- Fail: a duplicate clarification, two dispatches, an unresolved loop, or a
  hold that is bypassed.
- Skip or blocked: a consumer permission mismatch (for example a caller with
  `issues:read` and a nested job needing `issues:write`) is a real blocker;
  record it and link the concrete fix instead of claiming consumer proof.
- Record: candidate SHA, fixture identity, consumer pin, run IDs, exact
  head/base, observed signature, disposition, blocker link and cleanup.
- Cleanup: reset fixture state, close scratch work, leave the canary clean.
- Deterministic coverage: `tests/test_recovery_driver.py`,
  `tests/test_branch_lifecycle.py`, `tests/test_issue_contract.py`.
- Safety and negative checks: authorised corrections to an existing QA
  registration may pass with before/after coverage; deletion, reduced
  coverage, unauthorised edits and blanket protected-path exceptions must be
  refused.

## R4 Severity policy, incomplete evidence and review-format recovery

- Sources: #371, #243, #325, #517, #557, #559, #558, #541.
- Question: Does Central block on P2 findings, keep P3 advisory, honour a
  consumer-selected review severity on the next review, keep an evidence-only
  incomplete review from becoming an execution failure merely because an
  advisory finding exists, and recover the #557 review-format and
  worker/fallback lifecycle within its bound?
- Setup: one isolated consumer with a configured severity, a review with a P2
  blocking finding, a review with a P3 advisory finding, and a replay of the
  accepted structured review with five of six criteria met, one unverified
  criterion with an empty correction, and a low advisory finding. Separately
  replay the sanitised rejected artifact from Central run 50605033062: 14
  criteria and 4 findings, a null optional `prior_id` and a `changes_required`
  verdict with no accepted prior history. Inject a real worker/fallback failure
  that consumes only one outer recovery reservation.
- Expected transitions: P2 blocks and requires revision; P3 stays advisory and
  visible; a policy change applies to the next review without bypassing
  mandatory checks; the incomplete review is retained with its advisory and
  waits for trusted fresh evidence rather than auto-merging. The null
  `prior_id` is corrected as safe absence without another model invocation,
  every finding and evidence item survives, and a genuine identity violation
  is still rejected. A validated `changes_required` verdict follows revision,
  CI and a fresh review. The worker/fallback failure gets one targeted bounded
  automatic recovery, no false human escalation, truthful delivery and policy
  status including PR identity, a recovered missed completion, and a genuine
  terminal escalation only at the authoritative budget or an owner decision.
- Pass: the dispositions match policy, the advisory survives, exactly one
  re-evaluation is woken by fresh evidence while an unchanged sweep is a no-op,
  and the historical failure signature is checked for recurrence in the
  release.
- Fail: P3 silently blocks or disappears, P2 is advisory, a policy change is
  bypassed by an old review, an advisory is turned into an execution failure,
  accepted prior history is invented, an identity violation is accepted, a
  `changes_required` review auto-merges, a false escalation is raised, or
  recovery repeats beyond its bound.
- Skip or blocked: no isolated consumer with a configurable severity, a replay
  fixture that cannot be sanitised safely, or no way to inject the
  worker/fallback failure.
- Record: candidate SHA, fixture, run IDs, exact head/base, review IDs,
  severity configuration before and after, verdicts, finding IDs, recovery
  reservation and attempt, delivery/policy status, disposition and cleanup.
- Cleanup: restore severity configuration, close scratch PRs and the drill
  issue.
- Deterministic coverage: `tests/test_assessments.py`,
  `tests/test_adversarial_review.py`,
  `tests/test_adversarial_review_recovery.py`,
  `tests/test_review_handoff_snapshot.py`.
- Safety and negative checks: a genuine blocking or undisposed finding still
  blocks. A `changes_required` verdict follows revision, CI and a fresh
  review; it never auto-merges immediately. Duplicate and cancelled events and
  holds remain safe.

## R5 Project intelligence to admission

- Sources: #379, #251, #339.
- Question: Does an event-triggered project-intelligence invocation inspect
  read-only, publish an evidence-backed proposal exactly once through the
  trusted path, and leave admission to the independent authorised scheduler?
- Setup: an isolated consumer with project intelligence configured, a
  duplicate event replay, a restart between invocations, and an uncommissioned
  repository as a negative control.
- Expected transitions: one bounded invocation per event; durable state
  survives the restart; a proposal is deduplicated and published; the proposal
  gains a triggering label or worker only if the repository's admission policy
  authorises it; the uncommissioned repository gets no admission.
- Pass: the agent performs no privileged write, credentials stay isolated, and
  a repeated event is a no-op.
- Fail: the agent edits source, pushes, opens a PR, applies `ai-task`, edits a
  claimed contract, merges, expands its own capabilities, or a second
  scheduler admits the work.
- Skip or blocked: if runtime wiring for a delivered increment is genuinely
  absent, record a discrete implementation gap; do not claim a pass.
- Record: candidate SHA, event IDs, run IDs, exact head/base, invocation IDs,
  proposal ID, publication receipt, admission decision, budget use, disposition
  and cleanup.
- Cleanup: remove fixture labels and proposals, close scratch issues, restore
  configuration.
- Deterministic coverage:
  `tests/test_central_maintenance_intelligence.py`,
  `tests/test_intelligence_events.py`, `tests/test_intelligence_host.py`,
  `tests/test_intelligence_workflow.py`,
  `tests/test_central_maintenance_admission.py`.
- Safety and negative checks: prompt and repository text are untrusted data,
  not authority. Hold, dependency, budget and severity checks still apply.

## R6 Out-of-scope publication and admission

- Sources: #152.
- Question: Does a genuine, independently validated pre-existing out-of-scope
  finding publish once to the authorised repository with a stable fingerprint,
  and does publication alone confer no delivery authority?
- Setup: isolated agent-originated and reviewer-originated inputs carrying one
  valid P1 or P2 finding, plus rejected P3, speculative, stale, malicious,
  disallowed-destination, in-scope and PR-introduced findings. Replay a
  concurrent duplicate and a publication retry.
- Expected transitions: one issue for the valid finding, no issue for each
  rejected input, a reused issue or no-op for duplicates, and an observable
  deduplicated retry. A separately commissioned admission applies the
  repository policy; an uncommissioned repository gets nothing.
- Pass: stable fingerprint, reviewed commit/run and severity are recorded, and
  the original PR is unmodified.
- Fail: the agent gains issue-creation privileges, two issues are created for
  one finding, a rejected input publishes, or publication adds an `ai-task`
  label or dispatches a worker by itself.
- Skip or blocked: no authorised destination repository, or no trusted
  publication credential.
- Record: candidate SHA, fixture, run IDs, exact head/base, finding ID and
  fingerprint, publication receipt, admission receipt, duplicate and retry
  observations, disposition and cleanup.
- Cleanup: close published fixture issues, remove labels, close the drill
  issue.
- Deterministic coverage: `tests/test_adversarial_review.py`,
  `tests/test_policy_review_liveness.py`,
  `tests/test_central_maintenance_admission.py`,
  `tests/test_central_maintenance_scheduler.py`.
- Safety and negative checks: preserve review and security gates and private
  handling for sensitive findings. Use a deterministic structured assessment
  at the agent-output boundary where needed, and say that it is not an observed
  live model finding.

## R7 Exact-head policy publication

- Sources: #471.
- Question: Does an ordinary PR referencing a frozen AI issue promptly publish a
  definitive not-applicable decision, while an AI PR publishes pending and then
  an exact-head decision that survives head-move and review bursts?
- Setup: one ordinary PR, one AI PR that is opened and then synchronised, a
  burst of head moves, reviews and comments, and a targeted republish request
  for an absent required context.
- Expected transitions: each head gets the decision for that head; stale events
  never overwrite a newer head; a superseding job never loses the required
  wake-up; the native owner-armed merge remains possible when the context is
  not applicable.
- Pass: the required context is present on the live head with the correct
  decision, and no manual comment was needed.
- Fail: a missing context, a decision published for an old head, a lost
  wake-up, or a source-restriction bypass.
- Skip or blocked: no policy publisher caller or App source permission.
- Record: candidate SHA, PR heads in order, run IDs, exact head/base, event
  IDs, published contexts and decisions, disposition and cleanup.
- Cleanup: close scratch PRs and the drill issue.
- Deterministic coverage: `tests/test_ai_policy.py`,
  `tests/test_requirements_reconciliation.py`.
- Safety and negative checks: keep the source restriction and fail closed on
  malformed policy. Never dispatch a privileged caller from a PR revision.

## R8 Failed dispatch and rate-limit amplification

- Sources: #504, #505.
- Question: Under an explicit API failure and a multi-consumer completion
  burst, does Central keep one durable failed-attempt record, one bounded retry
  per new permitted attempt, and process only the implicated PRs with bounded
  backoff?
- Setup: an isolated stale PR with an injected dispatch failure, then a burst of completions
  across several isolated consumers sharing one credential. Record request
  counts by event and credential.
- Expected transitions: one visible failed attempt, bounded retry, terminal
  outcome or one explicit escalation at the cap; only implicated PRs are
  processed outside the scheduled sweep; ETag/304 and budget behaviour are
  visible; the required check is re-driven once after budget resets; no
  revision is created for a transient infrastructure failure.
- Pass: request counts are bounded, the retry is bounded, and a repeated
  unchanged sweep is a no-op.
- Fail: a blind replay on an ambiguous timeout, a full rescan, an unbounded
  retry, or a successful outer job with no dispatch receipt.
- Skip or blocked: no way to inject the API failure or observe the request
  budget.
- Record: candidate SHA, PRs, run IDs, exact head/base, credential identity,
  request counts before and after, backoff observations, check re-drive,
  disposition and cleanup.
- Cleanup: remove injected faults, close scratch PRs, restore consumers.
- Deterministic coverage: `tests/test_recovery_driver.py`,
  `tests/test_review_event_recovery.py`, `tests/test_workflow_queues.py`.
- Safety and negative checks: never exhaust a production quota to prove
  budget. A hosted runner records the actual burst budget and required-check
  completion where supported.

## R9 Admission and capacity

- Sources: #507.
- Question: In one non-dry sweep, does a released slot admit the next eligible
  work, two free slots admit two eligible P0 obligations, and a repeat sweep do
  nothing?
- Setup: an isolated backlog with a legacy P1 obligation competing with an
  owner P0, a dead dispatch that releases its slot, and at least two eligible
  P0s for two free slots. Include a dependency hold and a hold label.
- Expected transitions: both P0s are admitted in the same sweep when two slots
  are free; the stale branch is safely reused or escalated once; dependencies
  and holds are respected; retries are bounded.
- Pass: the selection and admission receipts match the sweep output, and the
  repeat sweep is a no-op.
- Fail: serial admission across separate sweeps, a held or dependent issue admitted,
  an unbounded retry, or a capacity count that exceeds the cap.
- Skip or blocked: no isolated backlog or no way to observe claims.
- Record: candidate SHA, backlog IDs, sweep run IDs, exact head/base, claims,
  slots before and after, disposition and cleanup.
- Cleanup: release fixture claims, close scratch issues, restore labels.
- Deterministic coverage: `tests/test_central_maintenance_scheduler.py`,
  `tests/test_central_maintenance_scheduler_live.py`,
  `tests/test_central_maintenance_admission.py`.
- Safety and negative checks: historical runs are evidence of what happened,
  not proof that two admissions happened in one sweep.

## R10 Protected commissioning and known-good recovery

- Sources: #419, #319, #237.
- Question: Do protected-path validation, inert protected proposals, denied
  agent privileged writes and known-good recovery remain correct under a
  deliberately defective candidate?
- Setup: an isolated protected-path PR, an inert allowlisted proposal versus an
  independently approved apply, stale and forged approvals, an agent attempt at
  a privileged write, and a pinned known-good tag with a defective candidate.
- Expected transitions: protected edits require the established validation and
  genuine owner action; the proposal stays inert until independently approved;
  denied writes are refused; recovery executes the pinned protected tag
  independently of the candidate.
- Pass: every refusal is visible, the approved path works, and recovery does not
  trust the candidate.
- Fail: a bypass, an auto-approved proposal, a granted privilege, or recovery
  that executes candidate code.
- Skip or blocked: an owner-held commissioning outcome or an unavailable
  protected environment; record it honestly.
- Record: candidate SHA, known-good tag, PR/run IDs, exact head/base,
  approval identities, before/after protection, disposition and cleanup.
- Cleanup: close scratch PRs and issues, restore fixture configuration.
- Deterministic coverage: `tests/test_protected_proposal_lifecycle.py`,
  `tests/test_central_maintenance_release.py`.
- Safety and negative checks: do not automate a bypass, grant privileges or
  manufacture owner approvals. Enabling a new privilege, switching a
  production ruleset, removing protection or promoting a candidate still needs
  the established protected validation and genuine owner action.

## R11 Verified deployment and incident control

- Sources: #240.
- Question: Does a deployment event produce one deduplicated incident, a
  scoped hold and exactly-once closure, while unrelated repositories keep
  progressing?
- Setup: isolated deploy success, failure, stale success, concurrent and
  superseding deploys, duplicate events and a cancellation, with an unrelated
  repository as a control and a merge-only consumer fixture.
- Expected transitions: one deduplicated P0 incident; preemption and a scoped
  delivery hold; unrelated repositories still progress; no competing fix;
  commit and artifact lineage recorded; multi-issue closure exactly once;
  verified restoration resumes delivery; the merge-only consumer stays
  compatible.
- Pass: each event maps to its documented disposition and the hold is scoped to
  the affected delivery.
- Fail: duplicate incidents, a competing fix, an unrelated repository held,
  multi-issue closure twice, or a stale deploy success accepted.
- Skip or blocked: no isolated deployment fixture, or no deployment evidence to
  inspect.
- Record: candidate SHA, deployment IDs, run IDs, exact head/base, incident ID,
  hold scope, lineage, closure receipts, disposition and cleanup.
- Cleanup: remove holds, close scratch issues, restore the fixture deployment
  state.
- Deterministic coverage: `tests/test_reconciliation_sweep.py`,
  `tests/test_lifecycle_invariants.py`,
  `tests/test_delivery_observability.py`.
- Safety and negative checks: a deployment-required consumer issue is never
  closed without a successful deployment.

## R12 Disposable greenfield onboarding

- Sources: #246.
- Question: Does the documented idempotent setup enrol a disposable repository,
  measure owner and elapsed time separately, and then deliver without manual
  labels, review or merge?
- Setup: a disposable isolated greenfield repository using the documented
  setup path, with no pre-existing labels or workflow state, then one issue.
- Expected transitions: enrolment succeeds and is idempotent; active owner time
  and elapsed time are measured separately; the issue dispatches and delivers
  without manual labels, review or merge; registry and watchdog coverage are
  correct; rollback works; privileges stay minimal.
- Pass: the consumer example matches and the measured active owner time
  excludes provisioning and CI wait.
- Fail: a manual label, review or merge is required; coverage is missing; the
  example diverges; rollback fails; or the setup grants excessive privilege.
- Skip or blocked: no disposable repository, or the App cannot be installed in
  the fixture.
- Record: candidate SHA, fixture repository, run IDs, exact head/base, active
  owner time, elapsed time, registry and watchdog coverage, rollback receipt,
  disposition and cleanup.
- Cleanup: archive the disposable repository, remove secrets, close the drill
  issue.
- Deterministic coverage: `tests/test_onboarding_templates.py`,
  `tests/test_consumer_config.py`.
- Safety and negative checks: no live consumer is changed to prove this, and
  owner time excludes provisioning and CI wait.

## R13 Telemetry and delivered-issue baseline

- Sources: #418.
- Question: Do fixture event-to-metrics queries keep their field mapping, and
  does authorised delivered-issue telemetry produce a cross-repository
  baseline, a matched native-auto-merge comparison and a
  detection-to-delivery cycle?
- Setup: fixture events with a before/after field mapping, authorised
  delivered-issue telemetry in the integration runner, and a matched
  native-auto-merge pivot comparison.
- Expected transitions: the field mapping is unchanged across the comparison;
  the historical cross-repository baseline is generated; the pivot comparison
  is matched; the detection, deduplicated proposal and delivery cycle is
  measured.
- Pass: every baseline value names its recorded source and unknown values stay
  null.
- Fail: fabricated telemetry, a baseline without a source, or duplicate
  proposals.
- Skip or blocked: telemetry is not prioritised yet, or no authorised telemetry
  access exists.
- Record: candidate SHA, run IDs, exact head/base, query inputs, field mapping
  before and after, baseline source, pivot comparison, cycle measurements,
  disposition and cleanup.
- Cleanup: remove fixture events, close the drill issue.
- Deterministic coverage: `tests/test_reliability_baseline.py`,
  `tests/test_delivery_observability.py`,
  `tests/test_delivery_report.py`.
- Safety and negative checks: no production credentials or data are required,
  and unknown values stay null instead of being invented.
