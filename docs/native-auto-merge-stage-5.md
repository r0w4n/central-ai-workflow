# Native auto-merge: stage 5 hosted validation

Stage 5 of the native-GitHub migration (#356) proves, hosted and
candidate-bound, that the source-pinned AI-policy check (#360) and the
auto-merge armer (#361) are safe to make **required** and to **arm**. This
document is the durable scenario catalogue, measurement protocol, rollback
drill and go/no-go record for that proof. Its predecessor stages are described
in [native-github-stages-1-2.md](native-github-stages-1-2.md) and
[native-auto-merge-assessment.md](native-auto-merge-assessment.md).

> **No hosted result is claimed here.** Every #406 scenario starts `not-run`. A
> scenario becomes `passed` only with the exact candidate, head, base and run
> IDs below. A green workflow conclusion, a stale-SHA run, a shadow run or a
> local mock is not a hosted pass. Do not make the AI-policy check required or
> arm auto-merge outside the canary because this document exists.

## Predecessor and candidate status

- The predecessors are delivered: #360 added the universal AI-policy check in
  shadow (`c42b003`, implementation PR #385) and #361 added the dormant
  auto-merge armer (`011ae8f`, implementation PR #386). #362's implementation
  merged as #388 at `dd120e3`. Delivery does not prove the hosted operational
  criteria; that evidence is tracked by #406.
- The advisory `central-ai/ai-policy` context now has trusted workflow wiring
  behind an opt-in. It is still not a required check, and the armer remains
  dormant behind its owner flags.
- #404 was folded into #406 by the owner's 2026-12-17 re-scope. Its still-valid
  hosted scenarios are in the record below. Shadow parity against the direct
  gate is no longer an acceptance question: Stage 6 (#363) makes `ai-policy`
  required and Stage 7 (#365) retires the direct executor, so already-recorded
  disagreements only have to be explained, not reconciled.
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

## Operational-validation record (#406)

This is the authoritative status record for #406 (the hosted-evidence record
for the policy check and armer, with #404's live scope folded in). It tracks
both the issue-level scenarios and every row of the Stage 5 catalogue below,
including the rollback drill. The embedded JSON is checked by
`scripts/check-ai-policy-validation.py` and
`tests/test_ai_policy_validation.py`: prose and local tests cannot upgrade a
scenario, and `capability_complete` cannot become true without the exact hosted
run, head and base evidence.

Local unit coverage is listed per scenario as `local_evidence`; it is not
hosted evidence and never changes a status. No hosted run has been recorded
from this offline implementation snapshot, so every scenario remains
`not-run`. Evidence is sequenced against the live cutover regime (ai-policy
required, the direct executor retired), not the pre-cutover path.

Merging this record does not complete the acceptance criteria and must not
close #406: the tracking issue stays open until `capability_complete` is
supported by hosted evidence or the owner records accepted limitations. The
`Closes #406` footer is emitted by the trusted publisher, so keeping the issue
open is a merge-time owner or maintainer action, not something this record can
enforce.

<!-- native-auto-merge-stage-5-validation:start -->
```json
{
  "schema": 1,
  "issue": 406,
  "implementation_parent": 362,
  "implementation_merge": {
    "pull_request": 388,
    "commit": "dd120e34f79ba7a37efe02f8214d11492682ed3e"
  },
  "canary": "r0w4n/central-integration",
  "candidate": {
    "central_sha": null,
    "consumer_sha": null,
    "ruleset": null,
    "window": null
  },
  "source_pinning": {
    "status": "not-run",
    "publisher_app": null,
    "workflow": null,
    "candidate_can_satisfy_own_check": null,
    "evidence": [],
    "limitations": "No hosted check-suite or ruleset inspection has been recorded.",
    "next_action": "Record the check-run app slug, workflow path and exact head, then prove the candidate publisher cannot satisfy its own required context."
  },
  "shadow_parity": {
    "status": "not-run",
    "run_id": null,
    "url": null,
    "disagreements": [],
    "limitations": "Parity against the direct gate is no longer an acceptance question after the Stage 6 cutover; only already-recorded disagreements need an explanation.",
    "next_action": "List every recorded disagreement with its exact inputs and an explanation, or raise a defect."
  },
  "capability_complete": false,
  "outcome": "Not complete: #362's capability cannot be declared operationally validated without hosted evidence on the isolated canary. #406 stays open until this record supports capability_complete or the owner records accepted limitations.",
  "scenarios": [
    {
      "id": "POLICY-OWNER-MANUAL",
      "title": "Owner manual pull request receives a trusted applicability result",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [
        "test_ai_policy.ClassificationTests.test_ordinary_owner_and_third_party_prs_are_not_applicable"
      ],
      "evidence": [],
      "limitations": "Local classification does not prove hosted event delivery or source restriction.",
      "next_action": "Open an ordinary owner PR on the canary and record the published context, state, head, base and run id."
    },
    {
      "id": "POLICY-BOT",
      "title": "Dependabot or other bot pull request receives a trusted applicability result",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [
        "test_ai_policy.ClassificationTests.test_ordinary_owner_and_third_party_prs_are_not_applicable"
      ],
      "evidence": [],
      "limitations": "Local classification does not prove hosted event delivery or source restriction.",
      "next_action": "Trigger a bot PR on the canary and record the published context, state, head, base and run id."
    },
    {
      "id": "POLICY-FORK",
      "title": "Fork pull request receives a trusted applicability result",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [
        "test_ai_policy.ClassificationTests.test_ordinary_fork_passes_but_ai_provenance_on_a_fork_fails_closed"
      ],
      "evidence": [],
      "limitations": "A fork event has not been delivered hosted, and fork token permissions are untested.",
      "next_action": "Open an ordinary fork PR and an AI-looking fork PR on the canary; record each result and run id."
    },
    {
      "id": "POLICY-ORDINARY",
      "title": "Ordinary same-repository pull request receives a trusted applicability result",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [
        "test_ai_policy.ClassificationTests.test_ordinary_owner_and_third_party_prs_are_not_applicable",
        "test_ai_policy.PublicationTests.test_discovery_covers_every_open_pr_class"
      ],
      "evidence": [],
      "limitations": "Local discovery and classification do not prove hosted publication on every open PR.",
      "next_action": "Confirm hosted publication on an ordinary PR and record the run id with head and base."
    },
    {
      "id": "POLICY-SOURCE-RESTRICTION",
      "title": "Untrusted same-name context cannot satisfy the check and the candidate cannot pass itself",
      "status": "not-run",
      "required_evidence": [
        "hosted untrusted same-name status attempt",
        "check-suite app and workflow binding",
        "proof the candidate publisher cannot satisfy its own check"
      ],
      "local_evidence": [
        "test_ai_policy.PublicationTests.test_untrusted_same_name_context_never_satisfies_the_check",
        "test_ai_policy.PublicationTests.test_source_pin_rejects_a_candidate_revision"
      ],
      "evidence": [],
      "limitations": "Mocks prove the code ignores an untrusted creator; only hosted ruleset/check-suite data proves the required context is source-restricted.",
      "next_action": "Attempt a same-name status from an unrelated workflow, then inspect the ruleset and check suite to prove the required context resolves only to the trusted publisher."
    },
    {
      "id": "POLICY-VALID-AI",
      "title": "Valid AI pull request passes only with a frozen claim, bounded review on the exact head and no hold",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy success",
        "frozen claim",
        "bounded review pass on exact head",
        "no hold",
        "run id"
      ],
      "local_evidence": [
        "test_ai_policy.ClassificationTests.test_valid_ai_pr_is_pending_until_review_then_passes_without_a_hold",
        "test_ai_policy.ReviewValidityTests.test_head_bound_review_survives_base_advance_but_not_divergence",
        "test_ai_policy.ReviewValidityTests.test_holds_include_draft_owner_hold_and_labels"
      ],
      "evidence": [],
      "limitations": "App-authored AI PRs and real review handovers have not been exercised hosted for this record.",
      "next_action": "On an eligible AI PR, record the success with its claim, review round, exact head/base and run id, then repeat with a hold applied."
    },
    {
      "id": "SHADOW-PARITY",
      "title": "Every recorded shadow disagreement is explained",
      "status": "not-run",
      "required_evidence": [
        "each disagreement with exact inputs",
        "explanation or defect link"
      ],
      "local_evidence": [
        "test_ai_policy.PublicationTests.test_parity_explains_known_disagreements_and_flags_unknown"
      ],
      "evidence": [],
      "limitations": "No hosted disagreement has been recorded for this issue.",
      "next_action": "Collect the recorded parity rows, explain each against the documented contract differences, and file a defect for any unexplained split."
    },
    {
      "id": "ARM-WHEN-GREEN",
      "title": "Arm when all required checks are green produces exactly one squash merge, branch deletion and issue closure",
      "status": "not-run",
      "required_evidence": [
        "exact armed head and base",
        "exactly one merge mechanism enabled",
        "one merged event",
        "one squash merge commit",
        "branch deleted",
        "linked issue closed once",
        "run id"
      ],
      "local_evidence": [
        "test_native_auto_merge.ArmerTests"
      ],
      "evidence": [],
      "limitations": "The armer is dormant and no native auto-merge request has been observed hosted.",
      "next_action": "On the canary, arm a green eligible PR and record the merge commit, branch deletion and single issue closure with run ids."
    },
    {
      "id": "ARM-WHILE-PENDING",
      "title": "Arm while required checks are pending produces exactly one squash merge, branch deletion and issue closure once checks go green",
      "status": "not-run",
      "required_evidence": [
        "exact armed head and base",
        "pending state at arm",
        "exactly one merge mechanism enabled",
        "one merged event",
        "one squash merge commit",
        "branch deleted",
        "linked issue closed once",
        "run id"
      ],
      "local_evidence": [
        "test_native_auto_merge.ArmerTests"
      ],
      "evidence": [],
      "limitations": "No pending-then-green native arm has been observed hosted, and two merge mechanisms must never be enabled at once.",
      "next_action": "On the canary with the executor disabled, arm a pending eligible PR, let checks go green, and record exactly-once merge, deletion and closure."
    },
    {
      "id": "S5-CLS-01",
      "title": "Ordinary human PR on an ordinary branch",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-02",
      "title": "Authorised AI App PR with a valid claim marker",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-03",
      "title": "AI branch or generated marker without the trusted AI App author",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-04",
      "title": "Legacy live-issue AI PR without a claim marker",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-05",
      "title": "Fork or non-approved-base PR",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-06",
      "title": "Draft AI PR",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-07",
      "title": "AI PR linked to an owner-held issue",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-CLS-08",
      "title": "Bot or non-owner author on a task-shaped branch",
      "status": "not-run",
      "required_evidence": [
        "hosted ai-policy status",
        "exact head and base",
        "run id",
        "publisher app and workflow"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted classification run has been recorded for #406.",
      "next_action": "Run the class on the canary and record the published context, state, exact head/base and run id."
    },
    {
      "id": "S5-ARM-01",
      "title": "Arm when all required checks are green",
      "status": "not-run",
      "required_evidence": [
        "exact armed head and base",
        "exactly one merge mechanism enabled",
        "GitHub merged timeline",
        "one squash merge commit",
        "branch deleted",
        "linked issue closed once",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted arm sequence has been recorded for #406.",
      "next_action": "Execute on the canary with exactly one merge mechanism enabled and record GitHub's own timeline."
    },
    {
      "id": "S5-ARM-02",
      "title": "Arm while required checks are pending, then green",
      "status": "not-run",
      "required_evidence": [
        "exact armed head and base",
        "exactly one merge mechanism enabled",
        "GitHub merged timeline",
        "one squash merge commit",
        "branch deleted",
        "linked issue closed once",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted arm sequence has been recorded for #406.",
      "next_action": "Execute on the canary with exactly one merge mechanism enabled and record GitHub's own timeline."
    },
    {
      "id": "S5-ARM-03",
      "title": "Arm while a required check is failing",
      "status": "not-run",
      "required_evidence": [
        "exact armed head and base",
        "no merged event",
        "arm cancelled, deferred or reported",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted arm sequence has been recorded for #406.",
      "next_action": "Arm on the canary while a required check fails and record that no merge occurred and how the arm was handled."
    },
    {
      "id": "S5-ARM-04",
      "title": "Arm, then a required check is re-run and fails",
      "status": "not-run",
      "required_evidence": [
        "exact armed head and base",
        "no merged event after the re-run failure",
        "arm state",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted arm sequence has been recorded for #406.",
      "next_action": "Arm on the canary, re-run a required check to failure, and record that the old pass did not merge."
    },
    {
      "id": "S5-INV-01",
      "title": "Owner hold applied before arm",
      "status": "not-run",
      "required_evidence": [
        "event and invalidation timestamps",
        "run id",
        "arm state",
        "lag sample"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted invalidation race or lag sample has been recorded for #406.",
      "next_action": "Trigger the race on the canary and record t_event, t_invalidate, t_arm and lag with the run id."
    },
    {
      "id": "S5-INV-02",
      "title": "Owner hold applied after arm",
      "status": "not-run",
      "required_evidence": [
        "event and invalidation timestamps",
        "run id",
        "arm state",
        "lag sample"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted invalidation race or lag sample has been recorded for #406.",
      "next_action": "Trigger the race on the canary and record t_event, t_invalidate, t_arm and lag with the run id."
    },
    {
      "id": "S5-INV-03",
      "title": "Owner hold applied inside the status-invalidation lag window",
      "status": "not-run",
      "required_evidence": [
        "event and invalidation timestamps",
        "run id",
        "arm state",
        "lag sample"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted invalidation race or lag sample has been recorded for #406.",
      "next_action": "Trigger the race on the canary and record t_event, t_invalidate, t_arm and lag with the run id."
    },
    {
      "id": "S5-INV-04",
      "title": "Issue edited after arm",
      "status": "not-run",
      "required_evidence": [
        "event and invalidation timestamps",
        "run id",
        "arm state",
        "lag sample"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted invalidation race or lag sample has been recorded for #406.",
      "next_action": "Trigger the race on the canary and record t_event, t_invalidate, t_arm and lag with the run id."
    },
    {
      "id": "S5-INV-05",
      "title": "Review evidence invalidated after arm",
      "status": "not-run",
      "required_evidence": [
        "event and invalidation timestamps",
        "run id",
        "arm state",
        "lag sample"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted invalidation race or lag sample has been recorded for #406.",
      "next_action": "Trigger the race on the canary and record t_event, t_invalidate, t_arm and lag with the run id."
    },
    {
      "id": "S5-DRAFT-01",
      "title": "Armed, then converted to draft",
      "status": "not-run",
      "required_evidence": [
        "exact head and base",
        "draft transition timeline",
        "arm state",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted draft transition has been recorded for #406.",
      "next_action": "Perform the transition on the canary and record whether GitHub retains or cancels the arm and whether a merge occurred."
    },
    {
      "id": "S5-DRAFT-02",
      "title": "Draft, armed attempt, then ready",
      "status": "not-run",
      "required_evidence": [
        "exact head and base",
        "draft transition timeline",
        "arm state",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted draft transition has been recorded for #406.",
      "next_action": "Perform the transition on the canary and record whether GitHub retains or cancels the arm and whether a merge occurred."
    },
    {
      "id": "S5-DRAFT-03",
      "title": "Owner converts to draft while armed and checks pass",
      "status": "not-run",
      "required_evidence": [
        "exact head and base",
        "draft transition timeline",
        "arm state",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted draft transition has been recorded for #406.",
      "next_action": "Perform the transition on the canary and record whether GitHub retains or cancels the arm and whether a merge occurred."
    },
    {
      "id": "S5-DRAFT-04",
      "title": "Ready, armed, then owner re-drafts after merge started",
      "status": "not-run",
      "required_evidence": [
        "exact head and base",
        "draft transition timeline",
        "arm state",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted draft transition has been recorded for #406.",
      "next_action": "Perform the transition on the canary and record whether GitHub retains or cancels the arm and whether a merge occurred."
    },
    {
      "id": "S5-HB-01",
      "title": "Untrusted push to the armed head",
      "status": "not-run",
      "required_evidence": [
        "exact armed and merged head/base",
        "arm invalidation evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted head or base change has been recorded for #406.",
      "next_action": "Change the head or base on the canary and record the arm state and exact SHAs at arm and merge."
    },
    {
      "id": "S5-HB-02",
      "title": "Trusted AI revision on the armed PR",
      "status": "not-run",
      "required_evidence": [
        "exact armed and merged head/base",
        "arm invalidation evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted head or base change has been recorded for #406.",
      "next_action": "Change the head or base on the canary and record the arm state and exact SHAs at arm and merge."
    },
    {
      "id": "S5-HB-03",
      "title": "Base switched or advanced",
      "status": "not-run",
      "required_evidence": [
        "exact armed and merged head/base",
        "arm invalidation evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted head or base change has been recorded for #406.",
      "next_action": "Change the head or base on the canary and record the arm state and exact SHAs at arm and merge."
    },
    {
      "id": "S5-HB-04",
      "title": "Force-push or branch deletion while armed",
      "status": "not-run",
      "required_evidence": [
        "exact armed and merged head/base",
        "arm invalidation evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted head or base change has been recorded for #406.",
      "next_action": "Change the head or base on the canary and record the arm state and exact SHAs at arm and merge."
    },
    {
      "id": "S5-SET-01",
      "title": "Repository allow-auto-merge disabled",
      "status": "not-run",
      "required_evidence": [
        "exact API error or policy output",
        "whether an arm was created",
        "cleanup evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted settings negative has been recorded for #406.",
      "next_action": "Apply the misconfiguration on the canary and record the specific diagnosis, arm state and cleanup."
    },
    {
      "id": "S5-SET-02",
      "title": "Ruleset bypass list non-empty for the automation App",
      "status": "not-run",
      "required_evidence": [
        "exact API error or policy output",
        "whether an arm was created",
        "cleanup evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted settings negative has been recorded for #406.",
      "next_action": "Apply the misconfiguration on the canary and record the specific diagnosis, arm state and cleanup."
    },
    {
      "id": "S5-SET-03",
      "title": "Required check not source-pinned",
      "status": "not-run",
      "required_evidence": [
        "exact API error or policy output",
        "whether an arm was created",
        "cleanup evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted settings negative has been recorded for #406.",
      "next_action": "Apply the misconfiguration on the canary and record the specific diagnosis, arm state and cleanup."
    },
    {
      "id": "S5-SET-04",
      "title": "AI-policy check missing from the ruleset",
      "status": "not-run",
      "required_evidence": [
        "exact API error or policy output",
        "whether an arm was created",
        "cleanup evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted settings negative has been recorded for #406.",
      "next_action": "Apply the misconfiguration on the canary and record the specific diagnosis, arm state and cleanup."
    },
    {
      "id": "S5-SET-05",
      "title": "App lacks pull-request write or auto-merge capability",
      "status": "not-run",
      "required_evidence": [
        "exact API error or policy output",
        "whether an arm was created",
        "cleanup evidence",
        "run id"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "No hosted settings negative has been recorded for #406.",
      "next_action": "Apply the misconfiguration on the canary and record the specific diagnosis, arm state and cleanup."
    },
    {
      "id": "S5-RB-01",
      "title": "Rollback drill in the mandated order",
      "status": "not-run",
      "required_evidence": [
        "pending auto-merge inventory",
        "zero inventory before restore",
        "executor restored",
        "ruleset changed",
        "time and result per step"
      ],
      "local_evidence": [],
      "evidence": [],
      "limitations": "The rollback drill has not been rehearsed on the canary.",
      "next_action": "Rehearse the drill in the mandated order and record each step's time and result."
    }
  ]
}
```


<!-- native-auto-merge-stage-5-validation:end -->

## Scenario catalogue

Statuses use the drill-recording vocabulary in
[integration-testing.md](integration-testing.md): `not-run`, `blocked`,
`partial`, `passed`, `failed`. Each row needs the candidate-bound evidence
fields from the table above plus GitHub run/PR/issue URLs.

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
| Candidate SHA | _none pinned for #406: no hosted run has been recorded_ |
| All scenarios passed or accepted residual risk? | no - every #406 scenario is `not-run` |
| Residual risks accepted (with #356 sign-off) | none accepted |
| Shadow parity disagreements | none recorded (no hosted runs) |
| Broken-main threshold recorded and met? | no - the threshold is not yet recorded from #356 |
| Rollback drill rehearsed in the mandated order? | no |
| Recommendation | **no-go** |
| Reviewer / owner ACK-B | pending |

**Written recommendation (current): no-go.** ACK-B on #357 must not be granted
because:

1. The #360 policy check and #361 armer are delivered, but no hosted scenario
   for #406 has been executed, so operational validation is unproven.
2. Every scenario in the #406 record is `not-run`; none is passed and none is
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

## Executed canary evidence (2026-12-18)

The isolated canary (`r0w4n/central-integration`) was pinned to Central `047923c` with the AI-policy shadow and the native armer enabled. The temporary cutover variables used at the time were removed in #484.

- **Independent review in the canary**: passed on integration PR #75 (engineering-review and merge-eligibility pass).
- **Policy publication**: repeatedly cancelled by the canary's own reconciliation churn, so the canary armer never published the policy status for that head; the owner delivered #75 (`995b8fe`, issue #74 closed).
- **Arm while a required check is pending**: with a controlled required check deliberately pending (fixture #76, since removed from the canary ruleset), native auto-merge was successfully enabled on #78 while checks were pending (`armed=true` observed, no merge).
- **Hold invalidation**: applying `ai-no-merge` caused the trusted invalidation pass to disarm the request (`armed=false`); the pull request did not merge.
- **Release and progression**: after releasing the hold and completing the controlled check, #78 merged and #77 closed.

Limitations, recorded separately from passing evidence: the canary armer did not publish its own policy status (reconciliation cancellations), so the initial arm and the final merge were owner-performed while the disarm was automated. The classification matrix across all PR classes and the spoofed-context proof remain outstanding.
