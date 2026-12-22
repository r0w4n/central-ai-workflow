# Reconciliation sweep

This document records the consolidation of Central's self-maintenance
reconciliation loops into one event-driven workflow with one schedule
([#420](https://github.com/r0w4n/central-ai-workflow/issues/420)). It is the
inventory required by the issue, the before/after obligation mapping and the
exception register for any future loop.

The design follows the repository principles: GitHub events are the normal
path, the schedule is missed-event recovery only, and if a loop cannot be
replaced or absorbed, that decision is recorded rather than implied.

## Inventory before consolidation

Six self-hosted callers ran on independent crons. All of them read overlapping
state for the same AI pull requests and issues.

| Caller | Cron | Obligations scanned | Actions | Native events already wired | Overlap |
| --- | --- | --- | --- | --- | --- |
| `central-ai-scheduler.yml` | `*/15` | `issue` rows: open `ai-task` issues, dependencies, assignees, AI branches/PRs, admission claims | Select and prioritise, apply `ai-task`, post an admission claim and dispatch `central-ai-task.yml` for each selected issue up to the free slots | `workflow_run` (task, review), `push` main, `issues`, `workflow_dispatch` | Same issues and AI PRs as the audit and recovery |
| `central-ai-branch-sync.yml` | hourly `:17` | `pr` rows: base behind, conflicts | Update branch (continuous updates off since #366; a required native up-to-date refresh or a confirmed conflict still runs once), record a conflict, dispatch remediation | `push` main, `workflow_run` (task, review, consumer CI) | Same PRs as reconciliation and the audit |
| `central-ai-reconciliation.yml` | hourly `:07` | `command`, `pr`, `ci`, `arm` rows | Route reviews, publish statuses, retry handover, arm native auto-merge, close episodes | `workflow_run` (consumer CI, task), `push` main, `workflow_call` | Same PRs as sync and the audit |
| `central-ai-liveness.yml` | `*/30` | All six obligation kinds plus heartbeat | Read-only audit and artifact | `push` main, `workflow_run` (task, review) | Scans everything |
| `central-ai-liveness-observer.yml` | hourly `:43` | Heartbeat only (watchdog, reconciler) | Open or update one alert issue | none (schedule and dispatch) | Watches the two callers above |
| `central-ai-liveness-recovery.yml` | hourly `:47` | All six obligation kinds | Bounded writes: durable outcomes, escalations, dispatch `implement` (pull request transitions are owned by the recovery driver and the sweep) | `workflow_run` (liveness) | Acts on what the audit sees |

Observed overlaps:

- Branch sync, review reconciliation and recovery all write around the same
  pull requests. Their per-target queues serialise each loop, but not the
  loops against each other.
- The audit and recovery read the same obligations minutes apart, so they can
  disagree about a moving PR.
- Activity from one loop (for example a sync push) can look like progress to
  another, which is the stall-masking class of defect behind the
  `progress_time` fix.
- The observer is the only loop whose duty is to watch the others, and it was
  itself a separate cron.

## Event-driven coverage

Normal advancement now happens on the event that carries the information. The
sweep's schedule does not take an action that an event already handles; it
re-runs the same idempotent handlers over live state.

| Event | Obligations it wakes | Handler |
| --- | --- | --- |
| `workflow_run` completed: Central AI task | `issue`, `command`, `pr`, `ci`, `arm` | scheduler, synchronize, reconcile, obligations, recover |
| `workflow_run` completed: Central AI review | same | scheduler, synchronize, obligations, recover |
| `workflow_run` completed: OpenCode AI task tests | `ci`, `pr`, `arm` | synchronize, reconcile, obligations |
| `workflow_run` completed: Adversarial review regression tests | `ci`, `pr`, `arm` | synchronize, reconcile, obligations |
| `push` to `main` | all | every handler |
| `issues` opened/labeled/reopened/closed | `issue` | scheduler, obligations |
| `workflow_call` (green CI remediation episode) | `command`, `pr`, `ci`, `arm` | reconcile |
| `workflow_dispatch` | all | every handler (owner-controlled; the scheduler defaults to a dry run) |

The hourly schedule exists because GitHub can miss or delay an event, a run can
be cancelled, and there is no native obligation-progress primitive. It is
recovery, not the normal path.

## Event scoping and API budget

Event-driven discovery is scoped to what the event names. The shared
`scripts/adversarial-review/event_scope.py` resolves a `workflow_run` to its
head SHA (and associated pull requests), a `pull_request*`/`issue_comment`
event to its pull request, an `issues` event to the matching
`ai/issue-<n>` branch, and a manual dispatch to its optional `pr_number`.
An unattributable completion targets nothing. Only the schedule, a
default-branch push and an explicit manual sweep scan every open pull request,
so a burst of completions costs one revalidation per event instead of one per
open pull request per event. The payload is still only a wake-up hint: each
target re-reads live state under its branch lock. `auto_merge.py discover`
exposes the same event-scoped arming targets and is the only auto-merge
discovery used by `reconcile-review.yml`; the schedule, a default-branch push
and an explicit manual sweep remain the full scans.

A targeted wake still favours its own target, but it is a hint rather than
proof that every other obligation is handled. On a healthy targeted scan the
review reconciler also evaluates up to three oldest out-of-scope eligible pull
requests in durable `updated_at` order and stops after one reservation. A
cancelled, failed or unreadable final wake therefore cannot strand a green pull
request until the hourly sweep, while a reserved or held older candidate cannot
starve the next one. GitHub advances `updated_at` when Central writes a
reservation or status, so later wakes rediscover the remainder from repository
state alone; no cursor, timer or parallel dispatcher is added. An unattributable
event remains a no-op.

Reads use the repository's own `GITHUB_TOKEN`; the shared installation token
is retained for publication, arming and label paths that must trigger
downstream workflows. The shared client sends `If-None-Match` for conditional
single-resource GETs, treats `304 Not Modified` as a successful unchanged read,
and counts requests, unchanged reads, rate-limit failures and the remaining
budget observed in response headers. `budget_report()` prints one line per run
(and appends it to the step summary), so an exhausted installation budget is
visible rather than silent. A rate-limit response is retried with a longer
jittered backoff and then surfaces as `RateLimitError` (infrastructure), never
as a review or implementation result that requests a code revision.


## After consolidation

`central-ai-reconciliation.yml` is the only scheduled workflow in
`.github/workflows`. One schedule (`17 * * * *`), one trigger surface and one
obligation view; each handler job keeps its own least-privilege token and
concurrency group.

| Obligation or duty | Before owner | After owner (job in the sweep) |
| --- | --- | --- |
| `issue`: admission and bounded dispatch up to the free slots | scheduler caller | `scheduler` |
| `pr`: base synchronisation and conflict handoff | branch-sync caller | `synchronize` |
| `command`, `pr`, `ci`, `arm`: review, statuses, handover, arming | reconciliation caller | `reconcile` |
| All obligations (including `implementation`): the single read-only view | liveness audit | `obligations` |
| Heartbeat: is the sweep still succeeding? | observer caller | `observe` |
| Actionable obligations: bounded recovery and escalation | liveness-recovery caller | `recover` (liveness plan plus the bounded recovery driver, one transition per fresh episode) |

The mapping is one-to-one: six callers became six jobs in one workflow, and no
obligation kind lost its owner. Every kind the watchdog projects - `command`,
`pr`, `ci`, `issue`, `implementation` and `arm` - is owned by a named job above
(or, for `implementation` continuations, by `recover` dispatching the task
workflow). The `obligations` job keeps the
`delivery-liveness-<run id>-<attempt>` artifact name, so
`central-ai-maintenance-discovery.yml` still consumes a successful audit, now
of the sweep run. Discovery no longer requires the whole sweep to be green: an
unrelated handler failure must not suppress a liveness alert, while a failed
audit has no report artifact and fails visibly instead of being mistaken for a
healthy backlog. Both heartbeat roles resolve to the sweep workflow, so a
single missed sweep is reported once instead of two loops accusing each other.

What did **not** change: the reusable workflows (`reconcile-review.yml`,
`sync-ready-prs.yml`, `delivery-watchdog*.yml`), their authorisation and
bounded-write rules, the trusted `job.workflow_sha` checkout, and the trusted
merge gate. The scheduler keeps its known-good tag pin verification; the sole
admission owner runs on trusted eligible events without an enablement variable.

## Exception register

Rule: a workflow may declare its own `schedule:` only with an entry in this
register. The entry must state (1) the obligation the loop owns, (2) why no
GitHub event covers it, (3) why a handler in the sweep is not sufficient, and
(4) when the exception is reviewed or expires. Without an entry, the sweep owns
the obligation and the new loop is rejected by review. New stall patterns add
a handler to the sweep; they do not add a loop.

| Loop | Obligation | Why no event | Why not the sweep | Review/expiry | Status |
| --- | --- | --- | --- | --- | --- |

The register is empty. The only documented residual is an **external monitor**
for a scheduler-level outage: it is not a GitHub workflow, cannot be a handler
in a workflow that the outage also stops, and is an operational service, not a
repository loop. It does not need a register entry, but it is the reason the
observer inside the sweep is not claimed as complete monitoring.

## Hosted drill: a dropped event is recovered by the sweep

The acceptance scenario cannot be executed from a local checkout; it needs a
hosted run. Run it as an on-demand drill in `r0w4n/central-integration`
following [integration-testing.md](integration-testing.md). Procedure for the
owner or a validation run:

1. Create one obligation without letting its event consumer act. For example
   post an owner `/ai review` command on a scratch AI PR while the review
   router is disabled for that PR, or record an admission claim and remove the
   dispatched worker before it starts.
2. Capture the obligation view: the `obligations` artifact before recovery,
   with the exact PR head/base and the obligation id and state.
3. Do not deliver the event. Dispatch the sweep manually
   (`gh workflow run central-ai-reconciliation.yml`) as the missed-event
   analogue; the schedule runs the same code path.
4. Verify the `recover` job routed the obligation to its mechanism and the
   later obligation view shows a durable outcome or a new worker run, not the
   same silent state.
5. Record run ids, exact head/base and before/after state on the drill issue.
   When this is #341 validation, also record them in
   [delivery-liveness-validation.md](delivery-liveness-validation.md).

Status: **hosted evidence pending**. The deterministic lost-event recovery is
covered by `tests/test_lifecycle_invariants.py`
(`test_lost_events_converge_under_eventual_redelivery`). No hosted result is
claimed here.
