# Native GitHub lifecycle: stages 1 and 2

This historical inventory was taken from central `main` after PRs #79, #83,
#87 and #88, and Rudiment `main` after PR #290, on 11 December 2026. Stage
1–2 later shipped in central PR #89 and Rudiment PR #292. For the current
status architecture, see [the Stage 3 assessment](native-auto-merge-assessment.md).

## Baseline and resulting architecture

| Concern | Before | Stage 1–2 result |
| --- | --- | --- |
| Issue closure | PR publisher already wrote `Closes #N`; merge API also used `Closes #N`. A scoped Issues App token closed the verified issue after merge, with scheduled recovery. | Trusted publication neutralizes other closing references and enforces one canonical footer. The merge gate verifies it and gives native closure a six-second window. The verified fallback and recovery remain because a hosted App merge did not close its linked issue. |
| Merged head branches | Both repositories already set `delete_branch_on_merge=true`; there is no central deletion job. | GitHub continues to delete merged heads. Abandoned branch cleanup is unchanged. |
| Engineering review | Bounded reviewer and immutable acceptance records appeared in PR comments; Actions job checks were attached to workflow runs rather than explicitly to the reviewed PR head. | An opt-in `central-ai/engineering-review` commit status reports current independent review and mandatory acceptance. |
| Unattended merge eligibility | Trusted merge gate rechecked live policy and performed a protected squash merge. | An opt-in `central-ai/merge-eligibility` commit status initially called the same gate in read-only mode. The later Stage 3 assessment separates its AI-policy decision from GitHub mergeability. |

The central bounded workflow has 11 jobs before and 12 after. Reconciliation
has 7 before and 9 after. The three new jobs are disabled unless both consumer
callers explicitly set `publish_native_statuses: true`. They make no model
calls. Event-specific reconciliation targets only affected AI PRs; the
existing schedule repairs missed events.

The production code count is **10,262 → 10,587 lines (+325)** across the
workflow YAML and `scripts/**/*.{sh,py,js}`, excluding tests, fixtures,
examples, documentation and generated files. There are 62 production files
before and 64 after. This stage adds code because native status checks need
a trusted head-bound publisher and live policy evaluation. No issue-closure
code was removed: the hosted App result below proves it is still necessary.

## Hosted baseline

- [Rudiment PR #289](https://github.com/r0w4n/Rudiment/pull/289) was squash
  merged by `central-ai-publisher[bot]` at 21:18 UTC on 10 December 2026. Its
  description and merge commit both contained `Closes #286`. The issue's
  timeline shows it was closed by `r0w4n` at 23:07 UTC, so native closure did
  not complete before manual intervention. The fallback must stay.
- Both repository settings report `delete_branch_on_merge=true`. PR #289's
  `ai/issue-286` head ref now returns 404. The central and consumer main
  rulesets prohibit deletion, non-fast-forward updates and merge methods
  other than squash. They enforce strict required checks.
- Central's required check contexts are `review-policy` and `OpenCode AI task
  security regression tests`. Rudiment's are `Code quality, unit tests, and
  build`, `Browser correctness and accessibility`, `fast`, `CodeQL
  (javascript-typescript)` and `CodeQL (rust)`.
- The central ruleset currently requires zero approving reviews. Manual
  approval for central changes remains a release policy and must be observed
  for this PR; repository administrators can raise the native approval count
  if a separate eligible reviewer is available.

## Code, credentials and API changes

- **Removed:** no production mechanism. Branch deletion was already native;
  issue-closure fallback has no verified native equivalent for this App.
- **Retained:** `merge.py`'s closure verification, reservation and recovery;
  all protected merge, review, acceptance and incremental revalidation policy.
- **Added:** `issue_reference.py` for trusted issue closing references;
  `status.py` for head-bound status decisions; one bounded-review publisher
  job and two reconciliation jobs.
- **API:** the new jobs read the PR, issue, review and acceptance evidence,
  current base, exact-head required check runs, native merge state and existing
  commit statuses. They POST at most one changed value per status context to
  `/statuses/{head}`. The existing merge API and issue PATCH remain unchanged.
- **Credentials:** no new secret is required. The new trusted jobs grant
  `statuses: write` to the Actions token and mint the existing scoped
  publication App identity to query its real merge permissions. Neither
  credential reaches consumer setup or the read-only reviewer. Existing
  Issues App permission remains necessary for the closure fallback.

## Release and rollback

1. Review and manually approve the central feature PR. Validate its test
   jobs and immutable `job.workflow_sha`; do not auto-merge central changes.
2. Merge the central PR, then review and merge the dependent Rudiment caller
   PR. Its only changes are `statuses: write`, opt-in and metadata event
   routing. Consumers pinned to immutable SHAs must update both callers to
   the same reviewed central release SHA. Consumers that omit the opt-in keep
   the old permissions and behavior.
3. On a new isolated or controlled AI PR, verify both status contexts on its
   exact head, their GitHub Actions source, same-head invalidation on labels,
   requirements and human vetoes, and no extra AI runs. Inspect the issue
   timeline and branch ref after an actual App squash merge. Local mocks and
   the PR test jobs do not prove hosted event delivery or status publication.
4. To roll back the status stage, revert the Rudiment caller PR or set both
   `publish_native_statuses` inputs to false and remove its added event routes
   and `statuses: write` grants. If the central change must be rolled back,
   revert the central PR and pin consumers to the preceding reviewed SHA.
   Keep the closure fallback and branch-deletion setting during rollback.

Native auto-merge remains a later stage. Before making either new status
required in a ruleset, validate hosted source restriction, asynchronous
invalidation and interaction with GitHub mergeability. The trusted merge gate
must stay authoritative until that migration is proven. A native status can
briefly show its previous value between a mutable GitHub event and the
reconciliation run; the gate's live recheck prevents it from authorizing a
merge on that stale value.

## Hosted status trial and feedback recovery

After the Rudiment caller opt-in was merged in PR #292, held issue #293 created
draft PR #294. Its exact-head CI and independent review passed. The engineering
status became `success`, but the delivery status remained `pending` with
"GitHub mergeability is not clean": GitHub reported `mergeable=MERGEABLE` and
`mergeStateStatus=UNSTABLE` because the delivery status itself was non-passing.
An issue edit then invalidated the same-head engineering status to `error` in
the ensuing reconciliation run. This proves event delivery and invalidation,
but also demonstrates a real gap between a metadata edit and its status update.

PR #90 allowed the **read-only status calculation** to accept `UNSTABLE` when
GitHub independently reported a conflict-free merge. A later architectural
review removed aggregate GitHub mergeability from status calculation entirely:
the two advisory statuses now report AI review and delivery authorisation only.
The actual merge path still requires `CLEAN` at both live rechecks and calls
GitHub's protected, head-conditional merge API. A held issue reports delivery
failure; the advisory status cannot grant a merge. The consumer's five existing
checks remain required, while the two AI statuses remain advisory. GitHub
auto-merge remains disabled.

Do not add the two AI statuses to Rudiment's global `main` ruleset: the
publisher intentionally covers only approved AI PRs, so other PRs would lack
those statuses. Native auto-merge also cannot atomically recheck issue edits,
labels and review evidence after it is armed. These are Stage 3 design blockers,
not settings to apply during this status rollout.
