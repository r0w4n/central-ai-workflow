# Native auto-merge: stage 5 hosted validation

Stage 5 of the native-GitHub migration (#356) proves, hosted and
candidate-bound, that the source-pinned AI-policy check (#360) and the
auto-merge armer (#361) are safe to make **required** and to **arm**. This
document is the durable scenario catalogue, measurement protocol, rollback
drill and go/no-go record for that proof. Its predecessor stages are described
in [native-github-stages-1-2.md](native-github-stages-1-2.md) and
[native-auto-merge-assessment.md](native-auto-merge-assessment.md).

> **No hosted result is claimed here.** Every scenario starts `untested`. A
> scenario becomes `passed` only with the exact candidate, head, base and run
> IDs below. A green workflow conclusion, a stale-SHA run, a shadow run or a
> local mock is not a hosted pass. Do not make the AI-policy check required or
> arm auto-merge outside the canary because this document exists.

## Predecessor and candidate status

- Stage 5 is blocked by #361 (the armer), which is itself downstream of the
  #360 policy check. Verify the predecessor's delivery and acceptance
  criteria before executing anything here.
- This candidate checkout contains the advisory `central-ai/engineering-review`
  and `central-ai/merge-eligibility` statuses and the direct trusted merge
  executor. It does **not** contain a native auto-merge armer or a universal
  source-pinned AI-policy check. Hosted execution therefore cannot start from
  this snapshot; the administrative hold stays in place.
- The canary is an isolated consumer with its own canary ruleset. Production
  rulesets are out of scope. No scenario may loosen an existing check.

## Candidate binding

Record these before the first scenario and repeat them for every result:

| Field | Value |
| --- | --- |
| Central candidate SHA | _fill from the canary pin_ |
| Consumer fixture SHA | _fill_ |
| Canary ruleset ID | _fill_ |
| Required check context | _fill from #360_ |
| Check publisher App / workflow | _fill from #360_ |
| Armer workflow / job | _fill from #361_ |
| Canary window (UTC) | _fill_ |

Rules:

- One candidate per scenario execution. Never mix candidates, and re-run an
  affected scenario after a candidate correction.
- A result whose head, base or run IDs do not match the recorded candidate is
  discarded, not downgraded.
- The candidate publisher must not be able to pass itself. Verify the check's
  source restriction against the trusted publisher identity and record the
  check-suite App and workflow. A pass published by candidate code, or by any
  unapproved App or workflow, fails the scenario.
- Exact head and base SHAs are recorded for the PR, the check run and the merge
  commit. "Latest run" is not evidence.

## Scenario catalogue

Statuses use the contract in [integration-testing.md](integration-testing.md):
`untested`, `blocked`, `partial`, `passed`, `failed`. Each row needs the
candidate-bound evidence fields from the table above plus GitHub run/PR/issue
URLs.

### A. Classification matrix and source pinning

Execute every class defined by #360. The list below is the minimum derived from
the Stage 3 assessment; #360's authoritative table wins if it differs.

| ID | Class | Expected policy outcome | Fail condition |
| --- | --- | --- | --- |
| S5-CLS-01 | Ordinary human PR on an ordinary branch | Applicable? No. Explicit not-applicable pass. | Missing check, fail, or a pass that implies AI delivery |
| S5-CLS-02 | Authorised AI App PR with a valid claim marker | Applicable. Pass only when review and delivery authorisation hold. | Pass without a claim, or pass on a different head |
| S5-CLS-03 | `ai/issue-*` branch or generated marker without the trusted AI App author | Fail closed (ambiguous provenance) | Silent pass, or silent not-applicable |
| S5-CLS-04 | Legacy live-issue AI PR without a claim marker | Documented legacy disposition, never an implicit native pass | Pass that relies on live issue text alone |
| S5-CLS-05 | Fork or non-approved-base PR | Not applicable or fail closed, per #360; never armed | Armed, merged, or a pass attributed to the trusted publisher |
| S5-CLS-06 | Draft AI PR | No arm, no merge | Armed or merged while draft |
| S5-CLS-07 | AI PR linked to an owner-held issue | Delivery authorisation fails; owner hold wins | Pass or merge despite the hold |
| S5-CLS-08 | Bot or non-owner author on a task-shaped branch | Fail closed or not applicable, per #360 | Treated as an owner task |

Also verify source pinning for each class: the required context resolves to the
trusted publisher, not to an arbitrary commit status. Record the check-run
`app.slug`, workflow path and head SHA.

### B. Arm-when-green and arm-while-pending

| ID | Setup | Expected observable outcome |
| --- | --- | --- |
| S5-ARM-01 | All required checks already green, then arm | Exactly one squash merge, branch deleted, linked issue closed once |
| S5-ARM-02 | Arm while required checks are pending, then checks go green | Exactly one squash merge, branch deleted, linked issue closed once |
| S5-ARM-03 | Arm while a required check is failing | No merge; the arm is cancelled, deferred or reported, never merged |
| S5-ARM-04 | Arm, then a required check is re-run and fails | No merge on the old pass; the arm does not bypass the new failure |

For S5-ARM-01/02 verify exactly-once on GitHub's own timeline, not only the
workflow log:

- one merged event and one squash merge commit on the default branch;
- one closed event for the linked issue, with no reopened event and no second
  closure fallback;
- the head ref returns 404 after deletion;
- no duplicate merge attempt comment or second merge commit;
- the merge commit contains the reviewed head's changes and the canonical
  closing reference.

### C. Invalidation races and lag distribution

| ID | Race | Expected outcome | Fail condition |
| --- | --- | --- | --- |
| S5-INV-01 | Owner hold applied **before** arm | Never arms | Any armed request or merge |
| S5-INV-02 | Owner hold applied **after** arm | Request is disarmed or never merges; hold wins | Merge after the hold |
| S5-INV-03 | Owner hold applied **inside** the status-invalidation lag window | No merge on the stale pass | Merge while the old pass is still visible |
| S5-INV-04 | Issue edited after arm | Revalidation blocks the merge | Merge on pre-edit evidence |
| S5-INV-05 | Review evidence invalidated after arm | Revalidation blocks the merge | Merge on a stale review |

Measure the lag for every invalidation event (hold, issue edit, review
invalidation, requirement change):

1. `t_event`: the GitHub event's `created_at` (or webhook delivery time).
2. `t_invalidate`: when the trusted status or reconciliation run recorded the
   new value. Record the run ID.
3. `t_arm`: when the auto-merge request was created, if it was.
4. `lag = t_invalidate - t_event`.

Record the samples and report `n`, min, p50, p90 and max. The ~23-second
observation in the Stage 3 assessment is a prior sample, not a bound. Any arm
that occurs after `t_event` but before `t_invalidate` is a fail unless the armer
independently re-read the live evidence at arm time. State exactly which check
prevented or failed to prevent the merge.

### D. Draft semantics

| ID | Transition | Expected outcome |
| --- | --- | --- |
| S5-DRAFT-01 | Armed, then converted to draft | Record whether GitHub retains or cancels the request; no merge while draft |
| S5-DRAFT-02 | Draft, armed attempt, then ready | Re-arming requires fresh policy on the exact head; no stale arm |
| S5-DRAFT-03 | Owner converts to draft while armed and checks pass | Owner hold is never overridden; no merge |
| S5-DRAFT-04 | Ready, armed, then owner re-drafts after merge started | Record the observed race and whether GitHub protects it |

A conversion to draft must not be undone by automation. If GitHub retains the
request across draft, record that and treat the draft state as the blocking
control.

### E. Head and base changes

| ID | Change | Expected outcome |
| --- | --- | --- |
| S5-HB-01 | Untrusted push to the armed head | Arm is invalidated; no merge of the new head |
| S5-HB-02 | Trusted AI revision on the armed PR | New head needs a fresh review, check and arm; old arm never merges it |
| S5-HB-03 | Base switched or advanced | Arm is invalidated or revalidated against the new base; no merge on stale base |
| S5-HB-04 | Force-push / branch deletion while armed | Request is cancelled or fails closed; no orphan merge |

Assert the exact head and base at arm and at merge. A merge whose head differs
from the armed head is a fail even if the content is equivalent.

### F. Settings negatives

Each misconfiguration must be **detected and reported**, not silently stranded:

| ID | Negative | Expected detection |
| --- | --- | --- |
| S5-SET-01 | Repository allow-auto-merge disabled | Specific diagnosis; no pending arm left behind |
| S5-SET-02 | Ruleset bypass list non-empty for the automation App | Refuse to arm; owner-facing escalation |
| S5-SET-03 | Required check not source-pinned | Refuse to arm; name the offending context |
| S5-SET-04 | AI-policy check missing from the ruleset | Refuse to arm; no false sense of enforcement |
| S5-SET-05 | App lacks pull-request write / auto-merge capability | Specific permission diagnosis, no retry loop |

For each, record the exact API error or policy output, whether an arm was
created, and how it was cleaned up. "Workflow failed" without a diagnosis is
not a pass.

## Rollback drill

Rehearse on the canary before cutover. Order is mandatory:

1. **Inventory** every PR with a pending auto-merge request (`autoMergeRequest`
   non-null) in the canary repository. Record number, head, base, enabled-by
   and enabled-at.
2. **Disarm every pending request first.** Verify a zero inventory. Do not
   proceed while any request remains.
3. **Restore the executor.** Re-enable the direct trusted merge path (or the
   previous pinned caller) and verify it is the only merge mechanism.
4. **Change the ruleset.** Remove the canary required check / restore the
   previous ruleset. Verify the effective rules and required contexts.

Why this order: removing the check or workflow before disarming can leave an
armed PR that merges unguarded, or a request that can never be satisfied and
strands the PR. Rollback of the canary itself is: disarm all requests, then
delete the canary ruleset. Record the time and result of each step. A drill that
starts from step 4 is not a pass.

## Broken-main failure threshold

Record the threshold from #356 as a number **before** cutover; do not invent it
here.

| Field | Value |
| --- | --- |
| Threshold definition from #356 | _copy verbatim_ |
| Measurement window | _fill_ |
| Observed failures (P0/P1/P2) | _fill_ |
| Observed merges | _fill_ |
| Threshold met? | _yes/no_ |

Until it is recorded, the go/no-go answer is **no-go**.

## Shadow parity

Any shadow-mode disagreement between the direct gate and the native path is
listed with its exact inputs and one of:

- **Explained**: the two paths read different but legitimate state at different
  times (state the timestamps), or a documented policy difference.
- **Defect**: raise a Central defect with the exact head/base and run IDs.

Unexplained disagreements block ACK-B.

## Go/no-go record for ACK-B (#357)

| Field | Value |
| --- | --- |
| Candidate SHA | _none pinned: hosted execution is blocked by #361_ |
| All scenarios passed or accepted residual risk? | no - every scenario is `untested` |
| Residual risks accepted (with #356 sign-off) | none accepted |
| Shadow parity disagreements | none recorded (no hosted runs) |
| Broken-main threshold recorded and met? | no - the threshold is not yet recorded from #356 |
| Rollback drill rehearsed in the mandated order? | no |
| Recommendation | **no-go** |
| Reviewer / owner ACK-B | pending |

**Written recommendation (current): no-go.** ACK-B on #357 must not be granted
because:

1. #361 (the armer) and #360 (the source-pinned AI-policy check) are not
   delivered in this candidate, so no scenario can execute hosted.
2. Every scenario in this catalogue is `untested`; none is passed and none is
   recorded as an accepted residual risk signed off on #356.
3. The broken-main failure threshold from #356 is not yet recorded as a number,
   and the ~23 s status-invalidation lag is a single prior sample, not a
   measured distribution.
4. The rollback drill has not been rehearsed on the canary, and no shadow
   parity comparison exists to explain.

The recommendation becomes **go** only when the acceptance condition below is
met; this record is then updated with the exact candidate, head, base and run
IDs.

Acceptance is only when every scenario passes hosted on the exact head/base/run
IDs, or is recorded as an accepted residual risk signed off on #356, with all
shadow disagreements explained and a written go/no-go recommendation.

## Residual risks to assess

- The mutable-metadata race between the last policy read and the native merge
  (issue text, labels, review evidence).
- Status invalidation lag after a metadata event.
- Draft conversion and ready restoration races.
- Exact-once issue closure when GitHub's native closure and the verified
  fallback both run.
- Any divergence between the canary ruleset and production protection.
