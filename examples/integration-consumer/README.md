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

## Isolation

The fixture has no production data, no deployment and no credentials beyond
the consumer secrets above. Its workflows run only on its own PRs. Keep it
private if the App token is installed there, and never reuse production
repository secrets in it.
