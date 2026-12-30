# Consumer compatibility contract

Central's reusable workflows are a cross-repository interface. This contract
lists what a consumer caller must provide. GitHub validates a caller's granted
permissions **statically for every called workflow**, even when an input is
false or a job would be skipped, so an omitted permission can startup-fail the
whole caller.

`*` marks a required input or secret. Permission levels are the maximum any
called job may request; the caller must grant at least that level.

| Reusable workflow | Required inputs | Required secrets | Caller job permissions | Main outputs |
| --- | --- | --- | --- | --- |
| `adversarial-review.yml` | `pr_number`, `automation_pr_author`, `approved_base` | none (`OPENCODE_GO_API_KEY`, `OPENAI_API_KEY`, `APP_ID`, `APP_PRIVATE_KEY`, `CENTRAL_MODEL_APP_ID`, `CENTRAL_MODEL_APP_PRIVATE_KEY` optional) | `contents: read`, `issues: read`, `pull-requests: write`, `actions: read` | `decision`, `handoff_id`, reviewed head/base/context, `review_claim_id` |
| `bounded-review.yml` | `pr_number`, `automation_pr_author`, `approved_base`, `required_checks` | `OPENCODE_GO_API_KEY`, `APP_ID`, `APP_PRIVATE_KEY` (`OPENAI_API_KEY`, `CENTRAL_MODEL_APP_ID`, `CENTRAL_MODEL_APP_PRIVATE_KEY` optional) | `contents: write`, `issues: write`, `pull-requests: write`, `checks: read`, `actions: write`, `statuses: write` | `merge_candidate`, head/base, `handover` |
| `reconcile-review.yml` | `automation_pr_author`, `approved_base`, `required_checks` | none required (`APP_ID`, `APP_PRIVATE_KEY` optional for handover recovery) | `contents: read`, `issues: read`, `pull-requests: write`, `checks: read`, `actions: write`, `statuses: write` | none (status publication) |
| `reconcile-and-recover.yml` | `automation_pr_author`, `approved_base`, `required_checks`, `owner` | none required (`APP_ID`, `APP_PRIVATE_KEY` optional; required for handover recovery) | `contents: read`, `issues: write`, `pull-requests: write`, `checks: read`, `actions: write`, `statuses: write` | none (status publication and bounded recovery) |
| `ai-policy.yml` | `automation_pr_author`, `approved_base` (`caller_workflow` for a targeted requeue) | none | `contents: read`, `issues: read`, `pull-requests: read`, `actions: write`, `statuses: write` | none (status publication) |
| `sync-ready-prs.yml` | `automation_pr_author`, `approved_base`, `caller_workflow` | `APP_ID`, `APP_PRIVATE_KEY` | `contents: read`, `issues: read`, `pull-requests: write`, `actions: write` | conflict reservation |
| `validation-eligibility.yml` | `automation_pr_author` (`required_checks` for ready_for_review callers) | none | `contents: read`, `checks: read`, `actions: read` (native job attempt lineage, #626) | `run_validation`, `reason` |
| `ci-remediation.yml` | `automation_pr_author`, `approved_base`, `caller_workflow` | none | `contents: read`, `pull-requests: read`, `issues: read`, `actions: write`, `checks: read` | `green_pr` |
| `pr-preview.yml` | `preview_repository_owner`, `preview_repository_name`, `preview_base_url`, `comment_marker` (`artifact_name` for publish) | `APP_ID`, `APP_PRIVATE_KEY` | `contents: read`, `pull-requests: write` | none |
| `opencode-ai-task.yml` | task-specific (`task_mode`, issue or PR identity) | `OPENCODE_GO_API_KEY`; `APP_ID`, `APP_PRIVATE_KEY` required for revision/remediation (`CENTRAL_MODEL_APP_ID`, `CENTRAL_MODEL_APP_PRIVATE_KEY`, `OPENAI_API_KEY` optional) | `contents: write`, `issues: write`, `pull-requests: write`, `checks: read`, `actions: write` | task and publication results |
| `graphify.yml` | none | none | `contents: read` | graph artifact |

> **Interface change (#677, read-only addition):** the `route` job of
> `ci-remediation.yml` now also requires `issues: read`. This is a
> caller-visible change: before adopting this Central revision, a consumer's
> `route` job must grant `issues: read` (the router reads the linked ai-task
> issue to honour `ai-no-merge` and owner-assignment holds; an unreadable
> issue read fails closed, so an un-migrated caller skips remediation for its
> AI PRs instead of dispatching). Update the consumer caller in the same
> reviewed PR that re-pins the workflow, following
> [RELEASING.md](RELEASING.md): merge Central first, update the thin caller
> to the reviewed SHA (or `@main`) with the added permission, and run the
> controlled live trial. `scripts/check-caller-compatibility.py` reports the
> missing scope for an un-migrated caller.

Optional inputs and their defaults are declared in each workflow's
`on.workflow_call` block; a consumer must not assume an input that is not
declared there.

## Consumer configuration ownership

One value has one authoritative owner. Central interprets and validates generic
inputs; the consumer declares project-specific choices in its caller workflows
or native repository settings.

| Value | Owner | Mechanism | Validation |
| --- | --- | --- | --- |
| Automation PR author | Consumer | Literal `automation_pr_author` in every Central caller | Must be identical everywhere; a mismatch fails the configuration check |
| Approved base branch | Consumer (native) | `github.event.repository.default_branch` | Literal-base drift is a configuration-check failure |
| Required check names | Consumer | Repository variable `AI_REQUIRED_CHECKS` with a documented literal fallback while the variable is unset | Every caller must agree; the check compares them with the native ruleset contexts |
| Remediation attempt budget | Consumer | `remediation_max_attempts` (Central default `3`) | Must be one value across callers that declare it |
| Per-run reported-cost ceiling | Consumer | Repository variable `CENTRAL_RUN_COST_CEILING_USD` (Central default `5` USD) | Must be a non-negative finite number; invalid, negative, `nan` or infinite values fail closed and stop agent retries |
| Review / merge opt-ins | Consumer | Explicit booleans (`sync_before_review`, `auto_merge`, `handover_recovery`, `publish_native_statuses`, `dependabot_revision_enabled`) | Central validates the consequences; never inferred |
| Caller permissions | Consumer | Per-job `permissions:` | Static caller/interface check |

`scripts/consumer-config/check.py` validates a consumer checkout:

```sh
python3 scripts/consumer-config/check.py --default-branch main \
  --repository owner/repo .github/workflows/*.yml
```

It fails closed for conflicting, malformed, empty or duplicate values, and for
divergence between the required checks and the native policy contexts (missing
or extra). `--repository` reads the live `AI_REQUIRED_CHECKS` value and every
applicable ruleset plus classic protection; the checker refuses to guess when
the effective variable or the complete native policy cannot be read. When the ruleset cannot be read it says so explicitly rather
than assuming native protection matches; pass `--ruleset` with an exported
ruleset JSON where `administration: read` is unavailable. Missing values never
silently drop a mandatory check: the Central review gate validates the
`required_checks` input itself and refuses to proceed on an empty or malformed
list.

## Central model variables

The reusable workflows read these optional repository variables from
`r0w4n/central-ai-workflow`:

| Variable | Role |
| --- | --- |
| `CENTRAL_AI_MODEL` | Implementation, revision, and remediation model |
| `CENTRAL_AI_REVIEW_MODEL` | Reviewer model |
| `CENTRAL_AI_ESCALATION_MODEL` | Optional escalation model for one revision attempt after the bounded workhorse attempts fail; validated against the workhorse allowlist. If unset, the failed revision reports the unset escalation note visibly. |

An absent variable uses the existing allowlisted default. A configured value
outside that role's allowlist fails closed. The workflow mints an installation
token restricted to `actions_variables: read`; the GitHub App must be installed
on `r0w4n/central-ai-workflow` and granted repository **Variables: read** there.
The owner must approve that installation permission before rollout.

`CENTRAL_MODEL_APP_ID` and `CENTRAL_MODEL_APP_PRIVATE_KEY` are optional and
separate from publication credentials (`APP_ID` / `APP_PRIVATE_KEY`). If the
dedicated pair is absent, the trusted reader uses the existing `APP_ID` /
`APP_PRIVATE_KEY` pair, so existing callers need no new secret mapping. The App
used for the read must be installed on Central with Variables: read; the owner
must grant and approve that permission. Without either credential pair, model
variables are not read and existing defaults remain in effect. These secrets
are used only in trusted variable-reader and publication steps, never in
consumer setup or agent execution. See `examples/adversarial-review.yml` for
the dedicated-secret mapping.

`APP_ID` and `APP_PRIVATE_KEY` are conditionally required by
`opencode-ai-task.yml` for revision and remediation modes, because those modes
must publish a revision that retriggers consumer checks. They remain optional
for ordinary implementation-mode callers.

Minimal onboarding for a new consumer is therefore: default branch configured,
one automation App identity, one repository variable (or explicit input) for the
required checks, explicit review/merge opt-ins, and caller permissions that
match the interface table above. No new configuration format is introduced.

## Release model

- **Default: follow protected central `main`.** This is the owner's preferred
  simple adoption path. Every merged central change was reviewed and passed the
  required checks, and each run records an immutable `job.workflow_sha`.
- **Strict reproducibility: pin every related caller to one reviewed 40-character
  central commit SHA.** This is the fastest rollback and is required when a
  consumer must not receive central changes until it has validated them.
- **Tags are optional anchors, not a promotion gate.** An annotated tag on a
  validated commit gives a human-readable rollback reference, but tags can be
  moved, so a SHA pin is the authoritative immutable reference. No release
  workflow, canary service or promotion automation is introduced.
- Never pin to an unmerged branch or rely on a mutable tag for protection.

## Rollout checklist

1. Open the central PR; run the required `review-policy` and security
   regression checks and obtain the required central approval.
2. Run `python3 scripts/check-caller-compatibility.py examples/*.yml` and, with
   a consumer checkout, `python3 scripts/check-caller-compatibility.py
   --central-root <central> <consumer>/.github/workflows/*.yml`. The check
   follows nested reusable-workflow calls, so a consumer router that declares a
   compatible boundary but under-grants a workflow it calls is rejected too.
   Inventory the consumer with `python3 scripts/consumer-config/footprint.py
   --central-only <consumer>/.github/workflows`; see
   [consumer-footprint.md](consumer-footprint.md).
3. If permissions, events, concurrency, inputs, secrets or publication changed,
   update every related consumer caller in a coordinated PR before broad
   rollout. Grant the minimum permission; never grant a consumer workflow token
   a permission that belongs to the publication App.
4. Merge central first, then the consumer caller. Watch the first run for
   `startup_failure`; a startup failure means a static caller/interface
   mismatch, not a flaky job.
5. Verify the resolved `job.workflow_sha`, exact head/base, the normal happy
   path, owner hold and release, missed-wakeup recovery and a duplicate no-op.
6. Record the run links and the observed outcomes. A green workflow alone is
   not proof that delivery completed.

## Rollback checklist

1. Fastest: change all related consumer `uses:` references back to the prior
   reviewed central SHA (or protected `main` if the defect is fixed there) in
   one consumer PR. Do not leave callers on mixed releases.
2. Alternatively, revert the central merge commit through a new reviewed PR.
   Never force-push central `main`.
3. Keep the caller permissions at the union required by the *older* workflow
   during rollback; remove extra permissions only after the rollback run
   succeeds.
4. Re-run the compatibility checker and verify a normal consumer run before
   closing the rollback.

## What still requires the owner

- Approving changes to the publication GitHub App's repository permissions and
  the installation approval prompt.
- Approving a consumer PR when its protection requires it.
- Deciding any model policy or paid-model authorisation.
- Enabling a native merge queue or auto-merge. Central does not enable either.

## Evidence and unvalidated transitions

- The checker covers all seven example calls and was run against the controlled
  consumer's 13 caller workflows with no mismatch.
- It found a real pre-existing gap: `examples/adversarial-review.yml` did not
  grant `actions: read` required by the review workflow. It is fixed here.
- Hosted conflict recovery (#61), live event delivery, App permission changes
  and branch-protection behaviour remain consumer-environment validations, not
  local proofs. No startup failure attributable to incompatible permissions
  occurred during this programme's central PR runs, but that is not a broad
  consumer trial.

## Dispatch payload validation (#623)

`scripts/check-caller-compatibility.py` reads trusted production dispatch
sources (the maintenance scheduler and the recovery driver's input builder) and
validates each transition with its own payload: the scheduler implementation
fields, the driver revision fields, and the driver remediation fields are never
merged. A route that accepts `pr_number` for another purpose is not blocked for
an implementation dispatch. Each payload is checked for required inputs, types,
choice options, and that every declared input value actually forwards
`inputs.<name>` for a `workflow_dispatch` event and the selected task mode
through the reusable task route, including separate mode-specific jobs and
repository-local reusable routers. A conditional branch taken only on another
event drops the value; an unsupported forwarding expression is reported as
unknown, never verified. It never treats a candidate workflow as authority.
Consumer-specific route filenames are accepted because a route is identified by
its declared contract, not by assuming Central's own filename.

Failures include a precise proposed caller delta: declare the missing input and
forward it, add or fix the dropped forwarding value, align the type/options, or
align the literal `required_checks` inventory with the configured policy.
Compatible thin callers that expose only the scheduler implementation contract
stay valid. Driver revision and remediation fields are required only when the
driver is dispatching that transition with trusted evidence. A revision
dispatch without trusted `comment_id` or `continuation_handoff_id` evidence is
rejected before dispatch. The driver validates its exact payload against the
installed caller route before POST; a known incompatibility is a definite
rejection, while transport failures and 5xx responses stay ambiguous.

The maintenance scheduler validates the installed caller manifest at the exact
delivery ref and reads the reusable workflows it names at their pinned
revision, including repository-local reusable calls (a consumer router or
Central's own local task call) resolved against the installed caller's
repository and ref. It walks required and extra inputs, secrets, nested calls
and job permission ceilings against that installed revision, not the running
checkout, and follows the selected nested chain for payload forwarding. It
compares literal `required_checks` values with the configured policy, read from
the trusted environment or the consumer repository variable and decoded once
for both the scheduler and the recovery driver entrypoints. A known incompatible
route avoids the doomed dispatch and no label or grant is written. An identical
already-rejected payload is suppressed before any label or grant write, so
repeated unchanged wakes do not burn attempts. A rejection record carries the
installed caller digest and the reusable revision-chain digest; a changed caller
or changed reusable revision (including a downstream fix behind `@main`) is a
verified correction and resumes once. Unreadable or unparseable manifests
remain unknown and fall through to the definitive HTTP 422 path, which records
a rejected grant, suppresses identical still-unknown attempts, preserves
ambiguity protection and resumes once after the route becomes readable and
passes the verified contract check.
