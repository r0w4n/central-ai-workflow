# Deployment completion boundary and fix-forward incidents

This document defines the generic lifecycle policy Central applies after a
protected merge (issue #240). Central owns the policy and evidence rules; each
consumer owns how it builds, tests and deploys.

## Per-consumer completion policy

A consumer declares one policy. The default preserves existing behaviour:

```json
{"mode": "merge-only"}
{"mode": "deployment-required", "environment": "production"}
```

`merge-only` completes the issue at a confirmed protected merge.
`deployment-required` keeps the issue open after merge until a trusted
production deployment that contains the delivered commit succeeds. The
environment defaults to `production`; an unknown mode, an unknown field or a
malformed environment fails closed rather than silently degrading to
merge-only.

The merge gate reads the policy from `COMPLETION_POLICY` (decoded JSON) in
`scripts/adversarial-review/merge.py`. The pure policy and evidence logic is
`scripts/adversarial-review/deployment.py`; the consumer's caller workflow is
the only place its project-specific policy should be configured.

## Trusted evidence and lineage

Deployment evidence is GitHub's native Deployments API, not a workflow
conclusion or a branch name:

- Deployments are filtered by their own `environment` field.
- Each deployment is correlated with its **newest** status, deduplicated by
  deployment and status id. Duplicate webhooks therefore cannot change the
  decision.
- Attempts are ordered by deployment creation time and then id. The newest
  **relevant** attempt is authoritative: a newer failure is never cleared by
  an older success, while a newer success recovers an older failure. An
  attempt that does not contain the delivered commit (unrelated code, a
  cancelled redeploy) does not erase an older proven delivery.
- A deployment counts for delivery only when its commit contains the
  pending delivered commit. The merge gate proves this with GitHub's compare
  API (`merge_base_commit.sha` equals the delivered commit, or the comparison
  is identical). A branch name, environment label or stale success is never
  accepted as lineage.
- `pending`, `queued`, `in_progress`, `inactive` and unreported attempts are
  not failures. Cancelled or superseded runs never create a false incident.
- A failed deployment of unrelated code is not evidence about this delivery
  and does not block it.

## Lifecycle statuses

| Situation | Issue status | Issue |
| --- | --- | --- |
| Merge-only consumer | complete | closes at protected merge |
| Deployment required, no trusted success | `merged/awaiting-deployment` | stays open |
| Verified production failure | `blocked` | stays open, P0 incident |
| Verified successful deployment of the delivered commit | complete | closes exactly once |

The merge gate's squash commit message uses `Closes #n` only for merge-only
consumers. A deployment-required consumer gets a non-closing reference so the
merge itself cannot complete the issue. If a native closing keyword from the
pull-request description still closed the issue, the gate restores it (unless
an owner deliberately reopened it) until delivery is verified. The restore is
itself a `reopened` timeline event, so deliberate reopens are distinguished
from automation restores by the event actor: only a non-automation actor bars
later verified closure.

The scheduled reconciliation is the fallback when that restore was interrupted.
For a deployment-required consumer it also scans recently closed issues (a
bounded 30-day window), and re-evaluates only those whose latest post-merge
closure was a native keyword/PR close (the `closed` timeline event records the
merged commit). A closure written by the trusted gate records no commit and is
treated as verified completion, so an old completed delivery is never reopened
from aged-out deployment evidence. An issue closed prematurely is restored and
stays open until a deployment containing its delivered commit succeeds.

## Incidents, holds and recovery

On a verified production failure the merge gate posts **one** deduplicated P0
incident on the linked issue. The marker is:

```text
<!-- central-ai-deployment-incident v=1 repo=owner/name env=production sha=<commit> -->
```

Repeated events or reconciliation reuse that marker instead of opening another
incident. Deduplication reads trusted markers from **every** issue the
deployment delivered, not only the issue a caller entered with, so the merge
path (which knows the completing issue) and the scheduled recovery (which knows
the whole delivered batch) agree on one incident even when their anchors differ.
The record is written once on a stable anchor issue (the lowest delivered issue
number) and names every issue the deployment delivered, so one failed deployment
that completes several merged issues cannot open one incident per issue. Only
markers written by the trusted automation App are accepted, so a forged comment
cannot suppress a real P0. A verified recovery posts the matching resolution
marker

```text
<!-- central-ai-deployment-recovered v=1 repo=owner/name env=production sha=<commit> -->
```

on the anchor and on every delivered issue that carried the incident, so a later
single-issue pass still observes the resolution. The incident no longer counts
as open. Ordinary delivery in the affected
repository (and any declared dependency scope) is held until a verified
successful deployment recovers it;
essential incident remediation and unrelated repositories are exempt. The
hold, affected-scope and prioritisation decisions are pure functions in
`deployment.py` (`hold`, `affected_scope`, `prioritise`) so the scheduler can
consume them without duplicating policy.

Fix-forward is the remediation. No automatic application rollback is performed,
and Central's separately authorised known-good infrastructure recovery
(issue #237, `release-recovery.md`) remains intact.

## Compatibility and validation

- Merge-only consumers need no change: the default is merge-only and the
  existing closure and recovery paths are unchanged.
- The pure policy is covered by `tests/test_deployment.py` (lineage, stale
  success, failure, supersession, concurrent attempts, duplicate events,
  cancellation, recovery, incident deduplication, delivered-issue aggregation,
  scoped hold, preemption and merge-only compatibility). Merge-gate integration
  is covered by `tests/test_adversarial_review_merge.py`.

## Unverified criteria

These are explicitly not claimed:

- No hosted test on an isolated consumer has run (successful deploy, stale
  success, failure, concurrent/superseding deploys, duplicate events,
  cancellation and recovery). Local deterministic tests do not substitute for
  it, and this revision environment has no isolated consumer, deployment
  credentials or hosted runner to produce that evidence.
- The reusable caller workflows still do not expose a `completion_policy` input
  or set `COMPLETION_POLICY`, so a consumer cannot select `deployment-required`
  in production delivery/recovery until that plumbing lands. The merge gate
  already reads the variable when it is set. Those workflows are protected
  maintenance paths under `.github/`, which this agent revision is explicitly
  not permitted to modify; the plumbing needs an owner-approved trust-boundary
  change with its own workflow tests rather than an AI-authored edit.
- Scheduler-driven hold release, incident issue creation and P0 preemption
  remain pure decisions (`hold`, `affected_scope`, `prioritise`) without a
  caller workflow. Wiring them requires the same protected `.github/` change
  and a trusted remediation signal, so an ordinary merge hold could never
  deadlock the fix-forward task that is meant to clear it.
- One deployment's incident is aggregated across the issues the scheduled
  recovery knows about and is deduplicated repo-wide across every delivered
  issue, but each issue is still closed by its own reconciliation pass rather
  than in a single transaction.
- Coordination with #239 (recovery) and #243 (lifecycle scenarios) has no
  recorded owner agreement. The concrete interface point is the pure
  `deployment.py` evaluator and its markers: #239's known-good infrastructure
  recovery (`release-recovery.md`) is a separately authorised, pinned protected
  tag and is independent of application fix-forward, while #243's lifecycle
  scenarios can consume the same decisions. Confirming or changing that
  interface needs an owner decision, which this revision cannot record as done.
