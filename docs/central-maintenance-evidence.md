# #237 acceptance traceability

This table maps every acceptance criterion of
[#237](https://github.com/r0w4n/central-ai-workflow/issues/237) to its evidence.
It distinguishes **local/simulated** evidence (unit and policy tests) from
**hosted** evidence (real GitHub Actions runs). A criterion is `MET` only when
its required evidence exists; implementation without validation is `PARTIAL`.

Status: `MET` = satisfied, `PARTIAL` = implemented but required hosted evidence is
missing, `UNMET` = not implemented.

The maintenance policy is in [central-maintenance.md](central-maintenance.md);
the known-good recovery path is in [release-recovery.md](release-recovery.md).

## Hosted runs

| Run | What it shows |
| --- | --- |
| [49421824279](https://github.com/r0w4n/central-ai-workflow/actions/runs/49421824279) | Scheduler dry run on `main`: selected `#228 [P1] bug` ahead of `#237 [P1] enhancement` |
| [49422010456](https://github.com/r0w4n/central-ai-workflow/actions/runs/49422010456) | First liveness audit: reported both heartbeats unavailable (config bug, fixed in #249) |
| [49422620157](https://github.com/r0w4n/central-ai-workflow/actions/runs/49422620157) | Liveness audit after #249: reconciler and watchdog heartbeats healthy |
| [49423463238](https://github.com/r0w4n/central-ai-workflow/actions/runs/49423463238) | Admission dispatch with an owner-authored (non-automation) claim rejected; no branch or PR created |
| [49485929787](https://github.com/r0w4n/central-ai-workflow/actions/runs/49485929787) | Implementation on #253: App-authored draft PR [#254](https://github.com/r0w4n/central-ai-workflow/pull/254) opened |
| [49486429637](https://github.com/r0w4n/central-ai-workflow/actions/runs/49486429637) | Bounded independent review of #254: passed and marked ready for human review; automatic merge job skipped because `auto_merge` is false |
| [49491998626](https://github.com/r0w4n/central-ai-workflow/actions/runs/49491998626) | Scheduler run admitted #228 through the trusted admission path and dispatched task run [49492026881](https://github.com/r0w4n/central-ai-workflow/actions/runs/49492026881) |
| [49492026881](https://github.com/r0w4n/central-ai-workflow/actions/runs/49492026881) | Implementation on #228: App-authored draft PR [#262](https://github.com/r0w4n/central-ai-workflow/pull/262) (`ai/issue-228`) opened |
| [49495620052](https://github.com/r0w4n/central-ai-workflow/actions/runs/49495620052) | Bounded independent review of #262: two independent reviews and two bounded revisions, then escalated to a human for unmet criterion `AC-eb2174403b49` (hosted lifecycle evidence); no merge performed |
| [49499498886](https://github.com/r0w4n/central-ai-workflow/actions/runs/49499498886) | Implementation on #263: App-authored draft PR [#264](https://github.com/r0w4n/central-ai-workflow/pull/264) (`ai/issue-263`) opened |
| [49500196324](https://github.com/r0w4n/central-ai-workflow/actions/runs/49500196324) | Bounded independent review of #264: one bounded revision, clean handover, then the **trusted automatic squash merge** job merged #264 as `d552d89`; #263 closed natively. No owner action in the loop |
| [49502632395](https://github.com/r0w4n/central-ai-workflow/actions/runs/49502632395) | Known-good recovery authority verified (`known_good_sha=75b6007`) and the scheduler dispatched at tag `known-good/2026-12-15` |
| [49502676619](https://github.com/r0w4n/central-ai-workflow/actions/runs/49502676619) | The dispatched scheduler **skipped**: its job condition at the time allowed only the default branch |
| [49506073401](https://github.com/r0w4n/central-ai-workflow/actions/runs/49506073401) | Recovery after #267 verified `known-good/2026-12-15b` against the pin and dispatched the scheduler at the tag |
| [49506101470](https://github.com/r0w4n/central-ai-workflow/actions/runs/49506101470) | The known-good scheduler **executed** at the pinned tag (pin verified) and selected nothing because #228 is in progress and #237 is assigned |
| [49568229696](https://github.com/r0w4n/central-ai-workflow/actions/runs/49568229696) | Held-PR trial: review of #299 completed while `ai-no-merge` was applied; no merge occurred |
| [#299](https://github.com/r0w4n/central-ai-workflow/pull/299) | After the owner released the hold, the trusted gate merged it as `fbb8f91`; #298 closed natively |
| [49600724032](https://github.com/r0w4n/central-ai-workflow/actions/runs/49600724032) | Review of #306 (#241): passed; the merge gate withheld automatic merge because the change touched the maintenance trust boundary |
| [#306](https://github.com/r0w4n/central-ai-workflow/pull/306) | Owner approved the exact reviewed head and merged through the protected path as `fc6cf64`; #241 closed |
| [49526761474](https://github.com/r0w4n/central-ai-workflow/actions/runs/49526761474) | Scheduler admitted #270 by owner-priority policy with no owner label (task 49526808574) |
| [49526776277](https://github.com/r0w4n/central-ai-workflow/actions/runs/49526776277) | A second scheduler run admitted #239 by the same policy (task 49526858291 -> PR #272) |
| [49532093682](https://github.com/r0w4n/central-ai-workflow/actions/runs/49532093682) | Discovery created deduplicated evidence issues #277/#278/#279 from a liveness report |
| [49539747136](https://github.com/r0w4n/central-ai-workflow/actions/runs/49539747136) | Recovery drill phase 1: with a defective known-good pin, the dispatched scheduler skipped; the defect was detected |
| [49540061918](https://github.com/r0w4n/central-ai-workflow/actions/runs/49540061918) | Recovery drill phase 2: pin corrected; the scheduler executed at the known-good tag (pin verified), restoring the delivery path |
| [49558093061](https://github.com/r0w4n/central-integration/actions/runs/49558093061) | Isolated consumer `central-integration` pinned to a simulated defective Central release: AI task failed at the injected defect |
| [49558819269](https://github.com/r0w4n/central-integration/actions/runs/49558819269) | Same isolated consumer re-pinned to known-good Central `main`: AI task succeeded and published App-authored draft PR [central-integration#56](https://github.com/r0w4n/central-integration/pull/56) |

The #264 chain is the first fully unattended Central merge: an
owner-authorised issue, implementation, independent review, bounded revision,
protected native squash merge by the publication App, and native issue closure.
The #262 chain is fail-closed evidence: an incomplete candidate was not merged,
and the chain reported the escalation instead of claiming success. The
escalation is an **unmet acceptance criterion** (required hosted lifecycle
evidence is missing), not a **code defect** (a fault in the implementation).
The two need different follow-up: a criterion needs the missing evidence,
whereas a defect needs a code correction.

## Commissioning outcomes (2026-12-15)

| Workstream | Outcome | Evidence |
| --- | --- | --- |
| #308 release-policy trust boundary | Resolved (#314) | `review.py`, `assessments.py`, `status.py` and `config/release-policy.conf` now require owner approval |
| #305 watchdog heartbeat | Resolved (#316) | Liveness audit wakes on pushes and task/review completion; schedules deliver nothing in this repo |
| #313 reviewer continuity | Resolved with hosted verification | Repair assembly (#315) and approved fallback reviewer (#317); drum-converter #102 review run 49656868604 accepted an assessment with prior history and PR #102 merged as `d66a94d` |
| #270 escalation livelock | Resolved (#273) | Escalation stays terminal across a Central policy revision |
| #239/#240/#242 architecture candidates | Escalated drafts #302/#304/#312 | Independent review has not reached a passing verdict; owner-scoped decomposition required |
| #311 liveness evidence for #228 | Owner-held | #228 is intentionally assigned; the finding is a hold, not a defect |

## Main acceptance criteria

| Criterion | Evidence | Status |
| --- | --- | --- |
| Owner-authorised issue picked up, implemented on an isolated branch, independently reviewed, tested and merged without routine intervention | Self-hosted callers (#238), admission and scheduler (#247), recovery (#248). Hosted lifecycle for #253: implementation run 49485929787 produced App-authored draft PR [#254](https://github.com/r0w4n/central-ai-workflow/pull/254); bounded review run 49486429637 passed and handed over ready for human review; merge eligibility reported only `Human acceptance or explicit auto-merge opt-in required`; the owner squash-merged #254 as `ec8ccb4` and #253 closed natively. The merge was a manual owner acceptance. Later cycle #263: implementation 49499498886, review 49500196324, trusted automatic squash merge of #264 as `d552d89` by `app/central-ai-publisher`, and #263 closed natively - no owner action after authorisation | MET |
| A subsequent authorised issue uses the released system | Subsequent cycles #256 -> PR #257 and #263 -> PR #264 used the released system; #264 completed unattended | MET |
| Defective candidate cannot merge/promote or weaken its own validation; missing, stale, forged or untrusted evidence rejected | Local: `test_central_maintenance.py` (no candidate-ref triggers, no inherited secrets, no `auto_merge`), `test_central_maintenance_admission.py` (forged author, edited, tampered, expired, changed issue, wrong id), `test_central_maintenance_release.py` (moved tag, pin mismatch, non-ancestor), `test_adversarial_review_merge.py` (trust-boundary paths need a current owner approval; ordinary paths unaffected), `test-authorise.sh` (admitted/foreign/non-dispatch). Hosted: run 49423463238, the #262 escalation (no merge on an unmet criterion) and #306 (automatic merge withheld for a trust-boundary change until owner approval). Hosted promotion proof missing | PARTIAL |
| Simulated defective release or failed worker detected and recovered through the known-good path; retries/concurrent events/restarts do not duplicate or loop; hosted recovery demonstrated | `central-ai-recovery.yml` + `release.py` (#248), `scheduler.py` claim/dedupe tests. Hosted drill on 2026-12-15: a defective known-good pin was detected because the dispatched scheduler skipped (49539747136); the pin was rolled back and the scheduler then executed at the corrected known-good tag (49540061918). The recovery workflow itself reports success after dispatch and cannot see the follow-up outcome, so detection was an observation. An isolated consumer drill reproduced a defective release (failure 49558093061), restored delivery after re-pinning to the known-good revision (success 49558819269, PR central-integration#56), and the recovered PR was independently reviewed and merged by `app/central-ai-publisher` as `883878e`, closing central-integration#55. No production consumer was touched | MET |
| Verified recurring consumer workflow defect produces one authorised, traceable Central issue eligible for the lifecycle; unverified/duplicate reports cannot trigger changes; existing watchdog reused | Watchdog/observer callers plus scheduler exist; evidence-backed admission of bot-reported issues is deliberately not enabled before hosted safeguards pass | UNMET |
| Mandatory security, review, regression and consumer compatibility tests pass; deterministic fault-injection and hosted lifecycle tests; criterion-to-test traceability | Hosted: every PR check green on #238-#250. Local: 524 Python tests, `test-workflow.sh` 258, `test-implementation-gate.sh` 30, `test-authorise.sh` 36, actionlint 1.7.12, caller compatibility. Hosted lifecycle demonstrated by #264; hosted promotion/recovery fault-injection still missing; this document is the traceability | PARTIAL |
| Routine operation needs no owner code review, PR management or manual retry; escalations are explicit | `auto_merge` is enabled and #264 merged unattended. Owner approval was required only for a trust-boundary change (#306), by design; #262 needed owner disposition; escalation is explicit | PARTIAL |
| Operating model, one-time setup, rollback/recovery, limitations and follow-ups documented; existing consumer delivery not disrupted | `central-maintenance.md`, `release-recovery.md`; no caller interface removed, consumer compatibility checks pass | MET |

## Additional acceptance criteria

| Criterion | Evidence | Status |
| --- | --- | --- |
| With three eligible items (a dependency and a higher-priority defect), the scheduler chooses correctly, claims exactly once and advances after completion or bounded failure without an owner label, assignment or prompt | Local: `test_central_maintenance_scheduler.py` (priority, bug tie-break, FIFO, dependency release, in-progress/exhausted/assigned skips, bounded multi-select), `test_central_maintenance_scheduler_live.py` (collector, one claim + one dispatch, dispatch-failure cleanup, bounded pages). Hosted: run 49421824279 (selection only); scheduler run 49491998626 created the claim and dispatched, and the task accepted the admission after #261. Multi-item advancement is not hosted | PARTIAL |
| Verified consumer failure produces one deduplicated issue, trusted admission, prioritisation, implementation, validation, release and outcome measurement without the owner; duplicates, restart and empty backlog stay safe | Deduplication and bounded selection are implemented and tested; admission of bot-reported issues is not enabled | UNMET |
| Unattended hosted maintenance cycle across multiple issues demonstrated; remaining manual steps reported as unmet | Scheduler run 49491998626 admitted #228 through the trusted admission path and dispatched task run 49492026881, which published App-authored draft PR [#262](https://github.com/r0w4n/central-ai-workflow/pull/262) (`ai/issue-228`); bounded review run 49495620052 performed two independent reviews and two bounded revisions, then escalated to a human for unmet criterion `AC-eb2174403b49` (hosted lifecycle evidence) with no automatic merge. Then #263 -> PR #264 was automatically merged as `d552d89` by the trusted gate. Scheduler admission, dispatch and autonomous merge are proven; multi-issue scheduler-driven sequencing is unproven | PARTIAL |

## Required owner setup / external dependencies

- `APP_ID` and `APP_PRIVATE_KEY` secrets plus the publication App installed on
  this repository (AI branches and pull requests cannot be created without it).
- `CENTRAL_MAINTENANCE_ENABLED` repository variable to enable scheduled
  scheduling.
- After hosted validation: a `known-good/*` tag ruleset and the
  `CENTRAL_KNOWN_GOOD_SHA` repository variable.
- `auto_merge` stays false until the hosted trust and release gates are proven.

No criterion above is upgraded on the strength of local tests alone.

## Native auto-merge migration programme (2026-12-17)

Stages 1-5 of #356 were delivered and closed (#358 #359 #360 #361 #362), and their
hosted operational criteria are tracked separately rather than being declared
complete: #341 #371 #375 #377 #379 #404 #406. Stage 6 (#363) requires the owner's
`ACK-B`/`ACK-C` cutover acknowledgements on #357.

The advisory `central-ai/ai-policy` shadow context is now published hosted on
pull-request heads (verified on #304's head) after its publisher was wired behind
an opt-in; it is not a required check.

## Project intelligence hosted proof (#562)

This section records hosted evidence for the project-intelligence capability
from #251, wired in #562. It is not a #237 acceptance criterion.

Hosted runs in `r0w4n/Rudiment` (the first registered consumer, caller PR
[#512](https://github.com/r0w4n/Rudiment/pull/512)):

| Run | Evidence |
| --- | --- |
| [50628406633](https://github.com/r0w4n/Rudiment/actions/runs/50628406633) | First real invocation. `prepare` reserved the run and staged the assessment, then failed writing the multi-line matrix to `GITHUB_OUTPUT`; fixed in Central #568. |
| [50631487626](https://github.com/r0w4n/Rudiment/actions/runs/50631487626) | Read-only analysis completed in 6m9s and uploaded a valid evidence-backed P1 assessment. Trusted publication looked for the wrong artifact path and recorded `assessment was not produced`; fixed in Central #571. |
| [50632945228](https://github.com/r0w4n/Rudiment/actions/runs/50632945228) | Read-only analysis completed in 4m23s. Publication still missed the assessment because uploading the key directory as the artifact root strips it from the artifact's internal path; fixed in Central #572. |
| [50633930306](https://github.com/r0w4n/Rudiment/actions/runs/50633930306) | **Hosted proof:** `prepare`, read-only analysis (7m1s) and trusted publication all succeeded. Publication recorded a clean **no-op** with no proposal issue; the closed-issue event had no issue content in the pinned checkout, and the documentation drift found is already tracked by Rudiment #462. |

Durable invocation state in Rudiment
[#518](https://github.com/r0w4n/Rudiment/issues/518) records the three failed
harness attempts followed by the no-op, demonstrating cross-invocation state,
bounded attempts and terminal replay protection. No proposal issue was created
in the final run, so no `ai-task` label or delivery worker was involved. The
safe-trigger follow-up is Rudiment
[#519](https://github.com/r0w4n/Rudiment/pull/519) (merged), which removed the
`pull_request` wake-up because a same-repository PR runs the caller file from
the PR ref while it holds the model secret and an issue-write token.

Residual: this proof is a no-op run. A hosted published-proposal run remains
useful evidence but is not claimed here; the deterministic proposal,
deduplication, budget and malformed-input paths are covered by
`tests/test_intelligence_host.py` and
`tests/test_central_maintenance_intelligence.py`.


## Canary evidence for #626 and #522 slice 2 (2026-12-24)

Hosted validation on `r0w4n/central-integration` at Central main
`684bc872ccf886a4c2f7da568a4a5bcd6ad828c7` (includes #658 `actions: read` and
#659 `reconcile-and-recover.yml`; #522 accepted architecture recorded in
`docs/consumer-footprint.md` via #668):

| Artifact | Evidence |
| --- | --- |
| central-integration [#90](https://github.com/r0w4n/central-integration/pull/90) (`944eef7d`) | Consistent re-pin of every cross-repository reusable call and README candidate line to `684bc87`; added `admission_comment_id` dispatch field; compatibility checker OK for 9 workflows; all controlled and required checks green. |
| central-integration [#91](https://github.com/r0w4n/central-integration/pull/91) (`c79c5d73`) | Canary caller migrated to `reconcile-and-recover.yml` (the stale removed native auto-merge input dropped; nested `issues: write` grant aligned); compatibility checker OK. |
| [Run 51568041937](https://github.com/r0w4n/central-integration/actions/runs/51568041937) | `reconcile_and_recover / reconcile` (nested `reconcile-review.yml@684bc87`) and `reconcile_and_recover / recover` (nested `delivery-watchdog-recovery.yml@684bc87`) both succeeded; logs show `Uses: ...@684bc872...`, `CENTRAL_SHA: 684bc872...`, and a passing `test "$(git -C automation rev-parse HEAD)" = "$CENTRAL_SHA"` step. |
| Scratch drill PR [central-integration #93](https://github.com/r0w4n/central-integration/pull/93) (closed, branch deleted) | Native rerun of required `Integration tests` job created attempt 2 ([159381073776](https://github.com/r0w4n/central-integration/actions/runs/51568470299/job/159381073776) `run_attempt: 1` → [159381517244](https://github.com/r0w4n/central-integration/actions/runs/51568470299/job/159381517244) `run_attempt: 2`); real `reopened` eligibility wake [51568716121](https://github.com/r0w4n/central-integration/actions/runs/51568716121) succeeded with `actions: read` declared. Full decision reasoning is recorded in Central #626's close-out comment. |

This is canary evidence only: installed Rudiment and drum-converter callers
have **not** yet migrated to `reconcile-and-recover.yml`. Those coordinated
consumer releases remain separate tracked work in
`docs/consumer-footprint.md` ("Outstanding consumer migrations").
