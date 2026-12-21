# Automatic independent review: incident #52

## Established cause

On 5 December 2026, Rudiment PR #197 opened at 14:36:07 UTC. Registration
run [47531459412](https://github.com/r0w4n/Rudiment/actions/runs/47531459412)
was created three seconds later and failed before any job ran. Its GitHub UI
annotation states that GitHub restricts `pull_request_target` on public
repositories by default and requires an applicable Actions policy to allow it.
The [jobs API](https://api.github.com/repos/r0w4n/Rudiment/actions/runs/47531459412/jobs)
returns zero jobs. The run has no referenced reusable workflows.

This is an event-policy rejection, before expression/job evaluation, token
issuance, checkout, Python registration, or workflow dispatch. Reusable workflow
depth, YAML syntax, concurrency, missing Actions write permission, and model
credentials do not explain this startup failure. They still need regression
coverage; changing them cannot repair this rejected event.

GitHub's [security guidance](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)
and [2 December enforcement announcement](https://blog.github.com/changelog/2026-12-02-github-actions-will-block-pull-request-target-by-default-in-affected-public-repo/)
document the applicable public-repository policy. The fix keeps that protection.

## Recurrence and architectural causes

| Priority | Finding | Evidence and consequence |
| --- | --- | --- |
| P1 | Automatic registration depended on an event forbidden by platform policy. | The same annotation is present on earlier [47514339836](https://github.com/r0w4n/Rudiment/actions/runs/47514339836) and [47519067396](https://github.com/r0w4n/Rudiment/actions/runs/47519067396). Separating registration from nested reusable calls retained the forbidden trigger. PR #197 reproduced it after that change. |
| P1 | Recovery depended on an unobserved cron event. | Reconciliation workflow 441985447 was active but had **zero runs**, not failed jobs. No CI-completion or publication wake-up existed. Successful application CI therefore did not imply independent review had started. |
| P1 | Reservation durability did not provide retry liveness. | The [old controller](https://github.com/r0w4n/central-ai-workflow/blob/dcbc2d5e119bb7dcfdb6b03ad7c9d7c67435ac57/scripts/adversarial-review/reconcile.py) reserved an attempt, dispatched once, and exited. A lost dispatch/failed worker needed a later sweep; a durable record alone could not resume it. |
| P2 | An incomplete worker result suppressed automatic recovery as if it were a code verdict. | The [old policy](https://github.com/r0w4n/central-ai-workflow/blob/dcbc2d5e119bb7dcfdb6b03ad7c9d7c67435ac57/scripts/adversarial-review/recovery_policy.py) treated `incomplete` as terminal. A fresh read-only attempt is safe before any revision handoff, within the existing budget. |
| P2 | Trigger restructuring was accepted without a live automatic lifecycle test. | Manual [recovery run 47545109621](https://github.com/r0w4n/Rudiment/actions/runs/47545109621) published a pass for head `64575a491cd52a437ec5d25e4aa21129df581eab` and base `ecc568d0da0dbdc8c91173b085888e1719cd8551`. That establishes that the worker path worked; it does not establish automatic registration or cron delivery. |

## Investigation of the absent schedule

Checked on 5 December 2026:

- The file was introduced in [984ed77](https://github.com/r0w4n/Rudiment/commit/984ed77b72916b885eab7bd6ad9b69112a40cb0b),
  merged onto `main`, and present in the base of PR #197. Its cron was
  `2-59/5 * * * *`. Actionlint accepts the configuration. GitHub documents range
  and step syntax and a minimum five-minute interval.
- The [workflow record](https://api.github.com/repos/r0w4n/Rudiment/actions/workflows/441985447)
  was active, created/updated at 12:36:28 UTC. Its unfiltered workflow-runs API
  returned `total_count: 0`; the UI independently showed no runs. There was no
  queued/running/failed reconciliation job to inspect.
- The repository was public, not archived/disabled, with default branch `main`.
  Actions was enabled. The read-only Actions policies query with inherited
  policies included returned `total_count: 0`; no custom event policy explained
  suppression of `schedule`.
- Other schedules ran: [Dependency security at 15:46:26](https://github.com/r0w4n/Rudiment/actions/runs/47538126191),
  [Performance at 12:13:32](https://github.com/r0w4n/Rudiment/actions/runs/47518495786),
  and [Quality at 11:09:25](https://github.com/r0w4n/Rudiment/actions/runs/47513003223).
  The actor that introduced the cron was the active owner, who also successfully
  invoked manual review. Repository inactivity and an account-wide schedule
  block are inconsistent with this evidence.

**The platform's internal reason for not creating this particular scheduled run
is not exposed by the available diagnostics.** GitHub documents delayed/dropped
schedules, but that is a possibility, not an established cause here. There is no
evidence justifying a speculative cron-syntax rewrite or security-policy change.
The provable architectural defect is requiring that unobserved event for
recovery. A GitHub Support investigation can use workflow ID 441985447 and the
12:36–18:30 UTC observation interval; it is not needed to restore review liveness.

## Target lifecycle and component decisions

```mermaid
stateDiagram-v2
    [*] --> Discover: CI completion / base push / sweep
    Discover --> WaitCI: eligible current PR
    WaitCI --> Reserve: exact-head mandatory checks green
    Reserve --> Observe: durable work signature + attempt, then dispatch
    Observe --> Observe: active run / reservation visibility grace
    Observe --> Reserve: absent or failed pre-handoff worker, budget remains
    Observe --> Reviewed: exact snapshot code verdict
    Observe --> Exception: work-state or scope budget exhausted / ambiguous revision handoff
    Reviewed --> Discover: head or base changes
```

| Component | Decision |
| --- | --- |
| Consumer `ai-review-start.yml` | Remove. No separate PR-open registrar or privileged PR event. |
| Consumer `ai-review-reconciliation.yml` | Retain as the **single** review discovery caller. Add consumer CI workflow completions and default-branch pushes; retain an hourly cron and operator dispatch as supplementary wake-ups. Ensure existing CI also runs when a draft becomes ready. |
| Central `reconcile-review.yml` / `reconcile.py` | Retain one generic metadata controller. Observe accepted/ambiguous dispatches and worker outcomes in the same finite invocation. No new webhook service, database, custom queue, or self-dispatch chain. |
| `adversarial-review.yml` consumer router | Retain automatic reservation-authorised dispatch and optional owner commands. Pin to the same immutable central release as the controller. |
| `bounded-review.yml` | Retain per-PR serialisation, exact-SHA CI wait, independent review and bounded revision DAG. |
| Central read-only reviewer and secure publisher | Retain credential isolation, artifact validation, fresh source/requirements verification and protected paths. OpenCode Go and provider selection are unchanged. |
| Comment reservations and verdicts | Retain durable GitHub state keyed by a base-independent work signature. An accepted verdict closes its review episode; a restart, base advance or empty revision cannot otherwise reset attempts, and a scope-wide safety cap bounds repeated episodes. Incomplete worker output permits bounded retry; it cannot approve code. |

The controller treats `workflow_run` as a wake-up signal only. It scans live PRs
and Checks API metadata; it never downloads upstream artifacts, restores their
caches, checks out their branches, or executes their code. Mandatory check names
and triggering CI workflow names remain consumer-owned. The central checkout is
its immutable reusable-workflow SHA with persisted credentials disabled.
The open eligible PR and its current head/base are themselves the durable review
obligation: losing a separate registration event cannot erase that work.

## Retry and interruption policy

- One repository-wide controller at a time; native `queue: max`, cancellation
  disabled. Every invocation scans current obligations, so duplicate wake-ups
  are interchangeable. Review execution remains serialised separately per PR.
- Check visibility may lag a completion event: poll for up to five minutes
  without consuming a model attempt. Red/missing checks never authorise review.
- Reserve before POST. Never blindly repeat a POST after an ambiguous response.
  Observe active runs and comments every 30 seconds. A missing run waits the
  existing 15-minute grace, then uses a **new** reservation. A failed/incomplete
  read-only worker follows the same budget. A published, valid assessment that
  is incomplete only for non-actionable hosted-evidence gaps is classified
  `evidence-pending`: it is not a worker failure, spends no review attempt,
  publishes one deduplicated verification obligation and waits for a trusted
  verification receipt (docs/bounded-review.md).
- The reservation records a base-independent work signature (PR source/diff +
  owner requirements) and its scope (requirements). A merged Central policy
  revision does not reset either, so an escalation stays terminal for the same
  source snapshot. Attempts are counted per review episode. An accepted
  independent verdict
  closes the episode that preceded it even when handover or merge is later
  deferred, so a subsequent base/head synchronisation starts the appropriate
  fresh review lifecycle at attempt one instead of inheriting the closed
  episode. Deterministic schema/contract failures allow two attempts per
  episode; transient execution failures (timeout, rate limit, temporary API
  interruption) allow three; stale or unclassified failures allow three or two
  respectively. A base advance, an empty/no-op revision or a duplicate event
  does not reset attempts while the episode is open.
- A separate global safety limit caps one scope (requirements) at six
  automatic attempts across every episode and source revision. It is not reset
  by an accepted verdict, a base advance, an empty/no-op revision, a duplicate
  event or a Central policy revision, so cosmetic revisions and base churn
  cannot restart the loop indefinitely.
- Exhaustion of either limit publishes one terminal escalation naming the
  stage, failure class, episode attempts, scope attempts, evidence link, the
  limit that stopped it and the smallest next step. It is keyed by the work
  signature (or scope, for the circuit breaker), so later automatic events are
  no-ops until the source or requirements actually change; a merged Central
  policy revision alone does not revive an escalated chain. A cached
  work-state escalation is revalidated against the live budget: an accepted
  verdict that closed the episode also clears the stop, while the scope safety
  stop remains terminal. An owner `/ai review` remains an explicit, auditable
  retry path.
- An exhausted review round or a scope-rejected remediation with a still-valid
  actionable contract is not an absorbing owner gate. `recovery_policy.py`
  owns one shared decision: it re-drives the contract for a bounded number of
  generations, then deterministically narrows (splits) it to its
  highest-priority work for re-admission, and only then hands an explicit
  decision to the owner. `recovery_policy.decide()` consults the same decision
  before it reports an exhausted review budget, so reconciliation never
  publishes an absorbing escalation that another authority would call
  dispatchable. `review.py` and `recovery_driver.py` consume the same
  contract, so one path cannot call a snapshot dispatchable while the other
  absorbs it. A genuine product decision (owner clarification, manual
  acceptance, ambiguity) has no code contract and stays an explicit owner gate.
  The decision layer does not by itself deliver the round-3 re-drive: revision
  mode accepts only authenticated review-handoff provenance and the bounded
  review workflow has no round-3 revise consumer. A continuation is therefore
  **not dispatched**. The recovery driver records it as a planned episode with
  an explicit owner decision (the exact narrowed scope and the next step) and a
  `handoff` record (assessment, contract identity, narrowed flag, the
  identity-only narrowed scope, `missing_inputs: comment_id,
  round3_revise_consumer`, `blocked_by: #575/#578`, and the exact protected
  paths `.github/workflows/bounded-review.yml`,
  `.github/workflows/opencode-ai-task.yml`,
  `scripts/opencode-ai-task/revision-gate.sh` and
  `scripts/opencode-ai-task/verify-review-handoff.py`). It never invents
  revision inputs the workflow does not declare, and it does not burn a
  generation on a dispatch the revision gate must reject: a planned (never
  dispatched) continuation record is excluded from the generation count, so
  the blocked gate is written exactly once and every later sweep is an
  idempotent no-op until a material input changes. The automatic handoff
  remains the active work in #575/#578.
- Active runs are read across all queued/running/waiting states and pages, once
  per scan. Durable completed verdicts suppress duplicate events for their own
  head/base only. Worker preparation also consumes each immutable reservation
  at most once under per-PR serialisation.
- A revision handoff may already have pushed. Preserve the existing fail-closed
  exception instead of replaying an ambiguous write. This change does not add
  publication credentials to the controller or modify merge policy.
- Three consecutive API scan failures stop as an infrastructure exception.
  Observation has a 5h50 deadline inside a six-hour hosted job. Durable state
  survives cancellation/timeouts; queued CI/push events or the sweep resume it.
  The system cannot promise progress during a GitHub outage with no event
  delivery; ordinary dispatch/worker recovery no longer needs cron delivery.

## Validation and release gate

Live deployment used central [PR #53](https://github.com/r0w4n/central-ai-workflow/pull/53)
and consumer [PR #198](https://github.com/r0w4n/Rudiment/pull/198), after owner
approval and successful hosted checks. The first normal issue submission
automatically produced [PR #200](https://github.com/r0w4n/Rudiment/pull/200),
mandatory CI, and an independent [pass](https://github.com/r0w4n/Rudiment/pull/200#issuecomment-7443875565)
for head `5f08a818f2c36f0e3f83d71fed63d7ba3f857778`. Four CI wake-ups completed
with one reservation, request and verdict for that snapshot.

For [PR #202](https://github.com/r0w4n/Rudiment/pull/202), the first controller
[47559551429](https://github.com/r0w4n/Rudiment/actions/runs/47559551429) was
deliberately cancelled before any step executed: GitHub allocated one cancelled
job record, with an empty steps array, and the PR had no reservation. A later
CI event started [47559763780](https://github.com/r0w4n/Rudiment/actions/runs/47559763780),
which dispatched an independent [pass](https://github.com/r0w4n/Rudiment/pull/202#issuecomment-7444070760)
and [final readiness](https://github.com/r0w4n/Rudiment/pull/202#issuecomment-7444089266)
for head `348d12c92866f7b1af72be3e06453e84173250d6`. No cron run, owner review
command or manually dispatched review was involved.

### Additional P1 finding from the new-head probe

Ordinary owner feedback automatically revised PR #200 to
`077e1482c2c3e352f0fb39a02f34deeb30640602`. Its old pass was not inherited.
The next CI run hit an npm registry HTTP 400 from the retired quick-audit
endpoint. [Quality 47559573982](https://github.com/r0w4n/Rudiment/actions/runs/47559573982)
failed; [Performance 47559574050](https://github.com/r0w4n/Rudiment/actions/runs/47559574050)
succeeded. The Performance completion legitimately woke aggregate remediation,
which detected the Quality failure. However, the source event's diagnostic run
ID was then used as the CI retry target. The trusted retry gate required that
successful Performance run to be failed and therefore rejected recovery.
[Remediation 47560264851](https://github.com/r0w4n/Rudiment/actions/runs/47560264851)
escalated after attempt one despite an eligible first-attempt Quality retry.

This is another instance of treating a wake-up event as authoritative state.
The central-only fix discovers actual failed first-attempt CI runs from live
exact-head metadata. It validates repository, head repository, branch, PR/base
association and run state, then preserves the existing sticky reservation and
pre-POST revalidation. The diagnostic source ID no longer selects the target.
No application code, security gate, retry budget or credential scope changes.
The already-paused pre-fix episode needs a deliberate migration resume; normal
new episodes use the corrected selection automatically.

Local verification: 63 Python regressions pass, central/example actionlint and
the queue validator pass. Fault injection calls the real controller and policy
with a simulated GitHub boundary: missing registration, accepted/lost dispatch
response, no run after successful POST, failed worker, duplicate event,
interrupted reservation, eventual check visibility, new head/base, red CI,
fork/author/provenance rejection, API outage and wrong-ref refusal. Existing
tests cover reservation replay, immutable origin and stale publication/handoff.

These are **not live end-to-end evidence**. The manual PR #197 recovery and a
successful test dispatch must not be reported as automatic acceptance. Hosted
recovery evidence for delivery liveness is recorded in
[docs/delivery-liveness-validation.md](docs/delivery-liveness-validation.md).

Release order:

1. Review/merge the central fix and use its full tested commit SHA in both
   consumer review callers. Ship the consumer workflow-only change: remove the
   registrar; add actual CI workflow names and `main` push wake-ups. No policy
   exemption, additional secret, or Rudiment application change is required.
2. Create a small owner-authored issue for a harmless documentation change. Let
   the normal implementation publisher create a fresh non-draft AI PR. Do not
   comment `/ai review` or dispatch its review. Record PR open time, CI completion
   event, controller run, reservation, worker run, exact head/base and published
   verdict. Require all five links, not just HTTP success.
3. Start with no active controller. On another fixture PR, cancel the first
   CI-triggered controller while it is **queued**, before its job starts. Verify
   that it created no reservation. Let a second configured CI workflow complete;
   require discovery and an independent verdict with no manual command and no
   intervening cron run. Record the cancelled zero-job controller, the subsequent
   CI event and the recovery chain. If cancellation arrives after registration,
   discard that trial; it does not demonstrate missed-registration recovery.
4. Deliver duplicate wake-ups while the worker runs and after it completes.
   Require one effective review per snapshot, no conflicting publications, and
   no reset of the attempt budget. A repeated dispatch of the same reservation
   must be consumed once.
5. Push a harmless new commit to the fixture PR. Require a new exact-SHA review;
   old approvals must be ignored. Also move its base and repeat. Change head
   while a review is running and verify stale publication/handoff is refused.
6. Fault-inject a dropped dispatch and failed pre-handoff worker in a controlled
   acceptance environment. With cron unavailable, require recovery in the same
   controller; drop all three and require one durable escalation. Restore all
   test configuration and retain evidence links before marking #52 resolved.

Native `workflow_run` reads its caller from the default branch. Therefore the
production event-delivery acceptance steps require deployment of the consumer
   caller; a feature-branch manual dispatch cannot substitute for them. Keep the
incident open until those live gates are complete.


## Explicit human acceptance

Use an owner-authored unchecked checklist item in the linked issue, e.g.
`- [ ] [manual] Audition the published preview and approve the sound.`
Use separate ordinary criteria for required engineering checks, objective
measurements, security and functional validation. The independent reviewer
must use the exact criterion text (without the marker) and the
`manual_required` status. The trusted publication job validates it against
the live authorised issue. The status does not establish that the human
approved anything.

A complete engineering pass with only explicit manual acceptance
outstanding can hand over the exact reviewed snapshot after mandatory CI,
mergeability and provenance checks. The trusted claim records
`central-ai-human-acceptance-required` and merge=0, reconciliation returns
`awaiting-human-acceptance` instead of reserving further AI runs, and the
native merge gate independently prohibits auto-merge while a declared
manual criterion remains. Leave ai-no-merge in place for tasks that require
manual merge regardless of checklist status. An authorised explicit review
or revision can restart work; a changed head requires fresh evidence, while a
base advance only invalidates evidence when the reviewed base is no longer
contained in the live base.
Unmarked or unverified engineering criteria remain blocking, not manual.
Old incomplete reviews are not retroactively promoted to passes.

## Owner clarification for ambiguous criteria

A criterion can be genuinely subjective or ambiguous, for example "the tom
sounds plausible", without an owner `[manual]` declaration. The reviewer must
not invent authorization, relabel the criterion advisory, or fail the whole
review schema. It returns `owner_clarification_required` with:

- `evidence` explaining why source, CI and the issue contract cannot settle it;
- `correction` containing one concrete plain-language question.

The trusted publisher accepts at most five such criteria, requires the
question, forces a non-passing verdict, and records
`central-ai-owner-clarification`. The bounded chain stops without a revision or
a ready marker; the final status quotes the exact criterion and question. No
merge is possible. Automatic recovery treats the question as terminal for that
head, including after a base advance, so the same review is not repeated.

The owner should answer the question in the authorised post-claim contract path
(a PR clarification within the original scope, or a new issue when the frozen
contract must change), then post `/ai review` if an explicit re-run is wanted.
An explicit `[manual]` checklist item still uses `manual_required`; clarification
never substitutes for it. Objective unmet or unverified engineering criteria
with a correction remain blocking and enter the bounded revision chain first.
