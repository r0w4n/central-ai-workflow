# Onboard a consumer repository

This is the canonical, ordered guide for connecting one repository to Central AI
Workflow. It is technology-agnostic: the consumer owns its application, build,
tests and CI; Central owns authorisation, agent execution, review, recovery and
the guarded merge gate.

Read [compatibility.md](compatibility.md) for the caller interface and
[integration-testing.md](integration-testing.md) before claiming hosted
validation.

## Single-source bootstrap (recommended)

The callers remain separate files because each one is a native GitHub event and
permission entry point. They do not contain duplicated delivery policy: the
reusable workflows own that. What was duplicated was their shared configuration.
Keep it in one file and render every caller:

```sh
git clone --depth 1 https://github.com/r0w4n/central-ai-workflow /tmp/central
cp /tmp/central/examples/consumer-bootstrap.json .
# Edit repository, automation_pr_author, required_checks, ci_workflow_names,
# central_revision and (optionally) watchdog_report.
python3 /tmp/central/scripts/consumer-config/bootstrap.py \
  --config consumer-bootstrap.json --target . \
  --registry ../delivery-registry.json --write
python3 /tmp/central/scripts/consumer-config/bootstrap.py \
  --config consumer-bootstrap.json --target . \
  --registry ../delivery-registry.json --check
```

The helper is idempotent: a second run reports every file unchanged. It writes
the five lifecycle caller files and, when `watchdog_report` is set, the three
delivery-watchdog callers plus one registry entry. It never reads, writes or
prints a secret value; it prints the secret names and native settings the owner
must still configure. Omit `--write` to see the plan first.

Rollback has two independent parts. Reverting the bootstrap pull request (or
deleting the generated callers) rolls back the consumer files. The
delivery-watchdog registry entry lives outside the consumer checkout, so remove
it separately:

```sh
python3 /tmp/central/scripts/consumer-config/bootstrap.py \
  --config consumer-bootstrap.json --target . \
  --registry ../delivery-registry.json --prune-registry --write
```

A stale registry entry is not harmless: the aggregate reports a consumer whose
report is missing as degraded and unhealthy rather than omitting it. Use
`--prune-registry --check` to preview the removal.

Existing consumers are **not** automatically migrated. The helper renders each
caller from the Central example and replaces the whole file; it does not merge
with the consumer's current caller. Consumer-specific values such as
`auto_merge`, `publish_native_statuses`, `remediation_max_attempts`, `setup`,
extra jobs or extra triggers would be reset to the example defaults. Run
`--check` against the consumer checkout, review the complete diff and re-apply
every consumer-specific choice before `--write`. A consumer that does not adopt
the bootstrap keeps its current callers unchanged, because the reusable
workflow interface does not change.

Registering the consumer in the registry is also not the same as covering it:
aggregation only reads a report that the consumer's own delivery-watchdog
callers must produce. When `watchdog_report` is set the bootstrap installs
`delivery-watchdog.yml`, `delivery-watchdog-observer.yml` and
`delivery-watchdog-recovery.yml`. After a hosted audit run, download its
`delivery-liveness-*` artifact and publish it with:

```sh
python3 /tmp/central/scripts/consumer-config/bootstrap.py \
  --config consumer-bootstrap.json --target . \
  --registry ../delivery-registry.json \
  --publish-report report.json --write
```

`--publish-report` validates that the report belongs to the configured
repository and writes it to `watchdog_report` under the registry root. Only
then is the entry a real liveness signal. Until the first report exists the
aggregate shows the entry as degraded and unhealthy, not covered. Publication is
still an owner step: the audit caller uploads a short-lived artifact and does
not write the registry itself.

## Integration inventory

Every remaining consumer field is justified below. Anything that is application
build, test, preview or deployment policy stays in the consumer.

This inventory was reconciled against Central's documented examples and against
both existing consumers' public default branch on 2026-12-16, read-only through
the GitHub API: Rudiment `main` at
`14a2f68beff0d861b3e3450a18823d59bb383de6` and drum-converter `main` at
`e84f9c0c4aa232614de4108f8a681a04cce0e254`. No consumer checkout was modified.

The read is committed as
[`consumer-integration-inventory.json`](consumer-integration-inventory.json):
for every caller it records the workflow path, the Git blob SHA of the exact
file, its native triggers, jobs, `with:` fields and secret names (never a secret
value). The per-consumer rows below were reconciled against that artifact, so a
reviewer can reproduce any row from this snapshot without a consumer checkout.
Fetch a pinned file and verify its blob SHA before reading a value:

```sh
owner_repo=r0w4n/Rudiment
sha=14a2f68beff0d861b3e3450a18823d59bb383de6
file=.github/workflows/opencode-ai-task.yml
gh api "repos/$owner_repo/contents/$file?ref=$sha" --jq '.content' \
  | base64 -d > /tmp/caller.yml
git hash-object /tmp/caller.yml   # must equal the artifact's blob_sha
gh api "repos/$owner_repo/contents/.github/workflows?ref=$sha" --jq '.[].name'
```

Repeat with `r0w4n/drum-converter` and
`e84f9c0c4aa232614de4108f8a681a04cce0e254`. A changed upstream file changes its
blob SHA, which is the signal to re-read the row; the artifact is a point-in-time
record, not a live mirror.

### Recheck record (2026-12-17)

- This revision was reviewed against base
  `2528f846c532ccd4c8e6cf128e00c7a57a2e71f3` (Central `main`) and head
  `b3f4398c86eb76e88189a7c3b329a0470260903c` (PR #338), the pinned snapshot
  for this revision. It supersedes the earlier `94d3c0a3`/`0c6d12b3` and
  `8adfbbbf` reads; the record commit for this revision follows that head and
  is captured by the trusted workflow.
- The revision handoff is run `50024179761` (round 2). The hosted CI runs
  recorded at head `b3f4398` are `50026440559` and `50026440580`; an earlier
  cited CI run `49911628240` was at `0c6d12b`, and independent review run
  `49921083285` produced the previous revision request. That evidence only
  covers those hosted jobs: consumer migration, greenfield enrolment timing,
  hosted backlog dispatch, watchdog aggregation/recovery and end-to-end
  delivery remain unverified and are not claimed.

### Caller entry points and fields

Each caller remains a separate file because it is a native GitHub event and
permission entry point. The fields below are the complete `with:` interface of
the documented examples, plus fields observed in the two consumers.

| Caller | Native entry point | Remaining fields and why the consumer owns them |
| --- | --- | --- |
| `opencode-ai-task.yml` | `issues`, `issue_comment`, `workflow_dispatch` | Event pass-through: `task_mode`, `issue_number`, `pr_number`, `comment_id`, `remediation_event`, `remediation_run_id`, `conflict_head`, `conflict_base`, `dry_run`. Routing: `caller_workflow`, `automation_pr_author`, `approved_base_branch`. Consumer policy: `remediation_max_attempts`, `implementation_max_attempts`, `setup`, `graphify`, `qa_registration_paths`, `dependabot_revision_enabled`, `proposal_paths`, `apply_proposal`. The event values come from the native payload; the rest are repository metadata, bounded-attempt policy, or application preparation and QA descriptors. |
| `adversarial-review.yml` | `issue_comment` | `pr_number`, `comment_id` (event), `automation_pr_author`, `approved_base`, `required_checks` (native protection), `setup`, `sync_before_review`, `auto_merge`, `publish_native_statuses` (risk policy). The advisory-only job keeps `pr_number`, `comment_id`, `automation_pr_author`, `approved_base`. |
| `ai-review-reconciliation.yml` | `workflow_run`, `push`, schedule, `workflow_dispatch` | `automation_pr_author`, `approved_base`, `required_checks`, `review_router` (local review filename), `handover_recovery`, `sync_before_review`, `publish_native_statuses`, `completion_policy` (deployment-mode policy). All are consumer policy or local-name coupling; the reusable workflow owns the recovery logic. |
| `ai-branch-sync.yml` | `workflow_run`, `push`, schedule, `workflow_dispatch` | `automation_pr_author`, `approved_base`, `caller_workflow` (local task filename). |
| `ai-ci-remediation.yml` | `workflow_run` | `automation_pr_author`, `approved_base`, `caller_workflow`, `remediation_max_attempts`, `quiesce_policy`, `pr_number`, `dry_run`. The green-episode job repeats `task_mode`, `pr_number`, `remediation_event`, `remediation_run_id`, `caller_workflow`, `automation_pr_author`, `approved_base_branch`, `setup`, `qa_registration_paths`. |
| `delivery-watchdog.yml`, `delivery-watchdog-observer.yml`, `delivery-watchdog-recovery.yml` | Schedule and owner `workflow_dispatch` | `approved_base`, `owner` (the authenticated Central owner), `automation_pr_author`, `required_checks`, `watchdog_workflow`, `reconciler_workflow` (local filenames; a mismatch makes a heartbeat unknown), `thresholds`/stale seconds, `max_writes`, `dispatch_workflow`. |
| `quality.yml`, `codeql.yml`, `performance.yml` | Consumer CI | Validation-eligibility reads `automation_pr_author` and `required_checks`; the build, test, browser and analysis commands stay consumer-owned. |
| `ai-pr-preview.yml` | Consumer preview/deployment | Preview repository, base URL, comment marker/title, required files and globs, forbidden paths. This is application deployment policy, not Central orchestration. |

| Bootstrap field | Owner | Why it cannot be inferred by Central |
| --- | --- | --- |
| `repository` | Consumer | Registry identity for watchdog aggregation; Central has no global allowlist |
| `automation_pr_author` | Consumer | The installed GitHub App's bot login differs per App installation |
| `approved_base` | Consumer (native) | Default branch metadata, or an explicitly approved base |
| `required_checks` | Consumer | Native protection contexts are consumer policy and may change |
| `ci_workflow_names` | Consumer | Workflow **display names** that produce those contexts differ from the contexts |
| `central_revision` | Consumer | Follow protected `main` or pin one reviewed full SHA |
| `review_mode` | Consumer | Bounded composite review or the advisory-only caller |
| `watchdog_report` | Consumer | Registry location for the published liveness report; setting it also installs the three watchdog callers |

Central permissions are declared per caller in
[compatibility.md](compatibility.md); grant only that interface level.

### Existing consumer reconciliation

Both consumers already install the audit, observer and recovery watchdog
callers. Neither publishes the audit artifact at a registry-relative
`watchdog_report`, so no hosted aggregate showing them healthy is recorded
here. The values below are the consumer-specific configuration that remains
after Central's reusable interface.

**Rudiment** (`main` at `14a2f68`):

- Task: `setup: true`, `qa_registration_paths` for browser, accessibility and
  unit QA, `dependabot_revision_enabled: true`, `approved_base_branch`. These are
  application preparation and project QA descriptors.
- Review, sync and merge policy: `sync_before_review: true`,
  `handover_recovery: true`, `auto_merge: true`,
  `publish_native_statuses: true`, and `required_checks` from
  `AI_REQUIRED_CHECKS`. The checks mirror native protection; the opt-ins are
  owner risk decisions.
- Remediation: `remediation_max_attempts: 3`, `quiesce_policy: reenter`, plus
  the green-episode `setup` and `qa_registration_paths`.
- Preview: preview repository, base URL, comment marker/title, required files
  and globs, forbidden paths. These describe Rudiment's deployment.
- Watchdog: `required_checks` from `AI_REQUIRED_CHECKS` and
  `reconciler_workflow: ai-review-reconciliation.yml`, matching its local file.

**drum-converter** (`main` at `e84f9c0`):

- Task: `proposal_paths` and `apply_proposal` (consumer workflow inputs).
- Review, sync and merge policy: `setup: false`, `auto_merge: true`,
  `publish_native_statuses: true`, `handover_recovery: true`, and
  `required_checks: ["CI"]`. The check matches native protection; the opt-ins
  are owner risk decisions.
- Remediation: `remediation_max_attempts: 3`, plus `pr_number` and `dry_run`
  pass-through.
- Watchdog: `required_checks: ["CI"]` and `reconciler_workflow:
  reconcile-review.yml`, matching its local file.

**Migration:** drum-converter names its callers `reconcile-review.yml`,
`sync-ready-prs.yml` and `ci-remediation.yml`, while the bootstrap writes
`ai-review-reconciliation.yml`, `ai-branch-sync.yml` and `ai-ci-remediation.yml`.
The bootstrap now recognises exactly those three legacy names: `--check` reports
each as `delete` and `--write` removes it in the same reviewed pull request, so
the migrated caller set is the bootstrap set and duplicate orchestration is not
left behind. Other workflow files are never touched. Rudiment already uses the
bootstrap names, so no legacy file is reported for it.

The bootstrap still replaces each caller wholesale: review the complete diff and
re-apply consumer-specific values (`auto_merge`, `publish_native_statuses`,
`remediation_max_attempts`, `setup`, extra jobs or triggers) before `--write`.

Caller filenames read from each consumer's `.github/workflows` at the pinned SHA
(committed at [`consumer-integration-inventory.json`](consumer-integration-inventory.json),
2026-12-16):

| Consumer | Central callers present | After bootstrap |
| --- | --- | --- |
| Rudiment `14a2f68` | `opencode-ai-task.yml`, `adversarial-review.yml`, `ai-review-reconciliation.yml`, `ai-branch-sync.yml`, `ai-ci-remediation.yml`, `delivery-watchdog.yml`, `delivery-watchdog-observer.yml`, `delivery-watchdog-recovery.yml` | Same names; no legacy deletion |
| drum-converter `e84f9c0` | `opencode-ai-task.yml`, `adversarial-review.yml`, `reconcile-review.yml`, `sync-ready-prs.yml`, `ci-remediation.yml`, `delivery-watchdog.yml`, `delivery-watchdog-observer.yml`, `delivery-watchdog-recovery.yml` | Three legacy files deleted; `ai-review-reconciliation.yml`, `ai-branch-sync.yml`, `ai-ci-remediation.yml` created |

Validation of the rendered set is deterministic and Central-owned
(`tests/test_consumer_bootstrap.py`, including legacy deletion and idempotency,
and `scripts/check-caller-compatibility.py`). No consumer checkout was modified
and no consumer CI ran, so the live migration result for either consumer
remains **unverified**; the table records the planned set, not a hosted result.

The plan was reproduced on 2026-12-17 from the pinned files: each caller was
fetched at the pinned SHA (command above) into a throwaway
`.github/workflows` directory, every fetched file's `git hash-object` matched
the inventory's `blob_sha`, the bootstrap configuration used the inventory's
values, and `bootstrap.py --check` reported 8 `update` entries and 0
create/delete entries for Rudiment, and 5 `update`, 3 `create` (the bootstrap
names replacing the legacy files) and 3 `delete` entries for drum-converter.
Reviewing the rendered diff confirmed that `ai-pr-preview.yml`, `quality.yml`
and `ci.yml` are untouched, and that each changed caller is replaced wholesale:
consumer-specific values (`auto_merge`, `publish_native_statuses`,
`remediation_max_attempts`, `setup`, extra jobs or triggers) revert to the
example defaults and must be re-applied after rendering. This is a
deterministic pinned-file migration plan, not a hosted migration.

No consumer-specific field above is duplicated Central policy: each is either a
native event value, a local filename, native-protection metadata, an owner risk
opt-in, or application build/QA/preview configuration.

## 1. Prerequisites

- `gh` authenticated as the repository owner (`gh auth status`).
- An existing repository (public or private) with the intended default branch
  (this guide uses `main`).
- A GitHub App for publication, installed on the consumer. The examples use
  `central-ai-publisher[bot]`; substitute your App's bot login consistently.
- An OpenCode Go API key for the selected model.
- The repository may call public reusable workflows (Central is public; the
  consumer setting is `Settings → Actions → General → Allow all actions and
  reusable workflows` unless a stricter policy explicitly allows them).
- Rulesets are not available on every plan or repository visibility. If the
  ruleset UI is unavailable, use classic branch protection with equivalent
  settings and verify it through the API. Do not proceed with an unprotected
  default branch.

## 2. Create the bootstrap branch first

Never push configuration directly to a protected `main`.

```sh
git clone https://github.com/OWNER/REPO.git
cd REPO
git switch -c bootstrap/central-ai
mkdir -p .github/workflows .github/actions
```

## 3. Configure the GitHub App and secrets

In the App's **Permissions & events → Repository permissions**:

| Permission | Access | Why |
| --- | --- | --- |
| Contents | Read and write | Create and update AI branches |
| Pull requests | Read and write | Create, update and merge AI PRs |
| Issues | Read and write | Verified issue-closure fallback |
| Actions | Read and write | Dispatch bounded recovery/retry runs |

Install the App on the consumer and confirm the repository appears under the
installation's repository access.

Add repository secrets (`Settings → Secrets and variables → Actions`):

| Secret | Required | Use |
| --- | --- | --- |
| `APP_ID` | Yes for revision/remediation/merge; recommended for initial PRs | App authentication |
| `APP_PRIVATE_KEY` | Same as `APP_ID` | App authentication |
| `OPENCODE_GO_API_KEY` | Yes | Agent model access |
| `OPENAI_API_KEY` | Only for the `ai-model:codex` label | Separate OpenAI API credential; a ChatGPT subscription is not one |

Never put a secret in an issue, label, comment or workflow file. `gh secret list`
shows names only.

## 4. Actions permissions

`Settings → Actions → General → Workflow permissions`:

1. Select **Read and write permissions**.
2. Enable **Allow GitHub Actions to create and approve pull requests**.

These are repository settings that workflow YAML cannot change. Central's
authorisation preflight checks them and fails with remediation instructions when
it can detect a problem. Grant only the permissions the callers declare; do not
add repository-wide write access beyond that.

## 5. Labels

```sh
gh label create ai-task        --repo OWNER/REPO --description "Start Central AI implementation" --color 0E8A16
gh label create ai-no-merge    --repo OWNER/REPO --description "Owner hold: no automatic merge"     --color FBCA04
# Optional model selection, created only if used:
gh label create "ai-model:free"         --repo OWNER/REPO --color BFD4F2
gh label create "ai-model:glm-5.3-flash" --repo OWNER/REPO --color BFD4F2
gh label create "ai-model:glm-5.3"       --repo OWNER/REPO --color BFD4F2
gh label create "ai-model:codex"         --repo OWNER/REPO --color BFD4F2
```

Only the repository owner applies `ai-task`; Central revalidates the author,
sender, live label and issue state. `ai-no-merge` may be applied to the PR or its
issue. `ai-model:*` must be applied before `ai-task`, at most one, and selects
the implementation model. `reviewer:*` is a separate optional namespace for the
independent reviewer: at most one, ignored by implementation, with the enabled
aliases listed in `config/review-models.conf`. `no-graphify` is optional when
Graphify is offered.

## 6. One bootstrap pull request

Install every caller together. Rename the Central examples to these consumer
filenames; the names in `workflow_run.workflows`, `caller_workflow` and
`review_router` must agree with them.

| Consumer file | Central source | Purpose |
| --- | --- | --- |
| `.github/workflows/opencode-ai-task.yml` | `examples/generic-opencode-ai-task.yml` | Issue implementation, revision and remediation execution |
| `.github/workflows/adversarial-review.yml` | `examples/bounded-review.yml` | Bounded independent review chain (composite; recommended) |
| `.github/workflows/ai-review-reconciliation.yml` | `examples/reconcile-review.yml` | Missed-event recovery and native statuses |
| `.github/workflows/ai-branch-sync.yml` | `examples/sync-ready-prs.yml` | Base synchronisation and conflict handoff |
| `.github/workflows/ai-ci-remediation.yml` | `examples/ci-remediation.yml` | CI-failure routing, green-episode closure |
| `.github/workflows/quality.yml` | your own CI | Required consumer checks |

`examples/adversarial-review.yml` is the advisory-only alternative to the
composite review caller. Install **one** of them, not both, and keep the same
display name if you switch. Optional extras: `examples/custom-environment-opencode-ai-task.yml`
shows a caller with `setup: true` and a local setup action, and
`examples/generic-graphify.yml` installs the standalone Graphify indexing
workflow. Delivery-liveness monitoring is opt-in: `examples/delivery-watchdog.yml`
is the read-only scheduled audit, `examples/delivery-watchdog-observer.yml` is
the separately scheduled heartbeat observer (it opens one alert issue), and
`examples/delivery-watchdog-recovery.yml` is the owner-dispatched bounded
recovery pass. See [delivery-liveness.md](delivery-liveness.md).

```sh
base=https://raw.githubusercontent.com/r0w4n/central-ai-workflow/main/examples
curl -fsSL "$base/generic-opencode-ai-task.yml"   > .github/workflows/opencode-ai-task.yml
curl -fsSL "$base/bounded-review.yml"             > .github/workflows/adversarial-review.yml
curl -fsSL "$base/reconcile-review.yml"           > .github/workflows/ai-review-reconciliation.yml
curl -fsSL "$base/sync-ready-prs.yml"             > .github/workflows/ai-branch-sync.yml
curl -fsSL "$base/ci-remediation.yml"             > .github/workflows/ai-ci-remediation.yml
```

Then make the configuration explicit in every caller:

- `automation_pr_author`: the App bot login (`central-ai-publisher[bot]`).
- `approved_base`: your default branch (`main`).
- `required_checks`: a JSON list of the **check context names** your protection
  requires, for example `'["Integration tests", "Secondary integration tests"]'`.
  This is not the workflow display name.
- `caller_workflow: opencode-ai-task.yml` in the sync and CI-remediation callers.
- `review_router: adversarial-review.yml` in the reconciliation caller.
- Every `workflow_dispatch` input the router sends must be declared by the task
  caller. In particular, keep `remediation_run_id` (diagnostics only) declared
  alongside `remediation_event` and `remediation_max_attempts`; otherwise GitHub
  rejects the remediation dispatch with HTTP 422.
- `workflow_run.workflows` lists: the **workflow display names** that produce
  those checks, plus `OpenCode AI task` and `Adversarial AI review routing`.
- `auto_merge: false` until the merge gate has been validated live under strict
  protection. Repository auto-merge capability is separate from this input.

Required check names should come from one source. The documented pattern is a
repository variable `AI_REQUIRED_CHECKS` with a literal fallback in every
caller that declares it. All callers must agree.

## 7. Consumer CI

The consumer owns its QA. A minimal technology-independent example:

```yaml
name: CI
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
  workflow_dispatch:
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0   # Central's diff and base checks need history
      - run: ./your-build-and-test-command
```

The workflow **display name** (`CI` above) is what `workflow_run.workflows`
matches. The job/check **context** is what branch protection requires and what
`required_checks` lists. They are different strings.

## 8. Protect `main`

Protection must require a pull request, your check contexts, strict
up-to-date branches, and must block force pushes and deletion. Do not give the
publication App a bypass.

Sequencing avoids a bootstrap deadlock:

1. Open the bootstrap PR and let its CI produce check runs once.
2. Create the ruleset (or branch protection) requiring those exact contexts.
3. Merge the bootstrap PR through the protected path.

An importable template is [`examples/main-ruleset.template.json`](../examples/main-ruleset.template.json).
Replace `CI` with your contexts and `main` with your default branch. If you add
required checks before they have ever run, the bootstrap PR cannot merge.

## 9. General repository settings

| Setting | Recommended | Effect |
| --- | --- | --- |
| Allow auto-merge | Enabled for the capability, **auto_merge input remains false** | Lets GitHub own native auto-merge; Central's gate still decides eligibility |
| Automatically delete head branches | Enabled | Native cleanup after merge |
| Allow squash merging | Enabled | The trusted merge gate uses a squash merge |
| Allow merge commits | Consumer choice | Branch synchronisation creates normal merge commits on PR branches, not on main |

## 10. Preflight checklist

Run these before the first `ai-task`:

```sh
REPO=OWNER/REPO
gh auth status
gh workflow list --repo "$REPO"
gh secret list --repo "$REPO"
gh label list --repo "$REPO"
gh api "repos/$REPO" --jq '{default_branch,allow_squash_merge,allow_auto_merge,delete_branch_on_merge}'
gh api "repos/$REPO/actions/permissions/workflow"
gh api "repos/$REPO/rulesets" --jq '.[] | "\(.id) \(.name)"'
gh api "repos/$REPO/actions/variables" --jq '.variables[] | "\(.name)=\(.value)"'
python3 scripts/consumer-config/check.py --repository "$REPO" .github/workflows/*.yml
```

Also confirm manually: the App is installed on the repository; the `ai-task`
label exists; every `workflow_run.workflows` entry matches a real workflow
display name; every `required_checks` entry matches a real check context in
protection; and all callers pin the same Central revision.

## 11. Dry run and first smoke test

1. Dispatch the task caller with `dry_run: true` for a small open owner issue.
   It performs authorisation, live-issue and duplicate checks only.
2. Create a deliberately tiny issue (one file plus its test) with objective
   acceptance criteria.
3. Apply `ai-task` as the owner.
4. Observe: claim, early draft PR, implementation, required CI, independent
   review, any bounded revision, App-authored ready-for-review promotion.
5. Inspect exact head/base SHAs, check-run names and conclusions, and the
   acceptance record; a green workflow alone is not proof.
6. Apply `ai-no-merge` and confirm the hold is reported and no merge occurs.
7. Only after that evidence, consider `auto_merge: true` for an isolated trial
   under strict protection.

## 12. Merging and keeping the branch current

- The trusted merge gate revalidates the exact head/base, review claim, policy
  and native protection immediately before a squash merge. It never bypasses
  protection.
- After a base change, branch synchronisation updates AI PRs with a normal merge
  commit and reruns CI and review. On a genuine conflict, Central records the
  exact snapshot and dispatches bounded remediation; resolve manually only
  after an escalation.
- If your local branch diverged after a squash merge, do not rebase the merged
  history. Fetch and start the next change from the updated default branch:

```sh
git fetch origin
git switch main && git pull --ff-only
git switch -c next-change
```

## 13. Troubleshooting

For escalation, recovery and owner controls beyond the checks below, use the
[operations runbook](central-maintenance.md#operations-runbook).

| Symptom | Check |
| --- | --- |
| Workflow does not appear | File on the default branch, valid `on:`, Actions enabled, `gh workflow list` |
| `GH013` / protected branch push rejected | You pushed to `main`; use a PR, and check the ruleset/bypass list |
| Required check missing | Exact check context name vs workflow display name; `gh pr checks`; protection configuration |
| Caller starts but jobs skip | Event type/action, label name, issue open/owner-authored/non-PR, job `if` conditions |
| `workflow was not found` | The pinned Central SHA is not reachable from a Central branch; pin a commit on `main` |
| 403 from the API | The job lacks the named scope (`checks: read`, `issues: write`, `actions: write`, ...) |
| Runs queue forever | Concurrency group/`queue` setting and an older run still holding it; cancel stale work |
| Review never starts | Required checks not green on the exact head, active remediation/revision, or no ready PR |
| Merge declined | Read the structured decline: hold, draft, manual acceptance, stale review, base moved or protection |
| Agent changed outside scope | Inspect the scope gate; the trusted validator must block publication |

## 14. Optional project intelligence

A consumer that wants event-driven project analysis commits
`.central-ai/intelligence/<project>.json` and its prompt, then asks the owner to
enable the hosted capability under an approved budget. The mechanism is generic:
the prompt defines objectives, and Central validates the configuration,
capabilities, proposals, deduplication and budgets. Proposals become ordinary
backlog issues; they do not start delivery or grant `ai-task`. Start from the
two examples in [`examples/project-intelligence/`](../examples/project-intelligence)
and read [project-intelligence.md](project-intelligence.md). This is an opt-in
capability, not a required onboarding step.

## 15. What this guide does not prove

Installing callers does not by itself prove a hosted lifecycle. Record a real
trial, its candidate SHA and its check/review/merge evidence before claiming
any scenario passed. Unverified steps must stay marked as such in
[integration-testing.md](integration-testing.md) and
[`integration/scenarios.json`](../integration/scenarios.json).

### Enrolment timing evidence

The proposed target is approximately five minutes of **active owner setup**,
excluding external provisioning (repository creation, App installation
approval) and hosted CI wait. No greenfield enrolment has been recorded
against this guide revision, so the target is not yet proven. Record both
timings when it is:

| Date | Consumer | Active owner time | Hosted wait | Total elapsed | Unavoidable authorisation steps | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| _unrecorded_ | | | | | App installation, secrets, native protection approval | |

The remaining owner steps are unavoidable because each grants authority the
bootstrap must not hold: installing the App authorises repository access,
adding secrets writes credentials that must never pass through the helper, and
approving native protection changes repository policy.

Active time covers editing the bootstrap file, adding secrets and approving
native protection. Waiting for the first hosted run is reported separately and
is not charged to the owner. A subsequent issue must still be delivered without
manual labels, assignment, review or merge under the consumer's approved
policy; record its run and PR links with the timings.
