# Delivery liveness recovery hosted validation (#341)

This is the operational acceptance record for
[#239](https://github.com/r0w4n/central-ai-workflow/issues/239), tracked by
[#341](https://github.com/r0w4n/central-ai-workflow/issues/341). It records what
hosted evidence exists for the six required scenarios, what is still missing and
whether #239's architecture capability can be declared complete.

The record is deliberately separate from implementation acceptance. #239 was
closed and its implementation merged as #302 (`a97bd2f`); neither proves that
the capability works operationally. A scenario is only `passed` with its exact
run ids, head/base and before/after obligation state.

The embedded JSON record below is authoritative and is checked by
`scripts/check-delivery-liveness-validation.py` and
`tests/test_delivery_liveness_validation.py`. Prose cannot upgrade a status.

## Platform limitation

Native schedule delivery in this repository is **sporadic and delayed**, not
absent and not dependable. Between 2026-12-15T17:02Z and 2026-12-16T12:28Z the
liveness audit and observer crons (intended every 30 and 60 minutes) produced
only four schedule runs, at times that do not match their crons:

- liveness audit: [49607889383](https://github.com/r0w4n/central-ai-workflow/actions/runs/49607889383), [49751832160](https://github.com/r0w4n/central-ai-workflow/actions/runs/49751832160)
- observer: [49597150263](https://github.com/r0w4n/central-ai-workflow/actions/runs/49597150263), [49750437420](https://github.com/r0w4n/central-ai-workflow/actions/runs/49750437420)

A five-minute cadence therefore cannot be claimed from schedules. Event-driven
wake-ups (push and workflow completion) are the supported equivalent, and a
cadence can only bound detection, never recovery. A scheduler-level outage is
still invisible to both the audit and the observer; an external monitor remains
required.

## Open evidence gaps

The automatic recovery path now exists in the caller and the watchdog:

- `.github/workflows/central-ai-liveness-recovery.yml` runs on completion of
  the Central AI liveness audit, hourly as reconciliation, and on owner
  dispatch. The audit stays read-only; the write pass is bounded and
  serialised.
- The watchdog's implementation dispatch sends the full non-dry-run payload
  (`issue_number`, `task_mode=implementation`, `dry_run=false`) and mints a
  single-attempt admission claim when there is no trusted checkpoint resume
  (`scripts/adversarial-review/watchdog.py`).

Having the path is not evidence that it recovered anything. A hosted trial on
2026-12-16 did exercise it: the implementation run for scratch issue #387 was
cancelled, automatic liveness recovery passes ran, and a continuation
(`49913275951`) was created by `github-actions[bot]`, not the owner. That
attempt then ended `blocked`. The three recovery scenarios are therefore `partial`, not `passed`:
the recovered attempt did not complete and the watchdog's own recovery artifact
is not publicly readable. They become `passed` only when a completed run with
its exact head/base, before/after obligation state and reported outcome is
captured. `scripts/opencode-ai-task/publish-pr.sh`
also appends a canonical `Closes #N` footer to implementation pull requests; a
pull request carrying this record must not close #341, so the trusted publisher
or the owner has to remove that reference.

## Wake-up delay

The workflow-run wake-ups on 2026-12-16 were measured from the public Actions
API. The source is the unique completed run of a triggering workflow
(`Central AI task` or `Central AI review`) between the previous liveness run and
the wake-up; the delay is the wake-up run's creation time minus the source run's
completion time.

| Source (completed) | Wake-up (created) | Delay | Wake-up result |
| --- | --- | --- | --- |
| [49795078643](https://github.com/r0w4n/central-ai-workflow/actions/runs/49795078643) task, 12:20:00Z | [49795089491](https://github.com/r0w4n/central-ai-workflow/actions/runs/49795089491) 12:20:02Z | 2s | success |
| [49795078897](https://github.com/r0w4n/central-ai-workflow/actions/runs/49795078897) review, 12:20:06Z | [49795111489](https://github.com/r0w4n/central-ai-workflow/actions/runs/49795111489) 12:20:08Z | 2s | cancelled |
| [49895734065](https://github.com/r0w4n/central-ai-workflow/actions/runs/49895734065) task, 20:35:11Z | [49898660602](https://github.com/r0w4n/central-ai-workflow/actions/runs/49898660602) 20:35:14Z | 3s | success |
| [49894348758](https://github.com/r0w4n/central-ai-workflow/actions/runs/49894348758) review, 20:14:28Z | [49894388689](https://github.com/r0w4n/central-ai-workflow/actions/runs/49894388689) 20:14:32Z | 4s | success |

The measured delay is two to four seconds across task and review completions,
and task-driven and review-driven wake-ups have both completed successfully,
not merely been enqueued. "Immediate" is measured, not asserted. The
concurrency policy serialises overlapping wake-ups (49795111489 was cancelled),
which is not lost work. The exact base and the obligation state before and after
are still not captured, so the scenario remains partial.

`base` is a property of a pull request, not of a `workflow_run` or `schedule`
event. Wake-up, schedule, observer and alert rows therefore record the exact
`head` but no `base`; only recovery rows and passed scenarios must carry both.

## Results at a glance

| Scenario | Status | Evidence |
| --- | --- | --- |
| Stranded admitted issue | partial | Continuation 49913275951 was created by github-actions[bot], not the owner; the attempt ended blocked |
| Lost dispatch | not run | Local tests only; no hosted lost-dispatch reconciliation recorded |
| Restart/interruption | partial | Cancelled run 49911667474 was followed by one continuation 49913275951; the attempt ended blocked |
| Event-driven wake-up | partial | Workflow-run wake-ups recorded with 2-4s measured delays; the recovery pass also woke from liveness completion |
| Five-minute cadence | partial | Decision: event-driven wake-ups are the supported equivalent; schedules only bound detection |
| Independent observation | partial | Observer opened and closed #305; no recovery outcome has ever been reported |

## Outcome

`architecture_complete` is **false**. #239 cannot be declared operationally
complete: event-driven wake-ups and independent heartbeat alerting are partially
evidenced, and a hosted trial proved automatic recovery dispatch but the
continuation ended blocked. Stranded-issue and restart/interruption recovery are
partially evidenced; lost-dispatch recovery and the watchdog's
recovery-outcome report still have no hosted evidence.

This record is not acceptance: #341 stays open until the six scenarios are
evidenced, even if the implementation pull request merges. A pull request that
carries this record must not close #341; a `Closes #341` footer has to be
removed before merge.

## Recording a hosted run

1. Run the scenario against an exact Central revision and note the head/base.
2. Capture the workflow run ids and URLs, the obligation id, and the state
   before and after (stalled, durable dispatch, terminal outcome).
3. Add an `evidence` row with `run_id`, full `head`, full `base`, `event`,
   `conclusion` and a short note. Mark recovery evidence with `role:
   "recovery"`; the independent-observation scenario needs one such row, not
   only observer/alert rows. For a wake-up, record `source_run_id`,
   `source_completed_at`, `started_at` and `wakeup_delay_seconds` together; the
   validator recomputes the delay from the timestamps, and a `passed`
   event-driven wake-up needs at least one row carrying all four. Fill
   `before`/`after` and
   `reported_outcome` (one of `dispatched-verified`, `dispatched-unverified`,
   `terminal` or `durable`, optionally with a `:detail` suffix) before marking a
   scenario `passed`.
4. Never flip a status from a merge, a green workflow conclusion alone or a
   local test. Re-run the validator and its tests.

Older observer/schedule rows may omit `base` because it was not captured when
they were recorded. It is mandatory for any row marked `role: recovery` and for
any scenario marked `passed`, and is validated as a full SHA whenever present.

<!-- delivery-liveness-validation:start -->
```json
{
  "schema": 1,
  "issue": 341,
  "parent": 239,
  "updated": "2026-12-16",
  "candidate": {
    "repository": "r0w4n/central-ai-workflow",
    "sha": "a97bd2f13a46915ee934d03ef7371d4b4fb22f38"
  },
  "platform_limitations": [
    "Native schedule delivery is sporadic and heavily delayed. Four schedule runs were observed in about nineteen hours across crons that intend 30- and 60-minute cadences, at times that do not match the cron. A five-minute cadence cannot be assumed.",
    "A scheduler-level outage cannot be detected by the same scheduler. The observer is independent of the audit but shares GitHub's scheduler and API failure domain, so an external monitor is still required.",
    "central-ai-liveness-recovery.yml runs after each Central AI liveness audit, hourly as reconciliation and on owner dispatch. At the 2026-12-16T22:52Z query, the 32 recorded caller runs (latest created 22:33Z) were 23 successful, 1 in progress and 8 pending; all were workflow_run events and none an owner dispatch. The reusable delivery-watchdog-recovery.yml has no direct runs because it is only called. The caller's own recovery artifact is not publicly readable."
  ],
  "scenarios": [
    {
      "id": "stranded-admitted-issue",
      "title": "An admitted ai-task issue with no in-progress implementation is detected and automatically recovered without an owner dispatch",
      "status": "partial",
      "before": "Scratch issue #387 was admitted; implementation run 49911667474 was cancelled at 2026-12-16T21:42Z with no pull request holding the work.",
      "after": "Automatic recovery passes ran at 21:48Z (for example 49913266155, success) and continuation 49913275951 was created at 21:48:43Z by github-actions[bot], not the owner. PR #394 was opened on head db0d237a7b57346fc33a3936f8105a8127e2c01f / base 94d3c0a303843dc67d2a6141589b7564ee100021 with the durable marker phase=blocked attempt=1 max=3 checkpoint=none run=49913275951, and was closed at 22:30Z.",
      "required_evidence": [
        "Recovery run id and URL",
        "Exact issue number and the exact head/base",
        "Obligation state before (stalled) and after (durable dispatch or terminal outcome)",
        "Proof that no owner dispatch started the worker"
      ],
      "evidence": [
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49911667474",
          "run_id": 49911667474,
          "head": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "event": "issues",
          "conclusion": "cancelled",
          "note": "The interrupted implementation worker; the owner cancelled it and the trial recorded it as a simulated interruption."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49913266155",
          "run_id": 49913266155,
          "head": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "event": "workflow_run",
          "conclusion": "success",
          "note": "Automatic liveness recovery pass, started 21:48:40Z from a liveness completion rather than an owner dispatch; continuation 49913275951 was created three seconds later."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49913275951",
          "run_id": 49913275951,
          "head": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "event": "workflow_dispatch",
          "conclusion": "failure",
          "note": "Continuation created at 21:48:43Z by github-actions[bot]; it recorded a blocked implementation and did not complete."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/pull/394",
          "head": "db0d237a7b57346fc33a3936f8105a8127e2c01f",
          "base": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "note": "Draft pull request for the continuation; its durable marker is phase=blocked attempt=1 max=3 checkpoint=none run=49913275951."
        }
      ],
      "limitations": [
        "The continuation was dispatched automatically, but it failed at attempt 1 of 3 and the lifecycle recorded an actionable blocker instead of retrying, so end-to-end recovery is not evidenced.",
        "The watchdog's recovery.json/markdown artifact is not publicly readable, so its own reported outcome cannot be quoted; only the durable pull request record is available.",
        "The owner recorded an earlier central-integration trial (issue #71, released revision 52b1869) that did not continue a cancelled implementation; the continuation fix is newer than that trial."
      ],
      "next_action": "Capture a completed recovery pass with the watchdog's reported outcome and the exact head/base, then mark this scenario passed; until then the automatic-dispatch result stays partial."
    },
    {
      "id": "lost-dispatch",
      "title": "A workflow dispatch lost after a merge is reconciled by the event-driven wake-ups",
      "status": "not-run",
      "required_evidence": [
        "Recovery run id and URL",
        "Exact head/base at the lost dispatch",
        "Durable dispatch intent before and after (attempt count and state)",
        "Proof that a second worker was not created"
      ],
      "evidence": [],
      "limitations": [
        "Durable-intent and bounded-retry behaviour is covered by local tests only; no hosted recovery pass has run."
      ],
      "next_action": "Induce a lost dispatch in a hosted recovery pass and record the durable intent and the next audit."
    },
    {
      "id": "restart-interruption",
      "title": "A cancelled or interrupted worker is reconciled on the next wake-up with no duplicate worker",
      "status": "partial",
      "before": "One interrupted worker: implementation run 49911667474 was cancelled at 2026-12-16T21:42Z.",
      "after": "One continuation worker: run 49913275951 was dispatched at 21:48:43Z after the cancelled worker had ended. PR #394 records attempt=1 and no second dispatch, but the continuation ended blocked.",
      "required_evidence": [
        "Both run ids (interrupted and reconciling)",
        "Exact head/base",
        "Worker count before and after",
        "Durable record showing deduplication rather than a second POST"
      ],
      "evidence": [
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49911667474",
          "run_id": 49911667474,
          "head": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "event": "issues",
          "conclusion": "cancelled",
          "note": "The interrupted worker; it was cancelled and ended at 21:42:19Z."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49913275951",
          "run_id": 49913275951,
          "head": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "event": "workflow_dispatch",
          "conclusion": "failure",
          "note": "The single continuation created by github-actions[bot]; no concurrent duplicate worker is recorded."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/pull/394",
          "head": "db0d237a7b57346fc33a3936f8105a8127e2c01f",
          "base": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "note": "Draft pull request carrying the durable marker phase=blocked attempt=1 max=3 checkpoint=none run=49913275951."
        }
      ],
      "limitations": [
        "The continuation proves one follow-up dispatch after the interruption, but it ended blocked, so reconciliation to a completed implementation is not evidenced.",
        "The watchdog artifact that would show durable-intent deduplication is not publicly readable; the attempt=1 marker is the available durable record."
      ],
      "next_action": "Capture a continuation that reconciles to completion, with both run ids, exact head/base, worker count before/after and the deduplication record, then mark this scenario passed."
    },
    {
      "id": "event-driven-wakeup",
      "title": "Reconciliation is immediate on task/review completion",
      "status": "partial",
      "required_evidence": [
        "Source workflow completion time",
        "Reconciliation run id and start time",
        "Exact head/base",
        "Obligation state before and after"
      ],
      "evidence": [
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49794120864",
          "run_id": 49794120864,
          "head": "72ed8c471d0e98bc0b53602d3f5fbda5767bf677",
          "event": "workflow_run",
          "conclusion": "success",
          "note": "Reconciliation woke from a workflow_run event."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49795089491",
          "run_id": 49795089491,
          "head": "ed2362c021fbef4af707e7c39799505c93d7e3fd",
          "event": "workflow_run",
          "conclusion": "success",
          "source_run_id": 49795078643,
          "source_completed_at": "2026-12-16T12:20:00Z",
          "started_at": "2026-12-16T12:20:02Z",
          "wakeup_delay_seconds": 2,
          "note": "Liveness audit woke from the Central AI task completion (unique triggering run since the previous liveness run); delay measured from the public Actions API."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49795111489",
          "run_id": 49795111489,
          "head": "ed2362c021fbef4af707e7c39799505c93d7e3fd",
          "event": "workflow_run",
          "conclusion": "cancelled",
          "source_run_id": 49795078897,
          "source_completed_at": "2026-12-16T12:20:06Z",
          "started_at": "2026-12-16T12:20:08Z",
          "wakeup_delay_seconds": 2,
          "note": "Woke from the Central AI review completion (unique triggering run in that interval) and was cancelled by the concurrency policy; this is serialisation, not lost work."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49898660602",
          "run_id": 49898660602,
          "head": "acccdefd4da6a4ee3dc1632a8059245f35349a15",
          "event": "workflow_run",
          "conclusion": "success",
          "source_run_id": 49895734065,
          "source_completed_at": "2026-12-16T20:35:11Z",
          "started_at": "2026-12-16T20:35:14Z",
          "wakeup_delay_seconds": 3,
          "note": "A task-completion wake-up that completed successfully, measured independently of the earlier task pair. Delay from the public Actions API."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49894388689",
          "run_id": 49894388689,
          "head": "5aee8b3184cce2808aba8f5560a4cc793ab68c12",
          "event": "workflow_run",
          "conclusion": "success",
          "source_run_id": 49894348758,
          "source_completed_at": "2026-12-16T20:14:28Z",
          "started_at": "2026-12-16T20:14:32Z",
          "wakeup_delay_seconds": 4,
          "note": "A review-completion wake-up that completed successfully (the source review run was skipped, and the earlier review pair was cancelled by concurrency). Delay from the public Actions API."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49913266155",
          "run_id": 49913266155,
          "head": "94d3c0a303843dc67d2a6141589b7564ee100021",
          "event": "workflow_run",
          "conclusion": "success",
          "note": "Automatic recovery pass woke from a liveness completion at 21:48:40Z; the continuation run was created three seconds later. The exact source run, base and obligation state were not captured."
        }
      ],
      "limitations": [
        "The wake-up delay is measured (2-4s) for task and review completions, and both kinds completed successfully. The recovery pass also woke from a liveness completion, but the obligation state before/after and the exact base are not captured, so the scenario is not passed."
      ],
      "next_action": "Capture the obligation state before/after and the exact base for a wake-up, then attach a recovery run that reports its outcome."
    },
    {
      "id": "five-minute-cadence",
      "title": "The reconciliation cadence is documented and justified, or the event-driven equivalent is evidenced",
      "status": "partial",
      "required_evidence": [
        "Configured cron or event trigger",
        "Observed run timestamps against the intended cadence",
        "Statement of what the cadence can and cannot bound"
      ],
      "evidence": [
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49607889383",
          "run_id": 49607889383,
          "head": "e127f603ae4bc387ae65453b02f81f8ec1b08709",
          "event": "schedule",
          "conclusion": "success",
          "note": "Liveness audit schedule delivery, 2026-12-15T17:52Z."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49751832160",
          "run_id": 49751832160,
          "head": "a80aebfa66df4bf0f7e6fdb11ae5afdf7369922e",
          "event": "schedule",
          "conclusion": "success",
          "note": "Liveness audit schedule delivery, 2026-12-16T08:17Z."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49597150263",
          "run_id": 49597150263,
          "head": "cd9ac5dbccb2877dd5ccaf5a49292b38a1faa5a4",
          "event": "schedule",
          "conclusion": "failure",
          "note": "Observer schedule delivery, 2026-12-15T17:02Z; it opened #305."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49750437420",
          "run_id": 49750437420,
          "head": "a80aebfa66df4bf0f7e6fdb11ae5afdf7369922e",
          "event": "schedule",
          "conclusion": "success",
          "note": "Observer schedule delivery, 2026-12-16T08:09Z; it closed #305."
        }
      ],
      "limitations": [
        "Decision: event-driven wake-ups are the supported equivalent; the five-minute cadence is retained only as a detection bound. Only four schedule runs were delivered in about nineteen hours, and their times do not match the cron. The event-driven equivalent now has a measured 2-4s wake-up delay across task and review completions (see event-driven-wakeup). A cadence bounds detection, never recovery."
      ],
      "next_action": "Keep the event-driven equivalent as the supported path; a five-minute schedule is not claimed until the platform delivers it."
    },
    {
      "id": "independent-observation",
      "title": "The watchdog reports the recovery outcome, not just an alert",
      "status": "partial",
      "before": "Watchdog heartbeat missed; observer opened issue #305.",
      "after": "Heartbeat healthy; observer closed issue #305. No recovery pass ran.",
      "required_evidence": [
        "Observer run id and URL",
        "Alert issue URL",
        "Recovery run id and URL",
        "Recovery outcome recorded by the watchdog"
      ],
      "evidence": [
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49597150263",
          "run_id": 49597150263,
          "head": "cd9ac5dbccb2877dd5ccaf5a49292b38a1faa5a4",
          "event": "schedule",
          "conclusion": "failure",
          "note": "Independent observer detected the missed/unknown heartbeat."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/issues/305",
          "note": "One alert issue, opened 2026-12-15T17:02Z and closed 2026-12-16T08:09Z."
        },
        {
          "url": "https://github.com/r0w4n/central-ai-workflow/actions/runs/49750437420",
          "run_id": 49750437420,
          "head": "a80aebfa66df4bf0f7e6fdb11ae5afdf7369922e",
          "event": "schedule",
          "conclusion": "success",
          "note": "Observer closed the alert after a healthy heartbeat."
        }
      ],
      "limitations": [
        "Alerting is evidenced. A hosted recovery pass has now run (49913266155), but its watchdog-reported recovery outcome is not publicly readable, so no recovery outcome can be quoted."
      ],
      "next_action": "Run a hosted recovery pass and attach its recovery_result (dispatched-verified, dispatched-unverified or a durable outcome) to this record."
    }
  ],
  "outcome": {
    "architecture_complete": false,
    "summary": "#239 cannot be declared operationally complete. Event-driven wake-ups are measured at 2-4s across task and review completions and independent heartbeat alerting is partially evidenced. Hosted recovery runs now exist: a trial on scratch #387/#394 produced continuation 49913275951 from github-actions[bot], not an owner dispatch, but the attempt ended blocked. Stranded-issue and restart/interruption recovery are therefore partially evidenced; lost-dispatch recovery and the watchdog's recovery-outcome report still have no hosted evidence. Native schedules are sporadic, so the five-minute cadence is replaced by the event-driven equivalent. #341 must stay open until all six scenarios are evidenced."
  }
}
```
<!-- delivery-liveness-validation:end -->
