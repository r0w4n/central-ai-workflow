# Consumer validation eligibility

`validation-eligibility.yml` is the single shared policy that decides whether a
consumer's expensive pull-request validation should run. Consumers keep their
native event triggers and their application checks; they only route the decision
into those jobs.

## Interface

| Item | Value |
| --- | --- |
| Input | `automation_pr_author` (required): the App identity that authors AI pull requests |
| Input | `required_checks` (optional): JSON list of required check names; explicit input required for callers listening to ready_for_review, matching the review/merge configuration |
| Output | `run_validation`: `true` (run), `false` (verified empty draft or proven reuse) or `blocked` (the required check must fail) |
| Output | `reason`: short explanation, also printed to the job log |
| Caller job permissions | `contents: read`, `checks: read` (read-only checkout at `job.workflow_sha` plus exact-head check runs) |
| Secrets | none |

The reusable workflow performs no API mutation and receives no write scope. It
checks out Central at the immutable `job.workflow_sha`, verifies the checkout
HEAD, and runs `scripts/validation-eligibility/decide.py`.

## Decision

Outside the verified ready-promotion case below, validation **runs** for every event except a pull request that is simultaneously:

- `opened` or `reopened` (never `synchronize`, `ready_for_review`, `closed` or an
  edited event),
- open and a draft,
- authored by the configured automation identity,
- a same-repository head on an `ai/issue-<n>` branch,
- carrying the implementation-pending body marker, and
- reported by GitHub with exactly `0` changed files.

Any missing, empty or unexpected metadata runs validation. A completed
implementation is always pushed, which produces a `synchronize` event, so it is
validated even while the pending marker is still present: the predicate never
infers completion from marker removal. Incomplete implementation checkpoints are
preserved on the separate `ai/checkpoint/issue-<n>` branch, which has no pull
request and therefore produces no validation events.

Manual dispatch, schedules, `main` pushes, human pull requests, fork heads and
preview cleanup are unaffected.

## Ready promotion is never skipped evidence

A `ready_for_review` promotion must not turn a skipped required job into
passing evidence:

- An **empty** head (zero changed files) is `blocked`: nothing was ever
  implemented, so the required check fails with an actionable message instead
  of reporting success.
- Only a same-repository AI App-authored and App-promoted open PR can reuse
  evidence. Human, manual, scheduled and uncertain cases run validation.
- Every configured required check must have a successful primary
  `synchronize` check on the exact head, with a successful eligibility
  check in the same native GitHub Actions run and check suite. The eligibility
  check name binds the PR number, event and base SHA. Mutable PR associations
  returned by GitHub are not used as historical snapshot evidence.
- The current run is excluded. Parallel promotion checks with matching native
  eligibility markers may be pending or successful without invalidating
  primary evidence. They never count as primary evidence themselves.
- Missing, failed, skipped, cancelled, foreign or otherwise unproven evidence
  runs full validation rather than manufacturing a passing check. The live
  target ref must match the event base before and after the evidence read.
  Historical unmarked runs cannot be reused during rollout. A race where
  a sibling marker is not yet visible conservatively runs validation.
- Missing/malformed configuration, missing snapshot metadata or an API failure
  also run full validation. Empty promotion remains blocked.

Callers must therefore wire the required jobs fail-closed (see the Rudiment
reference callers):

```yaml
  code-and-unit:
    name: Code quality, unit tests, and build
    needs: validation-eligibility
    if: always()
    steps:
      - name: Refuse a missing eligibility decision
        if: needs.validation-eligibility.result != 'success' || needs.validation-eligibility.outputs.run_validation == ''
        run: exit 1
      - name: Refuse unproven promotion
        if: needs.validation-eligibility.outputs.run_validation == 'blocked'
        run: exit 1
      # ... real steps gated on run_validation == 'true'
```

## Skipped checks and protection

A job skipped by a job-level condition still reports a check run, and GitHub may
treat a skipped required check as satisfied for some protection purposes. The
deferral therefore only applies to a draft that cannot be merged, and the
required jobs are wired to run (`if: always()`) and fail when the gate did not
produce a decision. The Central merge gate independently rejects skipped,
failed, pending or missing check runs, so a deferred draft can never be handed
over or auto-merged as if it were validated.

## Consumer integration

```yaml
  validation-eligibility:
    permissions:
      contents: read
      checks: read
    uses: r0w4n/central-ai-workflow/.github/workflows/validation-eligibility.yml@main
    with:
      automation_pr_author: central-ai-publisher[bot]
      required_checks: ${{ vars.AI_REQUIRED_CHECKS || '["Integration tests"]' }}
```

Callers must not duplicate the predicate or interpret lifecycle markers
locally. Required check names and triggers stay with the consumer. All promotion callers must explicitly pass the same required_checks expression as the trusted review and reconciliation callers. The consumer-config checker now also rejects missing promotion inputs, in addition to its existing divergent-list checks. A repository variable is preferred; if a consumer uses a fallback, keep the same validated fallback in every caller. Preview-only callers without a ready_for_review trigger need no list.

### Caller topology and conservative trade-off

Every required check eligible for reuse must be produced by a job downstream
of the shared eligibility job **in the same native Actions run and check
suite**. A caller may own several required jobs, and several independent
callers may contribute evidence to one snapshot. Required check names must
be unique to the intended validation jobs. An additional same-named check
from an unmarked run (for example push CI, manual dispatch, merge queue or
a historical attempt) is intentionally not ignored, even if green. Because
the policy reads all attempts, such a row can prevent reuse for that head;
a fresh fully validated head is needed. Unsupported topologies continue
running real validation, not reporting synthetic success.

Each promotion caller receives the same full required-check list as the
trusted merge/review policy. Evidence is assembled across marked runs, and
all required checks must have proven primary success before any caller
reuses validation. A missing, slow, failed or path-filtered check therefore
can cause every caller to run its real suite again. This is an intentional
conservative coupling: one policy, no additional per-workflow check
configuration and no partial reuse. The trusted merge gate still performs
its own independent AND across required checks. Revisit per-workflow reuse
only if measured hosted results show that this trade-off is unacceptable.

The configuration checker recognises conventional block-style trigger
declarations and activity lists (including inline lists and common inline
mappings); it is not a general YAML parser. Comments and job conditions
do not declare promotion activity. GitHub/actionlint remain authoritative
for workflow syntax.

## Evidence

Local unit tests cover the full metadata truth table, the marker-timing case,
checkpoint branch naming, non-pull-request events, promotion refusal of an empty
head, promotion reuse only with complete exact-head success, exclusion of the
current run, and API/config failure defaults. The Central merge-gate test pins
the rejection of skipped check runs, including a skipped row beside an earlier
success.

Roll out Central first, then coordinate consumer caller changes. Existing checks
without the snapshot marker require a real validation run; use a fresh
synchronize event in a controlled consumer for the hosted acceptance test.
The new eligibility check name is not itself a required check: remove any
required-protection entry for the previous fixed eligibility check name,
because a dynamic name containing the PR, base and event will never satisfy it.
Each caller's own required job name must also appear in `required_checks`; the
consumer-config checker compares that list with native protection when a
ruleset or live value is available. The marker is a protected-workflow naming
convention, not a cryptographic attestation: it is trusted only because
workflow-file changes pass protected-path validation. Rollback to the previous
Central revision and caller configuration is conservative: full validation
resumes.

Hosted evidence is a pre-release gate, not a unit-test substitute. Use the
[isolated integration consumer](../examples/integration-consumer/README.md)
with the candidate Central commit pinned by full SHA. The runbook there
includes parallel promotion, check-name and suite association, visibility,
negative evidence and native protection checks. Record exact check-run
metadata and workflow logs as well as the final PR lifecycle. Do not
enable the candidate broadly or close #154 on simulated evidence alone.
