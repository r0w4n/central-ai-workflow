# Hosted validation for #245: branch-sync and merge latency

This records what could be measured from hosted data for
[#245](https://github.com/r0w4n/central-ai-workflow/issues/245) after its
implementation merged as [#329](https://github.com/r0w4n/central-ai-workflow/pull/329)
(commit `5aee8b3184cce2808aba8f5560a4cc793ab68c12`). It is an evidence record,
not a claim that #245 is complete. Every value below is either an observed
number with its source or explicitly `unknown`.

## Snapshot and method

| Item | Value |
| --- | --- |
| Measurement time | 2026-12-16, approximately 20:19-20:22 UTC |
| Measured repository | `r0w4n/central-ai-workflow` (public) |
| Main tip at measurement start | `acccdefd4da6a4ee3dc1632a8059245f35349a15` (2026-12-16T20:19:25Z) |
| Candidate checkout | `344ab86` on `ai/issue-375`; parent and measured revision `5aee8b3` (#329) |
| Access | Read-only, unauthenticated public GitHub REST API; no token, no writes, no Git fetch |
| Branch-sync workflow | `454365278`, `.github/workflows/central-ai-branch-sync.yml` |

Only public REST reads were used. Job logs are not readable without
authentication, so per-job queueing, the PR set of an individual run and the
`updated`/`deferred`/`conflicted` outcome of a run are **unknown** here. Runner
minutes are wall-clock workflow durations (`updated_at - run_started_at`), not
billing.

## Measurement 1: main advance to update start, update completion, fresh CI, fresh review

| Stage | Observed | p50 | p95 | Oldest / max | Status |
| --- | --- | --- | --- | --- | --- |
| Main advance -> first branch-sync run created | 5 base advances: 4, 4, 5, 4, 6 s | 4 s | 6 s | 6 s | Measured at workflow level, not per PR |
| Main advance -> branch update **start** | not separable from a shared workflow run without job logs | unknown | unknown | unknown | UNVERIFIED |
| Main advance -> branch update **completion** | 39 merge commits across 4 PRs: min 8 s | 30.0 s | 137.1 s | max 222.0 s | Measured (correlation, see caveat) |
| Update completion -> fresh CI started | PR #329 final head `08c72a7862`: merge commit 20:10:21Z, first check started 20:10:33Z (12 s) | 1 sample | 1 sample | 12 s | Partially measured |
| Update completion -> fresh CI complete | Last check `OpenCode AI task security regression tests` completed 20:11:44Z (83 s) | 1 sample | 1 sample | 83 s | Partially measured |
| Update completion -> fresh review | No review/assessment record on the final head and base; latest assessment was 15:07:59Z on `25bf7640` with base `52b1869b`, five hours before merge | unknown | unknown | unknown | NOT DEMONSTRATED |

Update-completion samples (merge commit time minus the most recent main commit
before it) came from PRs #329, #325, #336 and #339. Raw per-PR counts: 10, 10,
9 and 10 merge commits. This is a correlation: a two-parent merge commit shortly
after a main advance is consistent with branch synchronisation, but the public
API does not label its cause. Values are seconds after the base commit, and all
39 were under 600 s.

Representative base advances and the first sync run they produced:

| Base tip | Base commit time | Sync runs observed for that tip | First run | Runs span |
| --- | --- | --- | --- | --- |
| `acccdefd4d` | 20:19:25Z | 4 | 20:19:29Z (+4 s) | 0.4 min |
| `2f67cc735a` | 20:16:34Z | 14 | 20:16:38Z (+4 s) | 2.3 min |
| `5aee8b3184` | 20:12:31Z | 23 | 20:12:37Z (+6 s) | 3.4 min |
| `6db5dd0d5a` | 20:09:44Z | 22 | 20:09:48Z (+4 s) | 2.2 min |
| `8d98109467` | 15:34:43Z | 69 | 15:34:48Z (+5 s) | 263.2 min |

The `8d98109467` row is the clearest oldest-latency observation: wakeups for
that one base advance were still running at 19:57:58Z, 4 h 23 min after the
advance. `52b1869b25` was omitted from the start column because earlier runs for
it had fallen outside the 100-run API windows.

## Measurement 2: latency by cause

| Cause | Evidence | Status |
| --- | --- | --- |
| Active branch writer | Not observable without job logs | UNVERIFIED |
| Genuine conflict | No `central-ai-sync-conflict` marker in PR #329's 23 comments; other PRs were not fetched | Partially checked |
| Capacity / API delay | Run-level queue wait is 0 s in the sample (`run_started_at == created_at`), but the workflow still took 422 s median per run; per-PR job queueing is not public | UNVERIFIED |
| Holds | None of the four sampled PRs carried `ai-no-merge` | Observed for 4 PRs |
| Avoidable queue wait / duplicate work | 69 completed runs for one base tip, and 14-23 runs in the first minutes of each recent base advance | Observed (see Measurement 4) |

The causes cannot be cleanly separated from public data. The duplicate-run
evidence needs no causal split: many runs are doing work for the same base tip.

## Measurement 3: issue-to-delivery latency and resource cost

| Issue | Issue created | PR merged | Issue-to-delivery |
| --- | --- | --- | --- |
| #245 | 2026-12-14T23:08:16Z | 2026-12-16T20:12:33Z | 45.07 h |
| #243 | 2026-12-14T23:08:13Z | 2026-12-16T20:09:47Z | 45.03 h |
| #326 | 2026-12-16T08:54:59Z | 2026-12-16T20:16:36Z | 11.36 h |
| #251 | 2026-12-14T23:53:12Z | 2026-12-16T20:19:27Z | 44.44 h |

With four samples the median is 44.74 h and p95 is about 45.05 h; this is too
small a cohort to characterise a distribution.

Branch-sync resource cost: the workflow had **929 runs** at measurement time
(879 completed). In the latest 100 completed runs the total duration was
**804.2 runner-minutes** for a median of 422 s (7.0 min), p95 1108.5 s (18.5 min)
and max 1443 s (24.1 min). Scaling that sample mean to all 929 runs gives a
rough **~124 runner-hours** estimate for this workflow to date. This is an
estimate from a non-random sample, not billing.

## Measurement 4: redundant base-change wakeups are coalesced

**FAIL for the measured window.** In the latest 100 completed branch-sync runs:

| Base tip | Completed runs | Runner minutes | p50 | p95 |
| --- | ---: | ---: | ---: | ---: |
| `8d98109467` | 69 | 539.7 | 413 s | 1078 s |
| `6db5dd0d5a` | 19 | 90.2 | 296 s | 486 s |
| `52b1869b25` | 12 | 174.4 | 895.5 | 1131 s |

The recent-any-status window repeats the pattern: 37 runs for `8d98109467` and
23 for `5aee8b3184`. The branch-sync caller has no workflow-level concurrency
group; only the per-PR synchronise job is serialised (`group:
central-ai-branch-<repo>-<pr>`, `cancel-in-progress: false`, `queue: max`).
Redundant wakeups are therefore queued and executed rather than coalesced.

#329 reduces the PR matrix inside each completion-triggered run by targeting
the PR named in the finished run's title. It does not reduce the number of
runs, and no completed run after the 20:12:31Z merge existed at measurement
time, so its effect on fan-out is not yet observed.

## Measurement 5: native merge queue

**NOT EVALUATED.** Repository merge-queue and branch-protection settings are
not readable from the public REST API without administration access. No claim
is made about availability or compatibility with exact-snapshot checks,
independent review and owner veto.

## Outcome evaluation

| Requirement | Result |
| --- | --- |
| Baseline p50/p95 and oldest latency for every stage | FAIL (partial): update completion measured; update start and fresh review not measured |
| Latency separated by cause | FAIL (partial): only duplicate-run and hold evidence; causes not separable |
| Overall issue-to-delivery latency and resource cost | PARTIAL: four issues and a sampled branch-sync cost estimate |
| Coalescing evidence | FAIL for the measured window; post-#329 effect unproven |
| Native merge queue evaluation | NOT EVALUATED |

**#245's capability cannot be declared complete from this evidence.** The
measurements that would prove the improvement (per-PR update start, fresh
review, a post-#329 comparison, and the cause split) still require
authenticated access to job logs and a matched window after the change.

## Limitations

- Unauthenticated API access: no job logs, no check-run history beyond the
  fetched head, no branch-protection data.
- PR merge commits are correlated with base advances, not proven to be
  branch-sync commits.
- The branch-sync workflow runs are shared across PRs; a run cannot be assigned
  to one PR without job data.
- Most sampled data predates the #329 merge; the post-change window is too
  short to compare.
- Four PRs and four issues are a small sample. Percentiles are descriptive
  only.
- Runner minutes are wall-clock durations, not billing, and include queue and
  retry time inside each run.

## Reproduction

Public reads used (no token):

```sh
curl -sS https://api.github.com/repos/r0w4n/central-ai-workflow/commits?sha=main\&per_page=100
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/actions/workflows/central-ai-branch-sync.yml/runs?per_page=100"
curl -sS "https://api.github.com/repos/r0w4n/central-ai-workflow/actions/workflows/central-ai-branch-sync.yml/runs?status=completed&per_page=100"
curl -sS https://api.github.com/repos/r0w4n/central-ai-workflow/pulls/329/commits
curl -sS https://api.github.com/repos/r0w4n/central-ai-workflow/issues/329/comments
curl -sS https://api.github.com/repos/r0w4n/central-ai-workflow/commits/08c72a7862/check-runs
curl -sS https://api.github.com/repos/r0w4n/central-ai-workflow/issues/245
```

Recompute update-completion deltas by taking each two-parent PR commit's
committer date minus the latest main commit date before it. Recompute the
coalescing table by grouping branch-sync runs on `head_sha` (the main tip at
run creation). Unauthenticated requests are rate limited (60/hour); an
authenticated read is required for a larger window or job logs.
