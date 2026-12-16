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
`watchdog.recovery_plan` / `watchdog.execute_recovery` boundary against a fake
GitHub boundary, virtual time and replayable faults (lost, duplicate and
out-of-order delivery, uncertain writes). It does not mock the policy under
test.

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
| `held` | Intentional hold: draft PR, `ai-no-merge` label, human change request, manual acceptance, owner clarification, rejected command outcome, or an owner assignee on an `ai-task` issue | the hold is removed, or the work closes | owner |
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
| L4 | Recovery survives crash/restart and uncertain writes without duplicating side effects. | `existing_outcome`, `execute_recovery` | harness `test_uncertain_write_is_retried_without_duplication` |

No invariant above is a claim of exhaustive proof. The harness explores a
finite event set and generated interleavings, not all GitHub histories.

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
| controller loop under fault injection | `reconcile`, `review` | `tests/test_review_event_recovery.py` |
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

| Failure signature | Incident | Affected invariant | Fixture | Regression | Status |
| --- | --- | --- | --- | --- | --- |
| repeated identical failure reset the idle clock (livelock) | #228 | S9, L1 | *reconstructed* four identical failures | harness `test_reconstructed_228_livelock_escalates` | deterministic |
| `prior_id` identity lost across rounds | #215, #196 | S1 (identity), acceptance identity | existing assessment fixtures | `tests/test_assessments.py` | deterministic |
| policy revision invalidation | #181 | S2, review freshness | existing recovery fixtures | `tests/test_review_event_recovery.py`, `tests/test_assessments.py` | deterministic |
| conflict identity changed by unrelated churn | #213 | S1, S5 | existing merge-tree fixtures | `tests/test_branch_lifecycle.py` | deterministic |
| terminal status not repaired | #214 | S2 | existing status fixtures | `tests/test_native_status.py`, `tests/test_reconcile_status.py` | deterministic |
| orphaned admitted work | #221 | S5, L1, L2 | #260 snapshot | `tests/test_delivery_liveness.py` | deterministic + hosted #260 evidence |

A closed defect is not reopened without a reproduced residual failure. Recurrence
across later releases requires hosted evidence, which is recorded in
`integration/scenarios.json`, not inferred from a single passing run.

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

## Running

```sh
python3 -m unittest discover -s tests -p 'test_lifecycle_invariants.py'
python3 -m unittest discover -s tests -p 'test_delivery_liveness.py'
python3 scripts/check-integration-catalogue.py integration/scenarios.json
```

The harness runs in well under a second and needs no network, browser, model or
hosted service, so it is suitable for routine mandatory checks.
