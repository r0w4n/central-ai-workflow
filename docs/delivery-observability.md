# Paired delivery observability

The primary outcome of a Graphify trial is **delivery of a review-ready change**, not the duration of the first implementation. A quick failed run does not beat a slower successful run. Compare matched tasks and preserve both arms, including failures.

## What is recorded

Each coding-agent attempt and each independent-review invocation records a numeric JSON object in its job log and step summary:

- `CENTRAL_AGENT_METRICS`: mode, attempt, model, observed input/output/reasoning/cache-read/cache-write/total tokens, per-field coverage, reported cost, tool calls and tool errors, and approximate shell discovery/exit counts.
- `CENTRAL_GRAPHIFY_PROMPT`: whether a fresh graph was actually offered to the coding agent.
- `CENTRAL_GRAPHIFY_METRICS`: effective enablement, query starts/completions, successful/failed/interrupted calls and invalid/unavailable queries. A completed CLI call is not proof its answer was relevant or used.
- `CENTRAL_REVIEW_ATTEMPT`: trusted per-attempt review record with the attempt number, selected model, whether it was a repair pass, and whether the result was a valid review or an invalid outcome. It contains no model output. The compare report summarises these per model as attempts (the denominator), valid rate, a 95% Wilson confidence interval, repair success, observed review seconds and calls per valid result. A chronological trend is reported only for attempts whose log lines carry a timestamp; undated attempts are counted separately. Groups below 20 attempts are flagged as small samples, and small samples (including test fixtures) are not evidence of a hosted improvement.

Token fields retain OpenCode's native definitions; do not add them together (reasoning, cache and total may overlap). Missing fields are null, not zero. A truncated stream or missing final step is partial even if some usage is observable. Reported cost is the CLI estimate, not actual provider billing or subscription spend. Read/search tool counts count invocations, not files or unique source lines. Shell classification is explicitly heuristic. The metrics are advisory for PR decisions and are never used to approve or block a PR. Numeric records do not contain prompts, graph questions, file contents or credentials. Existing ordinary coding-agent text and shell diagnostics remain visible.

A deterministic spend guard reads the trusted metrics between agent attempts and stops further continuation when reported cost exceeds the per-run ceiling or two consecutive attempts show no progress. The default ceiling is `5` USD. Set the repository variable `CENTRAL_RUN_COST_CEILING_USD` to override it; invalid, negative, `nan` or infinite values fail closed and stop retries. Missing cost telemetry is reported as `unknown` and does not prove the ceiling was met.

## Compare two arms

From a Central checkout, with GitHub CLI authenticated for read access to the consumer's Actions logs, issues, PRs and checks:

```bash
python3 scripts/compare-ai-delivery.py \
  --repo OWNER/REPO \
  --a-issue 101 --a-run 123456789 \
  --b-issue 102 --b-run 123456790 > comparison.json
```

The numbers are examples. Supply the actual initial workflow run ID for each issue. The script discovers a single PR for its issue branch; use `--a-pr` or `--b-pr` to resolve ambiguity. Add `--a-extra-run ID` / `--b-extra-run ID` (repeatable) for retries that are not linked in central bot comments. It performs only GET requests. Logs must still be retained; old runs without these markers have unknown usage, not zero. Incomplete linkage, log expiry and cancelled steps can undercount observed activity. The report includes:

- Initial caller SHA, workflow conclusion and elapsed time; issue text match.
- Every observed agent attempt and job, including review/revision/remediation, effective graph setting and setup timing.
- Observed total active agent step time and token/cost/tool subtotals by mode. Active time sums steps and is not wall clock.
- PR creation outcome, first/latest readiness transition, time to readiness, time to merge, and observation window if never ready.
- Independent review history, latest verdict on the exact PR head, P0–P3 findings and acceptance-criteria counts, plus exact-head CI check status. Readiness alone does not prove that all branch protections are met.
- Per-model review validity: attempts, valid verdicts, repair attempts and successes, observed review seconds and calls per valid result. The sample size is whatever retained logs provide; a missing outcome is unknown, not invalid.

## Reliability baseline

For a cohort view rather than a matched pair, run the read-only baseline over a
date window:

```bash
python3 scripts/reliability-baseline.py \
  --repo OWNER/REPO --since 2026-12-01 --until 2026-12-12 \
  --output baseline.json
```

It reuses the same GitHub reads and trusted comment markers. It reports the
eligible `ai-task` issue cohort (including issues with no PR), delivery outcomes
and terminal reasons, median/p95 time to merge, review outcomes and incomplete
rate, reviews/revisions/remediations per PR, merge attempts and
first-attempt-to-merge time, owner interventions, agent-run markers, and
estimated runner minutes split between AI-system and all workflows. Runner minutes sum each completed run because parallel jobs use
separate runners, while wall-clock minutes are the union of run intervals so
concurrent work is counted once. Incomplete runs, expired logs and missing
timestamps stay unknown rather than zero, and a merged change without
timestamps is reported as missing rather than a zero-hour merge. Workflow names
are classified by an overridable regex, so the control-plane share is an
estimate, not billing. Per-model validity needs job logs and is reported as unknown here;
use the paired comparison with retained logs. The Markdown summary is printed
and the full JSON (with issue/PR links) is written to `--output`. The JSON is a
versioned audit snapshot (`schema` 1) with an explicit `coverage` block for
collection, permissions, retention and known limits; it reuses existing reads
and does not add a dashboard or controller.

The report separates a deliberate hold, manual acceptance, owner clarification
or pending work from a failed loop. An open PR with a terminal hold or
escalation is included in the non-pending denominator and counts as not
delivered. The 11 December audit used different cohorts and definitions;
reconcile them before claiming any improvement. Escaped-defect rate and actual
billing remain unknown.

### Complexity cohorts

Each issue also carries a small, versioned ordinal complexity band
(`simple` < `medium` < `complex`) with its source, confidence and rationale.
The band is read from the documented `ai-task-config` metadata and kept
separate from priority. The rationale is a brief summary drawn from the
contract, not the source label: the scope title, the number of acceptance
criteria and whether dependencies, risk and validation are described. When the
contract gives no usable text the rationale is `unknown` with the reason. It is
never derived from elapsed time, retries or the final outcome. When a trusted
issue claim exists, its frozen, digest-verified contract snapshot is the source
and the classification is not retrospective; a difference from the current issue
body is reported as `current_contract_changed` rather than silently relabelled. Without a claim,
the current issue body is used and the classification is explicitly
retrospective with lower confidence. Missing, duplicate, unclosed, unsupported
or otherwise ambiguous metadata stays `unclassified`; complexity is never
inferred from priority, elapsed time, retries or the final outcome, and an
invalid claim does not fall back to the mutable body. The summary groups
outcomes, merge rate, median/p95 time to merge, reviews, revisions and owner
commands per band so like is compared with like. A small band is not evidence
of an improvement.

### Merge friction and eligibility provenance

The baseline reads lifecycle markers only from the Actions bot; ordinary PR
comments, including text that copies a marker, are ignored, and owner `/ai`
commands are matched to the issue owner's identity. A trusted
`central-ai-merge-attempt` marker is the merge gate's reservation after it has
verified the exact head, base, mandatory checks and independent review, so the
first one is an eligibility snapshot. The report counts merge attempts, PRs with
more than one attempt or more than one exact head/base snapshot, the hours from
the first verified attempt to the merge, and the reason-coded deferrals and
declines. First-attempt-to-merge can include legitimate base updates, required
checks and owner holds; it is not by itself avoidable friction, and missing
timestamps stay missing rather than zero. Complexity cohorts include merge
attempts so like-for-like bands can be compared.

### PR reconstruction

`reconstruct_pr(pr, comments, commits, events)` in the baseline script turns
unmodified GitHub REST objects for one pull request into a machine-readable
record: the PR window, merged-by identity, commit activity split into base
synchronisations and other commits, ready/draft transitions, trusted reviews
with their exact head/base where an assessment records it, owner-hold periods,
merge attempts and reason-coded deferrals/declines, recovery markers and
escalations, and owner intervention. It takes supplied GET responses and makes
no request itself, so it adds no collector, controller or dashboard.

Attribution is deliberately conservative:

- A base update and an owner hold are **legitimate**; their elapsed time is not
  avoidable friction.
- A review repeated on the **same exact head/base snapshot** is a candidate for
  avoidable work because the snapshot did not change. Reviews are paired only
  with the immediately following trusted assessments marker; the head/base are
  exact, but the markers share no id, so anything else is an explicit unknown.
- Everything else is **unknown**. No trusted marker records why a snapshot
  changed or a run was retried, and elapsed time alone is not evidence of
  avoidability. Job logs and artifacts are not part of these objects, so active
  agent minutes are unknown rather than estimated.

Two real records are retained in `docs/reconstructions/`:

| PR | Window | Commits (base syncs) | Ready transitions | Reviews (paired) | Owner hold | Merge attempts | Merged by |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| [Rudiment #450](https://github.com/r0w4n/Rudiment/pull/450) | 2.45 h | 7 (5) | 5 | 5 (5) | 0 h | 1 | `central-ai-publisher[bot]` |
| [Rudiment #299](https://github.com/r0w4n/Rudiment/pull/299) | 71.35 h | 63 (60) | 39 | 32 (12) | 33.69 h | 0 | `r0w4n` |

For #450 the one-line implementation took two commits; the 2h27m PR-to-merge
window is dominated by five base synchronisations, each followed by a fresh
review, and a single merge attempt that succeeded 3.6 seconds later. No review
repeated on an unchanged snapshot, so there is no evidenced avoidable review
work - the repeated revalidation was driven by the moving base, and whether that
base churn was avoidable is unknown.

For #299 (the #228 livelock context) the window is dominated by an owner hold:
`ai-no-merge` was applied at `2026-12-13T09:30:17Z`, never removed, and the PR was
merged by the owner while still labelled, so the hold interval is measured to
the merge and the release time itself is unknown. 60 of 63 commits are base
synchronisations and 39 ready transitions follow them; 20 reviews have no
paired assessment. The hold, the base updates and the owner merge are reported
separately from the seven escalation markers and one revision and one
remediation attempt. None of this proves a cause; the records keep the
unknowns.

Both records were collected on 2026-12-16 from the read-only public GitHub REST
API without a token, and only retained records are represented. They can be
regenerated with `gh api --method GET` for the PR, its issue comments, commits
and issue events, then passing the parsed objects to `reconstruct_pr`.

## Interpret results

Start both arms from the same base with identical issue text, model/variant, CI, workflow revision and review policy. Apply `no-graphify` only to the control and hold automatic merges on both, so human merge timing does not determine the result. Compare actual effective enablement and prompt availability, not just labels. The bounded-review revision caller currently does not opt in to Graphify; this change measures that existing policy rather than changing it. Verify each recorded attempt.

Score delivery first: exact-head acceptance/review/CI outcomes and whether each arm becomes ready. Compare time to readiness only for successful arms and report failures separately. Include the entire linked lifecycle's active time, retries, review findings and remediation, and token usage where complete. Repeated matched trials are required before drawing a causal conclusion. An enabled graph that the agent never queries is a test of availability, not demonstrated use; even a successful query is not proof it improved the change.
