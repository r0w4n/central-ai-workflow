# Recovery driver hosted validation (#482)

Slice 5 of [#466](https://github.com/r0w4n/central-ai-workflow/issues/466)
proves the recovery driver on the real stuck set across Central, Rudiment and
drum-converter. This document is the evidence plan and readiness record.

**No hosted result is claimed.** The driver runs in the sweep only after this
change is deployed to Central `main`, and a consumer must first be able to reach
an unattended terminal outcome. Every row below stays `not-run` until it has
exact run ids, head/base SHAs and before/after state.

## Candidate binding

| Field | Value |
| --- | --- |
| Central main SHA | _fill after merge_ |
| Driver | `scripts/adversarial-review/recovery_driver.py` |
| Sweep | `central-ai-reconciliation.yml` (the only scheduled loop) |
| Evidence issue | #466 (slices: #478-#482) |

The driver dispatches only directly targetable transitions (remediation and
revision). Review, handover and completion are reported to the sweep's own
reconcile handlers without consuming an episode; a genuine escalation is
recorded once with the named owner decision.

## Readiness survey (2026-12-18, read-only)

| Repository | Central pin | `central-ai/ai-policy` required | Policy publisher enabled | Native auto-merge enabled (repository) | Required checks defined | Armer / driver wiring |
| --- | --- | --- | --- | --- | --- | --- |
| `r0w4n/Rudiment` | all AI callers `@main` | no | no (publisher PR #471 opened after this survey) | yes | yes (5 native contexts) | `drive` not enabled |
| `r0w4n/central-ai-workflow` | local callers, executes `job.workflow_sha` on `main` | yes (integration 15368) | yes (sweep + event caller) | yes | yes (3 native contexts) | armer and driver enabled by the sweep |
| `r0w4n/drum-converter` | all AI callers `@main` | no | no | yes | yes (2 native contexts) | `drive` not enabled |

Gaps that prevent an unattended terminal outcome in the two consumers:

1. no `central-ai/ai-policy` publisher is enabled, so the armer refuses on a
   missing policy context even though the arming pass runs with the caller
   (#495 removed the workflow switch; no cutover variable is required, #484);
2. neither ruleset requires the AI-policy context;
3. the recovery driver is itself opt-in (`drive: true`): a consumer's recovery
   caller that does not enable it runs no driver downstream, regardless of the
   other rows.

These are recorded, not changed by this slice: consumer settings are owner
decisions. Until they are resolved (or accepted as limitations), hosted
recovery in Rudiment and drum-converter can reach a review, revision or
remediation transition but not an unattended merge.

## Fixtures and current state

| Pull request | Surveyed state | Required evidence |
| --- | --- | --- |
| Rudiment #466 | open, draft, blocked; head moved past the latest assessment; CI remediation escalated 1/3 after a scope-rejected candidate | assessment-driven revision plus CI remediation proceeds, or a named decomposition/product decision after bounded attempts |
| Rudiment #352 | open, draft, dirty; conflict remediation escalated 3/3; owner clarification recorded 2026-12-17; revision failed | recorded clarification plus a newer Central revision mint a fresh episode; conflict retried; the same clarification is not demanded again |
| Rudiment #446 | open, draft, unstable; repeated CI remediation pauses; last revision completed 2026-12-17 | exact-head review dispatched from green checks, then handover/arming or policy-compliant clean completion |
| central #338 | **closed unmerged** 2026-12-18 17:36:58Z; last AI-policy status pending since 11:36 | record it as closed for this proof, or justify reopening before using it as a fixture |
| drum-converter #133 | open, draft, unstable; revision rejected 2026-12-17; no AI-policy evidence | a terminal outcome (handover, completion or named escalation) |

No human review exists on any of the five PRs.

## Evidence checklist per repository

For every fixture, record on #466:

- the Central revision and each run's immutable `job.workflow_sha`;
- the material episode key and its inputs (claim, head, base, policy revision,
  blocker signature, owner clarification);
- the one dispatched transition and its run id, or the named escalation and
  the exact owner decision;
- proof that a duplicate sweep with the same key dispatched nothing;
- the watchdog alert before/after: the row clears when the PR reaches a
  terminal state, and a remaining escalation is genuine and named;
- holds, manual acceptance and frozen contracts were preserved.

Per repository the proof is complete only when at least one fixture reaches a
terminal state (merged, completed or explicitly escalated) without an owner
comment, and the negative cases (hold label, manual acceptance, pending policy,
stale event) are shown not to bypass the owner gate.

## Relationship to #303

[#303](https://github.com/r0w4n/central-ai-workflow/issues/303) owns the
narrower diagnostic-guard/QA checkpoint-resume failure exposed by Rudiment PR
#400. This slice owns the general non-absorbing delivery obligation and the
re-evaluation of already-stuck PRs. Evidence from both is linked on #466; this
proof never claims to have fixed #303, and #303's diagnosis is not duplicated
here.

## Status

| Repository | Fixture | Evidence |
| --- | --- | --- |
| `r0w4n/central-ai-workflow` | #338 | not-run (fixture closed) |
| `r0w4n/Rudiment` | #466, #352, #446 | not-run |
| `r0w4n/drum-converter` | #133 | not-run |

#466 closes only when this hosted proof exists; merging the driver code is not
evidence that it passed.

## Receiver observation (#615)

A dispatched recovery episode is no longer treated as a silent lease timeout.
The dispatch response binds GitHub's receiver run ID and the installed
reusable-chain evidence to the attempt in the episode ledger, together with
the effective workflow route. Consumer route overrides are
written into the episode record, so observation follows the route that was
actually dispatched. On the next recovery pass, `receiver_state` accepts a
`workflow_dispatch` run on the approved base branch and exact base commit only
when it carries the recorded run id. Display titles, pull request numbers and
the same head are never enough to adopt a manual run or a second mechanism's
run as this attempt's receiver; the installed consumer shape (`OpenCode AI
task`, empty `pull_requests`) is bound by its persisted run id. The observation
distinguishes reserved, accepted, worker-started, completed-with-effect,
green-no-op, rejected-before-start, failed-after-start, timed-out and
indeterminate evidence.

- The observer reads a bound run directly by ID, independently of the
  repository-wide run index. After a lost response, an automatic revision can
  recover the run ID from a trusted status record echoing the exact #601
  continuation comment; title, head and timing alone never bind a receiver.
- Transient observation failures (unavailable or malformed run index, uncovered
  truncated window, or an ambiguous dispatch without an authoritative run id)
  are held through the bounded read-back window before any terminal owner
  outcome. Transport timeouts stay distinct from definite HTTP rejections.
- Worker and effect markers must bind to the same receiver run ID; a
  newer marker from another attempt is never accepted as this attempt's effect.
- A definite failure before worker acceptance (for example an authorization
  error in seconds, as in drum-converter #146) does not write a terminal record
  while the caller contract is unchanged. The episode holds as a no-op; a
  verified installed-caller correction spends one automatic retry within the
  existing attempt cap. Central checks the rejected receiver's caller revision
  and the current route with the same dispatch payload. A changed digest or a
  currently compatible caller alone does not prove a repair. If the prior
  defect cannot be established, the driver does not retry automatically.
- Missing or indeterminate run evidence fails closed and never transfers
  ownership; a late start of the bound run is observed as running and holds the
  episode.
- A green run with no accepted worker or verifiable effect escalates once.
- A failed worker with a validated checkpoint can spend exactly one bounded
  retry within the existing attempt cap.
- A failed remediation worker with remaining durable budget uses the existing
  bounded retry policy when the mechanism reports a newer attempt; exhausted
  work escalates once instead of staying a permanent no-op.
- A corrected material snapshot (changed head/base/policy/owner/work) starts a
  fresh episode; unchanged duplicate wakes stay no-ops.
