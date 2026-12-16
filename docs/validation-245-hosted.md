# Hosted validation for #245: branch-sync and merge latency

This records what can be measured from hosted data for
[#245](https://github.com/r0w4n/central-ai-workflow/issues/245) after its
implementation merged as [#329](https://github.com/r0w4n/central-ai-workflow/pull/329)
(commit `5aee8b3184cce2808aba8f5560a4cc793ab68c12`). It is an evidence record,
not a claim that #245 is complete. Every value below is either an observed
number with its source or explicitly `unknown`.

This revision replaces the earlier 20:20 UTC snapshot. It records exact run
IDs, uses the public job metadata (`GET .../actions/runs/{id}/jobs`), which
attributes each matrix job to a pull request, and reads the repository ruleset
that decides whether a native merge queue is configured.

## Snapshot and method

| Item | Value |
| --- | --- |
| Measurement time | 2026-12-16, approximately 21:23-21:45 UTC |
| Measured repository | `r0w4n/central-ai-workflow` (public) |
| Main tip at measurement start | `acccdefd4da6a4ee3dc1632a8059245f35349a15` (2026-12-16T20:19:25Z) |
| Candidate checkout | `0404260e` on `ai/issue-375` (PR #376) |
| Access | Read-only, unauthenticated public GitHub REST API: workflow runs, jobs, issues/labels, check runs and repository rulesets. No token, no writes, no Git fetch. |
| Branch-sync workflow | `454365278`, `.github/workflows/central-ai-branch-sync.yml` |
| Branch-sync run totals at fetch | 978 runs, 956 completed |

Public reads only. Job logs require authentication, so log text and step
outputs are **unknown** here; job names, timestamps, conclusions and the public
step statuses are readable. A run's matrix job is named `synchronize / sync
(<n>)`, where `<n>` is the pull request number, so a run can be attributed to
the PRs it attempted. A job's `created_at` is when the queued job was created
and `started_at` is when it began executing. Runner minutes below are wall-clock
workflow durations (`updated_at - run_started_at`), not billing.

The branch-sync caller has no workflow-level `concurrency:` block. Only the
per-PR matrix job is serialised in `sync-ready-prs.yml`:
`group: central-ai-branch-<repo>-<pr>`, `cancel-in-progress: false`,
`queue: max`.

## Measurement 1: main advance to update start, update completion, fresh CI, fresh review

| Stage | Observed | p50 | p95 | Oldest / max | Status |
| --- | --- | --- | --- | --- | --- |
| Main advance -> first branch-sync run created | 4 base advances: 4, 6, 4, 4 s | 4 s | 6 s | 6 s | Measured at workflow level, not per PR |
| Main advance -> branch update **start** (sync job `started_at`) | 195 sync jobs from 22 sampled runs | 610 s | 1340 s | 3817 s | Measured on a sample |
| Main advance -> branch update **completion** (sync job `completed_at`) | same 195 jobs | 620 s | 1351 s | 3826 s | Measured on a sample |
| Update completion -> fresh CI first check | 4 PR heads (see below) | 14 s | - | max 16 s | Measured, 4 samples |
| Update completion -> fresh CI complete | same 4 heads | 72 s | - | max 83 s | Measured, 4 samples |
| Update completion -> fresh review | No review record exists on the final head and base of #329; the latest assessment is 15:07:59Z on `25bf7640` with base `52b1869b`, five hours before merge | unknown | unknown | unknown | NOT DEMONSTRATED |

The first-run figures use the earliest branch-sync run for each base tip:
`6db5dd0d5a` run `49893387454`, `5aee8b3184` run `49893979637`, `2f67cc735a`
run `49894834209`, `acccdefd4d` run `49895429657`.

Job-level latency per base tip (only the runs marked `*` in the run ID index
were sampled):

| Base tip | Base commit | Sampled runs | Sync jobs | Start p50 | Start p95 | Start max | Completion p50 | Completion max |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `6db5dd0d5a` | 20:09:44Z | 3 | 30 | 68 s | 169 s | 189 s | 77 s | 210 s |
| `5aee8b3184` | 20:12:31Z | 3 | 30 | 497 s | 697 s | 721 s | 508 s | 739 s |
| `2f67cc735a` | 20:16:34Z | 3 | 30 | 610 s | 768 s | 824 s | 619 s | 840 s |
| `acccdefd4d` | 20:19:25Z | 13 | 105 | 746 s | 1343 s | 3817 s | 755 s | 3826 s |

`5aee8b3184` is the #329 merge commit; runs for it and the later tips were
created after the merge (20:12:31Z), so they execute the merged workflow.
`6db5dd0d5a` is the only pre-merge tip in the sample. The 3817 s maximum is a
run created at 21:22:34Z, about an hour after the base advance.

Fresh CI samples (check runs on the final PR head, measured from the merge
commit time):

| PR | Head | First check | All checks complete |
| --- | --- | ---: | ---: |
| #329 | `08c72a7862` | 12 s | 83 s |
| #325 | `b48ccee5438` | 16 s | 62 s |
| #336 | `e798a429f2` | 16 s | 83 s |
| #339 | `a027f4c778` | 10 s | 62 s |

Check run IDs are, for #329 `153760563220` and `153760562613`; #325
`153551576940` and `153551576813`; #336 `153762303227` and `153762287736`;
#339 `153765377881` and `153765373577`.

Fresh review: `GET /pulls/329/reviews` returned no review records. Review
evidence is comment-based chain records for #329 (comment IDs):
`7767503545` (10:33:05Z) reviewed `e58a8861`; `7772063289` (13:18:39Z)
reviewed `ecbf5aa4`; `7774950398` (14:54:52Z) reviewed `25bf7640`;
`7775382542` (15:07:59Z) is the assessment for `25bf7640` with base
`52b1869b`. The final head `08c72a78` was merged at 20:12:33Z with no
assessment of its own. The observed outcome is therefore that **no fresh
review occurred**; a p50/p95/oldest for this stage is undefined, not merely
missing.

## Measurement 2: latency by cause

| Cause | Evidence | Status |
| --- | --- | --- |
| Active branch writer | Sync job execution is p50 10 s, p95 20 s, max 35 s (165 post-#329 jobs); queue wait is p50 525 s. Consecutive jobs for the same PR never overlapped (0 of 179 pairs), so the queue is per-PR serialisation. Whether the holder is a real writer or a duplicate run is not visible without logs. | Partially measured |
| Genuine conflict | 14 sync jobs failed in the sample; one job (`153762401943`, PR 364, run `49893979637`) dispatched bounded conflict remediation successfully. Failure cause (conflict vs other error) is not readable without logs. | Observed, cause unverified |
| Capacity / API delay | Job queue wait (`created_at` -> `started_at`): pre-#329 p50 30 s, p95 77 s, max 97 s (n=30); post-#329 p50 525 s, p95 787 s, max 1213 s (n=165). Run-level queue wait is 0 s (`run_started_at == created_at`). Capacity and per-PR serialisation cannot be separated from public data. | Partially measured |
| Holds | All 14 PRs in the sample had no labels at all: no `ai-no-merge`, no conflict label. | Observed |
| Avoidable queue wait / duplicate work | The same (base tip, PR) pair was attempted by up to 11 sampled runs; see Measurement 4. | Observed |

Step outcomes for the 194 sync jobs in the sample (public step statuses):
133 had the outcome-report step skipped, which the workflow does when the
action is empty, `current` or `skipped` (no update reported); 46 had a
successful report step with a non-empty, non-no-op action; 1 dispatched
conflict remediation; 14 failed. The individual actions
(`updated`, `deferred`, `blocked`, `conflicted`) are step outputs and are not
public, so they cannot be split further.

## Measurement 3: issue-to-delivery latency and resource cost

| Issue | Issue created | PR merged | Issue-to-delivery |
| --- | --- | --- | --- |
| #245 | 2026-12-14T23:08:16Z | 2026-12-16T20:12:33Z | 45.07 h |
| #243 | 2026-12-14T23:08:13Z | 2026-12-16T20:09:47Z | 45.03 h |
| #326 | 2026-12-16T08:54:59Z | 2026-12-16T20:16:36Z | 11.36 h |
| #251 | 2026-12-14T23:53:12Z | 2026-12-16T20:19:27Z | 44.44 h |

With four samples the median is 44.74 h and p95 is about 45.05 h; this is too
small a cohort to characterise a distribution.

Branch-sync resource cost: 978 runs existed at fetch time (956 completed). The
latest 100 completed runs took **1196.4 runner-minutes** in total: median
12.21 min (733 s), p95 20.64 min (1238 s), max 21.13 min (1268 s). Scaling the
sample mean to all 978 runs gives a rough **~195 runner-hours** estimate for
this workflow to date. This is a wall-clock estimate from a non-random window,
not billing, and the post-#329 window contains long per-PR queue waits that are
not billed runner time.

## Measurement 4: redundant base-change wakeups are coalesced

**FAIL for the measured window: the same pull requests are repeatedly
attempted by separate runs for one base tip.**

Latest 100 completed branch-sync runs at the snapshot (run IDs are listed in
the index at the end):

| Base tip | Completed runs |
| --- | ---: |
| `acccdefd4d` | 41 |
| `6db5dd0d5a` | 22 |
| `5aee8b3184` | 19 |
| `2f67cc735a` | 14 |
| `8d98109467` | 4 |

Across the whole 100-run window the durations are 1196.4 runner-minutes in
total, p50 733 s, p95 1238 s, max 1268 s; they are not attributed per tip. The
earlier snapshot's per-tip split (`8d98109467` 69 runs, 539.7 runner-minutes)
is no longer in the latest 100-run API window and is not reproduced here.

Job attribution for the sampled runs:

| Base tip | Sampled runs | Distinct PRs | (run, PR) occurrences | Max runs for one PR | Runs adding no new PR |
| --- | ---: | ---: | ---: | ---: | ---: |
| `6db5dd0d5a` | 3 | 10 | 30 | 3 | 2 of 3 |
| `5aee8b3184` | 3 | 10 | 30 | 3 | 2 of 3 |
| `2f67cc735a` | 3 | 10 | 30 | 3 | 2 of 3 |
| `acccdefd4d` | 13 | 12 | 104 | 11 | 10 of 13 |

"Runs adding no new PR" counts a run whose PR set is entirely contained in the
union of earlier sampled runs for that tip. Because the first sampled run is
the baseline, this is a lower bound on redundancy.

The earlier inference from base-tip counts alone was weaker: several runs for
one tip could have been one run per eligible PR. The job data removes that
ambiguity. Each sampled run carries the full eligible-PR matrix (10 PRs in most
runs), and consecutive runs repeat the same PR set. For `acccdefd4d`, PRs 338
and 364 were each attempted by 11 of 13 sampled runs.

Post-#329 effect: 19 sampled runs were created after the merge (14 redundant by
the measure above) and 3 before it (2 redundant). The change did not remove the
repeated matrix in the sample. The post-merge window is about one hour and is
not duration-matched to the pre-merge sample, so this is a descriptive
comparison, not a before/after experiment.

Run creation also trails the base advance: across the 100 completed runs the
delay from base commit to run creation is p50 100 s, p95 1492 s, max 15795 s.
The 15795 s case is four `8d98109467` runs created 4.3 h after that tip.

## Measurement 5: native merge queue

**EVALUATED: no native merge queue is configured.** The active branch ruleset
for `main` (`Protect main - central workflow`, id `28865777`) is publicly
readable and contains these rules: `deletion`, `non_fast_forward`,
`required_linear_history`, `pull_request` and `required_status_checks`. There
is no `merge_queue` rule. The pull request rule has
`required_approving_review_count: 0`, `dismiss_stale_reviews_on_push: true`,
`require_last_push_approval: false`, `required_review_thread_resolution: true`,
`require_extra_approval_for_unattributed_changes: true` and
`allowed_merge_methods: ["squash"]`. The status check rule has
`strict_required_status_checks_policy: true` with contexts `review-policy` and
`OpenCode AI task security regression tests`.

Because no merge queue is enabled, there is nothing to test for compatibility
with exact-snapshot checks, independent review or owner veto. Whether the
repository plan could enable one was not readable and is not claimed.

## Outcome evaluation

| Requirement | Result |
| --- | --- |
| Baseline p50/p95 and oldest latency for every stage | PARTIAL: update start and completion measured on a 22-run sample; fresh CI has 4 samples; fresh review not demonstrated |
| Latency separated by cause | PARTIAL: queue wait, holds and duplicate work measured; writer vs duplicate holder and conflict vs other failure not separable without logs |
| Overall issue-to-delivery latency and resource cost | PARTIAL: four issues and a sampled branch-sync cost estimate |
| Coalescing evidence | FAIL for the measured window: redundancy is shown by job attribution; post-#329 effect descriptive only |
| Native merge queue evaluation | EVALUATED: not configured (no `merge_queue` rule); compatibility not applicable |

**#245's capability cannot be declared complete from this evidence.** The
missing measurements are fresh independent review on the final snapshot and a
duration-matched before/after window; separating writer, conflict and capacity
causes needs authenticated job logs.

## Limitations

- Unauthenticated API access: no job logs and no step outputs, so the action of
  each sync job (`updated`, `deferred`, `blocked`, `conflicted`) and the exact
  failure cause are unknown.
- Job attribution covers 22 of the 100 runs in the window, selected across the
  base-tip groups; counts are samples, not the full population.
- Runner minutes are wall-clock workflow durations, not billing, and include
  queue wait that is not billed.
- Fresh CI has four samples from four PRs; percentiles are descriptive only.
- Issue-to-delivery figures are from the earlier same-day snapshot; the
  underlying issue and merge timestamps are historical facts.
- The post-#329 window (about one hour) is not duration-matched to the
  pre-merge sample.
- The ruleset read shows configuration, not plan availability of merge queues.

## Reproduction

Public reads used (no token):

```sh
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/actions/workflows/central-ai-branch-sync.yml/runs?status=completed&per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/actions/workflows/central-ai-branch-sync.yml/runs?per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/actions/runs/<run_id>/jobs?per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/commits?sha=main&per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/commits/<head_sha>/check-runs?per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/pulls/329/reviews?per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/issues/329/comments?per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/issues?state=all&per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/rulesets"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/rulesets/28865777"
```

Recompute job-level latency by taking each `sync (<pr>)` job's `started_at` or
`completed_at` minus the committer date of the base commit named by the run's
`head_sha`. Recompute redundancy by grouping sampled runs by `head_sha` and
comparing the PR numbers in their job names in chronological order.

## Run ID index

Latest 100 completed branch-sync runs, grouped by the base tip (`head_sha`) the
run saw. `*` marks runs whose jobs were sampled. Full IDs:

```
8d98109467 (4): 49884747540, 49885286827, 49890752371, 49890917032
6db5dd0d5a (22): 49893387454*, 49893474282*, 49893559633, 49893573598, 49893580727*, 49893593129,
  49893591746, 49893593647, 49893594744, 49893610238, 49893618862, 49893622882, 49893714542,
  49893735274, 49893741145, 49893744622, 49893750523, 49893753885, 49893778130, 49893781115,
  49893810391, 49893859637
5aee8b3184 (19): 49893979637*, 49894035225, 49894038716*, 49894077706, 49894139972, 49894146918,
  49894154217, 49894210357, 49894247557*, 49894283457, 49894284962, 49894291885, 49894297673,
  49894322359, 49894329231, 49894368702, 49894388863, 49894478454, 49894711319
2f67cc735a (14): 49894834209*, 49894895254, 49894959622*, 49894975304, 49894983602, 49894996593,
  49895038435, 49895053374*, 49895112292, 49895132277, 49895136182, 49895139787, 49895154507,
  49895320583
acccdefd4d (41): 49895429657*, 49895484796, 49895504137*, 49895529432, 49895552505*, 49895606917,
  49895620948*, 49895653335, 49895697568, 49895705972*, 49895715871, 49895775934, 49895783360,
  49895799191*, 49895805811, 49895901007, 49896100708*, 49896102226, 49896278573, 49896667906*,
  49896691041, 49896841300, 49897063525, 49897121994, 49897135029*, 49897167027, 49897260525*,
  49897278443, 49897294377, 49897314497, 49897437462, 49897916943, 49897985061*, 49898053208,
  49898204456, 49898372632, 49898660567, 49898711655, 49899920774*, 49900069084, 49908131793*
```
