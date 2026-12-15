# Delivery liveness

This document defines the liveness invariant, obligation identities, state
projection, ownership, timeout policy and failure domains for the independent
delivery watchdog. The parent issue is #221; this is the first of four ordered
slices (#222-#225). The watchdog is a read-only audit in this slice: it never
dispatches, merges or writes.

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

| Identity | Admitted by | Authority |
| --- | --- | --- |
| `command:<repo>:<pr>:<comment-id>` | Authenticated owner comment starting `/ai` | Immutable comment id, body, author and timestamps |
| `pr:<repo>:<number>` | Same-repository AI branch `ai/issue-N` by the automation author | Pull request head, base, author |
| `ci:<repo>:<pr>:<check>` | Required check on an admitted PR | Exact-head check run |
| `sync:<repo>:<pr>` | Admitted PR behind the approved base or conflicted | Base tip and mergeability |
| `issue:<repo>:<number>` | Open issue labelled `ai-task` | Issue state and linked AI PR |

An ordinary open issue, a Dependabot PR or any other PR without an owner
command is **not** an AI task and creates no obligation. A command creates an
obligation to acknowledge and answer it even when the PR is not eligible to
execute automation. Superseded commands are completed with their successor
recorded; they are never replayed.

Durable evidence markers consumed by the projection include the delivery
status, review claim, acceptance assessment, chain handoff, recovery
reservation, recovery escalation, remediation, revision status and the
watchdog outcome/escalation records. Only comments authored by
`github-actions[bot]` on the exact issue/PR URL are trusted.

## State projection

| State | Meaning | Actionable |
| --- | --- | --- |
| `completed` | Merged/closed, superseded, or terminally acknowledged | no |
| `held` | Intentional hold: draft, `ai-no-merge`, human veto, manual acceptance, owner clarification | no (owner visible) |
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

Automation owns recovery and escalation while `owner="automation"`. Owner
holds, vetoes, manual acceptance and clarification transfer the visible next
action to `owner="owner"`. Escalation text states the exact blocker, evidence
links, the smallest next action and who owns it.

## Failure domains

- **GitHub API**: partial, paginated, rate-limited or unavailable reads. The
  report records `unknowns` and is degraded, never an empty healthy backlog.
- **Scheduler**: a missed schedule cannot be detected by the same scheduler.
  The watchdog heartbeat is checked independently; a genuinely external
  observer is required for scheduler-level outages (slice 3).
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

Known gaps for later slices: durable acknowledgement writes and recovery
routing (#225), cross-consumer registry and external monitoring (#223), and
hosted integration validation (#224).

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

Missing reads, truncated pages, unavailable job detail, unknown heartbeats and
unconfigured checks are recorded under `unknowns`; `summary.healthy` is false
whenever an unknown exists. An edited owner command is visible but is never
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
  "failure_domains": {"api": [], "scheduler": [], "evidence": [],
                      "configuration": [], "other": [],
                      "queue": {"waiting": 0, "oldest_waiting_age_seconds": 0,
                                "obligations": []}},
  "latency": {"threshold_to_detection": {"samples": 0, "p50_seconds": null,
                                          "p95_seconds": null,
                                          "oldest_outstanding_seconds": 0},
              "detection_to_dispatch": {"samples": 0, "p50_seconds": null,
                                         "p95_seconds": null,
                                         "oldest_outstanding_seconds": 0},
              "dispatch_to_resolution": {"samples": 0, "p50_seconds": null,
                                          "p95_seconds": null,
                                          "oldest_outstanding_seconds": 0},
              "note": "..."},
  "obligations": [{"id": "...", "kind": "command", "state": "orphaned",
                   "eligible": false, "owner": "owner", "age_seconds": 0,
                   "idle_seconds": 0, "blocker": {"class": "policy",
                   "detail": "...", "evidence": ["https://..."]},
                   "next_action": "...", "detail": "..."}],
  "unknowns": []
}
```

`failure_domains` keeps separate things separate: an API read failure, a
missed scheduler heartbeat, incomplete evidence (truncated or missing pages), a
configuration gap (no required checks), and ordinary queue waits. A waiting
obligation inside its documented threshold is a legitimate capacity wait, not
a failure; it is still never counted as health. GitHub is a shared failure
domain, so an API or scheduler outage is reported as an outage rather than as a
backlog of unhealthy obligations.

`latency` reports three segments with samples, p50, p95 and the oldest
outstanding value. `threshold_to_detection` is the age past the documented
threshold at this snapshot. Detection itself is not persisted, so
`detection_to_dispatch` measures threshold crossing to the durable dispatch
intent and is an **upper bound**. `dispatch_to_resolution` uses the durable
intent and terminal outcome stamps. A missing sample is unknown, not zero, and
scheduling cadence is not a five-minute recovery guarantee.

`recover-plan` adds a bounded `recovery_plan` (action, owner, idempotency key)
without performing it. `heartbeat` emits the current watchdog beat.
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
  reconciled (`central-ai-obligation-outcome` with `state=escalated`; the
  legacy `central-ai-obligation-escalated` marker is still recognised).
- Optionally request an existing recovery workflow for eligible work.
  `--dispatch-workflow` remains the default for `command`/`pr` review work and
  `--dispatch-workflows '{"ci":"...","sync":"..."}'` maps a kind to its own
  authorised workflow. Dispatch is skipped while that workflow has an active
  run, so duplicate scans cannot create a retry storm; the workflow then
  revalidates provenance, holds, approvals and checks under its own policy.

Every obligation kind has an explicit route. Kinds without a configured
mechanism escalate with their blocker instead of inventing a new controller:

| Kind | Eligible action | Ineligible action |
| --- | --- | --- |
| `command` | `reconcile-existing-recovery` | `acknowledge-terminal-outcome` |
| `pr` | `reconcile-existing-recovery` | `escalate` |
| `ci` | `ci-remediation` | `escalate` |
| `sync` | `sync-existing-recovery` | `escalate` |
| `issue` | `escalate-issue-admission` | `escalate` |

A dispatch is an at-most-once request **under the caller's serialised
concurrency group**, not a verified recovery. Before the POST the recovery pass
posts a trusted durable intent record (`central-ai-obligation-dispatch`) with
the obligation identity, workflow and attempt number. On a later run or a
restarted runner that record is read back:

- an active run of the requested workflow is `deduplicated-active`;
- a run created after the intent is `dispatch-observed`; it proves delivery,
  not resolution, and the next audit verifies the outcome;
- an intent without a run is `deduplicated-pending` during a 15-minute grace
  period, so an uncertain API response cannot immediately duplicate the POST;
- after the grace period a lost dispatch may be retried, up to three durable
  attempts per obligation and workflow, then `dispatch-exhausted`. Exhaustion
  writes a terminal escalation outcome so the next audit surfaces the incident
  instead of the failure disappearing; automatic retries stop.

The intent is written before the POST and is never rewritten, so a crash
between the write and the request leaves a conservative, bounded record rather
than an unbounded retry loop. After writing an intent the pass re-reads the
comment list: if a concurrent pass recorded a higher intent id, it does not
POST. Together with the caller's serialised concurrency group this prevents a
pair of racing passes from both requesting the same worker. The guarantee is
conditional on that serialisation and on comment visibility; if the intent's
identity cannot be verified the pass deliberately does not POST and waits for
the grace period. Attempts are per obligation, and the existing per-run and
active-run deduplication still apply, so there are no competing decision
policies or duplicate workers.

Every write is re-checked against the live comment list immediately before it
is posted, must target the audited repository and a positive PR/issue number,
and carries the obligation id as its idempotency key. Recovery never pushes
code, approves a review, changes a check or merges. A failing or rate-limited
write is reported and does not abort the audit.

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
| `delivery-watchdog-recovery.yml` | Owner `workflow_dispatch` only | `issues`/`actions` write, `pull-requests`/`checks` read, serialised |

The audit caller never receives write permission. The recovery caller is
currently owner-dispatched: a write pass is an explicit owner decision, and
its workflow concurrency group serialises writes per repository. The observer
runs on a different schedule and opens or updates exactly one actionable issue
when a heartbeat is missed or unknown.

### Proposed cadence

The target is immediate event-driven wakeups where the consumer's caller
supports them (`workflow_run` completion, `issues`, `issue_comment`,
`pull_request`) plus a five-minute reconciliation sweep as a safety net for
missed events. Five minutes is the smallest supported GitHub schedule interval
and is justified against the 15-minute idle threshold: it bounds reconciliation
lag to roughly a third of the threshold without polling more often than the
platform supports. The 30-minute audit and hourly observer remain the
reconciliation defaults until a consumer opts in, because changing a caller's
triggers is a consumer workflow change, not a Central code change. Scheduling
recovers work; it does not make recovery faster than the queue, API or the
workflow's own runtime, and the latency report above keeps those waits
separate. Enabling a scheduled **write** pass also needs the consumer's
explicit authorisation; this document does not grant it.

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
6. **Watchdog outage.** The observer workflow checks the watchdog and
   reconciler heartbeats on a separate schedule and raises one alert issue.
   Check that issue first; then inspect the Actions schedules and run the
   watchdog manually. An unknown heartbeat is not health.
7. **Cross-consumer view.** Collect each consumer's report artifact and run
   `aggregate --registry ...`. A degraded row names the consumer and reason;
   missing reports are never silently dropped.
8. **Recovery.** Run the recovery caller manually with `max_writes` and the
   authorised dispatch workflow(s) for the kinds being recovered. It writes at
   most the cap and never merges. Re-run the audit afterwards and confirm the
   obligations moved to a durable outcome with a later timestamp. A
   `dispatch-exhausted` result leaves an escalation record: read it instead of
   re-dispatching the same workflow.

Rollout: audit-only first for at least one week, compare with known PRs and
owner commands, then enable the observer, then use recovery manually before
considering any schedule. Rollback is disabling the caller; the watchdog holds
no state of its own and audit mode has no write path.
