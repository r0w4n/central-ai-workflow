# Hosted integration drills

`r0w4n/central-integration` is Central's disposable hosted consumer: an
on-demand canary and destructive-drill sandbox. It is not a product, and it is
not a coverage record. There is no standing scenario catalogue and no coverage
percentage. A hosted drill exists only for the request that asked for it, and
its evidence lives on that issue or pull request. Deterministic behaviour
belongs in the local suites; a hosted drill answers what only real GitHub
events, App permissions, checks, protection and merge gates can show.

## Assets and responsibilities

| Asset | Owner | Purpose |
| --- | --- | --- |
| `r0w4n/central-integration` | Central Integration | Disposable consumer, canary and destructive-drill sandbox |
| Its caller workflows | Central AI Workflow contract | Real reusable workflows pinned to one Central commit |
| The drill issue or pull request | The requester | Objective, expected result, exact evidence and cleanup |
| Central AI Workflow issues | Central AI Workflow | Findings raised from a drill |

The fixture stays simple. It must not implement Central behaviour or
orchestrate around it: a drill drives the documented consumer interface and
observes the real result.

## Before a drill

- State the question the drill answers and its pass/fail criteria. "Run the
  workflow and see" is not a drill.
- Get owner authorisation for any destructive step: changing settings,
  protection, pins, or deliberately breaking delivery.
- Check the canary is clean: no open scratch PRs or AI branches, `main` green.
- Never put production data or credentials in the canary.

## Re-pin to current Central main

A drill that needs current Central pins every cross-repository caller in
`central-integration` to one full commit SHA.

1. Resolve current Central main:

   ```sh
   gh api repos/r0w4n/central-ai-workflow/commits/main --jq .sha
   ```

2. In a reviewed fixture pull request, update every
   `uses: r0w4n/central-ai-workflow/...@SHA` in
   `central-integration/.github/workflows/*.yml` to that SHA, consistently,
   and update the candidate line in the canary README. Never mix revisions in
   one drill.
3. Merge through the canary's normal protection. Never bypass it.
4. On the first run, verify `job.workflow_sha` is the pin for each reusable
   call. A pin that no longer resolves must be replaced, not worked around.

No opt-in variable, input or switch is required: the pin is the only switch.

## Run a drill

1. Create one synthetic issue in `central-integration` with the objective,
   expected result, failure signals, evidence to capture and cleanup.
2. Apply only the documented trigger as the owner (`ai-task` for a normal
   implementation, or the specific label, comment or dispatch the drill tests).
   Do not perform work the workflow owns. For a dispatch-only drill, use the
   workflow's documented inputs, for example
   `gh workflow run ai-review-reconciliation.yml --repo r0w4n/central-integration`;
   never dispatch a workflow that is supposed to start from the event under test.
3. Observe the real lifecycle: discovery, claim, branch, draft PR, CI, review,
   revision or remediation, handover, merge and issue closure.
4. Inspect exact head/base SHAs, check-run names and conclusions, job steps and
   comments. A green workflow summary is not a pass.
5. Record the candidate SHA, run/PR/issue links and exact head/base on the
   drill issue.

Destructive actions a drill deliberately needs (introducing a conflict, moving
the base, applying a veto, cancelling a run, breaking a pin, exhausting
retries) must be stated in the drill and performed only as described. They are
allowed here because the repository is disposable; they are never staged in a
production consumer.

## Clean up

Close the scratch PR, delete the AI branch, and close the drill issue once its
evidence is captured. Leave `main` clean.

## Recording a drill

Use `not-run`, `blocked`, `partial`, `passed` or `failed`. `passed` requires the
exact candidate SHA and GitHub evidence links. A pending, cancelled, skipped or
incomplete execution is never `passed`. Record what happened, not what was
expected.

Record at least: canary pin SHA, pin PR, drill issue or PR, run IDs, exact
head/base, check conclusions, status and cleanup. Never paste credentials or raw
model output; redact logs through the existing Central diagnostics. Evidence
must let another agent reconstruct the drill without this conversation.

## Raise findings as Central issues

When a drill deviates from documented behaviour, raise an issue in
`r0w4n/central-ai-workflow` before changing Central code. Include:

- the canary pin (full SHA), drill issue or PR, and run links;
- exact head/base and check conclusions;
- expected versus actual behaviour and the smallest reproduction;
- impact, and whether delivery was stranded.

The canary is evidence, not the fix location. Fix Central in Central, then
re-run the drill on the new pin if needed.

## Drill recipes

Reusable procedures for common questions are in
[integration-drill-recipes.md](integration-drill-recipes.md). A recipe is not a
coverage record: it has no result, and each actual drill is recorded on the
issue or pull request that requested it. The recipe contract is executable:
`scripts/integration-drills/drills.py` evaluates a recorded observation file
into an explicit `passed`/`failed`/`skipped`/`blocked` disposition, requires the
evaluated candidate SHA to match the recorded `candidate_sha`, bounds a
duplicate invocation by `(scenario, candidate, key)` on the verified SHA
(in-process by default, or across commands with `--ledger <path>`), and its
`--self-check` exercises the deterministic fixture matrix:

```sh
python3 scripts/integration-drills/drills.py --self-check
```

## Historical records

[Central Integration #8](https://github.com/r0w4n/central-integration/issues/8)
is a retired status matrix from earlier trials. It is history, not coverage
evidence. There is no maintained catalogue and no central status file; do not
recreate one. Record each drill on its issue or pull request.
