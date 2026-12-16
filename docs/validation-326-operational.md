# #326 operational validation: hosted baseline and intervention comparison

Issue [#377](https://github.com/r0w4n/central-ai-workflow/issues/377) validates
the delivery-throughput capability implemented for #326 (merged as #336,
`2f67cc7`) against hosted data. This record separates what was reproduced from
what is still missing. It does **not** declare #326 complete.

Collected 2026-12-16 with read-only, unauthenticated public GitHub REST `GET`
requests (search API) from this checkout. No repository was written to, no
workflow was dispatched and no token was used.

## Required hosted evidence

| Requirement | Status | Evidence |
| --- | --- | --- |
| Reproduce a historical baseline across Central, Rudiment, drum-converter and other registered consumers from previous data | PARTIAL | Merged AI PR history was reproduced for four consumers (table below), but only for merged PRs, only where the current issue body is retained, and with no complexity metadata (every issue is `unclassified`). |
| Use #324's integration-queue trial (or another verified intervention) to compare baseline and trial on matched work | UNMET | [#324](https://github.com/r0w4n/central-ai-workflow/issues/324) is still **open** (re-verified 2026-12-16, native status *In progress*). An integration-queue implementation is open as draft, unmerged PR [#335](https://github.com/r0w4n/central-ai-workflow/pull/335), but no matched trial runs or baseline/trial comparison were recorded. No other verified intervention arm exists. |
| Demonstrate a hosted end-to-end cycle where the data identifies a systemic inefficiency, a deduplicated proposal is admitted, implemented, validated and the improvement is measured | UNMET | No such hosted cycle is recorded. It needs an observed admission -> implementation -> validation -> measured improvement sequence, which this checkout cannot produce or observe. |

## Historical baseline (reproduced)

Cohort: merged pull requests whose title matches `ai: issue`, per consumer.
`PR` is pull-request creation to merge; `issue` is linked-issue creation to
merge, joined by the `#N` in the PR title. Hours. `n` is the retained sample.

| Consumer | Merged AI PRs | PR median | PR p95 | Issue median | Issue p95 | Issue links retained |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `r0w4n/central-ai-workflow` | 16 | 0.50 | 14.34 | 12.98 | 45.04 | 13 |
| `r0w4n/Rudiment` | 165 | 1.57 | 19.22 | 3.26 | 31.08 | 90 |
| `r0w4n/drum-converter` | 54 | 0.75 | 6.72 | 0.77 | 6.92 | 54 |
| `r0w4n/central-integration` | 5 | 0.10 | 13.99 | 0.11 | 14.00 | 5 |

Rudiment is the only consumer with more than one month of merges: 31 in
2026-11 (PR median 0.57 h) and 134 in 2026-12 (PR median 1.78 h). All other
records are from 2026-12. Medians move with which PRs happen to be in the small
window; a month-over-month difference is not evidence of an improvement.

### Complexity cohorts are empty

Every retained issue body across the four consumers has **no**
`ai-task-config` block, so `complexity_record` classifies all 240 merged PRs as
`unclassified` (source `unknown`). The #336 summary therefore cannot compare
like with like on this data. A trusted issue-claim snapshot, which may carry the
metadata, was not fetched: it needs one comments read per issue, well beyond a
read-only unauthenticated request budget. Until issues carry the metadata (or a
claim snapshot is collected), the complexity-adjusted capability has no
historical cohort to validate against.

## Intervention comparison

None is possible yet:

- #324 is open. Its acceptance criteria include a matched hosted baseline
  versus trial with at least three concurrent clean PRs, a blocked/held case and
  recorded queue waiting, branch updates, CI executions and review calls.
  Re-checked 2026-12-16: the issue is in native status *In progress* and was
  claimed by Central maintenance for a single bounded implementation attempt
  ([admission comment](https://github.com/r0w4n/central-ai-workflow/issues/324#issuecomment-7767101436)).
  A draft, unmerged implementation is open as
  [#335](https://github.com/r0w4n/central-ai-workflow/pull/335); a claim or a
  draft implementation is not a trial and no baseline/trial runs were published.
- No alternative verified intervention is recorded: #324 is the only
  intervention trial in the record, and #335 is its unmerged implementation.
- Splitting the baseline at #324's creation time (2026-12-16T07:16:58Z) would
  compare 163 Rudiment PRs before with 2 after, 10 Central before with 6 after
  and 50 drum-converter before with 4 after. The post sample is too small, is
  not matched work, and the "intervention" has not been applied, so that split
  is deliberately **not** reported as a comparison.
- Rudiment #450 (one-line change, five base synchronisations, five reviews) is
  the motivating case in #324, but a single reconstruction is not a baseline.

## Outcome evaluation

**#326 cannot be declared complete.** The measurement tooling exists and a
partial historical baseline is reproducible, but two of the three required
hosted criteria have no evidence: the #324 intervention trial has not run, and
no hosted end-to-end improvement cycle has been observed. The remaining work
belongs to #324 (run the trial) and to a later cycle that measures it, not to a
change in this repository. #377 therefore stays open until that hosted evidence
exists; this record cannot be closed by editing documentation.

Re-verified 2026-12-16 through the public API: #377 is open, #324 is open and
#335 is an open draft, unchanged from the collection above.

Keeping #377 open cannot be done by editing the agent summary. The trusted
publisher always appends exactly one canonical `Closes #377` footer, converts
closing keywords in the summary to plain references, and the merge gate rejects
a pull request whose sole closing reference is not that footer
([bounded-review.md](bounded-review.md)). Merging this pull request will
therefore close #377 natively. Until the hosted evidence exists, the executable
options are to hold the pull request (the `ai-no-merge` label is checked live at
merge) or to reopen #377 immediately after a merge; the verified closure
fallback does not re-close a deliberately reopened issue.

## Reproduce

With `curl`/`jq` against the public API (no token):

```bash
# merged AI PRs, paged
curl -sG https://api.github.com/search/issues \
  --data-urlencode 'q=repo:r0w4n/Rudiment is:pr is:merged in:title "ai: issue"' \
  --data-urlencode 'per_page=100' --data-urlencode 'page=1'
# issue cohort (created_at, body)
curl -sG https://api.github.com/search/issues \
  --data-urlencode 'q=repo:r0w4n/Rudiment label:ai-task is:issue' \
  --data-urlencode 'per_page=100'
```

Join on the `#N` in the PR title, take `pull_request.merged_at` as the merge
time and classify the issue body with `complexity_record` from
`scripts/reliability-baseline.py`. Raw responses were kept in runner scratch
space, not committed.

## Limitations

- Only merged AI PRs are counted; open, closed-unmerged, held and failed work is
  excluded, so this is a delivery-latency cohort, not a success rate.
- PR selection is by title text (`ai: issue`). A differently titled AI PR is
  missed; the issue link is parsed from the title, not an authoritative
  association.
- Issue bodies are the current text, not a frozen claim snapshot, and may have
  changed since delivery.
- No job logs or artifacts were read: tokens, per-model review validity and
  active agent time are unknown, not zero.
- Search results are capped at 100 per page (paged here) and are a point-in-time
  view of retained history.
- Medians and p95 over mixed complexity and unknown retries are descriptive
  only; they do not attribute cause.
