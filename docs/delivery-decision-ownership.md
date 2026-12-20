# Delivery decision ownership

This document records the evidence audit for architecture issue #244: where the
delivery lifecycle makes state-changing decisions, which authority owns each
one, and whether the current snapshot contains a residual conflict or
measurable duplication that would justify a production consolidation.

It is deliberately an audit, not a new orchestration design. The decision for
this increment is recorded in [Decision](#decision).

## Scope and method

- Audited the checked-out Central revision (`ai/issue-244` base) without network
  access: reusable and self-hosted workflows under `.github/workflows/`, the
  trusted Python and shell entry points under `scripts/`, and the deterministic
  suites under `tests/` and `scripts/*/test-*`.
- Counted **decision authorities**, not files or controllers. A workflow is an
  execution mechanism; an authority is the code and durable record that decides
  whether a state transition may happen.
- Checked prior work first:
  - **#100** ("give each pull request one authoritative agent loop", commit
    `2015c0b`) already moved remediation-loop ownership into
    `recovery_policy.py` plus the remediation gate/status scripts.
  - **#228** (livelock) has no merged change in this snapshot. Its current work
    is not recreated here.
  - **#242** (reliability baseline) is now merged in this snapshot
    (`scripts/reliability-baseline.py`, `fe66efa`). It needs a token-backed
    hosted run to produce a baseline, which this environment cannot perform.
  - **#243** (validated lifecycle contract) is not present in this snapshot, so
    no production consolidation may be commissioned against it yet. Its absence
    is itself evidence against a speculative refactor.
- Reproduced duplication by reading the same decision in more than one
  execution path (see [Residual duplication](#residual-duplication)). No
  writer was switched, so no shadow comparison of a candidate is warranted in
  this increment; the procedure for one is recorded for later work.

## Authority inventory

| Decision | Authoritative owner | Execution mechanisms | Durable evidence / writes | Independent because |
| --- | --- | --- | --- | --- |
| Issue authorisation and admission | `scripts/opencode-ai-task/authorise.sh`, `scripts/central-maintenance/admission.py` | Task workflow; scheduler; owner comment | Admission record, claim markers | It decides whether any agent may start; it is upstream of every other path. |
| Implementation, revision and CI remediation work | Task workflow stages plus `revision-router.sh`, `remediation-decision.sh`, `remediation-gate.sh` | Event-driven task runs, revision runs, remediation runs | Implementation status, revision and remediation markers | It owns the only branch-writing agent loop; the per-PR branch queue serialises it. |
| Branch synchronisation and conflict reservation | `scripts/branch-sync/sync.py` | `sync-ready-prs.yml` (event and schedule) | Native `update-branch`; sync conflict/dispatch markers | It is the only native branch updater and the only writer of conflict-dispatch reservations. |
| Independent review | `scripts/adversarial-review/review.py` | `adversarial-review.yml`, `bounded-review.yml` | Review request, claim and verdict comments | It is read-only on the branch and is the only producer of an acceptance verdict. |
| Review recovery | `scripts/adversarial-review/reconcile.py` with `recovery_policy.py` | `reconcile-review.yml` (event, schedule, owner dispatch) | Recovery reservation, consumption and escalation markers | It reuses the review router but owns the bounded recovery budget; it never reviews or merges itself. |
| Handover (draft to ready) | `scripts/adversarial-review/handover.py` | `bounded-review.yml`, `reconcile-review.yml` | Handover-pending and review-ready markers | It holds the only forward `gh pr ready` transition and a pull-request-scoped token. |
| Native merge completion and verified issue closure | `scripts/adversarial-review/auto_merge.py` (bounded completion), `scripts/adversarial-review/merge.py` (verified closure) | `bounded-review.yml` final and merge jobs, `reconcile-review.yml` armer and recovery jobs | Bounded-completion reservation marker, native merge, closure record | `auto_merge.py` holds the only pull-request merge call (#477), revalidated twice against the exact head, policy, claim and owner gates; `merge.py` owns verified issue closure. Native auto-merge stays GitHub-owned. |
| Advisory status and lifecycle reporting | `scripts/adversarial-review/status.py`, `scripts/delivery-report/report.py` | `bounded-review.yml`, `reconcile-review.yml` status jobs | Commit statuses and one sticky PR comment | It is observational: it has no merge, handover or dispatch capability. |
| Delivery watchdog | `scripts/adversarial-review/watchdog.py` with `liveness.py` | `delivery-watchdog.yml` (read-only audit), `delivery-watchdog-observer.yml` (one alert issue), `delivery-watchdog-recovery.yml` (owner dispatch) | Audit report; bounded recovery writes only with `--confirm`; the observer closes only its own heartbeat alert issue | Observation must not depend on the controller it observes; recovery is a separate, explicitly confirmed mode. Alert-issue housekeeping is not delivery issue closure. |
| Release and known-good recovery | `scripts/central-maintenance/release.py` | `central-ai-recovery.yml` (owner dispatch) | Verified release tag and recovery record | It decides which orchestration revision executes, independently of the candidate PR and merge gate. |

Every row has one authority. Several rows have more than one execution
mechanism (event-driven, scheduled, recovery, owner-dispatched). That is the
intended shape: one policy, multiple mechanisms, not multiple policies.

## Shared decisions already consolidated

These are evidence that the programme has already done the useful
consolidation, so a rewrite would recreate existing work:

- `recovery_policy.py` is the single grammar and policy for eligibility,
  trusted comments, handover records, assessment state, remediation/ review
  activity, active runs, handoff runs and checkpoint recovery. `reconcile.py`,
  `handover.py`, `merge.py`, `status.py`, `review.py` and `branch-sync/sync.py`
  import it rather than re-parsing markers.
- `review.py` owns the live PR checks (`check_pr`, `same_snapshot`,
  `snapshot_valid`, `base_contains`, `base_tip`, `base_fresh`,
  `required_checks_green`), review context digesting and trusted claim
  validation.
- `merge.py` owns delivery policy (`assert_delivery_policy`), context
  verification (`verify_context`) and human vetoes. `status.py` and
  `handover.py` call those functions instead of copying them.
- `assessments.py` owns the acceptance record, `issue_contract.py` owns the
  frozen issue contract, and the delivery report owns sticky presentation.
- Native GitHub remains authoritative for branch protection, required checks,
  mergeability, the merge result and issue closure. Central only revalidates
  the exact snapshot around those native decisions.

## Residual duplication

The audit reproduced the following duplication. None of it is a conflicting
decision: on the same durable record the paths agree, because they share the
functions above.

| Candidate | Where it appears | Evidence | Disposition |
| --- | --- | --- | --- |
| Final handover revalidation | `handover.py::handover`, `merge.py::verify_context` | Both re-read the review request and claim, verify immutability and trust, recompute the context digest, reject superseding comments and re-read the acceptance assessment. | Keep. They run in different trust boundaries with different tokens (pull-request write versus merge). Consolidating them would couple the ready transition to merge authority, which #244 explicitly forbids. The duplicate cost is a bounded number of read-only API calls. |
| Advisory status recomputation | `status.py::engineering/delivery`, `merge.py::merge_candidate` | Status publishes the same engineering and delivery policy that the merge gate enforces. | Keep. Status is the observational path and must not become a second merge controller. It already delegates to `merge.verify_context` and `merge.assert_delivery_policy`; only presentation is duplicated. |
| Base freshness interpretation | `review.base_contains`/`snapshot_valid`, `review.base_fresh`, `branch-sync/sync.py::run` | Evidence consumers share one ancestry contract; review-start and sync still answer their own directional questions. | Resolved in #540. `base_contains` proves a reviewed base is an ancestor of the live base and `snapshot_valid` adds the exact-head requirement for review, handover, policy publication, arming, status and recovery. `base_fresh` ("may review start") and sync ("may the native update run") keep their distinct directional contracts. |
| Review-start preconditions | `review.py::prepare_round`, `reconcile.py::scan` + `recovery_policy.decide` | Both compose remediation activity, checkpoint recovery, terminal evidence and active runs. | Keep. They are already composed from the same helpers and own different things: an event-driven review chain versus a durable recovery reservation. |
| Stale worker status | `reconcile.py::reconcile_terminal_statuses`, `recovery_policy.remediation_active` | One closes a completed worker's stale marker; the other treats a fresh marker as active. | Keep. They read the same record for different purposes under the PR branch lock; the status reconciler never replays the worker. |
| Watchdog projection | `watchdog.py`/`liveness.py` versus `reconcile.py` | Both derive obligations from PR state. | Keep. The watchdog is intentionally an independent read-only observer so a controller bug cannot hide itself. |

No second native merge executor, forward ready transition, branch updater,
review-chain recovery dispatcher or release authority exists.

## Shadow mode

No candidate decision was changed, so there is nothing to shadow. When a
specific consolidation is proposed, use this read-only procedure:

1. Capture representative observations with `watchdog.py collect` or replay an
   existing audit JSON; never add a second writer.
2. Feed the same immutable input to the current and candidate pure decision
   functions in a test process.
3. Compare outcomes against the invariants: no merge without current exact-head
   review, CI and native protection; no review start for a terminal or active
   episode; no ready transition without a current passing record; no recovery
   beyond the durable budget.
4. Investigate every divergence before switching any writer. Roll back by
   keeping the current caller until the candidate has equivalent or better
   deterministic and hosted evidence.

## Measurements

| Measure | This snapshot |
| --- | --- |
| Native merge executors | 1 (`merge.py`) |
| Forward ready transitions | 1 (`handover.py`) |
| Native branch updaters | 1 (`branch-sync/sync.py`) |
| Review-chain recovery dispatchers | 1 (`reconcile.py`, reservation-bound) |
| Watchdog audit projections | 1 (`liveness.audit`), read-only |
| Release authorities | 1 (`central-maintenance/release.py`) |
| Advisory status publishers | 1 (`status.py`) |
| Delivery issue closers | 1 (`merge.py`) |
| Watchdog alert-issue closers | 1 (`delivery-watchdog-observer.yml`, its own heartbeat alert only) |
| Unbounded reconciliation loops | 0; recovery is bounded by the durable budget and watchdog writes by `WRITE_CAP` |
| Delivery latency | Not measured here; #242's baseline tooling is available but matched hosted cases are not |

## Decision

Leave the production implementation intact for this increment.

- No residual **conflicting** decision was reproduced. The residual duplication
  is bounded read-only revalidation across deliberate trust boundaries, and
  most shared decisions are already single-sourced.
- The evidence gate is still not satisfied: #243's validated lifecycle contract
  is absent, #242's merged baseline tooling has not been run against matched
  hosted cases here, and no specific interleaving where two authorities disagree
  has been reproduced. #228 remains the owner of its livelock work.
- Consolidating the remaining duplicates would either merge independent trust
  and privilege (forbidden) or move stage-specific predicates into a new shared
  abstraction without measured benefit, which is the speculative refactor the
  issue warns against.

Revisit when #242/#243 provide matched failure evidence and a specific
interleaving shows two authorities disagreeing. Until then, incremental
ownership tests (below) protect the isolation without changing behaviour.

Follow-up: #540 resolved the base-freshness duplication with one shared
ancestry contract (`review.base_contains` / `snapshot_valid`) across review,
handover, policy publication, arming, status and recovery. It also replaced the
blanket draft hold with one draft-ownership decision: automation-published
drafts remain delivery work, only an owner conversion (or unverified
provenance, which fails closed) is a hold, and branch synchronisation targets a
draft only for a genuine conflict or a native up-to-date requirement. The other
dispositions in this audit remain unchanged.

## Executable contract

`tests/test_decision_ownership.py` pins the ownership boundaries that this
audit relies on: one native merge writer, one forward ready transition, one
branch updater, reservation-bound review recovery, an observational status
publisher, one delivery issue closer and a read-only watchdog audit. A future
consolidation must update that contract deliberately rather than acquiring a
second authority silently.

The contract scans both the trusted `scripts/` entry points and
`.github/workflows/` YAML, because a workflow shell step exercises the same
authority as a Python entry point. It matches the actual write forms, not one
spelling of them: the REST endpoints (`/merge`, `update-branch`), the `gh`
commands (`gh pr merge`, `gh pr ready`, `gh issue close`) and the GraphQL
mutations (`mergePullRequest`, `markPullRequestReadyForReview`,
`updatePullRequestBranch`, `closeIssue`). The reverse ready transition
(`--undo`, owned by review/return-to-draft) is excluded by line. Issue closure
is scoped: closing a delivery issue has exactly one writer (`merge.py`), while
the watchdog observer may close only its own heartbeat alert issue, which it
identifies by title.

## Verification

- `python3 -m unittest tests.test_decision_ownership`: 9 tests, all passing.
- `python3 -m unittest discover -s tests -p 'test_*.py'` on this snapshot: 608
  tests, all passing.
- Hosted lifecycle evidence is not claimed here; no production decision path
  changed.
