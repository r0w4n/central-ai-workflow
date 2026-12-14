# Test-level evidence contract

`scripts/test-results.py` normalises hosted test evidence into one bounded,
versioned JSON document. It is read-only and outside the merge-critical path.
It exists so flakiness, shared failures and retry cost can be discussed from
evidence rather than from check names.

## Supported inputs

Real consumer artifacts, read from local Actions artifact directories:

| Input | Kind | Notes |
| --- | --- | --- |
| `quality-results/latest.json` | `qa-report` | Consumer QA check report (`schemaVersion: 1`): check name, label, status, mandatory flag, duration |
| `quality-results/logs/*.log` | `playwright-list` | Playwright list-reporter lines: `✓/✘ [project] › path:line:col › test (duration)` |

A JUnit or Playwright JSON reporter could be added later as another kind; the
contract does not pretend to support a format that has not been observed.

## Contract

```json
{
  "schema": 1,
  "inputs": [{"path": "...", "kind": "playwright-list", "bytes": 0, "records": 0}],
  "tests": [{"test": "path::name", "project": "desktop-chrome", "attempts": 1,
             "occurrences": 4, "labels": ["pr-1"], "first": "failed",
             "final": "failed", "classification": "shared-failure",
             "failing_prs": 4, "affected_prs": 4, "duration_ms": 0}],
  "checks": [{"check": "browser", "label": "failed", "status": "failed",
              "mandatory": true, "duration_ms": 0, "source": "..."}],
  "summary": {"tests": 0, "failed_tests": 0, "failure_to_pass": 0, "checks": 0,
              "failing_checks": 0, "classification": {}},
  "unknowns": [{"path": "...", "reason": "no supported evidence found"}],
  "truncated": false,
  "limits": {"max_inputs": 200, "max_records": 20000, "max_input_bytes": 20000000},
  "notes": ["..."]
}
```

## Classification

| Value | Meaning |
| --- | --- |
| `test-retry` | Within one label a test failed and then passed on a later recorded attempt |
| `workflow-rerun` | Failure then pass where the caller metadata records a workflow rerun (`run_attempt > 1`) |
| `same-revision-rerun` | Failure in one label and pass in another, with every participating label mapped to the same revision |
| `different-revision-pass` | The same, but the mapped revisions differ; this is not treated as a flake |
| `unverified-failure-to-pass` | Failure and pass observed without enough revision/attempt metadata to distinguish retry, rerun or revision |
| `shared-failure` | The same test failed in two or more labels with no pass. This is a **suspicion** of a common cause, never proof: matching signatures can be coincidental. Affected PRs stay visible. |
| `persistent-failure` | The test failed in exactly one label with no later pass |
| `passed-after-retry` | Every attempt in the label passed but more than one attempt was recorded |
| `passed-first-attempt` | Exactly one passing attempt |

A `--metadata` JSON object may map each artifact label to `{revision, run_attempt}`.
Without it, a failure-to-pass stays `unverified` rather than being called a
flake. Categories (`harness-or-flake`, `changed-revision`, `unknown`,
`shared-test-failure`, `test-failure`, `passed`, plus check categories such as
`check-failure`, `cancelled` and `security-advisory`) are report-only and never
change a check conclusion.

Missing artifacts produce an `unknowns` entry, never a zero or a pass. A
repeated identical line is counted as the next attempt because the list format
does not distinguish a retry from a duplicate report. Cross-revision
comparability is unknown: the log carries no revision, so the caller labels
each artifact directory (its name is the label) and must not compare different
revisions as one flake rate.

## Bounds and sanitisation

At most 200 inputs, 20,000 records and 20 MB per input. Only normalised,
printable test identities and fixed fields enter the contract; raw log lines,
ANSI escapes and error text are never copied. Truncation is explicit.

## Demonstration: the four-PR cold-start case

Four Rudiment browser artifacts from 13 December 2026 (PRs #352, #386, #387,
#390) were downloaded and labelled. The result:

- 305 distinct test identities, 8 check records, 4 failing browser checks.
- `tests/e2e/performance-correctness.spec.ts::cold-start scoring origin is
  reconciled with the usable output clock` failed in all four labels:
  `classification=shared-failure`, `affected_prs=4`, `failing_prs=4`.
- No test was classified as a verified flake. The report does not claim a
  common root cause; the issue's separate investigation established the shared
  correction.

During the demonstration, an artifact download initially fetched the same
latest artifact three times because a shell loop did not split its run IDs.
The corrected downloads have distinct timestamps and hashes matching their
runs. This is recorded because it is exactly the kind of attribution error the
contract must not hide.

## Renames and partial histories

Each label reports how many distinct tests and failures it actually observed.
A label with a shorter history is shown as partial; nothing is filled with
zero. Labels are ordered chronologically when the QA report supplies
`startedAt`; unknown times sort last and the per-label failure rate keeps its
denominator explicit. When the same project, file and line carry different test
names across labels, they are listed as **rename candidates** but deliberately
kept as separate identities: a line can legitimately host a different test
later. Expired or absent artifacts remain unknown inputs, never empty results.

## Running with the reliability baseline

```sh
python3 scripts/reliability-baseline.py --repo OWNER/REPO \
  --since 2026-12-13 --until 2026-12-14 \
  --test-results artifacts/pr-1 --test-results artifacts/pr-2 \
  --output baseline.json
```

The Markdown report adds a ranked failing-test table, shared-failure counts,
unknown inputs and truncation warnings. The JSON report carries the full
contract under `test_evidence`. Artifact directories are local downloads; the
script never fetches or executes test code.

Add `--test-results-pr LABEL=PR` to attribute observed AI runner minutes and
remediation markers to a failing signature. The mapping is caller supplied;
co-occurrence is not causation. Unmapped labels, PRs with no baseline record
and all unattributed AI time are reported separately, and minutes remain
wall-clock estimates rather than billing.

Add `--agent-metrics PR=FILE` (repeatable) with `CENTRAL_AGENT_METRICS` log
lines to attribute observed active agent seconds and provider-reported token
usage. Each PR is counted once; null values stay unknown, unreadable files are
reported as errors, and the CLI-reported cost is an estimate, not billing.

## Remaining limitations (#174)

- The list-reporter format does not distinguish an explicit test retry from a
  duplicate line; retry versus rerun versus different revision depends on
  caller-supplied `--metadata`.
- Categories are report-only inferences from available evidence. Application
  regression versus harness versus infrastructure cannot always be established
  and is reported as `unknown`, never invented.
- Rename candidates are surfaced but never merged automatically.
- Artifacts are downloaded by the caller; this tool does not fetch them.
