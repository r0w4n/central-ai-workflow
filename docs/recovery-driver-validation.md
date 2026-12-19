# Recovery driver hosted validation (#482)

Slice 5 of [#466](https://github.com/r0w4n/central-ai-workflow/issues/466)
proves the recovery driver on the real stuck set across Central, Rudiment and
drum-converter. This document is the evidence plan and readiness record.

**No hosted result is claimed.** The driver runs in Central's hourly sweep, and
a consumer must first install its recovery caller and be able to reach an
unattended terminal outcome. Every row below stays `not-run` until it has exact
run ids, head/base SHAs and before/after state.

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

## Readiness survey (2026-12-18, read-only; consumer wiring rechecked for #497)

| Repository | Central pin | `central-ai/ai-policy` required | Policy publisher enabled | Native auto-merge enabled (repository) | Required checks defined | Armer / driver wiring |
| --- | --- | --- | --- | --- | --- | --- |
| `r0w4n/Rudiment` | all AI callers `@main` | yes (integration 15368, owner 2026-12-18) | yes: event caller installed; recovery caller proposed in Rudiment #481 | yes | yes (5 native contexts) | no opt-in switch; scheduled recovery caller proposed in #481 |
| `r0w4n/central-ai-workflow` | local callers, executes `job.workflow_sha` on `main` | yes (integration 15368) | yes (sweep + event caller) | yes | yes (3 native contexts) | armer and driver run in the hourly sweep |
| `r0w4n/drum-converter` | all AI callers `@main` | no: owner ruleset step still pending | yes: event caller #135 merged; recovery caller proposed in drum-converter #137 | yes | yes (2 native contexts) | no opt-in switch; scheduled recovery caller proposed in #137 |

Neither consumer passes a repository variable or an opt-in input: after #495
and #496 the armer and recovery driver have no workflow switch, and installing
the callers is the opt-in.

Gaps that prevent an unattended terminal outcome in the two consumers:

1. `r0w4n/drum-converter`'s ruleset does not yet require `central-ai/ai-policy`
   (owner-only ruleset step) and still requires the Central review context;
2. the recovery/reconciliation caller pull requests (Rudiment #481,
   drum-converter #137) are not merged, so the scheduled recovery pass is not
   installed in either consumer yet;
3. no hosted proof exists for either consumer, so no terminal outcome is
   claimed.

These are recorded, not changed by this slice: consumer settings and pull
requests are owner decisions and live outside this repository. Until they are
resolved (or accepted as limitations), hosted recovery in Rudiment and
drum-converter can reach a review, revision or remediation transition but not an
unattended merge.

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

#466, the consumer-wiring issue #497 and its slice issues close only when this
hosted proof exists per repository; merging the driver code or updating these
readiness records is not evidence that it passed. A documentation-only change
must not carry a closing reference for #497.
