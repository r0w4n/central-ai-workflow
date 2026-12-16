# Deployment completion policy

Issue completion is normally confirmed by a protected default-branch merge.
Some consumers only consider a change delivered after their own production
deployment succeeds. This document defines the generic policy Central applies
in that case. Deployment mechanics remain entirely in the consumer.

## Explicit policy

A consumer declares one mode:

| Mode | Completion boundary |
| --- | --- |
| `merge` (default) | Confirmed protected merge of the reviewed head |
| `deployment` | Confirmed protected merge **and** a newer trusted deployment of the delivered commit |

The trusted merge process reads `COMPLETION_POLICY` (`merge` or `deployment`)
and, for deployment mode, `COMPLETION_ENVIRONMENTS` (comma-separated, default
`production`). A repository without deployment requirements keeps `merge` and
completes at protected merge. An invalid or empty declaration fails closed.

This is a small, generic interface: Central does not know how the consumer
builds, publishes or deploys. It only correlates GitHub deployment evidence
with the commit Central delivered.

## Evidence correlation

For each required environment Central reads GitHub deployments and their
statuses and considers only the **newest deployment by creation time** (the
deployment id breaks ties). Status completion time never reorders deployments.

A deployment is trusted evidence only when:

- its newest status is `success` (not an older success followed by a newer
  failure, cancellation or pending status);
- the delivered merge commit is an ancestor of the deployed commit (GitHub
  compare evidence), not merely a green deployment of unrelated code;
- the deployment was created after the issue's merge.

Consequences:

- A late success of a superseded deployment cannot clear a newer failure.
- A cancelled or inactive deployment creates no incident.
- Duplicate deployment/status events are idempotent.
- Several merged issues close from one successful deployment only when their
  delivered commits are contained in the deployed commit. An issue merged
  after the deployment waits for a newer one.
- Every required environment must succeed.

## Issue status and native closure

In deployment mode the merge commit uses `Related to #N` rather than a closing
keyword. If GitHub still closes the issue natively from the pull-request body,
Central reopens it only when the closing timeline event belongs to this merge
and no verified deployment exists. The reopen Central performs is recognised by
its App identity, so it is not mistaken for a deliberate owner reopen: the
bounded reconciliation scan can still close the issue after the deployment
succeeds. A reopen by anyone else after the merge is preserved and stops
automatic closure.

The issue stays open with one deduplicated status comment:

- `awaiting-deployment` - merged, no verified deployment yet;
- `blocked` - the newest trusted deployment failed;
- `delivered` - a trusted deployment covered the merge, followed by closure.

## Failed deployment, hold and fix-forward

A failed newest deployment for a required environment creates at most one P0
incident issue labelled `ai-deployment-incident`, with a marker binding the
repository, environment, deployment and commit. Replaying the same event
reuses it. A second failure while an incident is open never starts a competing
fix.

Central also creates one P0 fix-forward issue labelled `ai-task` and `bug` for
that incident, then applies `ai-deployment-incident` to ordinary open AI task
issues. The label is only a cache: the scheduler and the merge gate also re-read
live open-incident state, so ordinary work created after the incident is held
too, while the marked fix-forward issue remains eligible. Replaying an existing
incident reapplies the hold. A merge is refused while an incident is open unless
its linked issue is that remediation task. The scheduler reports held work as
`held`.

There is no automatic application rollback. Central's separately authorised
known-good infrastructure recovery remains unchanged.

## Recovery

The existing post-merge recovery scan re-reads deployment evidence on bounded
events. Only a success deployment **created after** the failed deployment
closes the incident, removes the hold and resumes ordinary delivery. An older
success can never recover a newer failure. Delivered issues close exactly once
with the deployment evidence, and the incident is closed as completed.

The bounded fallback is the trusted reconciliation path:
`central-ai-reconciliation.yml` runs `reconcile-review.yml` hourly on a
schedule (`cron: '7 * * * *'`) and on `workflow_run`/`push` wake-ups, and
`merge.py recover-issues` re-reads live deployment state for each verified
merge. A trusted success is therefore acted on at the next event or within one
scheduled sweep, without replaying an older success over a newer failure. The
same path applies the incident/hold/recovery plan when the delivered issue is
already closed, so a verified success still closes the incident and releases
the hold exactly once.

The reconciliation caller does not currently pass `COMPLETION_POLICY`, so those
jobs run with the `merge` default. The merge process therefore treats its own
durable `<!-- central-ai-deployment-status ... -->` comment as recorded state:
when that marker exists on the delivered issue, reconciliation resumes the
deployment policy using `COMPLETION_ENVIRONMENTS` (default `production`) instead of
closing the issue at protected merge. A merge-only issue has no such marker and
closes immediately. The marker is written by the first deployment-mode
post-merge run; if that run never reached the issue, reconciliation cannot infer
deployment completion and the issue closes at merge. Multi-environment
consumers must wait for the `COMPLETION_ENVIRONMENTS` input described below.

## Validation status

Deterministic regressions cover successful, stale, failed, superseded,
duplicate, cancelled, multi-issue and multi-environment evidence, P0
preemption, competing-fix suppression, hold/release (including work created
after the incident), recovery ordering, native-close/reopen followed by a
verified deployment, recovery when the issue is already closed, reconciliation
resuming a recorded deployment policy under the merge default, and merge-only
compatibility. Hosted tests on an isolated consumer deployment
(success, stale success, failure, concurrent deployments, duplicate events,
cancellation and recovery) have **not** been run in this workspace; they are
required before claiming hosted behaviour.

Two items remain uncommissioned rather than verified:

- Caller wiring of `COMPLETION_POLICY`/`COMPLETION_ENVIRONMENTS` lives in the
  consumer-facing reusable workflows under `.github/`. The state in this
  snapshot is:
  - `bounded-review.yml` exposes `completion_policy` and passes
    `COMPLETION_POLICY` to its final, merge and status jobs; the Central caller
    sets `merge`. `completion_environments` is **not** exposed, so a
    multi-environment consumer cannot declare its environments yet.
  - `reconcile-review.yml` passes neither variable to `closure-gate`, the merge
    and merge-recovery jobs, or the `discover-issues`/`recover-issues`
    reconciliation jobs. Recorded per-issue deployment status still keeps
    reconciliation in deployment mode (see [Recovery](#recovery)), but a
    consumer that wants deployment mode for a brand-new delivery must select it
    on `bounded-review.yml`.

  Remaining wiring is a consumer configuration change: expose
  `completion_environments` (and `completion_policy` on the reconciliation
  workflow) and pass both to every job that runs `merge.py`.
- Production rollout of deployment mode requires the independently enforced
  release and recovery gates from #237 to be commissioned and verified.
  [central-maintenance-evidence.md](central-maintenance-evidence.md) still
  records hosted promotion proof as partial, so deployment mode is not claimed
  as production-ready and must not be enabled for a production consumer yet.
