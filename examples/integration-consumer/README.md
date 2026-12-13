# Minimal hosted integration consumer

A disposable repository for exercising the Central delivery lifecycle with
seconds-long validation instead of a real application toolchain. It is a
fixture, not a product: nothing here is required by production consumers.

## What it contains

- `app.py` and `tests/test_app.py`: a tiny Python application whose suite runs
  in under a second.
- `.github/workflows/quality.yml`: the only consumer-owned workflow, using the
  shared validation-eligibility gate exactly as a real consumer does.

Install the production caller examples from `examples/` for the rest of the
lifecycle (`opencode-ai-task.yml`, `adversarial-review.yml`,
`reconcile-review.yml`, `sync-ready-prs.yml`, `ci-remediation.yml`,
`pr-preview.yml`) rather than maintaining divergent copies here.

## Setup (owner action required for the hosted part)

1. Create a private repository (for example `r0w4n/central-integration`) and
   copy this directory into it, including `.github/`.
2. Install the Central automation GitHub App on it and add the same Actions
   secrets a normal consumer uses (`APP_ID`, `APP_PRIVATE_KEY`,
   `OPENCODE_GO_API_KEY`; optionally `OPENAI_API_KEY`).
3. Configure a `main` ruleset requiring the checks declared by the installed
   callers (`Integration tests` for this fixture) and the review/merge settings
   you want to exercise.
4. The fixture passes `required_checks` explicitly, so no repository variable is
   needed; a real consumer may instead rely on `AI_REQUIRED_CHECKS`.

Steps 1-4 are external prerequisites; the programme does not create
repositories, install Apps or change repository permissions on its own.

## Scenarios to exercise

Run each in the integration repository and record the run link, exact head and
observed PR state - a green workflow alone is not evidence:

- successful delivery: issue -> draft PR -> completed push -> green CI ->
  independent review -> ready handover;
- failed CI: a deliberately failing test -> remediation dispatch -> corrected
  push -> new episode closed;
- recovery: cancel a run mid-review, then let reconciliation resume;
- duplicate/stale events: push twice quickly and replay a completion;
- reporting: the deterministic delivery status comment;
- conflict handling: advance `main` under an open AI PR for a clean merge and
  for a text conflict.

## Validation eligibility trial (Central #154)

Use an isolated consumer with the App installed and the approved native
ruleset. Do not use production `main` or existing in-flight PRs to stage
this trial. Before starting, pin **all** Central caller references to the
candidate full commit SHA (including the shared eligibility workflow);
verify `job.workflow_sha` in each hosted run. No need to merge the Central
candidate to test it.

For a representative parallel topology, copy `quality.yml` to a second
workflow, give its workflow and required job distinct names (for example
`Secondary integration tests`), and retain the eligibility dependency and
fail-closed steps. Configure both callers and the trusted review/merge
callers with the same full list
`["Integration tests", "Secondary integration tests"]` and configure the
fixture ruleset accordingly. Do not require the dynamic eligibility job
name itself. Keep auto-merge disabled unless specifically authorised for
the isolated trial.

1. Create an App-authored pending draft on an approved AI task branch via
   the existing implementation flow. Capture the empty-draft eligibility
   decision. Publish a real changed head and observe both synchronize
   workflows run the actual test commands. Record the reviewed head and
   base and successful independent review.
2. Inspect the exact-head native check runs before promotion:

   ```sh
   gh api --paginate --slurp \
     'repos/OWNER/REPO/commits/HEAD_SHA/check-runs?per_page=100&filter=all' \
     --jq '[.[].check_runs[] | {id,name,head_sha,status,conclusion,details_url,app:.app.slug,suite:.check_suite.id}]'
   ```

   Verify the complete eligibility name (including final
   `event=synchronize`, PR number and full base SHA) is not truncated;
   every required job has a successful marker with the same run ID,
   check-suite ID and head SHA. Capture native job URLs; never infer the
   historical base from mutable check-run PR associations.
3. Let the trusted App perform ready handover without changing the head
   or base. Both workflows must receive the native promotion event. Record
   each eligibility log/decision, including whether the other workflow's
   marker was visible while its checks were pending. Confirm both required
   jobs settle successfully with the real test steps skipped, and that
   native protection and trusted reconciliation progress on the unchanged
   snapshot. A green workflow alone is insufficient. If a sibling marker
   is not visible and full validation runs, record it as a failed efficiency
   acceptance case, not as successful reuse; repeat with fresh snapshots to
   investigate visibility races.
4. On separate fresh scratch PRs, test missing or malformed policy,
   a failed/cancelled or missing required check, changed head/base, human
   promotion, and a same-named check from an unmarked run. Confirm real
   validation executes whenever proof is missing, and empty promotion is
   blocked. Include a check without a same-run eligibility marker and
   confirm it cannot establish reuse. Preserve intentional holds and
   branch protection throughout.
5. Record candidate SHA, PR and run links, full marker names, check-suite
   and run IDs, before/after head/base, actual test-step conclusions,
   native protection result and independent review/merge disposition.
   Report any metadata-format mismatch, truncation, visibility race or
   residual rerun. Only successful unchanged-snapshot reuse with intact
   protections satisfies #154; partial evidence must be labelled as such.

## Isolation

The fixture has no production data, no deployment and no credentials beyond
the consumer secrets above. Its workflows run only on its own PRs. Keep it
private if the App token is installed there, and never reuse production
repository secrets in it.
