# Consumer validation eligibility

`validation-eligibility.yml` is the single shared policy that decides whether a
consumer's expensive pull-request validation should run. Consumers keep their
native event triggers and their application checks; they only route the decision
into those jobs.

## Interface

| Item | Value |
| --- | --- |
| Input | `automation_pr_author` (required): the App identity that authors AI pull requests |
| Input | `required_checks` (optional): JSON list of required check names, used to prove exact-head evidence on promotion |
| Output | `run_validation`: `true` (run), `false` (verified empty draft) or `blocked` (the required check must fail) |
| Output | `reason`: short explanation, also printed to the job log |
| Caller job permissions | `contents: read`, `checks: read` (read-only checkout at `job.workflow_sha` plus exact-head check runs) |
| Secrets | none |

The reusable workflow performs no API mutation and receives no write scope. It
checks out Central at the immutable `job.workflow_sha`, verifies the checkout
HEAD, and runs `scripts/validation-eligibility/decide.py`.

## Decision

Validation **runs** for every event except a pull request that is simultaneously:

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
- A **non-empty** head is reused (`false`) only when every name in
  `required_checks` already has a completed `success` on the exact head, and no
  attempt of that name failed, was skipped, was cancelled or is still pending.
  The check-run listing excludes the current run's own in-progress rows.
- Otherwise it is `blocked` with the offending check names. It never silently
  reruns the expensive suites, and it never accepts stale evidence.
- Missing/malformed `required_checks`, a missing head SHA, or an API failure run
  validation (`true`) rather than suppressing it.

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
locally. Required check names and triggers stay with the consumer.

## Evidence

Local unit tests cover the full metadata truth table, the marker-timing case,
checkpoint branch naming, non-pull-request events, promotion refusal of an empty
head, promotion reuse only with complete exact-head success, exclusion of the
current run, and API/config failure defaults. The Central merge-gate test pins
the rejection of skipped check runs, including a skipped row beside an earlier
success.

Hosted evidence for the empty-draft → completed-push → ready transition and for
the gate-failure path requires an eligible AI pull request in a consumer
repository. It is not claimed here.
