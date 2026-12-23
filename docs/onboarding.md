# Onboard a consumer repository

This is the canonical, ordered guide for connecting one repository to Central AI
Workflow. It is technology-agnostic: the consumer owns its application, build,
tests and CI; Central owns authorisation, agent execution, review, recovery and
the guarded merge gate.

Read [compatibility.md](compatibility.md) for the caller interface and
[consumer-footprint.md](consumer-footprint.md) for the thin-caller rule before
adding workflow logic to a consumer.
Read [integration-testing.md](integration-testing.md) before claiming hosted
validation.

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
| `.github/workflows/ai-review-reconciliation.yml` | `examples/reconcile-and-recover.yml` (or the two-job `examples/reconcile-review.yml` + `examples/delivery-watchdog-recovery.yml` layout) | Missed-event recovery, native statuses and bounded recovery orchestration |
| `.github/workflows/ai-branch-sync.yml` | `examples/sync-ready-prs.yml` | Base synchronisation and conflict handoff |
| `.github/workflows/ai-ci-remediation.yml` | `examples/ci-remediation.yml` | CI-failure routing, green-episode closure |
| `.github/workflows/quality.yml` | your own CI | Required consumer checks |

`examples/adversarial-review.yml` is the advisory-only alternative to the
composite review caller. Install **one** of them, not both, and keep the same
display name if you switch. Optional extras: `examples/custom-environment-opencode-ai-task.yml`
shows a caller with `setup: true` and a local setup action,
`examples/generic-graphify.yml` installs the standalone Graphify indexing
workflow, `examples/reconcile-and-recover.yml` is the single-caller layout for
reconciliation plus bounded recovery (same required-check names, event wakeups
including recovery on non-close task completions, and static scope union; the
nested jobs retain their narrower permissions and ordering, and Central owns
the close-run guard so recovery is never skipped). `examples/reconcile-review.yml`
remains the reconciliation-only layout for consumers that sequence
`examples/delivery-watchdog-recovery.yml` separately. Carry your existing
consumer values when migrating rather than copying an example verbatim.
`examples/ai-policy.yml` adds prompt event-driven publication of
the `central-ai/ai-policy` context when the consumer's ruleset requires it (the
reconciliation caller remains the missed-event sweep). Delivery-liveness monitoring is opt-in: `examples/delivery-watchdog.yml`
is the read-only scheduled audit, `examples/delivery-watchdog-observer.yml` is
the separately scheduled heartbeat observer (it opens one alert issue), and
`examples/delivery-watchdog-recovery.yml` is the bounded recovery pass (hourly,
on default-branch pushes, on workflow completion and on owner dispatch), which
also backfills free admission slots from the authorised backlog. See
[delivery-liveness.md](delivery-liveness.md).

```sh
base=https://raw.githubusercontent.com/r0w4n/central-ai-workflow/main/examples
curl -fsSL "$base/generic-opencode-ai-task.yml"   > .github/workflows/opencode-ai-task.yml
curl -fsSL "$base/bounded-review.yml"             > .github/workflows/adversarial-review.yml
curl -fsSL "$base/reconcile-and-recover.yml"      > .github/workflows/ai-review-reconciliation.yml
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

Native auto-merge is the only automatic merge mechanism. The direct trusted
merge executor is retired, and consumers create **no cutover variables**: there
is no arming opt-in and no executor switch to set. Do not enable it or make
`central-ai/ai-policy` required from this guide alone: a required context with
no publisher blocks every merge. The per-consumer settings checklist,
loose-check decision and arming proof are in
[native auto-merge consumer migration](native-auto-merge-consumer-migration.md).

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
`.central-ai/intelligence/<project>.json` and its prompt, protects that
directory in `CODEOWNERS`, and installs the thin caller
[`examples/project-intelligence.yml`](../examples/project-intelligence.yml)
(renamed to its own caller filename). Installing the caller is the opt-in: there
is no workflow input, repository variable or label to enable. The mechanism is
generic: the prompt defines objectives, and Central validates the
configuration, capabilities, proposals, deduplication and budgets. Proposals
become ordinary backlog issues; they do not start delivery or grant `ai-task`.
Central keeps durable invocation state in a machine-managed
`Central project intelligence state (<project>)` issue so budgets and event
replay survive across runs. Start from the two configuration examples in
[`examples/project-intelligence/`](../examples/project-intelligence) and read
[project-intelligence.md](project-intelligence.md). This is an opt-in
capability, not a required onboarding step.

## 15. What this guide does not prove

Installing callers does not by itself prove a hosted lifecycle. Record a real
trial, its candidate SHA and its check/review/merge evidence on the issue or
pull request before claiming any scenario passed. Do not mark an unverified
step as passed; [integration-testing.md](integration-testing.md) is the drill
runbook, and there is no central coverage catalogue.
