# Integration-slot queue (opt-in trial)

This document records the small, reversible trial requested by
[#324](https://github.com/r0w4n/central-ai-workflow/issues/324). It extends
Central's existing serialised merge path rather than adding a second merge
executor or a privileged third-party action.

## Problem

The trusted merge gate already serialises the final merge attempt per
repository and base branch. By then the selected pull request may have been
overtaken several times: another PR merges, the base moves, the branch is
synchronised again, CI reruns and an independent review has to reassess the
same changed files. A one-line change can therefore spend hours in repeated
synchronisation and review after it was ready.

The queue reserves the final integration slot **before** final branch
synchronisation, exact-head CI and independent review. Other pull requests
keep implementing, validating, reviewing and maintaining their branches in
parallel; only the final integration sequence is ordered.

## What is implemented

`scripts/adversarial-review/integration_queue.py` is a pure, deterministic
controller. Its durable state is an append-only sequence of trusted bot
comments on the candidate pull requests, using the same comment-as-state
pattern as Central's review and conflict reservations:

```text
<!-- central-ai-integration-reservation pr=42 head=<sha> base=<sha> priority=P2 epoch=7 state=reserved -->
<!-- central-ai-integration-reservation pr=42 head=<sha> base=<sha> priority=P2 epoch=7 state=released reason=expired -->
```

- **One slot per repository/default branch.** The latest effective reservation
  is the owner. A release closes only its own PR and epoch, so a release for
  another PR or an out-of-order lower epoch cannot clear a newer owner.
- **Fair order.** P0-P3 comes from ordinary labels (`P0`-`P3` or
  `priority: pN`), default P2. Priority is ordered first, then waiting age, then
  PR number. Waiting age promotes one level per six-hour window, so a
  lower-priority PR cannot be starved while a fresh P0 does not immediately
  overtake a long wait.
- **Recheck at consequential transitions.** The owner is kept only while its
  exact head/base (and, when supplied, the live base tip) is unchanged and it
  is still eligible. A confirmed merge, closed PR, draft, `ai-no-merge` hold,
  human veto, conflict, genuine CI/review blocker, active competing writer,
  changed snapshot or an expired reservation releases or advances the slot.
- **A live integration is not mistaken for an interrupted one.** The one-hour
  idle timeout is measured from the latest reservation event, and a renewal
  republishes the same epoch so it extends the window instead of creating a
  competing reservation. A caller that reports `integration_live` for the
  owning run prevents expiry entirely, and `decide` returns a `renew` marker
  once half the window has elapsed. Only an owner with no renewal and no live
  evidence is released as `expired`.
- **Holds do not block.** A held pull request retains branch maintenance, CI,
  impact review and bounded remediation, but cannot take or hold the delivery
  slot for other work.
- **Duplicate and competing recovery paths converge.** The reservation marker
  is a pure function of the durable events and the next epoch. Replaying the
  same event produces the same marker; a second copy is inert. The existing
  per-PR and per-base concurrency groups remain the writer exclusion, so two
  callers cannot execute the same integration step concurrently.
- **No idle runner.** The controller returns `wait` when nothing is eligible;
  it does not sleep while another workflow might produce a candidate.

The controller performs no GitHub access and executes no pull-request code.
A caller supplies candidates and trusted comments; the existing trusted
workflow boundary remains responsible for reading live state and posting the
marker with the automation App identity.

## Opt-in and rollback

Nothing invokes the controller by default, so default delivery behaviour is
unchanged. The trial is enabled by wiring a caller (for example the existing
reconciliation workflow in an isolated `central-integration` consumer) to run
`decide` before its final synchronisation/review sequence and to publish the
returned marker. Enable it only in that isolated fixture first.

Rollback is safe and immediate: stop invoking the controller. Reservation
comments are inert documentation and are ignored by the merge gate, which
continues to revalidate the exact head, base, review evidence, mandatory
checks and native protection on its own. No branch, review record or issue
state depends on the queue.

## Required hosted evaluation (not yet performed)

Deterministic tests do not prove reduced delivery latency. The trial still
needs a matched hosted baseline and trial on the isolated integration
consumer, with at least three concurrent clean PRs (including a trivial
one-line change) plus a blocked/held or interrupted case. Record, for each
delivered PR:

- PR and run links, exact candidate SHA and immutable `job.workflow_sha`;
- issue-to-merge time, separated into queue wait and active work;
- branch synchronisations, CI executions and independent review calls;
- completed linked issues and any manual intervention;
- confirmation that the trusted gate merged with fresh evidence on the exact
  head and base.

Only that evidence can show reduced redundant synchronisation/review churn
with equal or better overall latency and no starvation or weakened checks. A
green workflow is not evidence of delivery. If the trial shows no material
benefit or unsafe recovery, stop, record the evidence and choose the smallest
next decision, including revisiting native GitHub merge queues (a free
organisation for public repositories, or Enterprise if justified).

## Current status

Implemented and unit-tested: the deterministic reservation policy and its
test matrix (`tests/test_integration_queue.py`). Not yet done: hosted wiring,
the matched baseline/trial, and downstream consumer rollout. Those remain
untested acceptance criteria of #324 and must not be reported as passed.
