# Deterministic delivery reporting

## Objective

Give the owner one immediate, consistent operational view on the pull request:
what is running, where delivery stopped, and which workflow and job to inspect.
The report is observational. It never authorises work, dispatches a workflow,
changes a merge decision, weakens validation or invokes a model.

## Chosen mechanism

One sticky pull-request comment is maintained by a shared implementation:

- `.github/actions/delivery-status/action.yml` is the small composite interface.
- `scripts/delivery-report/delivery-status.sh` is the stable shell wrapper.
- `scripts/delivery-report/report.py` owns state merge, rendering and publication.

The action is invoked only by trusted workflow stages that already hold a
pull-request write token and a trusted central checkout. Untrusted agent jobs
never invoke it, including in steps after the agent. There is no external
service, heartbeat, polling loop or AI call.

GitHub Actions execution state is the authoritative evidence. The `reconcile`
mode reads the pinned workflow run and its jobs from the Actions API and records
the real job status, conclusion, timestamps, duration and job link. Explicit
stage transitions are recorded by trusted jobs that already know the outcome
(publication, review handover, merge, branch synchronisation and so on).

### Why this is the simplest secure option

- It reuses the existing trusted jobs, checkout, and `GITHUB_TOKEN`; no new
  credential or trust boundary is introduced.
- It adds no workflow runs: reporting happens inside the stages that already
  exist.
- It uses native GitHub execution records instead of inferring status from agent
  output.
- It consolidates formatting, state interpretation and publication in one
  implementation instead of editing each status script independently.
- A composite action is used as the interface, but it is explicitly not treated
  as a security boundary. Credential isolation comes from where it is invoked.

## State and update model

The comment begins with `<!-- central-ai-delivery-status pr=<n> -->` and carries
a hidden, bounded machine-readable state block. Records contain the stage,
status, repository run ID, run attempt, workflow and job names, timestamps,
duration, links, model/effort, round, reason and next action.

- **One comment per PR.** Duplicate events merge into the existing record.
- **Idempotent rendering.** Identical state produces an identical body and no
  API write.
- **Stale protection.** A record from an older run cannot replace the current
  execution of a stage. Explicit terminal or blocked outcomes outrank a later
  generic run reconciliation.
- **Blocker visibility.** An explicit blocked stage takes precedence over later
  unrelated activity. The latest activity is displayed separately. Starting a
  retry or observing a generic successful workflow does not resolve the blocker;
  a newer explicit success for that stage does. Retain the relevant outcome
  during state pruning. This is a reporting rule only, not merge eligibility.
  Existing comments without a recorded blocker are not reconstructed by this
  rule, and a stage must emit explicit success to clear its blocker.
- **Concurrent protection.** The state is re-read and merged immediately before
  writing. A bounded record cap keeps the comment small.
- **Correct association.** Publishing verifies the repository, PR number, head
  repository and approved `ai/issue-<n>` branch before writing.
- **Trusted author only.** Only bot-authored comments carrying the marker are
  read. A user-authored lookalike is ignored.

## Stage coverage

| Delivery stage | Reporting source |
| --- | --- |
| Authorisation | Run/job reconciliation from the task workflow after the early PR exists |
| Early PR creation | `prepare` reconciliation in the task workflow |
| Implementation | `implementation` stage records and run reconciliation |
| Artifact validation | `artifact-validation` stage in the publish job |
| Publication | `publication` stage in the publish job |
| Independent review | Bounded-review prepare/final plus review-worker reconciliation |
| Revision | Task-stage reconciliation for revision runs |
| CI remediation | Task-stage reconciliation for remediation runs |
| Branch synchronisation | `branch-sync` stage for meaningful sync outcomes only |
| Reconciliation | `reconciliation` stage for explicit handover/merge recovery |
| Handover | `handover` stage after a verified ready transition |
| Merge | `merge` stage in the bounded-review merge and reconciliation jobs |

Routine reconciliation scans, rejected requests, duplicate no-ops and
`scheduled` no-op syncs are not reported. Existing authoritative records
(independent review findings, acceptance assessments, revision/remediation
lifecycle markers and claim provenance) remain separate and unchanged.
The independent-review stage also records meaningful recovery progress:
a durable reservation appears as `waiting` (never as a started review), the
review request as `started`, and a recovery escalation as `blocked`. Machine
records such as reservation, consumption and review-request markers remain the
authoritative coordination state; the sticky comment is presentation only.

## Current-snapshot lifecycle view

The sticky comment now separates **current-snapshot gates** from historical
Central execution records. Publication and meaningful branch sync initialise a
pending view, and subsequent writes invalidate evidence when HEAD or the PR
base changes. The existing native-status reconciliation job (for consumers
opting into native statuses) reads configured required check runs for the exact
HEAD and reuses its engineering-review and AI merge-eligibility decisions.
Missing, skipped, cancelled and ambiguous duplicate checks are not passes.
Explicit Central blockers remain visible; owner holds and recorded remediation
are distinguished from ordinary CI waiting. A verified merged/closed PR takes
precedence over historical blockers. Snapshot writes recheck live PR identity
before and after publication; the existing bounded retry handles observed races.

The view is observational and does not introduce a workflow, polling loop or
model call. It refreshes on existing CI completion, base push, scheduled and
manual reconciliation events, not every check transition. Existing merge and reconciliation outcome hooks
can also publish a verified terminal snapshot after GitHub closes the PR.
A manual closure with no subsequent reporting hook is not guaranteed to refresh
the comment: native-status discovery scans open PRs only. A successful merge
job exit alone does not establish that GitHub merged the PR.
The evidence timestamp
describes when the displayed evidence was first observed; unchanged evidence
does not cause comment churn. Native GitHub merge requirements remain separate.
The existing reconciliation status job requires checks read and pull-request
write permissions (already granted to the reusable workflow by Rudiment).

## Read-only diagnosis and retained evidence

`report.py diagnose` reconstructs one delivery from the existing delivery-status
state and trusted lifecycle markers. It does not write a comment, dispatch work,
change a merge decision or call a model. Given a PR or issue URL (or `--repo`
with `--pr`/`--issue`) it prints one machine-readable JSON record:

```bash
python3 scripts/delivery-report/report.py diagnose \
  https://github.com/OWNER/REPO/pull/120 --retain-dir /secure/diagnostics
```

The record carries the target and stable snapshot key, correlated runs and
attempts, observed stages and blockers, significant transitions (with stale and
duplicate records separated), observed models, per-stage attempt and duration
coverage, causal failure signatures with an observed/inferred classification,
sanitised evidence links, terminal disposition and the smallest safe next action.
Every category is also listed as `observed`, `inferred` or `unavailable` with a
completeness score. A missing artifact is `unavailable` with a null value, never
zero, success or a skipped stage.

Only bot-authored markers are read; owner commands are counted separately for
the reliability fields (manual interventions, orphan age and delivery time) with
their denominators and coverage. Free text is bounded and redacted for
credentials, addresses and mentions, and raw prompts or model output are never
included. The `--input` option replays a JSON evidence fixture offline, which is
how deterministic regressions exercise the same code without GitHub access.

`--retain-dir` writes one private (`0600`), bounded, expiring record outside
ephemeral runner temp. Reading refuses a symlink, unexpected owner, group/other
permissions, an oversized file, a wrong schema or an expired record. Retention
defaults to 30 days and is capped at 365. Use access-controlled storage only
where it is already approved; otherwise keep the redacted structured record in
the approved location. Truncation is explicit in the record rather than silently
dropping evidence. This is diagnostic support for existing stages and for the
#237 reliability inputs, not a new controller or dashboard.

## Failure handling

- A reporting API or state failure is logged as a warning and does not fail the
  delivery workflow. Tests can opt into `DELIVERY_STRICT=1`.
- Report steps use `continue-on-error: true` and never dispatch, retry or
  restart AI work.
- Terminal job states come from the Actions API, not only from a cleanup step.
  A final `always()` reporting job reconciles jobs that completed, failed,
  timed out or were cancelled. Runner loss or a fully cancelled run remains
  covered by the existing reconciliation workflows on their next scan.
- Missing run or job data is left unknown or recorded as a failed terminal
  reconciliation; it is never invented as success.
- Out-of-order and duplicate events merge by run, attempt, stage and job.
- A closed or merged PR can receive terminal records; new start records are
  refused for a non-open PR.
- Reporting failures cannot change merge eligibility because the reporter has
  no merge or authorisation capability.

## Security constraints

- The reporter only runs in trusted jobs with pull-request write permission.
- The agent runner never receives the reporting token or the composite action.
- The reporter receives no model credential.
- The action only writes one marker-owned comment; it cannot edit authoritative
  review, remediation, revision or claim comments.
- The reporter validates the PR association before writing.

## Compatibility

No existing lifecycle marker is renamed or reinterpreted. The delivery comment
uses a new marker and hidden state block. Review, remediation, revision,
handover and merge policies continue to read their existing records.

## Validation evidence

- Python regression tests in `tests/test_delivery_report.py` cover initial
  publication, terminal transitions, duplicates, stale and concurrent updates,
  PR association, links, API failure, partial execution failure, cancellation
  mapping and bounded state.
- `scripts/delivery-report/test-delivery-status.sh` covers the stable shell
  interface, no-PR no-op and non-blocking failure.
- Static workflow assertions in `scripts/opencode-ai-task/test-workflow.sh`
  verify the shared action is wired only into trusted stages.

## Known gaps

- Hosted end-to-end validation of this reporting change, including a real
  cancellation, was not performed in a consumer repository. Central unit and
  workflow checks are the available evidence; the remaining hosted validation
  is explicitly unverified.
- The first draft PR can still trigger the consumer's normal pull-request
  workflows once on the unchanged base, as documented in the main README.
- A run that is force-cancelled before any `always()` job executes is repaired
  by the next reconciliation scan rather than instantly.
