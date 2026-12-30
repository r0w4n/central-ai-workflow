# Delivery liveness

This document defines the liveness invariant, obligation identities, state
projection, ownership, timeout policy and failure domains for the independent
delivery watchdog. The parent issue is #221; this is the first of four ordered
slices (#222-#225), extended by #239. The audit path is read-only; only the
explicit, confirmed recovery mode writes, and it never merges.

## Invariant

> Every automation obligation admitted into Central's delivery lifecycle either
> makes meaningful progress, completes, enters an explicit intentional hold, or
> escalates with an actionable reason.

A failed, skipped, cancelled, missing or ineligible workflow never silently
abandons admitted work. A visible blocked outcome is valid. Silent
abandonment is not. The watchdog is an audit of that invariant, not a merge
gate and not a second stage engine.

## Obligation identities

Obligations are derived from authoritative GitHub evidence, never from the
watchdog's own prior report.

| Identity | Admitted by | Authority | Recovery mechanism |
| --- | --- | --- | --- |
| `command:<repo>:<pr>:<comment-id>` | Authenticated owner comment starting `/ai` | Immutable comment id, body, author and timestamps | Existing review reconciler |
| `pr:<repo>:<number>` | Same-repository AI branch `ai/issue-N` by the automation author | Pull request head, base, author | Existing review reconciler |
| `ci:<repo>:<pr>:<check>` | Required check on an admitted PR | Exact-head check run | Existing CI remediation |
| `issue:<repo>:<number>` | Open issue labelled `ai-task` | Issue state and linked AI PR | Existing task/admission path |
| `implementation:<repo>:<pr>` | Trusted implementation lifecycle marker on an AI draft PR | Marker attempt/limit/run plus that run's conclusion | Existing implementation workflow (bounded continuation) |
| `arm:<repo>:<pr>:<draft\|stuck\|policy>` | Armed native auto-merge on an admitted PR, or the required AI-policy context missing/stale on the exact head | autoMergeRequest, draft and mergeable state, exact-head policy check/status | Existing review reconciler (armer) |

The mechanism column is an inventory of who owns the next step, not a second
policy. The watchdog requests a mechanism and revalidates afterwards; the
mechanism keeps its own authorisation, attempt limits and merge rules. A row
with no safe mechanism is escalated instead of guessed.

For the `arm:...:policy` obligation, a bounded same-head publication recovery
attempt by the armer counts as progress for one stall window: the context is
still pending, but it is not silently abandoned. The attempt is a durable
trusted marker, so a restart preserves both the progress and the remaining
bound; the obligation returns once that window passes without success.

An ordinary open issue, a Dependabot PR or any other PR without an owner
command is **not** an AI task and creates no obligation. A command creates an
obligation to acknowledge and answer it even when the PR is not eligible to
execute automation. Superseded commands are completed with their successor
recorded; they are never replayed.

## Recovery ownership (#677)

The liveness projection, the recovery driver and the event-path router share
one ownership predicate (`recovery_policy.is_central_owned`): the automation
author **and** a generated `ai/issue-<n>` branch **and** a same-repository
head **and** the approved base **and** the generated-PR marker. The
remediation gate (`remediation-authorise.sh`) and the review router already
enforce the same contract; the driver, the sweep and the CI-remediation
router's authorisation paths now do too (the router checks the same five
conditions inline in `jq`, including both accepted generated-marker forms).
A pull request without that provenance — local-agent work, human work, forks,
spoofed markers — is not Central's to recover:

- the driver classifies it as `not-owned` (an explicit, reported skip) and
  never writes an episode comment, never dispatches, and never claims its
  failures;
- episodes recorded before the ownership gate are released by a cleanup pass
  with one superseding `outcome=released` terminal record per key, exactly
  once; the original records are retained as audit history;
- the liveness `pr`, `ci`, `arm` and `implementation` obligations never
  project for a non-owned pull request (they already required the automation
  author and AI branch; the shared predicate adds the approved base and the
  generated marker so all surfaces agree exactly).

There is no opt-in switch, workflow input, repository variable or label:
ownership is read from provenance automatically.

### Dispatch lease

A recorded `outcome=dispatched` episode is a lease, not a permanent claim.
The dispatch gates deny silently (`acknowledge=silent`) with no callback, so
the only durable evidence that a dispatch was honoured is a trusted mechanism
record (remediation, revision, reservation, handoff, review request, claim or
escalation) written after the episode record. If no mechanism record exists
within `DISPATCH_LEASE_SECONDS` (45 minutes — between the hourly sweep and
the 7200s remediation staleness bound, so a genuinely queued mechanism is
never retried underneath), the lease has expired: the episode spends exactly
one more bounded attempt while the attempt cap allows it, then records one
named owner escalation. It is never a silent permanent no-op, and without a
verifiable clock it stays conservative.

### Event-path holds

The event-path CI-remediation router honours the same deliberate holds as the
driver and the projection: an `ai-no-merge` label, or the repository owner
assigned to the pull request or its linked ai-task issue, stops the dispatch
with an explicit notice. The PR's labels and assignees are read from the
pulls projection; the linked issue is read with the route job's
`issues: read` scope (callers grant it to the reusable `route` job). Holds
are checked before the bounded quiesce wait and re-read after it, so a hold
applied while checks were pending still stops the dispatch. An unreadable
hold source fails closed: the event is skipped and the next completed check
event retries once the read succeeds.

Durable evidence markers consumed by the projection include the delivery
status, review claim, acceptance assessment, chain handoff, recovery
reservation, recovery escalation, remediation, revision status, implementation
lifecycle and the watchdog outcome/escalation records. Only comments authored by
`github-actions[bot]` on the exact issue/PR URL are trusted.

## State projection

| State | Meaning | Actionable |
| --- | --- | --- |
| `completed` | Merged/closed, superseded, or terminally acknowledged | no |
| `held` | Intentional hold: owner-converted draft, `ai-no-merge`, human veto, manual acceptance, owner clarification | no (owner visible) |
| `in_flight` | An active run or recent meaningful progress | no |
| `waiting` | Inside a documented threshold or legitimate capacity wait | no |
| `unacknowledged` | Command older than the acknowledgement threshold with no run or durable acknowledgement | yes |
| `orphaned` | Failed/skipped/cancelled/missing path with no active recovery or terminal outcome | yes |
| `stalled` | No meaningful progress within the idle threshold | yes |
| `escalated` | Terminal actionable blocker published for the owner | yes |
| `unknown` | Observation is incomplete; never treated as health | reported |

Precedence: closed/merged -> superseded -> durable outcome -> intentional hold
-> active run -> ineligibility outcome -> failure without recovery ->
unacknowledged -> idle stall -> in flight.

**Meaningful progress** is the latest of the command time, trusted durable
lifecycle markers, active or successful runs, and the *first* run of a trailing
identical failure streak. Repeating the same failure does not reset the clock.
A delivery status refresh by itself is reported state, not progress.

## Timeouts and ownership

Defaults (validated, not service guarantees), overridable per caller:

| Threshold | Default | Owner of the next action |
| --- | --- | --- |
| Unacknowledged owner command | 5 min | Automation, else owner |
| Idle admitted work / failed CI without a decision / green CI without review | 15 min | Automation |
| Missed reconciler heartbeat | 65 min (hourly sweep default; tighten for event-driven callers) | On-call owner / external observer |
| Missed watchdog heartbeat | 90 min (30 min cadence) | On-call owner / external monitor |
| Unresolved stall surfaced as escalation | 60 min | Owner |

Central's consolidated sweep runs hourly and configures **both** heartbeat
thresholds to 90 minutes, because both heartbeat roles resolve to the one sweep
workflow. The 65-minute reconciler default is for callers with a tighter
cadence.

Automation owns recovery and escalation while `owner="automation"`. Owner
holds, vetoes, manual acceptance and clarification transfer the visible next
action to `owner="owner"`. Escalation text states the exact blocker, evidence
links, the smallest next action and who owns it.

## Failure domains

- **GitHub API**: partial, paginated, rate-limited or unavailable reads. The
  report records `unknowns` and is degraded, never an empty healthy backlog.
- **Scheduler**: a missed schedule cannot be detected by the same scheduler.
  The watchdog heartbeat is checked independently; a genuinely external
  observer is required for scheduler-level outages. Event-driven wakeups
  (issue, pull request and workflow events) are preferred where the caller
  supports them; a reconciliation cadence is a fallback, not a guarantee.
- **Shared GitHub failure domain**: every consumer audit, observer and
  recovery depends on the same GitHub Actions scheduler, API and status
  surface. An outage affects them together, so a green report cannot prove
  GitHub itself is healthy and an external monitor remains the only
  independent check. Central deliberately adds no permanent local agent and
  no second notification channel; alerts stay in GitHub issues.
- **Stage workflows**: failed startup, skipped/cancelled jobs, no-op success
  and failed reporting are projected as orphaned or unknown, not success.
- **Model output**: untrusted; the watchdog reads durable markers and run
  metadata only, never executes model text.
- **Watchdog itself**: read-only default, bounded runtime, no policy bypass and
  no write credential in audit mode.

## Current gaps and reuse

The existing reconciler (`reconcile.py`) is stage-specific: it only considers
PRs eligible for Central's review path, so an owner command on a
non-Central-authored PR (Rudiment #260) was never discovered and its five-hour
silence produced no escalation. Delivery reporting is sticky and useful but
is not an independent discovery mechanism. The watchdog therefore reads all
open PRs plus owner commands directly, and reuses the existing trusted marker
grammar, acceptance records, recovery policy vocabulary and delivery status
format instead of adding a new source of truth.

Durable outcome writes, per-kind recovery routing and verified dispatch are
implemented. Remaining gaps are caller-scheduled recovery with hosted evidence,
and independent external monitoring for a GitHub-wide outage (#239 follow-on,
#223). The hosted scenario record and its residual limitations are in
[delivery-liveness-validation.md](delivery-liveness-validation.md).

## Observation and environment interface

`watchdog.py collect` reads only authoritative GitHub data: open PRs for the
approved base, their comments, reviews, check runs, bounded run indexes and
job conclusions, linked issues, open `ai-task` issues, and recent successful
runs of the watchdog/reconciler workflows. Inputs:

| Variable | Meaning |
| --- | --- |
| `GITHUB_REPOSITORY` | Repository under audit (required) |
| `APPROVED_BASE` | Approved base branch (default `main`) |
| `OWNER` | Authenticated owner whose commands are obligations |
| `AUTOMATION_PR_AUTHOR` | GitHub App login expected on AI branches |
| `REQUIRED_CHECKS` | JSON list of mandatory check names; empty means CI obligations are not audited and the report is degraded |
| `WATCHDOG_WORKFLOW` / `RECONCILER_WORKFLOW` | Workflow names used for heartbeat evidence |

Heartbeat evidence is read from the newest completed run where the job that
owns each beat ran, using per-job conclusions rather than the workflow's
aggregate conclusion and the owning job's completion time rather than the
run's update time. GitHub names reusable-workflow jobs `<caller> / <child>`,
so in the consolidated sweep the watchdog beat binds to the `scheduler` job
and the `obligations / audit` job, and the reconciler beat binds to the
`reconcile` caller and its `reconcile / ...` child jobs (`discover_reviews`,
`discover_auto_merge`, and the other emitted children); an `issues` wake that
skips `reconcile` therefore cannot refresh the reconciler beat. The liveness
observer job is excluded from both, so an observer failure (for example after
a delayed schedule) cannot erase the success of the operational jobs it
observes and lock the sweep into permanent failure. At least one owning job
must have completed successfully; a failed, skipped-only, missing or
unavailable owning job result is never healthy, and a truncated job page (its
`total_count` exceeds the returned rows) is reported as unknown rather than
healthy. The beat time must come from the owning jobs' own `completed_at`
evidence: if any owning job that ran has no completion time, the beat stays
unknown instead of borrowing the aggregate run's `updated_at` or `created_at`.
Missing reads, truncated pages, unavailable job detail, missing job timestamps,
unknown heartbeats and unconfigured checks are
recorded under `unknowns`; `summary.healthy` is false whenever an unknown
exists. An edited owner command is visible but is never
executed silently. A PR review with an outstanding change request is a hold,
not an orphan.

## Health report

`watchdog.py audit` emits one JSON document and an optional Markdown view:

```json
{
  "schema": 1, "repository": "owner/name", "generated_at": "2026-...Z",
  "mode": "audit", "thresholds": {"command_ack_seconds": 300},
  "summary": {"obligations": 0, "by_state": {}, "actionable": 0,
              "oldest_obligation_age_seconds": 0,
              "oldest_actionable_age_seconds": 0,
              "degraded": false, "healthy": true},
  "heartbeat": {"watchdog": {"state": "healthy|missed|unknown"},
                "reconciler": {"state": "healthy|missed|unknown"}},
  "obligations": [{"id": "...", "kind": "command", "state": "orphaned",
                   "eligible": false, "owner": "owner", "age_seconds": 0,
                   "idle_seconds": 0, "blocker": {"class": "policy",
                   "detail": "...", "evidence": ["https://..."]},
                   "next_action": "...", "detail": "..."}],
  "unknowns": []
}
```

`recover-plan` adds a bounded `recovery_plan` (action, mechanism, owner,
idempotency key) without performing it. `heartbeat` emits the current watchdog beat.
`self-check` exits 1 on a missed heartbeat and 2 on an unknown one unless
`--allow-unknown` is set; unknown is explicitly not evidence of health.

## Bounded recovery

`recover` is the only mode with a write path, and it requires live observations
(never a replayed file) plus `--confirm`. Without confirmation it is a plan.
With confirmation it executes at most `--max-writes` actions (default 3, hard
maximum 10):

- Post one durable outcome record for an ineligible or orphaned owner command
  (`central-ai-obligation-outcome`), so the command is no longer silent.
- Post one escalation record for other actionable obligations that cannot be
  routed (`central-ai-obligation-outcome` with `state=escalated`; the legacy
  `central-ai-obligation-escalated` marker is still recognised).
- Optionally request the existing authorised mechanism for an eligible
  implementation obligation (`--dispatch-workflow`). Pull request transitions
  (review/reconcile, remediation, revision, handover, completion) are not
  dispatched here: the recovery driver builds their complete requests and the
  sweep's reconcile handlers own the review reservation, so liveness recovery
  never issues a bare dispatch. A bare workflow name routes the `implement`
  mechanism; `mechanism=workflow.yml` (or `kind=workflow.yml`) routes one
  mechanism and `*=workflow.yml` is an explicit wildcard.
  Invalid or conflicting targets are reported per obligation and never
  dispatched.

The dispatch API only starts a workflow that declares `workflow_dispatch`. The
watchdog sends the base `ref` and, for the `implement` mechanism, the task
inputs `issue_number`, `task_mode=implementation` and `dry_run=false`: the task
entry point defaults a dispatch to authorisation-only, so a continuation that
omitted `dry_run=false` would not implement anything. A fresh issue dispatch has
no checkpoint the task gate can trust, so the recovery pass also mints the same
single-attempt admission claim the maintenance scheduler uses and passes its
comment id as `admission_comment_id`; without it the dispatched run fails
authorisation. Other targets must do their own discovery (as the reconciliation
and branch-sync entry points do) or declare the inputs they need. Check the
target's declared inputs before configuring a route.

A dispatch is requested only when the target workflow has no active run. A pass
that observes an actionable obligation but defers the dispatch (an active run,
the per-pass dedup or the attempt cap) first writes a trusted first-detection
record (`central-ai-obligation-detected`) if none exists, so detection stays an
independent durable event rather than a timestamp stamped only at dispatch.
Before the POST the watchdog writes a trusted intent record
(`central-ai-obligation-dispatch`) on the exact issue/PR with the obligation id,
workflow, earliest first-detection time and attempt number. That record is the durable
evidence a restarted process consults: while a request is recent and unresolved,
or the attempt cap is reached, a restart returns `deduplicated-durable` instead
of creating a second worker. A retry is allowed only after a bounded backoff and
only up to the attempt cap, so retries stay bounded. When the attempt cap is
reached and no admission claim was minted for those requests, the pass writes one
visible escalation (`state=escalated`) on the issue naming the failure instead of
returning another silent no-op; later passes return `deduplicated-escalated`
until a new admission claim appears. After the POST the watchdog
polls the bounded run list and reports `dispatched-verified:<run>` only when a
new run is visible; otherwise it reports `dispatched-unverified`. A dispatch
request is not a recovery: the next audit decides whether the obligation
actually advanced. A completed run is a new attempt governed by the target
mechanism's own bounded policy, not by the watchdog, so the watchdog adds no
competing retry or livelock policy.

Every write is re-checked against the live comment list immediately before it
is posted, must target the audited repository and a positive PR/issue number,
and carries the obligation id as its idempotency key. Recovery never pushes
code, approves a review, changes a check or merges. A failing or rate-limited
write is reported and does not abort the audit. Only actionable rows are
planned, so an intentional hold is never recovered.

### Heartbeat recovery

A missed watchdog or reconciler heartbeat is recovered by the same confirmed
recovery pass, not by a new loop. It reuses the heartbeat evidence in the audit
report and the caller's already-registered `watchdog_workflow` /
`reconciler_workflow` names, so there is no opt-in switch, input or repository
variable and no consumer-side logic beyond the existing thin caller.

The rolling `Delivery watchdog heartbeat missed or unknown` alert is the
durable record. Trusted `central-ai-heartbeat-recovery` markers on it record the
first request, each attempt and the terminal outcome, and only an issue authored
by the automation identity is adopted. Before a dispatch the pass writes the
requested record, then calls `workflow_dispatch` for the registered workflow.
The pass reads the workflow's own declaration and sends `dry_run=false` only
when that input exists, so the recovered run applies the scheduler instead of
stopping at its report-only default; a workflow without the input receives a
plain `ref` dispatch. Every POST outcome is recorded too: a
failed or not-yet-visible run leaves its reason on the alert rather than only in
the run log. A repeated sweep is a no-op: an in-flight run, a recent request or
an existing escalation is deduplicated per episode. Retries are bounded by an
attempt cap and a growing backoff; only budget exhaustion or an
authority/permission rejection writes a terminal escalation, and it names the
blocker. Heartbeat writes (alert creation, records and dispatches) share the one
recovery-pass write budget with obligation recovery, the driver and backlog
admission, so the documented `max_writes` cap covers the whole pass; release
receipts for dead claims are charged during collection too, and backlog
admission stops filling slots once the remaining budget cannot cover an
admission's claim, dispatch and any marker label, and reports the skipped
issue. A release that cannot fit the remaining budget is deferred and reported
instead of written. When the heartbeat returns,
the episode is recorded as recovered and the existing delivery observer closes
the rolling alert on its healthy-heartbeat pass, so admission proceeds without
owner labels, comments or a manual dispatch. Alert closure keeps its single
owner; recovery never closes an issue itself. Unknown heartbeat evidence never
dispatches: unknown is not proof that the scheduler died.

The deterministic behaviour (stale, fresh, failure/backoff, dedupe, permission
failure, recovery clearing) is covered by mocked-API regression tests. The
hosted end-to-end proof is integration coverage (#520), not a checkout claim.

### Recovery driver

The same recovery pass always runs the bounded recovery driver for open AI
pull requests (`recovery_driver.py`): each PR is classified from live state, a
fresh episode is keyed by its material inputs (frozen claim, head, base,
Central policy revision, blocker signature and recorded owner clarification),
and exactly one transition is requested for it: a direct dispatch for
remediation or revision, the sweep's own reconcile handlers for review,
handover and completion (reported without consuming an episode, since a
dispatch cannot name the PR), or one named escalation. Installing and
scheduling the caller is the opt-in; there is no `drive` switch. Route
overrides (`driver_routes`) are needed only where a consumer's caller filename
genuinely differs, and an unroutable mechanism fails loudly in the recovery
report instead of silently doing nothing. The durable
`central-ai-recovery-episode` record is written before the dispatch, so a
duplicate sweep or a restart converges on a no-op instead of a second worker.
A failed dispatch is not absorbed by that reservation: it is recorded as a
failed attempt on the PR (class, reason and next attempt), the next sweep
spends exactly one more bounded attempt, and the final attempt records one
explicit escalation naming the owner decision instead of retrying forever.
A dispatch whose response is ambiguous (a timeout or transport error) is
recorded and counted too, but it is never replayed blindly because the POST may
have started a worker. It is held through the bounded read-back window. The
observer can recover the exact automatic revision receiver from its trusted
continuation receipt, and escalates once if the outcome remains unknown. An
acknowledged dispatch binds GitHub's returned run ID and installed reusable-chain
evidence to the attempt. A receiver that rejected before a worker started
retries only after the caller's defect and correction are verified within the
existing attempt budget.
Every considered PR is reported in `driver_result`/`recovery.md`, including
deliberate skips and their reasons (held, in-flight, waiting, already
recorded, budget, excluded), and sweep-owned transitions are reported without
consuming an episode. One pass has one write budget: a PR already acted on by
the liveness recovery is excluded. A recorded escalation is not absorbing: a
material change mints a fresh episode, while a genuine terminal decision names
the exact owner decision. Terminal and held PRs plan no transition (a hold is
reported as a reasoned skip).
The driver is a handler inside the sweep, not another watchdog and not another
scheduled loop.

## Recovery latency and attribution

The report keeps three stages separate instead of collapsing them into one
"recovery time":

| Stage | Start | End | Bounded by |
| --- | --- | --- | --- |
| `stall_to_detection_seconds` | The configured stall/acknowledgement threshold | A durable first-detection record | Scheduler cadence |
| `detection_to_dispatch_seconds` | A durable first-detection record | A durable dispatch record | Mechanism eligibility and queue |
| `dispatch_to_resolution_seconds` | A durable dispatch record | A later terminal outcome | Worker execution and API |

Each stage reports `observed`, `p50`, `p95` and `oldest_outstanding_seconds`.
A stage with no durable evidence is listed in `unknown_stages`; it is never
reported as zero or healthy. Detection is recorded durably by the pass that
first observes an actionable obligation, even when dispatch is deferred, and is
never inferred from the threshold crossing, so the first two stages never
double-count the same wait.
Resolved obligations still contribute their completed samples; a row is not
dropped merely because it is no longer actionable. A five-minute reconciliation
cadence can only bound detection. It is not a five-minute recovery guarantee,
and the report does not claim one.

`attribution` separates causes that need different responses:

- `queue_wait_observations`: runs legitimately queued or waiting for capacity.
- `scheduler_heartbeat_missed` / `heartbeat_unknown`: a missed or unreadable
  heartbeat, reported separately from work that is merely slow.
- `api_degraded`: observations degraded by unavailable, truncated, timed-out
  or rate-limited GitHub reads.

Durable records are trusted bot markers on the exact issue/PR. A dispatch
record (`central-ai-obligation-dispatch`) proves only that a request was made;
a terminal outcome record proves the durable resolution. Untrusted comments are
ignored. Actionable incidents that remain unresolved are recorded in one rolling
`Delivery liveness alert` issue maintained by the recovery pass; it is the only
notification channel and it closes itself once no actionable obligation
remains. There is no local agent or second notifier. Repository-level conditions - a failing post-merge run on the
approved base - are advisories in the same alert: they carry no dispatch
mechanism and clear when the next run on that workflow succeeds. Repository settings negatives (auto-merge
disabled, non-empty ruleset bypass actors) are advisories too: they name the
owner action and clear when the setting is corrected.

The watchdog does not auto-route any platform-defect class. A recurring defect
surfaces as an unresolved obligation and an observer issue; it reaches the
#237/#152 trusted issue-admission path only as an owner-authored issue with an
explicit P0-P3 marker or as a trusted-evidence issue carrying the
maintenance-evidence marker and run links (`docs/central-maintenance.md`). This
reuses the existing scheduler and admission policy rather than duplicating it
or the #228 livelock policy.

## Cross-consumer registry

`watchdog.py aggregate --registry registry.json` combines per-consumer reports
into one view without network access. The registry is data, not a Central
allowlist:

```json
{"schema": 1, "consumers": [
  {"repository": "owner/one", "report": "reports/one.json"},
  {"repository": "owner/two", "report": "reports/two.json"}]}
```

Relative report paths resolve from `--registry-root`. A consumer with a
missing or unreadable report appears as degraded and unhealthy with an
explicit unknown; it is never omitted or assumed healthy. Duplicate consumers
and invalid entries are rejected. Each report's own repository is checked
against its registry entry.

## Deployment

Three independent reusable workflows, each with a caller in `examples/`:

| Workflow | Trigger | Permissions |
| --- | --- | --- |
| `delivery-watchdog.yml` | Schedule (default every 30 minutes) | Read-only audit |
| `delivery-watchdog-observer.yml` | Separate hourly schedule | `issues: write` for one alert issue |
| `delivery-watchdog-recovery.yml` | Caller-defined; this repository's caller runs after the audit in the hourly sweep and on owner dispatch, and a consumer caller may add default-branch pushes and workflow completions so a freed admission slot is backfilled | `issues`/`actions` write, `pull-requests`/`checks` read, serialised |

The audit caller never receives write permission. The recovery caller in this
repository runs after the audit in the same sweep and on owner dispatch; the
write pass is bounded and serialised. The hosted recovery
runs observed so far were event-driven, not scheduled, so
no scheduled-recovery evidence is claimed. Its workflow concurrency group
serialises writes per repository, and dispatch deduplication makes a scheduled
or restarted pass safe rather than duplicating workers. The observer runs as a
separate job of the same sweep and opens or updates exactly one actionable issue
when a heartbeat is missed or unknown.

### Automatic recovery per scenario

The obligation inventory and routing are implemented in the watchdog, but
whether recovery runs without an owner is a property of the caller trigger, not
of the audit code. The required hosted scenarios, the exact evidence each one
needs and the current pass/fail record are kept in
[delivery-liveness-validation.md](delivery-liveness-validation.md); no scenario
is marked passed without its run ids, exact head/base and before/after
obligation state. The three scenarios named by the acceptance criteria map as:

| Scenario | Kind | Owning mechanism | Safe to automate? | Automatically invoked today? |
| --- | --- | --- | --- | --- |
| Admitted issue stranded before PR creation | `issue` | `implement` (existing implementation workflow) | Yes: the dispatch now carries the issue number the entry point requires and mints an admission claim when needed; the durable intent lives on the issue because there is no PR | Yes: the recovery job runs in the sweep and on owner dispatch; a hosted trial dispatched a continuation automatically, but the attempt ended blocked |
| Interrupted implementation with an existing draft PR | `implementation` | `implement` (bounded continuation) | Partly: the trusted lifecycle marker supplies the attempt, limit, run and checkpoint. An active run keeps the row in flight, so no duplicate worker is requested; a published checkpoint is dispatched as a trusted resume. Every other dispatched attempt (unobserved, stalled or interrupted before checkpoint publication) carries a minted single-attempt admission claim because the gate has no trusted resume to accept. An exhausted budget escalates to the owner. A blocked marker also escalates to the owner: the protected task gate only retries a blocked implementation for the authorised owner, so a bot continuation would be denied. An explicit owner hold (`ai-no-merge`, change-request veto, clarification or manual acceptance) keeps the row held, while the expected draft PR state is not itself a hold. | Yes: same recovery job (sweep event/schedule, owner dispatch); a hosted trial dispatched one continuation after a cancellation, and it ended blocked |
| Abandoned checkpoint | `pr` | `reconcile` (checkpoint and abandoned-handoff handling in `reconcile.py`) | Yes: the reconciler revalidates the checkpoint before acting | Yes: same recovery job (sweep event/schedule, owner dispatch); no hosted recovery evidence for this scenario yet |
| Eligible PR with a lost stage event | `pr` | `reconcile` | Yes: the reconciler re-reads the exact head and base | Yes: same recovery job (sweep event/schedule, owner dispatch); no hosted recovery evidence for this scenario yet |

`central-ai-reconciliation.yml` runs the liveness audit, the bounded recovery pass,
hourly as reconciliation and on owner dispatch. The audit itself stays
read-only; the write pass is bounded by `max_writes`, serialised by its
concurrency group and revalidates provenance and policy before every write.
Native schedule delivery is delayed, so the audit-completion trigger is the
prompt path and the schedule is only a fallback. `central-ai-reconciliation.yml`
is the only scheduled workflow in this repository; the recovery pass's own
schedule is the same hourly sweep. See
[reconciliation-sweep.md](reconciliation-sweep.md) for the loop inventory. The watchdog's
implement dispatch sends the full non-dry-run payload (`issue_number`,
`task_mode=implementation`, `dry_run=false`). A fresh attempt without a
checkpoint mints the same single-attempt admission claim the maintenance
scheduler uses (reusing `admission.py`), so the gate's existing admission
authority authorises the bot dispatch; the claim binds the live issue snapshot
and expires, and the task workflow revalidates it before dispatch. An actionable
row is also escalated durably (the observer opens or updates one issue) instead
of being silently dropped. A hosted trial on 2026-12-16 recorded an automatic
recovery dispatch: after an interrupted implementation, the continuation run
was created by `github-actions[bot]`, not the owner. The continuation ended
`blocked`, so end-to-end recovery is not evidenced, and the watchdog's own
recovery artifact is not publicly readable.

**What is not guaranteed:** both the watchdog and the observer run on GitHub's
scheduler. If that scheduler is out, neither can detect it. Configure an
external monitor (for example an uptime service or GitHub status webhook) on
the repository's Actions page or the observer issue, or accept that
scheduler-level outages are detected only when GitHub recovers. This is an
explicit residual gap, not a claim of end-to-end monitoring.

## Operational runbook

1. **Identify an orphan.** Open the latest watchdog report or run
   `python3 scripts/adversarial-review/watchdog.py audit --markdown report.md`.
   Actionable rows have `unacknowledged`, `orphaned`, `stalled` or `escalated`.
2. **Inspect evidence.** Follow the obligation's evidence links (run, job and
   comment URLs). Check the exact head/base, command comment, durable markers
   and whether a hold, veto or manual acceptance applies.
3. **Resume safely.** Prefer the existing trusted path: post `/ai review`,
   fix the reviewed input, sync the branch, or let the reconciler resume. Do not
   replay a coding handoff or bypass checks.
4. **Escalate.** If no safe automatic path exists, record the exact blocker,
   evidence, next action and owner in the PR/issue and on the health report.
5. **Verify recovery.** A new run or durable outcome with a later timestamp
   clears the finding; the same failure repeat does not reset the clock.
6. **Watchdog outage.** The observer job checks the watchdog and
   reconciler heartbeats in the sweep and raises one alert issue.
   Check that issue first; then inspect the Actions schedules and run the
   watchdog manually. An unknown heartbeat is not health.
7. **Cross-consumer view.** Collect each consumer's report artifact and run
   `aggregate --registry ...`. A degraded row names the consumer and reason;
   missing reports are never silently dropped.
8. **Recovery.** Run the recovery caller with `max_writes` and optional
   per-mechanism dispatch targets. It writes at most the cap and never merges.
   A `dispatched-verified:<run>` result means a new run was observed; a
   `dispatched-unverified` result means the request was made but not yet
   observed, and must not be reported as recovered. Re-run the audit afterwards
   and confirm the obligation advanced or moved to a durable outcome with a
   later timestamp. If the same incident recurs, link the evidence in the
   existing GitHub issue instead of opening a second tracker.

Rollout: audit-only first for at least one week, compare with known PRs and
owner commands, then enable the observer, then use recovery manually before
considering any schedule. Rollback is disabling the caller; the watchdog holds
no state of its own and audit mode has no write path.
