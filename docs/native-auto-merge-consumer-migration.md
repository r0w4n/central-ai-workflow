# Native auto-merge consumer migration (Stage 10, #368)

Per-consumer migration runbook and settings verification checklist for the
native auto-merge pivot (#356, Stage 10/#368). The human gates are on #357.

## Stage 10 status (2026-12-18 21:10 UTC)

| Step | Status |
| --- | --- |
| Rudiment policy publisher caller and hosted proof | **Done.** Caller #471 merged; hosted proof run 50384229662 published the trusted context on the exact heads; ruleset 28836605 now requires source-pinned `central-ai/ai-policy` (owner change, 2026-12-18). |
| drum-converter settings/publisher/proof | Publisher caller #135 merged and the context is published (run 50386397568). Settings verified. The `Protect main` ruleset does not require `central-ai/ai-policy` yet: **owner-only step pending**. |
| Issue close/re-scope batch | #324/#245 closed with #356 rationale; #237/#246/#371 re-scoped; #243/#369/#421 closed; #419 remains open for native controls. |
| Three-concurrent armed drill | Not started. No consumer cutover variable is created (#484). |
| Final verification table | This document, updated with the current live evidence. Drill rows remain pending. |

This document is documentation and verification only: it changes no
repository setting, ruleset, variable, secret or workflow. Only the repository
owner (an administrator) makes those changes; an agent may read the live state
and report it.

## Authorisation and rollout order

The authorisation is ACK-E on #357, [comment
7847663124](https://github.com/r0w4n/central-ai-workflow/issues/357#issuecomment-7847663124),
authored by `r0w4n` on 2026-12-18:

> ACK-E: downstream rollout and cap lift approved
> Repositories: r0w4n/central-ai-workflow, r0w4n/Rudiment, r0w4n/drum-converter (Rudiment first for verification and hosted proof)
> Admission cap: remains 2 concurrent for now; lift gradually later by owner decision. Unlimited does not return.
> Downstream settings per repository to be verified before arming native auto-merge there.

- **Rollout order:** `r0w4n/Rudiment` first (verification and hosted proof),
  then `r0w4n/drum-converter`, then re-verify `r0w4n/central-ai-workflow`.
- **Admission cap:** verified `CENTRAL_MAX_CONCURRENT_ADMISSIONS=2` in
  `r0w4n/central-ai-workflow`. ACK-E keeps it at 2; no lift is part of this
  document.
- **Merge mechanism:** native auto-merge is the only delivery mechanism. Per
  the owner decision of 2026-12-18 (#484), consumers create **no cutover
  variables**: do not set `NATIVE_AUTO_MERGE_ENABLED` or
  `DIRECT_MERGE_EXECUTOR_DISABLED`, and never gate work or a proof on them. The
  direct merge executor is retired and both variables are being removed from
  code, workflows, examples and docs. A downstream proof run must have neither
  variable present. Central's own repository still carries transitional values
  until #484 lands; that is not a consumer template.

## Non-negotiable sequencing

1. Verify the repository settings below **before** arming anything.
2. Verify the AI-policy publisher **before** making `central-ai/ai-policy`
   required. With no publisher, every pull request blocks on a context that
   never appears.
3. Prove the arming and disarming path on a scratch pull request before
   enabling the armer in a repository.
4. Never have two automatic merge mechanisms active for one repository.
5. Never remove a required context while any auto-merge request is armed.
6. Record exact head/base SHAs and run IDs. A green workflow alone is not proof.

## Verified per-repository state (2026-12-18)

Read live with `gh api` as the repository owner. No setting was changed.

| Repository | Visibility | `allow_auto_merge` | `allow_squash_merge` | `delete_branch_on_merge` | Cutover variables present |
| --- | --- | --- | --- | --- | --- |
| `r0w4n/central-ai-workflow` | public | true | true | true | transitional values until #484 lands |
| `r0w4n/Rudiment` | public | true | true | true | none (correct: consumers create none) |
| `r0w4n/drum-converter` | public | true | true | true | none (correct: consumers create none) |

| Repository | Active main ruleset | Strict required checks | Bypass actors | Required contexts | `central-ai/ai-policy` required |
| --- | --- | --- | --- | --- | --- |
| `r0w4n/central-ai-workflow` | `28865777` Protect main - central workflow | false | none | `review-policy` (integration 15368), `OpenCode AI task security regression tests`, `central-ai/ai-policy` (integration 15368) | **yes** |
| `r0w4n/Rudiment` | `28836605` Protect main - automated delivery | false | none | `Code quality, unit tests, and build`, `Browser correctness and accessibility`, `fast`, `CodeQL (javascript-typescript)`, `CodeQL (rust)`, `central-ai/ai-policy` (integration 15368) | **yes** (owner, 2026-12-18) |
| `r0w4n/drum-converter` | `29421973` Protect main | false | none | `CI` (integration 15368), `Benchmark QA` (integration 15368), `central-ai/engineering-review` (integration 15368) | **no: owner-only step pending** |

All three rulesets are `active`, target branch rules for `refs/heads/main`, and
have an empty `bypass_actors` list. `GET /repos/{repo}/branches/main/protection`
returns 404 for all three: there is no classic branch protection, the rulesets
are the only protection.

Notes:

- All three repositories are **public** today. Auto-merge is available on
  public repositories on the Free plan; private repositories need
  Pro/Team/Enterprise. Rulesets are not available on every plan or visibility;
  where they are unavailable, use classic branch protection with equivalent
  settings and verify it through the API. Re-check plan and visibility per
  repository before rollout.
- `r0w4n/drum-converter`'s ruleset currently allows squash, merge and rebase.
  The native request uses `SQUASH`, which is allowed. Squash-only is
  recommended hardening for the owner; it is not changed here.
- The non-policy contexts above are recorded as GitHub returns them. This
  document does not re-pin them.
- Central's required `central-ai/ai-policy` context is pinned to GitHub Actions
  integration `15368`. `r0w4n/Rudiment` now requires the same source-pinned
  context (owner change, 2026-12-18) and has the event-driven `ai-policy.yml`
  caller installed (#471). `r0w4n/drum-converter` has the same caller (#135,
  merged 2026-12-18) and publishes the context, but its `Protect main` ruleset
  does not require it yet. Adding it there is the remaining owner-only step.
- In both consumers the non-policy contexts are recorded as GitHub returns
  them; Rudiment's are currently unpinned (`integration_id` absent), unlike
  drum-converter's. Pinning them is an owner ruleset decision, not an agent
  change.

Read the same state again with:

```sh
REPO=r0w4n/Rudiment
gh api "repos/$REPO" --jq '{visibility,allow_auto_merge,allow_squash_merge,allow_merge_commit,allow_rebase_merge,delete_branch_on_merge}'
gh api "repos/$REPO/rulesets" --jq '.[] | "\(.id) \(.name) target=\(.target) enforcement=\(.enforcement)"'
gh api "repos/$REPO/rulesets/<id>" --jq '{bypass_actors, rules}'
gh api "repos/$REPO/branches/main/protection"        # 404 = rulesets only
gh api "repos/$REPO/actions/variables" --jq '.variables[] | "\(.name)=\(.value)"'
```

## Per-repository settings verification checklist

Repeat this section for each repository before arming native auto-merge. For
today's verified values see the tables above.

### 1. Plan and visibility

- [ ] Record visibility and plan.
- [ ] Confirm auto-merge is available (public: Free; private: Pro/Team/Enterprise).
- [ ] Confirm rulesets are available; otherwise use equivalent classic branch
      protection and verify the required contexts and bypass list through the
      API.

### 2. Merge capability settings

- [ ] **Allow auto-merge** is ON.
- [ ] **Allow squash merging** is ON (squash-only preferred).
- [ ] **Automatically delete head branches** is ON.

These are repository settings, not workflow YAML. The armer requests a
`SQUASH` merge, so the ruleset's allowed merge methods must include squash.

### 3. Loose required checks (strict freshness off)

- [ ] The main ruleset has `strict_required_status_checks_policy: false`.

Rationale: strict freshness requires every pull request to be current with its
base before merging. Once a request is armed, a base advance can block or churn
it and force repeated branch updates and reviews. The owner approved loosening
per repository in ACK-D after #365, and #366 removed strict base freshness from
the merge gate. Required contexts still apply to the exact merged snapshot,
the armer revalidates the exact head and base, and branch synchronisation keeps
AI branches current. This is an owner-approved exception for native
auto-merge consumers: the generic onboarding template
(`examples/main-ruleset.template.json`) remains strict, so do not loosen a new
consumer without the equivalent owner decision.

### 4. No ruleset bypass actors

- [ ] `bypass_actors` is empty (or contains no App, team or user that delivers
      AI pull requests).

A bypass actor can merge without the required checks and would defeat the
source pin and the armer's revalidation. The publication App must not be given
a bypass.

### 5. App installation and branch-protection ownership

- [ ] The publication App (`central-ai-publisher[bot]`) is installed on the
      repository and has access to it.
- [ ] Its repository permissions include **Contents: read and write**,
      **Pull requests: read and write**, **Issues: read and write** (closure
      fallback) and **Actions: read and write** (dispatch). Native arming is a
      repository write: a pull-requests-only token is refused with *Resource
      not accessible by integration*.
- [ ] The installation is not suspended and the owner has approved any pending
      permission update.
- [ ] The repository owner administers the ruleset/branch protection and will
      make the change. An agent must never edit protection.

Observed App activity: App-authored AI pull requests exist in
`r0w4n/Rudiment` and `r0w4n/drum-converter` (author `central-ai-publisher[bot]`),
so the App is installed there. Installation permission details are only
readable with App credentials: `GET /repos/{owner}/{repo}/installation` returns
401 with a user token. The owner verifies them in the App settings.

### 6. AI-policy publisher verified before it becomes required

- [ ] Install the publisher and let it run in shadow: copy
      [`examples/ai-policy.yml`](../examples/ai-policy.yml) to
      `.github/workflows/ai-policy.yml` (or enable
      `publish_ai_policy_shadow: true` from an event caller and keep
      reconciliation as the missed-event sweep).
- [ ] Set the consumer's `required_checks` and `workflow_run.workflows` names
      in that caller.
- [ ] On an ordinary owner pull request, observe `central-ai/ai-policy`
      `success` with an explicit not-applicable reason.
- [ ] On an AI pull request, observe `pending` while evidence is incomplete
      and then `success` or `failure` on the exact head.
- [ ] Record the observed status creator (expected `github-actions[bot]` for
      the Actions-token publisher), the check/status integration ID and the
      publishing workflow path for an exact head SHA.
- [ ] Attempt a same-name status from an unrelated workflow; confirm it does
      not become trusted evidence.

**Only after that**, in one owner change:

- [ ] Add `central-ai/ai-policy` to the ruleset's required contexts, pinned to
      the verified creator integration.
- [ ] Update the consumer's required-check source (`AI_REQUIRED_CHECKS` and/or
      caller fallbacks) in the same change. `scripts/consumer-config/check.py`
      compares declared required checks with native protection as exact sets
      and reports a divergence otherwise.

Never add the context first. A required context with no publisher blocks every
pull request, ordinary ones included.

### 7. AI-policy source pin

- [ ] The required context is source-pinned in the ruleset (integration ID),
      not merely matched by name.
- [ ] The pinned integration is the one observed publishing the trusted result.

Central pins to GitHub Actions integration `15368` because its publisher runs
with the Actions token. A required status check is pinned by integration, not
by workflow file: any workflow in the same repository with `statuses: write`
could publish the same context name. The publisher's own creator check
(`AI_POLICY_STATUS_CREATOR`, default `github-actions[bot]`) is defence in
depth, not a substitute for the pin. A stricter per-App pin requires the
publisher to publish with an App token; that is not part of this migration.

### 8. No cutover variables; one merge mechanism

- [ ] Confirm neither `NATIVE_AUTO_MERGE_ENABLED` nor
      `DIRECT_MERGE_EXECUTOR_DISABLED` exists in the consumer
      (`gh variable list`). Consumers create no cutover variables (#484).
- [ ] No workflow switch is required: installing the reconciliation caller is
      the opt-in (#495). Do not create either variable to make a proof run; a
      proof with either variable present is invalid and must be rerun with
      neither.
- [ ] Arming and disarm are governed by the frozen claim, exact-head
      `central-ai/ai-policy`, bounded review, holds/manual acceptance/
      escalation and the exact head.
- [ ] Native auto-merge is the only automatic merge mechanism. A hold, manual
      acceptance or draft conversion disarms any armed request before handover;
      never enable a second mechanism.

## Proving the native auto-merge arming path before enabling it

### Phase 0: inventory

```sh
REPO=r0w4n/Rudiment
gh pr list --repo "$REPO" --state open --json number,autoMergeRequest
```

Record every request already armed; never assume the baseline is empty. On
2026-12-18 Central had one owner-enabled `SQUASH` request (#483) and both
downstream repositories had none. Re-read immediately before any window.

### Phase 1: repository capability on a scratch pull request

This proves GitHub and the repository settings, not the Central armer. Use a
scratch PR in the same repository with a deliberately pending required check;
GitHub refuses to enable auto-merge on an already-clean pull request
(*Pull request is in clean status*).

```sh
gh pr view <n> --repo "$REPO" --json isDraft,headRefOid,baseRefOid,mergeStateStatus,autoMergeRequest
gh pr merge <n> --repo "$REPO" --auto --squash
gh pr view <n> --repo "$REPO" --json autoMergeRequest
# expected: mergeMethod SQUASH, headRefOid still the recorded head
gh pr merge <n> --repo "$REPO" --disable-auto
# expected: autoMergeRequest is null
```

Keep the required check pending and confirm no merge occurred. Then close the
scratch PR and delete its branch. Record the exact head, base and timestamps.

### Phase 2: Central armer on an eligible AI pull request

Owner-executed, canary repository first. No cutover variable is created
(#484):

1. Confirm the Phase 0 inventory and that neither `NATIVE_AUTO_MERGE_ENABLED`
   nor `DIRECT_MERGE_EXECUTOR_DISABLED` exists in the repository. No workflow
   switch is required: installing the reconciliation caller is the opt-in
   (#495).
2. Let reconciliation perform the arming pass for an eligible reviewed AI pull
   request (current claim, policy not failed, no hold, exact head and base).
3. Confirm the durable `central-ai-auto-merge-armed` record comment binds the
   exact head, base, policy, review decision and claim, and that
   `autoMergeRequest` on the PR matches that head.
4. Apply `ai-no-merge` (or convert the PR to draft) and confirm the trusted
   invalidation pass disarms the request and no merge occurs.
5. Release the hold and allow one real merge. Verify on GitHub's timeline:
   one merged event, one squash merge commit, head branch deleted, linked issue
   closed once.

If the running Central revision still reads the transitional flags (#484 not
yet landed), record that as a dependency and do not manufacture the proof by
creating them.

A pending `central-ai/ai-policy` check must keep the native path waiting; an
already-clean reviewed PR goes through bounded clean completion instead
(`central-ai-bounded-completion` reservation first). The full scenario
catalogue, including arm-while-pending, invalidation races and the rollback
drill, is in [native-auto-merge-stage-5.md](native-auto-merge-stage-5.md).

### Evidence record

Fill this in per repository with exact SHAs and run IDs. Use the status
vocabulary from [integration-testing.md](integration-testing.md); do not mark a
row passed without hosted evidence.

| Repository | Settings verified | Publisher verified | Scratch arm/disarm | Armer armed record | Hold disarmed | First native merge | Rollback drill |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `r0w4n/Rudiment` | 2026-12-18 (read-only); required context pinned 15368 | 2026-12-18: sweep run 50384229662; exact heads #352 `e93b79f`, #446 `c2f51d4`, #466 `de9d972`; creator `github-actions[bot]`, integration 15368 | not-run | not-run | not-run | not-run | not-run |
| `r0w4n/drum-converter` | 2026-12-18 (read-only); required context owner step pending | 2026-12-18: run 50386397568; exact head #133 `46c395e`; creator `github-actions[bot]`, integration 15368 | not-run | not-run | not-run | not-run | not-run |
| `r0w4n/central-ai-workflow` | 2026-12-18 (read-only); `central-ai/ai-policy` pinned 15368 | publisher installed; pin 15368 (hosted source proof recorded in [ai-policy-check.md](ai-policy-check.md)) | not-recorded here | not-recorded here | not-recorded here | not-recorded here | not-recorded here |

## Rollback

Order is mandatory:

1. Inventory and disarm every pending request
   (`gh pr merge <n> --disable-auto`, or the armer's disarm path). Verify a zero
   inventory.
2. Owner rollback in Central: disable the armer before restoring any previous
   merge mechanism. The transitional `NATIVE_AUTO_MERGE_ENABLED` and
   `DIRECT_MERGE_EXECUTOR_DISABLED` flags exist only in Central until #484
   lands; consumers must not create them.
3. Only after step 1, restore a previous merge mechanism if the owner decides
   to roll back.
4. Only then adjust the ruleset or required contexts.

Never remove the AI-policy required context while requests depend on it: an
unpublished required context strands every armed request exactly like the
defect it was meant to prevent. If the publisher is failing, fix or roll back
the publisher rather than deleting the context first.

## Open items

- **Owner-only step:** add `central-ai/ai-policy` as a required status check,
  source-pinned to integration `15368`, in drum-converter's `Protect main`
  ruleset: https://github.com/r0w4n/drum-converter/settings/rules. Rudiment's
  equivalent change is done.
- No downstream repository has proven the native arming path; no hosted native
  merge is recorded there. The three-concurrent armed drill is not started.
- Consumers create no cutover variables (#484). The transitional flag reads in
  the running Central revision are a dependency to record, never a reason to
  create a variable.
- App installation permissions are owner-verified only; the API refuses user
  tokens.
- The admission cap remains 2 (`CENTRAL_MAX_CONCURRENT_ADMISSIONS=2`); lifting
  it is a later owner decision after watchdog precision is maintained.
