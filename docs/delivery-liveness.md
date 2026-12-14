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
| Missed reconciler or watchdog heartbeat | 20 min | On-call owner / external observer |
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
  "obligations": [{"id": "...", "kind": "command", "state": "orphaned",
                   "eligible": false, "owner": "owner", "age_seconds": 0,
                   "idle_seconds": 0, "blocker": {"class": "policy",
                   "detail": "...", "evidence": ["https://..."]},
                   "next_action": "...", "detail": "..."}],
  "unknowns": []
}
```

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
- Optionally request an existing recovery workflow (`--dispatch-workflow`) for
  eligible orphaned review work. Dispatch is skipped while that workflow has an
  active run, so duplicate scans cannot create a retry storm; the workflow then
  revalidates provenance, holds, approvals and checks under its own policy.

Every write is re-checked against the live comment list immediately before it
is posted, must target the audited repository and a positive PR/issue number,
and carries the obligation id as its idempotency key. Recovery never pushes
code, approves a review, changes a check or merges. A failing or rate-limited
write is reported and does not abort the audit.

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
6. **Watchdog outage.** A missed watchdog heartbeat is detected by the
   independent self-check observer (slice 3). Without an external observer,
   scheduler-level outage detection is explicitly not guaranteed.

Rollout: audit-only first, review the report against known PRs, then enable
recovery routing per consumer. Rollback is disabling the scheduled caller;
the watchdog holds no state and never writes in audit mode.
