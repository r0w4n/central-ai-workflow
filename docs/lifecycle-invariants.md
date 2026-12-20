# Executable lifecycle invariants

This document is the authoritative, testable description of Central's delivery
lifecycle for the #221 obligation model. It does not introduce a new controller
or rewrite production as a state machine: it names the states and events that
already exist in the projection, states the entry/exit rules, ownership and the
safety/liveness properties, and maps each property to a production function and
a regression test.

The deterministic harness is
[`tests/test_lifecycle_invariants.py`](../tests/test_lifecycle_invariants.py).
It drives the real `liveness.audit` projection and the real
`watchdog.recovery_plan` / `watchdog.execute_recovery` / `watchdog.recover_live`
boundary against a fake GitHub boundary, virtual time and replayable faults
(lost, duplicate and out-of-order delivery, uncertain writes, restart, retry
exhaustion, stale identities, dependencies and a defective Central candidate).
Only the GitHub boundary is faked; the policy under test is never mocked.

Related contracts: [delivery-liveness.md](delivery-liveness.md) (the #221
invariant and obligation identities), [integration-testing.md](integration-testing.md)
(hosted evidence), [central-maintenance.md](central-maintenance.md) (#237
self-maintenance), [testing-strategy.md](testing-strategy.md) (check inventory).

## Scope

In scope: obligations derived from authoritative GitHub evidence
(`command`, `pr`, `ci`, `sync`, `issue`), their projection, intentional holds,
and bounded recovery. Out of scope: consumer application build/test/deploy
policy, live GitHub event delivery, and a claim of exhaustive proof.

## Lifecycle states

The states are `liveness.STATES`. `ACTIONABLE` is
`{unacknowledged, orphaned, stalled, escalated}`.

| State | Entry rule | Exit rule | Owner of next action |
| --- | --- | --- | --- |
| `completed` | PR closed/merged, command superseded, or terminal durable outcome (`completed`) | terminal; only a new obligation identity can appear | automation |
| `held` | Intentional hold: owner-converted draft, `ai-no-merge` label, human change request, manual acceptance, owner clarification, rejected command outcome, or an owner assignee on an `ai-task` issue | the hold is removed, or the work closes | owner |
| `in_flight` | An active run, recent meaningful progress, or a durable `acknowledged`/`recovered` outcome | progress ages past the idle threshold or a run concludes | automation |
| `waiting` | Inside a documented threshold or legitimate capacity wait | threshold expires | automation |
| `unacknowledged` | Owner command older than the acknowledgement threshold with no run or durable acknowledgement | a run or durable acknowledgement appears | automation, else owner |
| `orphaned` | Failed/skipped/cancelled/missing path with no active recovery or terminal outcome | recovery, a new run, or a terminal outcome | automation while eligible; owner otherwise |
| `stalled` | No meaningful progress within the idle threshold | progress, recovery, or escalation | automation |
| `escalated` | Surface threshold crossed or a durable escalation exists | owner decision or new progress | owner |
| `unknown` | Observation is incomplete or evidence is contradictory | a complete observation | reported, never health |

Precedence (from `liveness.project_command` and the surrounding projectors):
closed/merged -> superseded -> durable outcome -> intentional hold -> active run
-> ineligibility outcome -> failure without recovery -> unacknowledged -> idle
stall -> in flight. `pr`, `ci`, `sync` and `issue` rows follow the same spirit in
`project_ai_pr`, `project_checks`, `project_sync` and `project_issues`.

### Ownership

- Automation owns recovery and escalation while `owner="automation"`.
- Holds, vetoes, manual acceptance and clarification set `owner="owner"`.
- `escalated` always surfaces an owner decision; it is actionable by design and
  is never silently treated as healthy.
- An owner assignee on an `ai-task` issue is a hold and creates no obligation
  (`project_issues`); a bot assignee is not a hold.

## Events

Events are authoritative GitHub records, not webhook deliveries. Delivery may be
lost, duplicated or reordered; the projection reduces them by logical time.

| Event | Evidence | Production consumer |
| --- | --- | --- |
| owner command admitted | immutable comment id, body, author, timestamps | `owner_commands`, `project_command` |
| run started/concluded | run status, conclusion, head SHA, jobs | `relevant_runs`, `progress_time`, `project_command` |
| check started/concluded | exact-head check run | `project_checks` |
| base advanced / conflicted | base tip, mergeability | `project_sync` |
| PR opened/drafted/ready/merged | PR head, base, author, draft, merged | `project_ai_pr`, `project_command` |
| issue labelled/assigned/updated | issue state, labels, assignees | `project_issues` |
| durable outcome written | `central-ai-obligation-outcome` marker | `outcome_for`, `watchdog.existing_outcome` |
| escalation written | outcome `state=escalated` or legacy marker | `escalation_for` |
| hold applied/removed | labels, reviews, issue status, draft | `hold_reason` |
| recovery dispatched | workflow dispatch result | `watchdog.recover_live` |

## Invariants

Formal shorthand: for an admitted obligation `o` at observation `t`,
`S(o,t)` is its projected state, `A = ACTIONABLE`, and `E(o,t)` is the durable
outcome evidence in trusted comments.

### Safety (must hold for every observation, including partial ones)

| ID | Invariant | Production function | Regression |
| --- | --- | --- | --- |
| S1 | Obligation identities are unique and deterministic. | `liveness.discover` de-duplicates by id and sorts. | `test_delivery_liveness.ObligationDiscovery.test_duplicate_evidence_projects_one_obligation`; harness `test_safety_holds_for_every_delivery_order` |
| S2 | `S(o,t)=completed` implies terminal evidence (closed/merged, superseded, or terminal outcome). | `project_command`, `obligation(terminal=...)`, `TERMINAL_OUTCOMES` | harness `test_safety_holds_for_every_delivery_order` |
| S3 | A `held` obligation is never actionable. | `hold_reason`, `project_ai_pr`, `project_command` | `test_delivery_liveness.IntentionalHolds`, harness `test_hold_is_never_actionable` |
| S4 | An incomplete observation is never healthy; `unknown` is reported. | `liveness.audit`, `summary` | `test_delivery_liveness.DegradedObservations` |
| S5 | No admitted obligation silently disappears while its work is open and it was actionable; it must become non-actionable or terminal. | `discover`, `summary` | harness `test_safety_holds_for_every_delivery_order` |
| S6 | Every actionable obligation carries an explicit reason and next action. | `blocker`, `project_*` | harness `test_safety_holds_for_every_delivery_order` |
| S7 | Recovery writes at most the cap, never merges or pushes, and is idempotent per obligation. | `watchdog.recovery_plan`, `execute_recovery`, `existing_outcome`, `recover_live` | `test_delivery_liveness.Recovery`, harness `test_recovery_is_bounded_idempotent_and_explicit`, `test_uncertain_write_is_retried_without_duplication` |
| S8 | Untrusted comments can never suppress recovery or forge a terminal outcome. | `liveness.trusted`, `existing_outcome` | `test_delivery_liveness.RecoveryHardening.test_untrusted_outcome_cannot_suppress_recovery` |
| S9 | A repeated identical failure does not reset the progress clock. | `progress_time`, `run_signature` | `test_delivery_liveness.LifecycleStates.test_repeated_identical_failure_does_not_reset_the_progress_clock` |

### Conditional liveness (under the fairness assumptions below)

| ID | Invariant | Production function | Regression |
| --- | --- | --- | --- |
| L1 | Every admitted obligation eventually reaches `completed`, `held`, or an explicit `escalated` state (or is acknowledged in flight) within bounded thresholds. | `audit`, `summary`, thresholds | harness `test_reconstructed_228_livelock_escalates` |
| L2 | Bounded recovery makes every actionable obligation explicit: a durable outcome, a dispatch, or a non-actionable projection. | `recovery_plan`, `execute_recovery` | harness `test_recovery_is_bounded_idempotent_and_explicit` |
| L3 | Lost events converge once the transport redelivers them; duplicate delivery is a no-op. | `discover` (pure projection) | harness `test_lost_events_converge_under_eventual_redelivery`, `test_duplicate_delivery_changes_nothing`, `test_converged_projection_is_order_independent` |
| L4 | Recovery survives crash/restart and uncertain writes without duplicating side effects. | `existing_outcome`, `execute_recovery`, `recover_live` | harness `test_uncertain_write_is_retried_without_duplication`, `test_restart_after_uncertain_dispatch_does_not_repost` |

No invariant above is a claim of exhaustive proof. The harness explores a
finite event set and generated interleavings, not all GitHub histories.

## Fault-class coverage

The acceptance contract names the fault classes the harness must cover. This
table records the exact deterministic evidence for each and any intended
deferral with its owning follow-up. "Deferred" is a gap, not coverage.

| Fault class | Deterministic evidence | Hosted evidence |
| --- | --- | --- |
| lost events | `test_lost_events_converge_under_eventual_redelivery` | none for the current candidate |
| duplicate events | `test_duplicate_delivery_changes_nothing` | none for the current candidate |
| out-of-order events | all 120 permutations in `test_safety_holds_for_every_delivery_order`, `test_converged_projection_is_order_independent` | none for the current candidate |
| concurrency | the same generated interleavings (delivery orders) plus duplicate replay; no separate multi-process scheduler replay | none for the current candidate |
| crash / restart | `RecoveryRestart.test_restart_after_uncertain_dispatch_does_not_repost` replays a fresh `recover_live` process around the durable dispatch intent | none for the current candidate |
| uncertain writes | `test_uncertain_write_is_retried_without_duplication` | none for the current candidate |
| retry exhaustion | `RecoveryRestart.test_retry_exhaustion_escalates_visibly_instead_of_retrying` (one `escalated-no-admission` record, no new POST) and `test_repeated_exhaustion_does_not_duplicate_the_escalation` | none for the current candidate |
| stale identities | `StaleIdentities.test_stale_run_identity_cannot_reset_progress` | none for the current candidate |
| dependencies | `Dependencies.test_linked_pr_keeps_issue_in_flight_and_lost_dependency_is_visible` (linked implementation PR only; issue-to-issue `blocked-by` edges are not projected) | none for the current candidate |
| defective Central candidate | `DefectiveCentralCandidate.test_defective_candidate_run_escalates_instead_of_staying_in_flight` | none for the current candidate |
| deployment incidents | **deferred**: the release/deployment path is owned by #240 and the #237 hosted validation path; no deployment controller exists in this checkout | none |

## Fairness and availability assumptions

Liveness is conditional on:

1. Eventual redelivery of authoritative events (webhook retry or reconciliation).
2. Bounded retries and the documented recovery cap (`WRITE_CAP`, hard maximum 10).
3. GitHub API availability; partial reads degrade the report rather than
   producing a healthy empty backlog.
4. Authoritative timestamps and identities (comment id, head/base SHA) that
   delivery order cannot rewrite.
5. The scheduler itself being observed externally. A missed schedule cannot be
   detected by the same scheduler; the watchdog/observer heartbeat is checked
   independently and a scheduler-level outage remains an explicit residual gap.

If these assumptions fail, the correct outcome is a degraded or escalated
report, never a silent success.

## Production and test mapping

| Concern | Production | Deterministic regression |
| --- | --- | --- |
| obligation identity and discovery | `liveness.discover` | `tests/test_delivery_liveness.py` |
| command lifecycle, holds, outcomes | `project_command`, `hold_reason`, `outcome_for` | `tests/test_delivery_liveness.py`, harness |
| CI, sync and AI-PR projection | `project_checks`, `project_sync`, `project_ai_pr`, `project_issues` | `tests/test_delivery_liveness.py` |
| summary and degraded health | `summary`, `audit` | `tests/test_delivery_liveness.py` |
| bounded recovery writes | `watchdog.recovery_plan`, `execute_recovery`, `recover_live` | `tests/test_delivery_liveness.py`, harness |
| recovery driver classification, episodes and sweep wiring | `recovery_driver.classify`, `episode_decision`, `watchdog.driver_plan`, `drive_live` | `tests/test_recovery_driver.py` |
| controller loop under fault injection | `reconcile`, `review` | `tests/test_review_event_recovery.py` |
| review publication idempotency and finding identity | `review.publish`, `publish_out_of_scope`, `escalate_out_of_scope` | `tests/test_adversarial_review.py`, `tests/test_policy_review_liveness.py` |
| #237 self-maintenance admission/scheduling | `scripts/central-maintenance/*.py` | `tests/test_central_maintenance*.py` |
| conflict identity and branch sync | `scripts/branch-sync/sync.py` | `tests/test_branch_lifecycle.py` |
| native status and terminal reporting | `scripts/adversarial-review/status.py` | `tests/test_native_status.py`, `tests/test_reconcile_status.py` |
| acceptance identity | `scripts/adversarial-review/assessments.py` | `tests/test_assessments.py` |

## Hosted scenario reconciliation

`integration/scenarios.json` is a catalogue, not a coverage percentage. As
recorded on 13 December 2026 it has 66 scenarios: 14 `passed`, 1 `partial`, 51
`untested` (0 `failed`, 0 `blocked` entries; the catalogue `candidate` is
`blocked` because its pin pull request awaits owner merge). Recheck current
evidence before treating any entry as still true.

Current #224 evidence was **not available in this checkout**: no #224 artifact,
link or status is present in the repository, so these statuses are reconciled
only against the 13 December catalogue snapshot and must be rechecked against
#224's hosted record before they are relied on. Nothing here asserts that an
untested entry is missing a test; the harness maps invariant groups to catalogue
IDs below and leaves the hosted status as recorded.

The harness maps each invariant group to existing catalogue IDs
(`INVARIANTS` in the test module; the test fails if an ID disappears):

| Invariant group | Scenario IDs | Hosted status at last reconciliation |
| --- | --- | --- |
| admission and identity | `INT-TASK-001`, `INT-TASK-003` | passed |
| safety: terminal evidence | `INT-TASK-001`, `INT-REV-011` | passed |
| safety: no silent abandonment | `INT-RES-010`, `INT-RES-011` | partial, passed |
| recovery idempotence | `INT-RES-011`, `INT-REP-004` | passed |
| conditional liveness | `INT-RES-001`, `INT-RES-010` | untested, partial |
| intentional hold | `INT-TASK-003`, `INT-BR-008` | passed |
| lost-event recovery | `INT-RES-001`, `INT-RES-002` | untested |
| stale identity | `INT-TASK-003` | passed |
| recovery restart | `INT-RES-011` | passed |
| retry exhaustion | `INT-RES-011` | passed |
| dependency | `INT-TASK-001` | passed |
| defective candidate | `INT-REV-011` | passed |

### Re-scoped validation after Stage 2 (#341, #359)

The #341 validation scope is re-scoped, not expanded:

- **Retained:** cancellation and recovery coverage. `INT-RES-010`
  (cancellation leaves resumable state and no false success) and the recovery
  scenarios (`INT-RES-011`, `INT-RES-002`, `INT-RES-004`, `INT-RES-005`) stay
  in scope. #353 landed the bounded continuation for a cancelled
  implementation, so cancellation remains a live lifecycle concern.
- **Deferred:** sync-obligation scenarios. The branch-sync scenarios
  `INT-BR-001` through `INT-BR-004` are deferred to #367, which deletes the
  branch-sync path as part of the native pivot. They keep their recorded
  status and evidence; no new sync-obligation scenario is added here.

Deferral is a gap, not coverage: a deferred scenario is not evidence that the
behaviour passed. No hosted result is claimed by this re-scope.

### Stage 2 prerequisite status (verified 2026-12-17)

- **#351 merged** as `f8a10cc` with the owner's exact-head approval.
- **#353 merged** as `94d3c0a`; the automatic recovery caller now runs after
  each liveness audit (`49921484245`) and coalesces redundant passes.
- **Cancelled-implementation hosted scenario: partial.** A cancelled worker was
  followed by an automatic bounded continuation dispatch (`49913275951`,
  attempt 1 of 3), which then failed and recorded a blocker with budget left.
  That accounting distinction is tracked as an open defect (#352 follow-up).
- **#351 hosted inert-fixture evidence: not produced.** The coding model
  declines to edit allowlisted workflow files even under the explicit
  owner-authorised proposal instruction (recorded on #319).

Identified gaps: most `INT-RES-*`, `INT-CI-*` and `INT-SEC-*` scenarios have no
hosted evidence; `INT-RES-010` is only partial; and the candidate pin is
blocked. No hosted result is produced or claimed by this change. Hosted
release-gate automation for isolated consumers must go through the existing
independently controlled #237 validation path
(`docs/central-maintenance.md`, `docs/release-recovery.md`) and is **not**
implemented here.

## Historical failure map

Historical evidence was rechecked from the issue and PR record available in
this checkout; original hosted artifacts are not all available. Entries marked
*reconstructed* are synthetic fixtures, not sanitised originals.

| Failure signature | Incident / PR / run | Affected invariant | Fixture | Regression | Candidate / hosted outcome |
| --- | --- | --- | --- | --- | --- |
| repeated identical failure reset the idle clock (livelock) | #228 | S9, L1 | *reconstructed* four identical failures | harness `test_reconstructed_228_livelock_escalates` | **unavailable**: no exact candidate SHA or hosted run; reconstructed fixture only |
| `prior_id` identity lost across rounds | #215, #196 | S1 (identity), acceptance identity | existing assessment fixtures | `tests/test_assessments.py` | **unavailable**: deterministic suite only; no candidate-bound hosted run recorded |
| policy revision invalidation | #181 | S2, review freshness | existing recovery fixtures | `tests/test_review_event_recovery.py`, `tests/test_assessments.py` | **unavailable**: deterministic suite only; no candidate-bound hosted run recorded |
| conflict identity changed by unrelated churn | #213 | S1, S5 | existing merge-tree fixtures | `tests/test_branch_lifecycle.py` | **unavailable**: deterministic suite only; no candidate-bound hosted run recorded |
| terminal status not repaired | #214 | S2 | existing status fixtures | `tests/test_native_status.py`, `tests/test_reconcile_status.py` | **unavailable**: deterministic suite only; no candidate-bound hosted run recorded |
| orphaned admitted work | #221 | S5, L1, L2 | #260 snapshot | `tests/test_delivery_liveness.py` | hosted #260 evidence in `integration/scenarios.json`; the current candidate (`f2ad4cb...`) has no hosted run |

A closed defect is not reopened without a reproduced residual failure.
Recurrence across later releases requires hosted evidence, which is recorded in
`integration/scenarios.json`, not inferred from a single passing run. Because the
current candidate is pinned-blocked, recurrence is **not verified** here; the
"unavailable" entries are an explicit absence of evidence, not a claim that the
failure cannot recur.

## Known limitations and gaps

1. **Non-command escalation is durable but not folded back into the projection.**
   `project_command` consumes obligation outcomes, but `project_checks`,
   `project_sync` and `project_ai_pr` do not. A recovery escalation for a CI or
   sync obligation is therefore idempotent through `existing_outcome` while the
   report can still show `orphaned`. The harness asserts "durable outcome or
   dispatch or non-actionable", not a state rewrite. Closing this would be a
   production change requiring its own review.
2. **Hosted behaviour is unverified locally.** Live event delivery, App
   permissions, branch protection, scheduler outages and real model execution
   are not reproduced by these tests.
3. **#228 has no original artifacts here.** Its replay is reconstructed and
   labelled as such; it proves the clock rule, not the exact historical trace.
4. **The integration candidate is pinned-blocked.** No new hosted evidence can
   be recorded without the exact candidate SHA.
5. **No automated hosted release gate** was added; that work belongs to the
   #237 independently controlled validation path.
6. The generated interleavings are finite (a five-event set, 120 orders plus
   fault replays). This is targeted evidence, not exhaustive model checking.
7. **Deployment incidents are deferred.** There is no deployment controller in
   this checkout; deployment and release-gate behaviour belongs to #240 and the
   #237 hosted validation path. No deployment scenario is claimed.
8. **Issue-to-issue dependencies are not projected.** `project_issues` treats a
   linked open implementation PR as in-flight evidence; a `blocked-by` edge
   between issues has no state in the projection. The dependency scenario covers
   only the linked-PR relation.
9. **Concurrency is delivery-order concurrency.** The generated interleavings
   model competing event orders, not multiple scheduler processes racing on the
   same claim. Claim deduplication is covered by the #237 scheduler tests.

## Review evidence: as-built mapping and remaining proof

This section answers the 16 December architecture review explicitly. It links the
existing artifacts above rather than duplicating them. It does not change the
frozen #243 contract, and the live backlog having several active implementation
PRs is not evidence of admission starvation; the convergence bottleneck to
measure is review, validation and merge, not issue priority.

### 1. As-built versus intended transitions and authority

The as-built projection matches the intended table for the states it can derive,
with these explicit differences:

| Concern | Intended | As built | Evidence |
| --- | --- | --- | --- |
| Command lifecycle | terminal/held/in-flight/actionable from authoritative evidence | implemented in `project_command` in the documented precedence | `docs/delivery-liveness.md`, `tests/test_delivery_liveness.py` |
| Holds and vetoes | a hold is never actionable and belongs to the owner | implemented by `hold_reason`; owner-converted draft, `ai-no-merge`, change request, manual acceptance, owner assignee all project `held`/`owner`; automation-published drafts do not, and unknown draft provenance fails closed | harness `test_hold_is_never_actionable` |
| Merge authority | merge only through the trusted gate after review and checks | **not** modelled by this harness; a merge is only a terminal projection event | `docs/native-auto-merge-assessment.md`, `tests/test_adversarial_review_merge.py` |
| Non-command escalation | escalation should settle the obligation in the projection | escalation is durable and idempotent but is **not** folded back into `project_checks`/`project_sync`/`project_ai_pr` | known limitation 1 below |
| #237 self-maintenance | admission, claim and dispatch owned by the scheduler | implemented outside this harness; mapped in the production table | `docs/central-maintenance.md`, `tests/test_central_maintenance*.py` |

Authority remains as documented: automation owns recovery while eligible, the
owner owns holds and escalated decisions, and only the trusted merge gate may
merge.

### 2. Production decision functions actually exercised

Exercised by `tests/test_lifecycle_invariants.py` with no policy mocking:

- `liveness.audit` and the projectors it calls (`discover`, `project_command`,
  `project_checks`, `project_sync`, `project_ai_pr`, `project_issues`,
  `hold_reason`, `progress_time`, `run_signature`, `summary`, `blocker`,
  `trusted`, `outcome_for`, `escalation_for`);
- `watchdog.recovery_plan`, `watchdog.execute_recovery` and
  `watchdog.existing_outcome`.

Merely documented, or covered only by other suites, not by this harness:

- `watchdog.recover_live`: the harness's `dispatch` callable is a local stub, so
  real dispatch idempotency is assumed, not executed;
- the controller loops `reconcile`/`review` (`tests/test_review_event_recovery.py`);
- the adversarial review, merge gate and branch-sync decisions
  (`tests/test_adversarial_review*.py`, `tests/test_branch_lifecycle.py`);
- real GitHub API, App permissions, webhook delivery and workflow dispatch.

### 3. Outstanding hosted candidate-bound proof

No hosted result is claimed. The catalogue candidate is pinned at
`f2ad4cb7968b1f3c8f6a9a90ae03ee95745305fa` and is `blocked` on owner merge of
[central-integration#7](https://github.com/r0w4n/central-integration/pull/7).
The owning follow-up is the independently controlled #237 hosted validation path
(`docs/central-maintenance.md`, `docs/release-recovery.md`), not a new
controller in this PR. Hosted proof for live event delivery, App permissions,
branch protection and scheduler outage remains unverified until that path runs
against the exact candidate SHA.

### 4. Remaining failure signatures

| Signature | Status here | What remains |
| --- | --- | --- |
| #228 repeated identical failure reset the progress clock | reconstructed replay passes (`test_reconstructed_228_livelock_escalates`) | original artifacts are unavailable; this proves the clock rule, not the historical trace, and hosted recurrence is unverified |
| lost event / eventual redelivery | one five-event set, one order, two lost events, redelivery converges | finite evidence; duplicate and order permutations are covered, arbitrary histories are not |
| restart / crash | a fresh `recover_live` process reads the durable dispatch intent and does not POST again (`test_restart_after_uncertain_dispatch_does_not_repost`); an uncertain write is retried by a fresh `execute_recovery` call without duplication | the full scheduler process is not restarted; claim dedupe is covered by the #237 scheduler tests |
| retry exhaustion | `test_retry_exhaustion_escalates_visibly_instead_of_retrying` writes one visible escalation with no new POST; a second pass is `deduplicated-escalated` | hosted retry behaviour is unverified |
| stale identity | `StaleIdentities.test_stale_run_identity_cannot_reset_progress` | only the run-identity boundary is covered; live stale App identities are not reproduced |
| dependency | `Dependencies.test_linked_pr_keeps_issue_in_flight_and_lost_dependency_is_visible` | issue-to-issue dependencies are not projected (known limitation 8) |
| defective candidate | `DefectiveCentralCandidate.test_defective_candidate_run_escalates_instead_of_staying_in_flight` | a real defective release candidate is rejected by the #237 release path, not this harness |
| merge interleaving | a merge event is included in the 120 generated orders and merged work is asserted non-actionable | the merge gate's own decision logic is not exercised; it is covered by the adversarial review and merge suites |
| deploy / deployment incident | not covered | deferred to #240 and the #237 release path |

## Running

```sh
python3 -m unittest discover -s tests -p 'test_lifecycle_invariants.py'
python3 -m unittest discover -s tests -p 'test_delivery_liveness.py'
python3 scripts/check-integration-catalogue.py integration/scenarios.json
```

The harness runs in well under a second and needs no network, browser, model or
hosted service, so it is suitable for routine mandatory checks.
