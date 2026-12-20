# Universal AI-policy shadow check (Stage 3)

This is the Stage 3 design and trusted-policy implementation for the
native-lifecycle migration umbrella (#356). It consolidates the two advisory AI
statuses into one applicability decision that can publish on **every** pull
request:

- context: `central-ai/ai-policy`
- mode: shadow decision, published event-driven on the exact head
- authoritative merge decision: the trusted merge gate remains authoritative
- required check: Central's main ruleset requires it (source-restricted to
  GitHub Actions); consumers opt in until their own ruleset requires it
- aggregate GitHub merge state: **never read**

The implementation is `scripts/adversarial-review/policy_status.py`, covered by
`tests/test_ai_policy.py`. Workflow wiring is described under
[Opt-in and protected wiring](#opt-in-and-protected-wiring).

## Trusted publisher

The publisher must run trusted default-branch or pinned reusable-workflow code,
never pull-request-head code. A candidate must not be able to approve itself.
`verify_source()` requires a full 40-hex `CENTRAL_SHA` and a valid repository.
It deliberately ignores `GITHUB_WORKFLOW_SHA`: in a called workflow GitHub
always sets that to the *caller's* workflow revision, which downstream is the
consumer's own SHA, never the trusted Central revision. `CENTRAL_SHA` comes
from `job.workflow_sha` (the immutable revision of the called reusable
workflow), and the publishing job asserts that its automation checkout is at
that revision.

Positive AI provenance comes only from GitHub-provided identities:

- actor: the trusted AI App bot (`AUTOMATION_PR_AUTHOR`) with actor type `Bot`;
- repository: the pull request head is the same repository (not a fork);
- branch: `ai/issue-<n>`.

Pull-request text can never establish provenance. A claim or generated marker
on an untrusted actor only makes the decision ambiguous and fail closed.

## Event-driven exact-head publication

Publication is woken by `workflow_run` activity from Central and consumer
CI (the run head SHA identifies its open pull request), pull request reviews
and comments, linked issue label/state changes, default-branch pushes and
manual dispatch. A trusted review chain executes on the default branch, so its
completion run head is not the candidate head and cannot identify the pull
request. Its completion therefore dispatches one targeted publication for the
exact pull request it reviewed (`policy_status.py wake`). The dispatch is only a
wake-up: the dispatched run re-reads live pull request state and re-evaluates
trusted review evidence, so it cannot authorise a decision by itself. Targeted
dispatch wake-ups are keyed by their pull request, not the literal `sweep`, so
wake-ups for different pull requests never coalesce. Public repositories' default
Actions event policy blocks `pull_request_target` (startup failure before any
job). Neither the central caller nor consumer template uses it, and no
event-policy opt-in is required. Do not replace it with candidate-controlled
`pull_request`. PR lifecycle changes without a CI or comment wake are caught by
the hourly reconciliation sweep. The policy context remains required and
fail-closed until published.

The earlier suggestion in #471 to wake the caller directly on
`pull_request_target` is superseded by the #529 security decision: the trusted
event mechanisms above remain the intended path and the restriction is not
relaxed. Discovery still tolerates a lifecycle event if an environment delivers
one (for example a private repository), but no caller relies on it, and the
exact-head publisher re-reads live state either way.

The reusable publisher and sweep check out only the immutable trusted
`job.workflow_sha` in `job.workflow_repository`, with persisted credentials
disabled. They read live PR state from the API; no PR code or preceding run
artifacts are fetched or executed, and they cannot write a cache or source.

Publication has its own concurrency domain: each job is keyed by repository,
pull request and live head SHA (`ai-policy-<repo>-<pr>-<head>`) with
`cancel-in-progress: false` and `queue: max`, separate from the full
reconciliation's coalescing group. Superseding runs for other purposes cannot
cancel it, and a queued publication is never replaced. Duplicate wake-ups for
one target coalesce before a job starts (the survivor rescans live state);
wake-ups for different pull requests or heads never share a group. Runs for
one head serialise so a stale event cannot overwrite a newer decision; a new
head is a different key that must earn its own result. The job is bound to the
discovered head: if the live head moved before the job started, it publishes
nothing for the old head. It does not assume a future wake: it dispatches a
targeted republish for the live head, bounded to a small chain of hops (a burst
can outrun one dispatched run) and only while that head has no trusted status
yet. Exhausting the chain is never a silent success: it records an explicit
error and publishes a fail-closed pending diagnostic for the live head when no
trusted result exists. The dispatched run re-discovers live state
and carries no authority; a failed dispatch fails the run explicitly instead
of silently falling back to the sweep. Duplicate events are idempotent: an
identical latest trusted status is not republished.

Results are definitive:

- ordinary, fork and bot pull requests publish `success` with an explicit
  not-applicable reason, independent of an AI issue reference elsewhere;
- AI pull requests publish `pending` while evidence is incomplete, then
  `success`/`failure` from the exact-head decision;
- unreadable evidence is `pending`/`failure`, never an absent context;
- after every retry fails, an explicit `pending` diagnostic is published for
  the expected head only when no trusted status exists yet; an earlier
  decision is never overwritten.

Reconciliation (`central-ai-reconciliation.yml` calling `reconcile-review.yml`)
remains the missed-event recovery sweep: it publishes for every open pull
request on schedule, workflow completion and default-branch push. The
publisher's event triggers never replace that sweep.

## Same-head recovery and truthful diagnostics

An event can be missed, a publication run can fail, or a pending context can
remain after the review evidence became valid. The required context is recovered
for the **same head** without repeating the independent review:

- The trusted armer re-evaluates an exact head whose context is missing,
  failed, or still pending after the documented wait. It calls the same
  publisher (`policy_status.recover`), which re-verifies the frozen claim,
  exact head, reviewed/current base, review validity, holds and assessment.
  Recovery keeps the existing publication guard: the armer receives the
  caller's `publish_ai_policy_shadow` as `AI_POLICY_SHADOW`, so a consumer that
  has not enabled policy publication keeps its previous arming behaviour.
- Recovery writes only a **success**. Pending or failure publication remains
  with the normal policy flow, so recovery cannot race it by downgrading a
  newer authoritative result. A changed head, changed requirements, owner veto,
  hold, stale assessment or invalid handover therefore stays fail-closed.
- Attempts are durable trusted comments
  (`central-ai-auto-merge-policy-recovery`), limited to two, at least 30 minutes
  apart. A restart or duplicate event neither resets nor multiplies the bound.
  The liveness projection treats an attempt as progress for its stall window.
- The native armer's two-hour pending escalation runs only after that bounded
  recovery is exhausted. A later successful publication makes the timeout
  receipt moot instead of absorbing the pull request: the armer, required
  policy and recovery driver all ignore a timeout receipt once the exact-head
  context is successful. Genuine holds and supersession are still checked
  independently.

Diagnostics name the authoritative evidence, not the workflow job result or
GitHub's aggregate mergeability:

- the policy publisher logs the required context state and description for the
  exact head, separately from this workflow's job conclusion;
- a deferred merge reports the exact-head `central-ai/ai-policy` state (missing,
  pending, failure with its description) before a generic branch-protection
  message;
- the legacy direct/shadow parity adapter reports `not-applicable` when the
  retired direct executor is not configured, instead of inventing a
  human-acceptance or auto-merge opt-in that the native path does not have.

## Classification matrix

| Class | Provenance | Shadow result |
| --- | --- | --- |
| Owner manual / ordinary human | No AI branch, marker or App actor | `success` — not applicable |
| Dependabot / other bot | Bot actor, no AI branch or marker | `success` — not applicable |
| Ordinary fork | Head repository differs, no AI branch or marker | `success` — not applicable |
| Valid AI | Trusted App, same repository, `ai/issue-<n>`, valid frozen claim, bounded review pass on the exact head, no hold | `success` |
| Valid AI, awaiting evidence | Same, but no current review pass or policy changed | `pending` |
| AI branch / non-App | `ai/issue-<n>` without the trusted App actor | `failure` |
| Spoofed marker | Claim or generated marker without the trusted App actor | `failure` |
| AI provenance on a fork | Fork plus AI branch or marker | `failure` |
| App / no claim | Trusted App and AI branch, but no claim marker | `failure` |
| Legacy no-claim | Trusted App and AI branch with only the old generated marker | `failure` |
| Invalid claim | Malformed marker, changed payload, wrong issue, inactive issue or untrusted claim author | `failure` |
| App / other branch | Trusted App on a non-`ai/issue-<n>` branch | `failure` |

A failure is a fail-closed applicability result, not a claim that the pull
request is malicious. It means a future required check would not pass until the
provenance or evidence is repaired.

### Fork decision

Ordinary fork pull requests are not applicable and pass the shadow check. A
fork cannot carry trusted same-repository AI provenance, so a fork that uses an
`ai/issue-*` branch or Central marker fails closed. The check never attempts to
review or merge fork code.

## Review validity: head-bound and base-drift-tolerant

A bounded review is valid for an **exact head**. A later base advance does not
invalidate it when GitHub's comparison proves the reviewed base is an ancestor
of the current base (`ahead` or `identical`). This is deliberate: keeping strict
base equality would move churn from branch synchronization to a fresh review
after every base update, which is more expensive and no safer once the head is
unchanged.

The same `review.base_contains` / `snapshot_valid` predicate governs handover,
arming, engineering status and recovery classification. A diverged base is
never accepted: it routes to the existing bounded fresh-review or
conflict-remediation path instead of a continuous branch resync.

Validity is still lost when:

- the head changes (a new head needs its own review);
- the base diverged or was force-pushed (`diverged`/`behind` is not an additive
  advance);
- a newer independent review claim, owner feedback/review request or
  non-passing chain-status handover supersedes the pass (one shared predicate
  mirrors the armer, final handover and direct merge gate);
- the live issue requirements or owner PR discussion no longer match the
  context digest recorded at review time;
- the assessment's claim, head, base, context digest or policy does not match
  the trusted handover record;
- the review policy changed, or the assessment is not a passing current record;
- an owner hold applies.

The Central SHA is provenance, not policy identity. Each acceptance record also
stores the content identity of the complete review-policy closure (the review
engine, its trusted delivery action, the bounded/adversarial/reconcile
workflows, release policy and review-model configuration). A deployment that
changes none of those inputs is non-material: the existing evidence is rebound
to the new revision instead of spending a redundant review. A real policy
change keeps the evidence stale and re-opens exactly one bounded exact-head
review. Recovery work keys include the same identity, so an unrelated
deployment does not reset a durable budget or reopen a terminal scope stop,
while a material policy change does re-evaluate it. When the identity cannot be
computed, comparison falls back to the exact Central SHA (fail closed).

The reviewer, engineering status and this policy derive requirements from the
same verified frozen claim: owner-controlled issue title, body and owner issue
comments are frozen at claim time, while live administrative state (holds,
labels, lifecycle) and authorised PR discussion remain live. The context digest
covers stable comment identity and content (ID, text, author, author type, and a
native review state), not API metadata such as edit or submission timestamps,
author association or inline positions. A digest recorded before this canonical
schema remains valid only while its exact legacy inputs are unchanged; any
consumer that carries the evidence forward records the canonical digest, so
compatibility expires with that pre-existing evidence. Any real requirements or
discussion change still requires one bounded fresh review.

The direct executor is retired. The merge-eligibility recheck now uses the same
loose-base ancestry contract as the required policy: a reviewed base that is
contained in the live base stays valid. The shadow parity report therefore
explains any remaining disagreement by the direct gate's human-acceptance and
auto-merge requirements, not by base drift.

## Holds

A valid AI pull request passes only with no hold. Holds are an owner-requested
or GitHub-enforced stop:

- an owner draft conversion remains unacknowledged (owner draft hold);
- an outstanding human change request (`CHANGES_REQUESTED` from a user whose
  latest review state is still a change request);
- an `ai-no-merge` label on the pull request or linked issue.

Automation publishes AI pull requests as drafts, so draft state alone is not a
hold; the armer and merge gate still refuse to merge a draft.

## Parity report

For AI App pull requests the shadow job reports the existing direct
engineering/delivery policy when that legacy caller provides its inputs; with
no auto-merge input it reports `not-applicable` instead of inventing an opt-in.
It logs one JSON row plus a summary-table row:

```text
AI-policy parity: {"agree": false, "class": "ai-valid", "direct": "failure",
 "direct_detail": "...", "explained": true, "explanation": "...",
 "pr": 42, "shadow": "success"}
```

Known disagreements are explained by the different contracts:

- the direct gate additionally requires human acceptance and an explicit
  auto-merge opt-in;
- the direct gate fails closed when its evidence cannot be revalidated;
- a shadow failure against a pending direct gate means the shadow check found a
  hold or invalid evidence while the direct gate is still waiting for its
  snapshot, checks or acceptance;
- ordinary/fork/bot pull requests have no direct-gate decision.

A shadow failure against a **successful** direct gate stays unexplained and
warns: both gates enforce overlapping holds, so that split is a potential
defect to inspect, not something to explain away.

An unexplained disagreement emits a warning. Shadow never blocks on it. The
parity adapter calls only the existing AI-policy functions; it does not query
`mergeStateStatus`, `mergeable_state`, native auto-merge or the merge API.

## Opt-in and protected wiring

Merging this policy to Central `main` must not silently change every consumer
surface. The reusable publication job is therefore gated by the opt-in input
`publish_ai_policy_shadow` (default `false`), and its caller grants only the
permissions it needs. `AI_POLICY_SHADOW=true` is a second guard: without it the
publisher is a no-op, including same-head recovery from the armer. Central's
event caller (`central-ai-policy.yml`) uses
the dedicated `ai-policy.yml` reusable and cannot reach review or stale-status
reconciliation; its reconciliation caller (`central-ai-reconciliation.yml`)
enables the same opt-in for the recovery sweep. Other consumers keep the
default off.

The wiring followed the protected-change route: the exact workflow change was
made by the authorised maintenance agent on protected `main`. Central's main
ruleset now requires the `central-ai/ai-policy` context (source-restricted to
GitHub Actions integration 15368), so publication promptness is a delivery
blocker, and only the trusted publisher may write a passing result. Hosted
proof of source restriction to the trusted publisher remains mandatory before
consumers make the context required.

### Source restriction

Commit statuses are matched by context name, so an unrelated workflow with
`statuses: write` could try to publish the same name. The publisher:

- treats only the configured creator (`AI_POLICY_STATUS_CREATOR`, default
  `github-actions[bot]`) as prior evidence;
- warns about any other creator holding the same context;
- always publishes its own newer result instead of accepting the untrusted one.

That is defence in depth, not a substitute for repository policy. A future
required context must be source-restricted to the trusted publisher App or
workflow in the ruleset. Hosted proof of that restriction remains mandatory
before the check becomes required.

## Rollback

Disable the opt-in publication (or set `AI_POLICY_SHADOW=false`) and restore
the previous caller if event delivery misbehaves. The context is required on
Central's main ruleset: do not remove a required context while pending
auto-merge requests still depend on it, and never delete it as a first
response. A rollback that leaves the context unpublished blocks every armed
pull request exactly like the defect this publication path fixes.

## Validation state

Local: `python3 -m unittest discover -s tests -p 'test_ai_policy.py' -v`
(class matrix, claim trust, head-bound/base-drift review validity, supersession by
a newer review or handover, owner-context invalidation, hold handling including a
human change request, spoofed same-name context, source pin, opt-in, event-scoped
and sweep discovery, moved-head suppression, fallback diagnostics, exact-head
concurrency wiring, universal classification and parity explanations), plus the
existing native-status and reconciliation tests.

Not yet run: the hosted classification matrix with run IDs and exact SHAs,
hosted spoofing proof, hosted parity, and the event-driven delivery path
(trigger delivery, exact-head concurrency and prompt armed merge). They require
the protected workflow wiring above and a real repository event stream; local
mocks do not prove event delivery or status source restriction.

The hosted evidence ledger is the embedded record in
[native-auto-merge-stage-5.md](native-auto-merge-stage-5.md#operational-validation-record-406),
tracked by #406 (with #404's live scope folded in). It is checked by
`scripts/check-ai-policy-validation.py`: a scenario cannot be marked passed, and
#362's capability cannot be declared complete, without exact hosted run, head
and base evidence.


### Pending-policy arming recovery

Native arming remains allowed while the required context is pending, but the
same trusted head/base/review claim is recorded once. Repeated observations
are no-ops, including when a pending native request has disappeared. After
two hours (two scheduled recovery opportunities), the armer first attempts the
bounded same-head republication described above: valid durable evidence can
turn the context into success without another review. Only after those attempts
are exhausted is the pending policy escalated once and the native request
disarmed; a later successful publication clears the timeout receipt. Owner
feedback, active revision/remediation, newer claims, changed requirements and
human review vetoes invalidate delivery even if the head has not changed. The
branch queue serialises trusted arm/handovers; reconciliation serialises
reservation scans across wake events and refreshes comments before reserving.

Checkout audit (#529): both Central's caller and the shipped consumer template
are migrated. The installed Rudiment and drum-converter `ai-policy.yml`
callers were still using the blocked event at inspection; update them via
their respective protected PRs using the template, retaining their CI names.
The central-integration repository has no `ai-policy.yml` at that path.
Hosted verification is tracked separately in #520.
