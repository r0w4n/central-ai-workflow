# Hosted integration testing

`central-integration` is the disposable hosted consumer used to exercise the real
Central workflow. The durable scenario catalogue is
[`integration/scenarios.json`](../integration/scenarios.json); this document is
its contract.

## Assets and responsibilities

| Asset | Owner | Purpose |
| --- | --- | --- |
| `integration/scenarios.json` | Central AI Workflow | Version-controlled scenario catalogue, statuses and evidence links |
| `scripts/check-integration-catalogue.py` | Central AI Workflow | Schema, identity, status and evidence validation |
| `central-integration` issues | Central Integration | One synthetic issue per executed scenario |
| Central-generated PRs | Central AI Workflow | Observable test outcome; never edited by the tester |
| Central AI Workflow run logs | Central AI Workflow | Authoritative execution evidence |

Central Integration stays a simple, isolated fixture. It must not implement
Central behaviour or orchestrate around it: test scenarios drive the documented
consumer interface (labels, comments, dispatches, base moves) and observe the
real result.

## Candidate pinning

Every reusable workflow call in Central Integration is pinned to one full
Central commit SHA, consistently. The current intended candidate, the pinning
pull request and any blocker are recorded in the catalogue's `candidate` block
and in the Central Integration README.

- Update the pin only through a reviewed fixture pull request.
- Record the exact candidate SHA with every result.
- Never mix candidates within one scenario execution.
- Re-run affected scenarios after a candidate correction.
- A pin whose commit is no longer resolvable must be replaced, not worked
  around.

## Statuses

| Status | Meaning |
| --- | --- |
| `untested` | No execution on the recorded candidate |
| `blocked` | Cannot execute; `blocked_by` states the exact dependency |
| `partial` | Some observable evidence; success criteria not established |
| `passed` | Every success criterion is supported by recorded evidence |
| `failed` | Expected behaviour was not observed; raise a Central defect |

A green workflow conclusion alone is not `passed`. A pending, cancelled,
skipped or incomplete execution is never `passed`.

## Executing one scenario

1. Select an `untested` scenario whose preconditions can be satisfied.
2. Create a synthetic Central Integration issue describing the scenario and
   the objective acceptance criteria. Include the catalogue ID.
3. Apply only the documented trigger (`ai-task`, an owner comment, a label or
   a dispatch). Do not perform work the workflow owns.
4. Observe the actual lifecycle: discovery, claim, branch, draft PR, CI,
   review, revision/remediation, handover, merge, issue closure and cleanup.
5. Inspect exact head/base SHAs, check-run names and conclusions, job steps and
   relevant comments. Do not trust only the displayed summary.
6. Record the result in the catalogue: status, `candidate_sha`, GitHub
   `evidence_links`, the synthetic issue/PR, and any notes.
7. On a deviation, raise a Central AI Workflow defect issue with the candidate
   SHA, run/PR links and a reproducible scenario before changing code.
8. Clean up: close the scratch PR, delete AI branches, and close the synthetic
   issue when it has no further value. Terminal merged scenarios need no
   cleanup.

External actions that a scenario deliberately requires (introducing a
conflict, applying a veto label, cancelling a run, moving a target branch) must
be stated in the scenario and performed only as described.

## Evidence

Each executed scenario records GitHub URLs for the relevant run, PR, issue,
check suite or comment. Never paste credentials or raw model output. Redact
logs through the existing Central diagnostics. Evidence must let another agent
reconstruct what happened without this conversation.

Historical hosted results before this catalogue live in
[Central Integration #8](https://github.com/r0w4n/central-integration/issues/8).

## Validation

```sh
python3 scripts/check-integration-catalogue.py integration/scenarios.json
python3 -m unittest discover -s tests -p 'test_integration_catalogue.py'
```

The validator rejects duplicate IDs, unknown areas or statuses, missing
required fields, unbacked `passed`/`partial`/`failed` statuses, non-GitHub
evidence links, `blocked` without a reason, and an area with no scenario.
