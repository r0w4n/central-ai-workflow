# Native auto-merge architecture assessment

Assessment of central `main` after PRs #89 and #90 and Rudiment's held PR #294
on 11 December 2026. This change **does not enable native auto-merge**.

## Findings

| Responsibility | Current owner | Appropriate owner |
| --- | --- | --- |
| Independent AI review, acceptance, trusted provenance, owner hold and manual acceptance | Central review and merge scripts | Central AI policy |
| Required application CI, conflicts, strict branch freshness and protected merge | GitHub plus duplicate central reads | GitHub for enforcement; the current direct gate still rechecks before its merge API call |
| Issue closure | GitHub closing reference plus verified central fallback | GitHub first; retain fallback until App-initiated closure is reliable |
| Merged branch deletion | GitHub | GitHub |

The status publisher used to call `merge_candidate(dry_run=True)`. That path
read GitHub's aggregate merge state twice. Its own non-passing delivery status
made GitHub return `UNSTABLE`, creating the feedback loop found in Rudiment PR
#294. PR #90 allowed conflict-free `UNSTABLE` during dry-run, but still coupled
an AI-policy status to aggregate GitHub readiness. This change removes the
dry-run merge path. Status publication now checks AI review and live delivery
authorisation, while GitHub owns CI, conflicts and protection. The trusted
direct merge gate retains its strict live checks and protected squash API.

The current direct gate **narrows but does not eliminate** the mutable-metadata
race. It rereads issue, PR and review evidence, then posts a reservation and
calls the head-conditional merge API. An issue edit or hold can land between
the last read and that API call. The head SHA precondition and strict protection
cover head, base and native checks, but not issue text or issue labels. Native
auto-merge would leave the request armed for longer. GitHub documents required
reviews and checks as its merge conditions, and documents disabling auto-merge
on an untrusted head push or base switch; it does not promise an atomic check
of linked issue metadata. GraphQL's `expectedHeadOid` protects the *enable*
mutation, not later issue edits. Draft conversion and cancellation are useful
recovery actions, but their event handlers have the same delay.

The hosted issue edit in [Rudiment #293](https://github.com/r0w4n/Rudiment/issues/293)
left the old status visible for roughly 23 seconds before reconciliation.
The held [PR #294](https://github.com/r0w4n/Rudiment/pull/294) later showed
engineering `success` and delivery `failure` under central SHA
`036bdde25b4ede3f906e91db4da2e66fdc1ce232`, with the issue hold intact.
Those observations validate event delivery and the hold; they do not prove
that native auto-merge can preserve live-issue semantics.

## Simplification in this change

- Remove aggregate REST and GraphQL mergeability checks from AI statuses.
- Remove the dry-run merge path and its `UNSTABLE` exception. Only the direct
  executor reads native merge state, where `CLEAN` remains mandatory.
- Remove merge-policy App token minting and `checks: read` from both status
  publisher jobs. Their trusted `statuses: write` token remains isolated.
- Let native required CI checks represent CI. The engineering status now means
  independent review and AI acceptance passed on the reviewed snapshot; the
  delivery status means AI authorisation passed. Its established context name
  `central-ai/merge-eligibility` is retained for caller compatibility, but it
  is advisory and does not mean GitHub is ready to merge.

Measured production YAML and `scripts/**/*.{sh,py,js}` excluding test files:
**10,594 → 10,568 lines (−26)**, **64 → 64 files**. Bounded review remains
12 jobs and reconciliation 9 jobs; triggers and consumer interfaces are
unchanged. Two App-token mint steps and their requested write permissions are
removed from status publication. A successful status run no longer makes the
two GraphQL merge-state queries, two branch-rules queries, two compare queries,
or two exact-head CI queries previously made by dry-run. The direct merge job
continues those checks before merging. No additional model call is introduced.

This is a limited reduction. The stage 1–2 status rollout added 325 production
lines and three jobs without retiring the direct executor; this change does
not claim to complete that migration.

## Required status on ordinary PRs

The current status publisher intentionally targets only approved AI App PRs.
Making either AI status globally required today would leave ordinary PRs
waiting for a missing check. A future universal required AI-policy check must
publish a trusted applicability result on **every** PR. It can pass ordinary
PRs as not applicable, but must fail closed for ambiguous provenance (for
example, an `ai/issue-*` branch or generated marker without a trusted AI App
author). Classification must use GitHub actor and repository identity plus
trusted workflow provenance, never PR text alone. Every new AI PR must also
carry a valid claim marker; the legacy live-issue path cannot satisfy a future
native required policy check. Source restriction should
bind the required context to the trusted publisher. This needs hosted checks
for ordinary, AI and ambiguous PRs before any ruleset change.

Two advisory statuses remain useful while the direct gate is authoritative:
engineering can pass when an owner-declared manual acceptance blocks
unattended delivery. A future required gate may consolidate them into one
universal AI-policy context; it must not require both without proving ordinary
PR coverage and trusted source isolation. The Stage 3 shadow classification
matrix and the head-bound, base-drift-tolerant review-validity definition are
recorded in [ai-policy-check.md](ai-policy-check.md).

## Approved contract boundary and next change

The product owner chose to freeze the issue contract **when the agent claims
the issue**, rather than at review approval. Later issue edits are follow-up
work, not changes to the active PR's acceptance criteria; the owner files a
new issue for those changes. This stacked change records the title, body,
labels and preclaim owner comments in an unedited, digest-checked Actions bot
issue comment before the agent runs. New PRs carry the claim ID and digest;
implementation, review, status, direct merge and verified issue closure use
that claim. Duplicate delivery or an uncertain comment POST reuses the one
record. PRs already in flight without a claim retain live issue semantics.
The claim boundary is the final matching issue read before the comment POST;
GitHub has no conditional transaction covering issue edits and a new comment.
An edit that lands after that read is follow-up work. This small residual race
should be included in hosted validation and owner-facing guidance. Oversized
contracts fail closed if their compressed payload cannot fit one issue
comment; they need a smaller issue or a future chunked storage mechanism.
Native auto-merge is still disabled and the direct gate remains authoritative.
This prerequisite increases measured production YAML/script code from
**10,568 to 10,846 lines (+278)** and **64 to 65 files**, with no workflow
job or model call added. It reuses the authorizing job's Issues permission
and stores one comment per claimed issue. Claim creation adds bounded issue
and comment reads plus one comment POST; each later review reads the claim by
ID. The target migration must retire the direct merge executor and duplicate
policy checks to pay back this added complexity. If hosted validation cannot
show that this snapshot safely enables native merge, do not enable auto-merge.

The product owner also chose GitHub's **draft PR state** as the post-claim
hold, replacing a later `ai-no-merge` label as the native merge control. This
stacked change makes handover and the direct merge gate respect an owner draft
conversion recorded in GitHub's PR timeline until the owner marks it ready.
A direct draft conversion is enforced by GitHub; reacting to a label with an
event-driven draft conversion would reintroduce a delay. Existing labels
remain live holds under the current direct gate until the native migration is
implemented and validated. A simultaneous owner conversion and bot handover
remain separate API operations; the direct gate rechecks the hold before merge.

If a future design is approved, use one universal source-restricted AI-policy
check, native required CI and reviews, a head-bound squash auto-merge request,
and event-driven invalidation plus reconciliation. Test activation when checks
are already green, cancellation, delayed events, head/base changes, ordinary
PRs, issue closure and deletion in an isolated consumer. Remove the direct
merge executor only after those hosted tests pass; do not leave two automatic
merge mechanisms active. Rollback must disable **pending PR auto-merge
requests** before removing the required check or workflow. The stage 5 hosted
validation catalogue, lag measurement and rollback drill are recorded in
[native-auto-merge-stage-5.md](native-auto-merge-stage-5.md).

The trial's direct-merge recovery job also showed a 422 while requesting an
Issues-write App token for the verified closure fallback. That is an existing
installation-permission issue, separate from the status publisher token
removed here. Verify the fallback permission before claiming fully unattended
issue closure.

Sources: [GitHub auto-merge](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request),
[protected branches](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches),
[required check behavior](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks),
[GraphQL auto-merge input](https://docs.github.com/en/graphql/reference/pulls#enablepullrequestautomergeinput).
