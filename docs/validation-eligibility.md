# Consumer validation eligibility

`validation-eligibility.yml` is the single shared policy that decides whether a
consumer's expensive pull-request validation should run. Consumers keep their
native event triggers and their application checks; they only route the decision
into those jobs.

## Interface

| Item | Value |
| --- | --- |
| Input | `automation_pr_author` (required): the App identity that authors AI pull requests |
| Output | `run_validation`: `true` unless the event is a verified empty early implementation draft |
| Output | `reason`: short explanation, also printed to the job log |
| Caller job permissions | `contents: read` (the policy is checked out read-only from `job.workflow_sha`) |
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

## Skipped checks and protection

A job skipped by a job-level condition still reports a check run, and GitHub may
treat a skipped required check as satisfied for some protection purposes. The
deferral therefore only applies to a draft that cannot be merged. The Central
merge gate independently rejects skipped, failed, pending or missing check runs
(`required_checks_green` requires an actual `success` for every required check
name), so a deferred draft can never be handed over or auto-merged as if it were
validated.

A draft with no changed files that an owner manually promotes without any push
has never run application validation. Its required checks are skipped, so native
protection can consider them satisfied even though Central's merge gate refuses
the merge. Do not merge such a pull request: push the completed implementation
first. This residual native-protection behaviour is exactly why the shared policy
never defers a push or a non-empty head.

## Consumer integration

The Rudiment callers are the reference integration:

```yaml
  validation-eligibility:
    permissions:
      contents: read
    uses: r0w4n/central-ai-workflow/.github/workflows/validation-eligibility.yml@main
    with:
      automation_pr_author: central-ai-publisher[bot]

  build:
    needs: validation-eligibility
    if: needs.validation-eligibility.outputs.run_validation == 'true'
```

Callers must not duplicate the predicate or interpret lifecycle markers
locally. Required check names and triggers stay with the consumer.

## Evidence

Local unit tests cover the full metadata truth table, the marker-timing case,
checkpoint branch naming, non-pull-request events and the wiring contract that
keeps the policy out of YAML. The Central merge-gate test pins the rejection of
skipped check runs, including a skipped row beside an earlier success, which is
how GitHub retains duplicate check runs for one job name.

Hosted evidence for the empty-draft → completed-push → ready transition requires
an eligible AI pull request in a consumer repository. It is not claimed here;
the shared policy's conservative default is to run validation whenever that
transition is not verifiable.
