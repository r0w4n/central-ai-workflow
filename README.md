# Central AI Workflow

`central-ai-workflow` provides a reusable, security-hardened GitHub Actions
workflow that turns an authorised GitHub issue into a pull request and applies
authorised review feedback to that same PR using OpenCode. It was extracted
from the reviewed Rudiment automation at commit
`1722fe880607367c3dc694a3fc65d0a8e5b4cfa7`.

The reusable workflow is [`.github/workflows/opencode-ai-task.yml`](.github/workflows/opencode-ai-task.yml).
Consumers normally follow protected central `main`; a reviewed full commit SHA
is also supported for coordinated releases. A normal checkout always remains
the consumer's repository, while trusted scripts are fetched separately from
this repository at the immutable `job.workflow_sha` resolved for the run.

## Design principles

The purpose of Central AI Workflow is to deliver the product owner's intended
changes accurately, reliably and efficiently, with the least possible human
involvement in software delivery mechanics. Automation is a means to that end,
not a goal in itself. These principles govern design decisions, implementation
and review across the central workflow and its consumer interfaces.

1. **GitHub-native first.** Prefer supported, out-of-the-box GitHub capabilities
   wherever they meet the requirements: Issues and native issue statuses,
   reusable Actions, event triggers, concurrency and queues, check runs, draft
   and ready PR states, native branch updates, rulesets and branch protection,
   required checks, protected merging, native auto-merge where appropriate,
   squash merging and automatic deletion of merged head branches. GitHub should
   own its native lifecycle and enforce repository policy. Do not recreate
   native functionality in scripts, agents or external infrastructure. Custom
   orchestration is justified only for a demonstrable gap (for example, AI
   interpretation, implementation, independent review or semantic conflict
   resolution). Explain the gap and why the simpler native alternative is
   insufficient. Verify platform availability and permissions in the consumer.

2. **Hands-off delivery for the product owner.** The normal owner interaction
   is to define the desired outcome and acceptance criteria, prioritise the
   work, provide functional feedback and make genuine product or risk
   decisions. The owner should not need to write or review code, manage Git
   branches, manually trigger routine reviews, re-run failed jobs, resolve
   conflicts, merge routine eligible consumer changes or clean up merged
   branches. Automate the complete issue-to-delivery lifecycle within the
   repository's approved policy. Human approval remains mandatory wherever
   repository policy requires it; consumer auto-merge must be explicitly
   authorised and must never bypass native protections. Escalate only when
   automated recovery is exhausted, safety or evidence is uncertain, or an
   actual product decision is required. Report the specific problem, evidence
   and smallest actionable next step in plain language.

3. **Reliability and recoverability by design.** Prefer deterministic,
   idempotent, event-driven transitions with bounded retries, timeouts,
   deduplication, per-PR serialization and reconciliation of missed events
   or ambiguous API outcomes. Use GitHub as the authoritative source of live
   state; revalidate the exact head, base, requirements and mandatory checks
   before irreversible transitions. Never suppress a necessary recovery or
   strand a PR because a review, checkpoint or handover only partially
   completed. Preserve existing work and branch history; prefer native branch
   updates and ordinary merge commits to history rewriting. Fail closed on
   uncertain authorization or validation. Keep credentials and write
   operations inside trusted least-privilege boundaries.

4. **Efficiency and simplicity.** Minimise unnecessary agent calls, tokens,
   context, runner minutes, duplicated tests and infrastructure. Use native
   deterministic operations for mechanical work and reserve AI for tasks
   requiring reasoning. Prefer focused agent checks and consumer-owned
   comprehensive CI, reuse validated evidence only while it is current, and
   avoid unbounded loops, repeated unchanged tests and speculative complexity.
   Measure total delivery time and human effort, not merely agent runtime.

5. **Accurate feature delivery.** The authorised issue, acceptance criteria
   and owner-approved clarifications define the contract. Agents must implement
   the requested behaviour without unrelated changes. Independent review must
   verify the implementation against that contract and current CI evidence;
   remediate concrete blocking findings within scope, or document an evidenced
   challenge for independent adjudication. Assess P0–P3 findings under the
   configured review policy; keep advisory findings visible and do not turn
   them into unbounded remediation loops. Do not silently discard
   findings, claim success without evidence or compromise correctness for speed.
   Revalidate changed snapshots before handover or merge. Consumer repositories
   own application-specific build, test, preview and deployment policy.

6. **Minimal consumer footprint.** Consumer repositories hold only thin
   callers that delegate to Central reusable workflows. Some consumer workflow
   code is unavoidable on GitHub - event and schedule triggers, required-check
   publication and repository-specific configuration - but routing,
   classification, retries, recovery, state and permission unions belong in
   Central. Justify any consumer-resident logic or permission that cannot move,
   prefer Central reusable workflows pinned to a known-good SHA with an
   automated bump over drifting copies, and never add an opt-in switch, input
   or repository variable merely to keep logic in a consumer. A caller must
   stay statically compatible with every nested workflow it can reach.

Consumer wiring is inventoried in
[consumer-footprint.md](docs/consumer-footprint.md); the read-only audit tool is
`scripts/consumer-config/footprint.py`.

### Target lifecycle and definition of done

The intended consumer lifecycle is an authorised issue, implementation on an
isolated branch, draft PR, mandatory CI, bounded independent review and
revision, verified ready-for-review handover, synchronization with the
approved base, revalidation of any changed snapshot, and protected merge under
the consumer's configured approval policy. Use GitHub's native merged-branch
deletion where enabled. A stale or duplicate trigger must be a no-op, and
recoverable partial transitions must resume safely without replaying successful
side effects. A conflict requiring reasoning may invoke bounded AI remediation;
native clean branch updates do not require an agent.

An implementation is not done merely because a patch exists, a review passed
on an old snapshot or a workflow run completed. It is done when acceptance
criteria and mandatory quality gates are satisfied on the relevant snapshot,
the lifecycle reaches the intended terminal state, and no routine operational
work is left for the owner. An escalation must distinguish incomplete work from
verified delivery. These are design targets, not a claim that every current
workflow already implements them.

### Maintenance and release of the central workflow

The central workflow is shared delivery infrastructure, not an ordinary consumer.
Central now maintains itself through hosted automation: a trusted scheduler admits
prioritised owner-authored work and validated evidence-backed work, applies the
authorisation marker, claims exactly once and dispatches the existing agent,
review and merge stack. Automatic merge runs only behind the trusted merge gate,
which revalidates the exact head and a reviewed base still contained in the
live base, independent review, mandatory checks,
native protection and owner approval for any change to the maintenance trust
boundary ([central-maintenance.md](docs/central-maintenance.md)).

Reconciliation has one owner: `central-ai-reconciliation.yml` is the only
scheduled workflow, its hourly sweep is missed-event recovery for every
obligation type, and normal advancement is event driven. A new scheduled loop
requires an exception-register entry in
[reconciliation-sweep.md](docs/reconciliation-sweep.md) justifying why the
sweep cannot own the obligation; otherwise add a handler to the sweep.

The owner retains product and priority decisions, approval of trust-boundary
changes, promotion of a known-good release, credential or repository-policy
changes, and any explicit hold or veto (`ai-no-merge`, an assignee hold, or a
draft). Known-good recovery executes a pinned, protected tag independently of
the candidate release ([release-recovery.md](docs/release-recovery.md)). Evidence,
including hosted runs and unmet criteria, is recorded in
[central-maintenance-evidence.md](docs/central-maintenance-evidence.md); never
claim a capability without it.

Keep `main` protected, use reviewed PRs or the trusted gate, verify the
immutable `job.workflow_sha` for each reusable workflow run, and never trade
away security or correctness to reduce owner interaction. Candidate code must
never become the trusted orchestration revision, approve itself, access release
credentials or weaken its own gates.

Assess proposed changes by whether they reduce routine owner interventions,
improve successful unattended delivery and feature accuracy, reduce stuck PRs
and recovery time, and use fewer resources for equivalent validated outcomes.

## Optional code knowledge graph (Graphify)

Copy [`examples/generic-graphify.yml`](examples/generic-graphify.yml) into a consumer's `.github/workflows/graphify.yml`. The consumer owns event triggers, concurrency and any `.graphifyignore` configuration; Central owns the generic indexing implementation and pinned Graphify version. The reusable job checks out the caller, requires only `contents: read`, receives no model secrets, performs deterministic code-only indexing, and uploads `graphify-<checkout SHA>` to the caller's Actions run for 30 days. No generated files are committed. PR events index the checked-out merge commit, not the PR head; verify provenance before use. A reviewed full Central commit SHA may replace `@main` for coordinated releases. This is an optional standalone workflow, not a required QA gate. Its artifacts are for manual inspection and are not used as agent input. Validate a new consumer via its workflow run and inspect the graph, report and provenance artifact before enabling routine indexing. No token-saving claim is made without measurement.


For agent integration, set `graphify: true` in the reusable `opencode-ai-task.yml` caller's `with:` block (default `false`). Central installs the same pinned Graphify package and generates a fresh code-only graph from the actual clean checkout immediately before the agent runs. To run a baseline A/B comparison, create and apply the exact `no-graphify` label to the original issue before triggering the task. For newly claimed tasks, Central resolves the label from the claim snapshot once per agent job, overriding caller opt-in and skipping Graphify installation, extraction, prompt instructions, and local retry rebuilds. Revisions and remediation reuse the claim; legacy PRs still consult the live issue. The job summary records the effective policy and reason. Dependabot work without an original issue retains the caller default. No artifact lookup or persistent cache is used. Continuation attempts rebuild after their trusted checkpoints only when enabled. The graph and CLI are kept outside the target checkout and mounted read-only during OpenCode execution. The agent uses bounded graph queries for unclear or cross-component work, not simple known-file edits. If the source changes, a query refuses the stale graph; the agent continues using source inspection. Installation/extraction errors and conflict workspaces produce an explicit fallback notice. Build duration and advisory query count appear in the job summary; compare end-to-end duration, model tokens (where reported by the provider), QA outcomes and remediation count against matched graph-disabled tasks. No savings are assumed. Independent reviewers are unchanged.

## Optional project intelligence agents

A consumer may register a project-defined, event-driven intelligence agent that feeds the existing backlog. It is an input to Central's scheduler, not a second scheduler: it can inspect read-only, run ephemeral diagnostics and propose evidenced issues or refinements to unclaimed issues, but it cannot change source, push, open pull requests, apply `ai-task`, dispatch workers, edit a claimed contract, merge or expand its own capabilities. Commit `.central-ai/intelligence/<project>.json` plus a prompt and install the thin caller [`examples/project-intelligence.yml`](examples/project-intelligence.yml); installing the caller is the opt-in, with no workflow input or repository variable. Central validates the configuration, closed capability allowlist, structured proposals, deduplication and budgets, keeps durable state in a machine-managed issue, and a separate trusted publication job creates ordinary backlog issues under owner-approved policy. Prompts and repository/browser content are untrusted data. See [project-intelligence.md](docs/project-intelligence.md) and the two configuration examples in [`examples/project-intelligence/`](examples/project-intelligence).



```text
authorise (trusted API gate) -> prepare (branch + draft PR + status)
                             -> implement (read + model secret) -> validate (read)
                                                               -> publish (write)
                               failures ----------------------> notify (issue/PR write)
```

1. **Authorise** starts an implementation from an explicit `ai-task` label on
   the owner's own open issue, or from an explicit dispatch. Issue statuses are
   lifecycle reporting, not a trigger: Central records progress on the issue
   but never requires a status move to start or resume authorised work. The
   gate revalidates the live issue (author, state, body, label and duplicate
   state), refuses pull-request issues and non-owner activity, and skips
   duplicates. A verified checkpoint resume dispatched by the approved
   automation may continue from any reporting status; an unverified manual
   dispatch still requires an active (Todo or In progress) status. It then
   records a bot-authored claim of the issue title, body, labels and owner
   comments before starting the agent. The agent and later review use that
   claim. Owner changes after claim become a new issue; converting the PR to
   draft holds delivery. Revision
   mode re-reads the immutable feedback
   comment and verifies the human author, open PR state, Central AI
   provenance, automation PR author, approved base, same-repository
   `ai/issue-<n>` head, linked active issue, and exact current head SHA. The
   central policy requires the authorised user `r0w4n`; `ai-task` is a generic
   supported trigger, configured in the consumer caller.
2. **Prepare** runs only for initial implementation. It resolves the approved
   model and high reasoning effort, creates or recovers `ai/issue-<n>`, and
   creates or recovers its **draft** pull request before the agent starts. One
   empty marker commit is the smallest native way to open a PR before code
   exists; no placeholder application code is added. It publishes one trusted
   sticky status comment with the model and effort, workflow run link, current
   phase, timeout and bounded retry policy.
3. **Implement** checks out the caller at the runner workspace root, so
   `$GITHUB_WORKSPACE` is the Git repository root, and the central workflow
   under a temporary `automation/` directory that is removed before the agent
   starts. It proves the central checkout equals `job.workflow_sha`, snapshots
   the scripts before the agent starts, optionally
   runs the consumer's `.github/actions/setup-ai-task` local action, and
   verifies the central runtime (working directory, Git checkout, and required
   orchestration tools) in a trusted preflight before giving the agent only
   `OPENCODE_API_KEY`. The output is a restricted patch artifact—never the
   working tree or `.git` directory. The agent has a 60-minute execution cap per attempt,
   with a reserved finish-and-commit budget. It runs focused consumer checks;
   the consumer PR workflows remain the comprehensive regression gate. If the
   agent step fails or times out, a trusted snapshot commits its remaining
   non-ignored work and exports the same restricted patch format.
4. **Validate** starts on a fresh runner, verifies checksums and metadata,
   applies patches with hooks and credential helpers disabled, and rejects
   protected paths, traversal, symlinks, submodules, malformed patches, merge
   commits, or central-version drift.
5. **Publish** starts on another fresh runner with GitHub write permission and
   re-runs validation. For a completed initial implementation it pushes
   `ai/issue-<n>` to the existing early PR and records the summary; incomplete
   work is preserved on `ai/checkpoint/issue-<n>` and never reaches the PR
   branch. Revision mode requires a GitHub App token, verifies the remote head
   still equals the pinned SHA, then uses an exact lease to append commits to
   the same branch. Publication never merges or updates the default branch.
   A failed revision can append a validated checkpoint to the existing PR,
   preserving its history. The original run still reports failure. Project
   checks and a fresh independent review must pass before any opted-in merge.
6. **Notify** updates one comment-ID-keyed revision audit comment, dispatches a
   bounded automatic continuation of a recoverable implementation checkpoint,
   records a precise blocker when continuation is exhausted or not advancing,
   or reports an initial failure on the source issue.

Untrusted issue text is written to a file and passed to OpenCode as data. It is
never interpolated into executable shell. Agent-created Git metadata never
crosses jobs. Fresh target Git metadata in validation/publication comes only
from the pinned base checkout.

See [SECURITY.md](SECURITY.md) for the full threat model and
[TESTING.md](TESTING.md) for the regression matrix.

## Selecting an AI model with issue labels

Consumers may use `ai-task` as their **implementation trigger**. Add zero or
one model label **before** applying `ai-task` to the issue:

| Optional issue label | OpenCode model | Reasoning |
| --- | --- | --- |
| *(none)* | `opencode-go/beam-contributor` | `high` |
| `ai-model:free` | `opencode/deepseek-v4.1-flash-free` | `high` |
| `ai-model:glm-5.3-flash` | `opencode-go/glm-5.3-flash` | `high` |
| `ai-model:glm-5.3` | `opencode-go/glm-5.3` | `high` |
| `ai-model:codex` | `openai/gpt-5.3-codex` | `high` |

Changing a model label alone never triggers implementation. Invalid or multiple
`ai-model:` labels fail closed before any model call. Model choice is operational
policy, not a frozen requirement: every newly authorised agent invocation
(implementation, revision, remediation or review) re-reads the linked issue's
current labels, while the claim's frozen title, body and owner comments remain
authoritative for the task contract. A label change cannot alter an invocation
that is already running; the next one resolves the live labels. Historical
labels in a claim remain audit evidence only. All task complexities
default to the owner-managed OpenRouter `@preset/central`; use `ai-model:glm-5.3-flash`
to select an alternative or `ai-model:free` to explicitly select DeepSeek Free. Older `model:` issue metadata must be replaced with a model label. The live **source issue** controls model choice
for implementations, revisions and CI remediation; PR comments cannot select
or override a model. New agent runs read current issue labels, so changing
the issue label before a subsequent revision/remediation changes its model.

Each agent invocation uses OpenCode's explicit `#high` model variant and
fails if that variant is unsupported; it must not silently downgrade.

GLM labels use the existing `OPENCODE_GO_API_KEY` secret. Codex requires an
**OpenAI API credential**, wired separately as `OPENAI_API_KEY` in the caller
and reusable workflow. A ChatGPT subscription is not an OpenAI API key.
Never put keys into issues, labels, comments or PR text.

### Independent reviewer model

Review model choice is a separate namespace: zero or one `reviewer:<alias>`
label on the linked issue, resolved at the start of each review invocation from
[`config/review-models.conf`](config/review-models.conf). `ai-model:` labels
never affect reviews, and `reviewer:` labels never affect implementation,
revision or remediation. Unknown, disabled or multiple reviewer labels fail
closed with an actionable diagnostic.

| Reviewer label | Model |
| --- | --- |
| *(none)* | `openrouter/@preset/central` (central reviewer default) |
| `reviewer:savant` | `opencode-go/subq-savant-1.4-free` |
| `reviewer:glm` | `opencode-go/glm-5.3` |
| `reviewer:free` | `opencode/deepseek-v4.1-flash-free` |
| `reviewer:beam` | `opencode-go/beam-contributor` |
| `reviewer:ember` | `opencode-go/muse-ember-1.1-free` |

`reviewer:beam` remains an explicit Go override; `reviewer:iceman` is disabled.
The preset owns model and provider fallbacks for individual requests. Explicit
reviewer overrides may use the preset for the final fresh schema-recovery attempt.

Provision the four `ai-model:` labels in each consumer repository using
**Issues → Labels**. Then optionally choose one label before adding `ai-task`.
No label is required to use the OpenRouter preset default.

## Onboard a repository

For the complete, reproducible single-PR walkthrough (App, secrets, permissions,
labels, ruleset sequencing, preflight, smoke test and troubleshooting), see
**[docs/onboarding.md](docs/onboarding.md)**. The notes below summarise the
runtime contract.

Copy the generic caller from
[`examples/generic-opencode-ai-task.yml`](examples/generic-opencode-ai-task.yml)
to `.github/workflows/opencode-ai-task.yml` in the target repository, follow
protected central `main` as shown (or use a reviewed 40-character SHA for a
coordinated release), and add the
`OPENROUTER_API_KEY` Actions secret. Keep `OPENCODE_GO_API_KEY` only for explicit Go overrides.

The target repository owns its source, issues, `AGENTS.md`, development
instructions, and PR quality gates. The agent reads those instructions and runs
focused QA before committing; normal target-repository PR workflows remain
the authoritative merge gates. Project configuration cannot bypass central
artifact validation or change the approved model allowlist.

For browser tests, the consumer must ensure a clean-base comparison uses a
freshly built application. A checkout or stash without rebuilding cannot prove
that a failure predates the task. Agent instructions limit unchanged test
retries and require a short diagnosis when validation remains failing.

Repositories that need environment preparation set `setup: true` and provide a
local composite action at `.github/actions/setup-ai-task/action.yml`. The
action may use normal GitHub Actions setup and cache mechanisms for any stack.
Repositories that need no preparation omit the input (the default is `false`).
The action should install dependencies, make required tools available through
standard GitHub environment files, verify their versions, and report its cache
and timing diagnostics. It should not perform a mandatory full application
build: project validation remains the agent's responsibility and the target
repository's pull-request checks remain the authoritative merge gates.

Setup may restore reviewed caches, but it must not schedule post-job saves of
paths the later agent can modify under a trusted/default-branch cache scope.
Disable saves for the AI job or save immutable dependency data before the local
action returns. Never cache credentials, model sessions, issue data, or agent
state.

The setup action comes from the immutable caller revision (`github.sha`) and
runs only in the implementation job. This allows revision of an older PR head
that predates the consumer's setup action. The workflow temporarily stages the
caller's local actions at their normal workspace paths, then restores the PR
head's files and removes the setup checkout before OpenCode starts. Manual
retries should dispatch the caller workflow from the approved base branch.
After setup runs, the rest of that runner must be
treated as consumer-controlled: a process can persist, alter tools or modify
the workspace across later steps. Consequently the job has no repository write
permission or publication credential. Validation and publication use fresh
runners and never execute the consumer action. The model API key is necessarily
used later in the same implementation job, so consumers must review their base
setup action with the same care as any other code that runs alongside the
agent.

Implementation starts with a **draft** pull request created before the agent
runs; the bounded review chain marks it ready only after required checks and
review pass, and merging remains subject to the consumer's branch protection
and merge policy. The `draft` input is retained for caller compatibility but no
longer permits ready publication. Opening the draft PR can trigger the
consumer's normal `pull_request` workflows once on the unchanged base commit;
that is the consumer's policy. Central does not update the PR branch with
incomplete work, so checkpoints do not trigger further CI, previews, review or
CI remediation.
When callers also provide the optional
`APP_ID` and `APP_PRIVATE_KEY` secrets for a GitHub App installed on
the target repository (with contents: write and pull requests: write), the
prepare and publish stages mint a
short-lived App installation token for branch creation, the branch push and
pull request creation. Pull requests created with an App token trigger the target
repository's own `pull_request` workflows automatically, without the
held-for-approval gate that GitHub applies to `GITHUB_TOKEN`-created pull
requests. Without App credentials the reusable workflow falls back to
`GITHUB_TOKEN` and its documented manual repository settings.

Before the agent starts, the implement job runs a trusted preflight that fails
closed when `git rev-parse --show-toplevel` does not resolve to
`$GITHUB_WORKSPACE`, or when a tool required by central orchestration (Git,
Node, npm, or OpenCode) is missing. Project-tool verification belongs in the
consumer action. The authorise job preflights the
repository's Actions settings that gate pull request publication.

Required caller permissions are `contents: write`, `pull-requests: write`, and
`issues: write`. The called workflow narrows each job to the minimum it needs;
GitHub does not allow a called workflow to elevate beyond its caller.

### Repository settings that workflow YAML cannot change

Two manual repository settings must be enabled; declaring
`permissions:` in the caller cannot replace them:

1. **Read and write workflow token permissions.** Settings > Actions >
   General > Workflow permissions > *Read and write permissions*.
2. **Allow GitHub Actions to create and approve pull requests.** Settings >
   Actions > General > Workflow permissions > enable the checkbox. Without it,
   the publication stage fails with `GitHub Actions is not permitted to create
   or approve pull requests` even though the branch push succeeds.

The authorise stage queries
`GET /repos/{owner}/{repo}/actions/permissions/workflow` and fails with these
remediation instructions before implementation begins; if the API cannot
verify the settings with the available token, it warns so the settings can be
checked manually.

## Early draft PR and implementation recovery

For initial implementation, Central creates the `ai/issue-<n>` branch and its
draft pull request before OpenCode starts. One empty marker commit makes the PR
possible without placeholder application code. A single trusted status comment
records the selected model and high reasoning effort, the run link, the current
phase (`in-progress`, `checkpoint`, `completed` or `blocked`), the attempt
number and the timeout/retry policy.

- **Incomplete and recoverable:** a timed-out, interrupted or otherwise
  incomplete agent attempt is checkpointed, validated on a fresh runner and
  preserved on `ai/checkpoint/issue-<n>`. The status comment records the reason
  and the remaining work from the agent summary. Central immediately dispatches
  a bounded continuation of the caller workflow; it does not wait for consumer
  CI. Incomplete checkpoints never update the PR branch, so consumer CI,
  performance tests, preview deployments, independent review and CI
  remediation do not run for them.
- **Completed:** only a successful implementation that passes the
  implementation-stage artifact validation updates the PR branch. The PR body
  receives the completion summary and the normal closing reference, and the
  consumer's CI, review and remediation mechanisms apply to that exact head.
- **Blocked:** when the attempt budget is exhausted, the checkpoint did not
  advance, or safe continuation is impossible, the checkpoint is retained, the
  PR stays draft, and the status comment records the precise blocker and
  evidence. Owner attention is requested only there.

Initial implementation jobs allow up to five local agent attempts of 60 minutes
each (the initial attempt plus four retries), preserving safe checkpoints between
attempts. A successful attempt ends the loop immediately; unsafe recovery or
repeated unresolved diagnostic fingerprints can stop it earlier. The agent step
has a 305-minute limit and its enclosing job has a 335-minute limit, leaving
time for checkpoint capture and artifact export. Revision and remediation agent
steps allow 60 minutes within an 85-minute job. Independent review budgets are
unchanged.

The separate optional `implementation_max_attempts` input (default `3`) bounds
workflow continuation runs from published checkpoints, not local agent attempts.
Its limit is unchanged: multiple workflow runs can therefore exceed five hours
over the issue lifecycle. Existing callers need no change: automatic continuation uses
the same `workflow_dispatch` inputs as a normal implementation run. Passing CI
on an incomplete checkpoint is never treated as evidence that the acceptance
criteria are satisfied.

## Operational delivery reporting

Trusted stages maintain one sticky operational status comment per pull request
through a shared composite action and `scripts/delivery-report/`. It reports the
current stage, active and recent jobs, failures, waiting/blocked work and direct
workflow/job links from native GitHub execution evidence. It never invokes a
model, dispatches work or changes merge eligibility, and it runs only in
trusted jobs that already hold a pull-request write token. See
[deterministic delivery reporting](docs/delivery-reporting.md) for the state
model, stage coverage, security constraints and known validation gaps.

## Review feedback and repeated revisions

Consumers forward `issue_comment: created` events to the reusable workflow. On
an open AI-generated PR, the authorised human writes:

```text
/ai revise Describe the focused correction to make.
```

The explicit command is retained for compatibility, but it is not required: any
ordinary actionable comment from the authorised human on an AI-generated PR
starts a revision the same way. Central AI classifies each comment locally:

- explicit `/ai revise <feedback>` commands work exactly as before, including
  multiline feedback: everything after the command token is the request;
- ordinary actionable feedback is accepted as a revision request; polite
  requests phrased as questions ("could you please fix the merge conflict?")
  count as actionable, while bare discussion questions get an acknowledgement;
- blank lines, Markdown, bullet points and code blocks in feedback are
  preserved; feedback never has to fit a formatting convention;
- recognised but malformed commands (for example `/ai assist` or a bare
  `/ai revise`) get a public reply explaining the valid usage — they are never
  silently ignored;
- comments that look like a directive but are too vague get an acknowledgement
  asking for a concrete change;
- bot comments, automation status updates, pleasantries and unauthorised
  feedback are ignored silently.

The classifier hands the authorisation gate one JSON object with the complete
feedback text, so multiline comments are never truncated at the first line.

Central AI acknowledges the request, queues it behind earlier feedback for the
same PR, checks out the current PR head, and supplies the original issue,
current PR description, Git history, and new feedback to OpenCode. It then
uses the same fresh-runner artifact validation as initial implementation and
appends the result to the existing branch. The App-authenticated push emits the
normal `pull_request/synchronize` event, so consumer-owned checks and preview
workflows rerun without Central knowing the consumer's toolchain.

Each immutable comment ID is processed once. A single audit comment links the
workflow run and resulting commit. Bot comments, forks, unexpected
branches/authors, changed heads, closed or merged PRs, and unauthorised humans
are rejected. Feedback is untrusted task data and cannot change model policy,
permissions, protected paths, credentials, or publication behavior.

The trusted authorise and notify jobs need `pull-requests: write` to create or
update the status comment on a PR timeline. GitHub's issue-comment REST
documentation also lists `issues: write`, but a workflow token with only
`issues: write` and `pull-requests: read` can receive HTTP 403 for a PR
comment. The authorise job uses only `issues: read` for the linked issue; the
notify job also needs `issues: write` for initial issue status. OpenCode never
receives either job's GitHub token. Status failures identify the REST operation
and required permission in the workflow log.

Revision mode requires `APP_ID` and `APP_PRIVATE_KEY`, because GitHub suppresses
new workflow runs for pushes made with `GITHUB_TOKEN`. Set
`automation_pr_author` to the login that creates initial PRs, such as
`central-ai-publisher[bot]`. Retry a failed revision by manually dispatching
the consumer workflow in `revision` mode with the existing PR number and the
original comment ID; GitHub's **Re-run jobs** action is also accepted.

## Automatic CI-failure remediation

Remediation mode (`task_mode: remediation`) closes the CI loop without human
intervention. The consumer owns the event wiring; Central owns the policy,
state and execution:

1. The consumer's router workflow listens for `workflow_run: completed` events
   of the check workflows it cares about, resolves the AI-generated PR that
   owns the head commit (via `GET /repos/<owner>/<repo>/pulls?head=<owner>:<branch>`
   — the owner, not the full repository name, and URL-encoded query
   parameters), waits for concurrent checks to quiesce, and dispatches
   the task workflow with `task_mode: remediation`, the PR number,
   `remediation_run_id`, and `remediation_event: checks-failed` (or
   `checks-passed` when everything is green, which only closes the episode).
2. Central revalidates everything authoritatively: the PR must be open,
   same-repository, on an approved `ai/issue-<n>` branch, created by the
   approved automation App with Central provenance, and attached to an open
   issue that is still an active task (Todo or In progress). Failing checks
   are re-read from the **current** head commit,
   so stale events for superseded commits are dropped instead of remediating.
3. A single persistent status comment per PR records the episode: current
   status, failing checks, attempt number and limit, corrective summary,
   workflow links and the final outcome.
4. Remediation reuses the implementation pipeline: the agent receives the
   original issue, the PR description, failing check names and redacted log
   excerpts, must reproduce failures locally, fix root causes, and is
   forbidden from weakening assertions or touching protected paths. The push
   uses the same exact head-SHA lease as revisions and reruns consumer checks.
5. Attempts are counted per failure episode (one episode spans the commits the
   remediation itself pushes) and are bounded by `remediation_max_attempts`
   (default 3). Failed attempts dispatch a bounded retry automatically; a
   head that is not a descendant of the episode's last commit starts a fresh
   episode; exhausting the limit escalates with actionable diagnostics and
   stops the loop.
6. One agent loop owns a PR at a time. An in-progress independent review or
   accepted revision defers remediation; an in-progress remediation episode
   defers the bounded review. The per-PR concurrency queue serialises all
   branch writers. Only the bounded review handover promotes a PR to ready:
   a green remediation episode reports the CI outcome and never declares human
   readiness. Nothing is ever auto-approved or merged, and human-created PRs
   are never touched.
7. Wake the existing review reconciler on both consumer CI completion and
   completion of the AI task that closes a green remediation episode. Install
   the matching caller names and run title from `examples/` so ordinary task
   completions do not start reconciliation jobs. The reconciler uses the
   event as a wakeup and verifies live PR ownership and required checks for
   the current head before reserving an independent review.

Consumers need `actions: write` in the calling workflow's permissions. The
reusable workflow's notify job statically requests `actions: write` to
dispatch bounded remediation retries via `caller_workflow`, and a nested job
may never request more than its caller grants — a caller that grants only
`actions: read` (or omits the scope) makes the whole caller workflow invalid
on every event. Failing-check verification goes through the Checks API, so
callers must also grant `checks: read`; job-log excerpts additionally need
`actions: read`. A missing grant makes the remediation gate fail with an
explicit API-error diagnostic instead of silently skipping — remediation is
never guessed from an unverifiable result. Log retrieval and
episode-state parsing happen in Central; consumers never duplicate that logic.

## Complexity and model selection

ChatGPT-generated development specifications may include one strict metadata
block anywhere in the issue body:

```markdown
<!-- ai-task-config
complexity: medium
-->
```

`complexity` is `simple`, `medium`, or `complex`. If the block or field is
absent, the documented default is `medium`. Model selection is controlled by
approved issue labels only; legacy `model:` metadata is rejected. Duplicate
blocks, unknown fields, unsupported complexity values and malformed content
fail closed.

Mappings live in [`config/models.conf`](config/models.conf). All task
complexities use `openrouter/@preset/central` unless an approved model label
selects an alternative. The default must be identical across complexities and
present in the approved allowlist. Ordinary issues require no additional metadata.

Create `@preset/central` in the same OpenRouter account/workspace as each
repository key. Set model order and provider routing there, then supply the
`OPENROUTER_API_KEY` Actions secret to every caller, including review and
remediation. See [the migration and verification guide](docs/openrouter.md).
Central registers the preset with the pinned OpenCode CLI and requests explicit
high reasoning without substituting a physical model. Use text/tool-capable
reasoning models that support this request contract. Provider/model changes in
the preset need no Central code edit, but should be smoke-tested.

OpenRouter controls request-error fallback; it does not judge code quality or
retry failed tests. Existing bounded implementation and review recovery remain
responsible for task outcomes. Free quotas are shared across account keys and
free models. Paid fallback consumes the account balance; use per-key limits and
keep automatic top-ups disabled when a fixed prepaid budget is intended.
The draft PR records complexity, model, and central automation SHA.

## Issue lifecycle and manual testing

Applying `ai-task` is the implementation trigger. GitHub's native issue
statuses are lifecycle reporting:

| Status | Behaviour |
|---|---|
| Backlog | No agent activity until the owner applies `ai-task`; the label starts implementation regardless of status. |
| Todo | Optional planning signal; it neither starts nor blocks implementation. |
| In progress | The agent is implementing; Central records this on accept. |
| In review | GitHub moves the issue itself when the AI pull request is published. |
| Done | Set automatically when the pull request merges and closes the issue. |

Assignments, commands and status moves do not otherwise start an agent. To use
a GitHub Projects board, status sync is optional reporting.

Owner-authored titles may sequence work with a second bracket after priority:
`[P1][#475] Limb independence 2/3: ...` holds admission until #475 is closed as
completed. Exactly one same-repository dependency is allowed; chains name the
previous slice, and slice numbering such as `2/3` is descriptive only. An open
dependency, or one closed as not planned or duplicate, keeps the issue ineligible
even if `ai-task` is applied manually, and the scheduler fills the slot with the
next eligible issue. A public-authored issue gains no priority or dependency
behaviour from title markers. Native `blockedBy` still works. Malformed,
missing, self-referential, cyclic or cross-repository markers never admit and
are reported with the offending marker. No switch or input enables this
convention. See [central-maintenance.md](docs/central-maintenance.md).

Dry-run performs authorisation, live-issue and duplicate/idempotency checks
only. For a live end-to-end test, use an open issue authored by `r0w4n`, apply
`ai-task`, and confirm that a `ai/issue-<n>` draft PR is created
before the agent starts, that a repeated move while work is active is queued
rather than starting a second agent, that a completed task is rejected as a
duplicate while its pull request is open, and that `/ai revise` feedback appends
a descendant commit with reruns of the consumer checks. Close the scratch PR and
delete its branch afterward.

## Production settings

Required:

- Actions must be enabled and permitted to call this public reusable workflow.
- Add the `OPENROUTER_API_KEY` repository secret; retain Go credentials only for deliberate overrides.
- Set Actions workflow permissions to read/write and enable GitHub Actions to
  create pull requests (Settings > Actions > General > Workflow permissions).
  These are manual repository settings; workflow YAML cannot enable them, and
  the authorisation preflight fails with remediation instructions when the API
  can detect they are missing.
- Protect the default branch and require the target repository's own QA checks.
- Follow protected central `main` in every related caller, or update all
  callers together to the same reviewed full central commit SHA.

Recommended:

- Require the central **OpenCode AI task security regression tests** check on
  central-repository pull requests.
- Require approval for workflow runs on bot-created or first-time PRs where the
  repository's policy supports it.
- Retain the default seven-day restricted-artifact lifetime, or reduce it to
  match organizational policy.

Release and pin-update instructions are in [docs/RELEASING.md](docs/RELEASING.md).
Per-consumer native auto-merge rollout, including the settings verification
checklist and the AI-policy sequencing rule, is in
[native auto-merge consumer migration](docs/native-auto-merge-consumer-migration.md).


### Agent diagnostic guardrails

All three task modes use a central OpenCode V2 shell lifecycle plugin loaded
from the trusted automation snapshot, outside the target checkout. Ordinary
shell commands have a maximum 60-second wall-clock budget (including the
termination grace). For legitimate longer focused project checks, put
`# ai-project-check: <specific reason>` on a separate first line and request a
sufficient shell timeout; the hard cap is five minutes. The consumer still
owns its authoritative PR checks. Do not use this exception for exploratory
browser reproductions or blocked locators.

After two unsuccessful runs of an identical command in the same shell and directory
with the same tracked patch, the guard refuses further runs. A specific
tracked change permits a focused retry; merely committing the same patch or
continuing after a timeout does not reset the count. The guard preserves
command output and exit codes. Each attempt allocates 40 minutes to focused
investigation and implementation, 15 minutes to focused validation, and five
minutes to summary and checkpoint finalisation. In the validation window,
shell checks use `# ai-validation: <specific check>` or the existing longer
`# ai-project-check:` marker; further exploratory shell commands are refused.
The trusted log records the 900-second reserve and time spent in marked
focused commands. After 55 minutes of each 60-minute attempt,
only short, simple Git finalization commands are allowed through the shell;
write the summary using file editing tools. Mark every check used to verify
the implementation. Unmarked exploration retains its exit code and retry cap.
Failed or interrupted marked validation remains a blocker until the guard
observes the same command succeed on stable source. The retry can use the
longer marker without changing its identity. A missing hook or unresolved
validation prevents an otherwise successful agent exit from completing.
Existing checkpoint, artifact validation and publication rules continue to apply.

This is an operational control, not a security boundary: the agent runner
and consumer setup remain untrusted. Exact-command matching does not infer
semantic equivalence between different commands. Changed tracked and nonignored
untracked source enter the evidence fingerprint. Project checks remain in
consumer repositories. Review and validate hook compatibility with the
pinned OpenCode CLI before releasing a new immutable workflow SHA.


## Independent adversarial AI review diagnostics

Install `examples/reconcile-review.yml` alongside the review router in
`examples/bounded-review.yml` (consumer filename `adversarial-review.yml`).
Consumers that also run the bounded recovery pass can replace the two-job
reconciliation + recovery sequence with the single
[`examples/reconcile-and-recover.yml`](examples/reconcile-and-recover.yml)
caller; it preserves the same wakeups (including recovery on non-close AI task
completions), inputs, ordering and permission union, with Central owning the
close-run guard.
Use protected central `main` for both callers, or pin both to the same reviewed
full central commit SHA and update them together. Consumer CI workflow
completions and default-branch pushes discover eligible AI PRs automatically;
the hourly cron and manual dispatch are fallbacks. Pending wake-ups coalesce
because each run rescans live PR state. The controller observes briefly; later
events resume durable reservations within the work-state budget described in
[recovery policy](REVIEW-RECOVERY.md). Remove the old `pull_request_target`
registration caller. Public repositories' default event policy blocks that
trigger; the policy publisher uses CI/workflow, review, comment and issue
wakeups plus the recovery sweep instead. Never replace it with a privileged
candidate-controlled `pull_request` trigger. Update installed policy callers
from [the thin template](examples/ai-policy.yml) while retaining their own CI
workflow names; no repository event-policy opt-in is needed. See [incident analysis, recovery policy and live
acceptance gates](REVIEW-RECOVERY.md). OpenCode Go and provider independence are
preserved.

An authorised `/ai review` on an eligible AI-generated PR starts an advisory,
read-only review. The reviewer command has a **30-minute timeout** inside a
35-minute Actions job, with numeric progress logged approximately once a minute
without logging the model's raw output. A timeout publishes **timed out** and a
failed review job publishes **incomplete**; neither is a verdict on the code.
A completed review is **stale** only if the PR revision or review inputs changed.
Previous review-status comments written by the Actions bot are excluded from the
discussion snapshot so unrelated review completions cannot invalidate an active
review. Owner issue amendments made before claim and later PR clarifications
remain included.
The authorised job snapshots GitHub Actions runs, jobs and named step outcomes
for the reviewed commit (consumer workflow requires `actions: read`), and gives
this bounded metadata to the tokenless read-only reviewer. GitHub Actions step
outcomes are not individual test-case reports. Missing metadata is labelled
unavailable, not treated as failed CI; owner-authored PR feedback can clarify
the original acceptance criteria without replacing them.

Automatic pre-handoff recovery retries incomplete workers within its budget.
Each completed review also writes an immutable, bot-authored acceptance record
on the PR. Stable `AC-` identifiers derive from each criterion's attributed
source and exact text. The record holds the status, evidence, correction,
source-file fingerprints, reviewed head/base, authorised requirements digest
and central policy SHA. Later reviewers receive it as context and may correct
an earlier verdict with an explicit evidence-based reason. The trusted
publisher rejects silent omission while requirements and policy are unchanged;
an issue or policy change invalidates the previous assessments. Actionable
`unverified` engineering gaps with concrete corrections enter the same bounded
revision chain as unmet criteria. Explicit owner-declared manual acceptance
does not trigger a coding revision. A genuinely subjective or ambiguous
criterion that no source or CI evidence can settle returns
`owner_clarification_required` with one concrete question instead of failing
schema validation or guessing hidden marker syntax. That is a terminal,
non-passing outcome: the bounded chain stops, the final status quotes the exact
criterion and question, no revision or automatic merge runs, and recovery does
not repeat the review for the same source. The owner clarifies the contract
through the authorised post-claim path (a new issue when the frozen contract
must change) and may post `/ai review` to re-run the review explicitly.

After branch synchronization, a full source tree and PR diff identical to the
prior passing review, with unchanged requirements and policy, can receive a
trusted incremental revalidation claim without another model call. When the
head is a verified merge that contains both the prior reviewed commit and the
current base, reuse is also possible if the PR diff blobs are identical and the
complete base change list touches no reviewed file and no file cited by a
criterion; this is base-only revalidation, and fresh mandatory CI covers the
merged snapshot rather than a new AI read. Required CI must pass on the new
exact head. Any source-tree, base-file or diff uncertainty falls back to the
independent reviewer; unchanged file names alone never authorise reuse. That
reviewer receives a trusted change-impact inventory of PR diff blobs, base
paths (when GitHub comparison is complete), and criteria whose cited evidence
changed; it starts with affected areas and checks possible indirect
dependencies before retaining any earlier assessment. The existing merge gate
still requires current-base ancestry, exact-head CI, protection and human veto
checks. Reconciliation checks active worker run IDs before declaring a handoff
abandoned and closes stale status comments only after a completed run and
observation window.

GitHub's merge queue is the native mechanism for keeping a reviewed change
current with a moving base. It is not enabled or assumed here: the repository's
rulesets do not configure it, and enabling it would change merge mechanics that
need hosted validation. The direct merge executor remains authoritative, with
base-only reuse reducing redundant reviews where the comparison is provably
disjoint.


For before/after measurement, run `python3 scripts/compare-ai-delivery.py`
with matched issue/run/PR pairs (see `--help`). It combines existing Actions
agent telemetry with assessment records, review modes, stage durations,
revision/remediation attempts, validation reserve use and merge deferrals.
Unavailable values remain `null`; provider-reported model costs are not
treated as actual billing. Branch-sync and prevented-recovery counts remain
unavailable where no trustworthy event record exists.

An owner can still submit a fresh `/ai review` after an exceptional escalation.
The tokenless reviewer never changes code or merges PRs. A separate trusted
gate may auto-merge an opted-in PR after exact-head CI, a passing independent
review, current-base ancestry, human veto checks and native branch protection.

### Draft ownership, base synchronization, and conflict recovery

Agent-created PRs remain draft through implementation, CI, independent review,
and agent revisions. The bounded-review final stage initiates automatic
handover: it rechecks the exact head, base, and required consumer CI,
the immutable review request, the passing claim, and the claimed issue plus
current owner PR discussion digest, then uses the publication App to mark a
successful PR ready. A redundant or stale review trigger leaves an already
verified PR ready. A failed or exhausted chain leaves the PR draft with its
status on the PR. Accepted manual
or automatic revisions return a ready PR to draft before agent work. The
`draft` caller input remains accepted for compatibility but cannot bypass this
handover. P0/P1 findings and unmet blocking criteria require revision or a concrete
evidenced challenge; unresolved blockers exhaust into human review. P2/P3
findings and explicitly advisory diagnostic gaps remain visible without
triggering automatic revision.
Trusted draft transitions use a narrowly scoped publication App token; the
default Actions token still reads the PR and verifies its exact snapshot.
The reconciliation caller can also retry a failed ready handover from a
trusted passing review claim, even if the final status job was cancelled
before recording handover. Enable
`handover_recovery: true` and pass the same `APP_ID` and `APP_PRIVATE_KEY`
secrets used by the bounded-review caller, as in
[the example](examples/reconcile-review.yml). Existing callers keep their
previous behavior until this opt-in is added. Recovery rechecks the exact
snapshot, review claim, discussion digest, and mandatory checks under the
same per-PR branch queue; a new owner request or changed evidence blocks it.
If the original bounded-review caller opted into automatic merge, recovery
also runs the existing native merge gate after handover. A durable merge
attempt record prevents replay after an uncertain native merge. Recovered
handover records written before this release remain eligible for ready
handover only; they have no durable merge opt-in and cannot auto-merge on
recovery. Consumers using the protected central `main` branch receive this
path on new runs without changing caller references. Consumers using immutable
SHA references should update the review, reconciliation, and sync callers
together. A recovered
implementation checkpoint becomes reviewable after the trusted implementation
status records completion on the exact pull-request head; a legacy checkpoint
PR can still be released by a trusted ready-for-review remediation status.
Later branch updates require fresh CI and review but do not reinstate the
historical checkpoint block.

Automatic issue closure after a verified merge additionally requires **Issues:
Read and write** on the publication GitHub App installation, not on the
consumer workflow token. See [issue closure and rollout](docs/bounded-review.md#issue-closure-and-rollout)
for permission approval and recovery of eligible previously merged issues.
The trusted PR publisher provides a canonical native closing reference, and
GitHub's automatic merged-branch deletion setting handles AI branch cleanup.
The trusted merge token also requests Issues write to enable native issue
closure; approve the installation permission before rollout. The verified
closure fallback remains until a hosted App merge proves native closure without
an explicit issue update. The native review/delivery status rollout is documented in
[bounded review](docs/bounded-review.md#native-review-and-delivery-statuses).

Expected policy states are not workflow failures. An owner `ai-no-merge` hold,
a draft or owner draft hold, outstanding manual acceptance, a human change
request or a stale review produces one structured decline comment, no merge and
a successful run; the next meaningful state change re-evaluates eligibility.
An unapproved Issues write permission prevents minting the trusted merge token.
For previously merged PRs, a missing fallback closure permission is recorded
once as an actionable capability notice rather than a repeated red reconciliation. Grant the
permission (or delete the notice to retry immediately); the next bounded probe
resumes closure against the existing merge commit without replaying the merge.

To synchronize AI branches, install
[the thin consumer caller](examples/sync-ready-prs.yml) with the AI task and
review callers, all using the protected central `main` branch or the same
reviewed **full immutable central SHA**. GitHub resolves each reusable run to
an immutable `job.workflow_sha`, which central checks before execution.
Set the consumer's target branch, approved App bot login, and AI task caller
filename there. The installed App needs contents and pull requests write;
the caller also grants actions write for explicit conflict dispatch. The
consumer owns its mandatory CI, previews, and branch protection. A base push,
ready-for-review event, or completion of an AI task or review discovers open AI
PRs, including drafts. Per-PR queues exclude agent branch writes. GitHub's
native update-branch operation makes a merge commit with an expected head;
forks are skipped. The App-authored update triggers the consumer's PR checks. Review
reconciliation then requires a fresh verdict for the new head and base. Match
the `workflow_run.workflows` names in the caller to the consumer's AI task and
review router names. These completion events wake a deferred branch after
active work ends and target only the PR named by the finished run's title
(`AI task issue #N`, `AI task PR #N`, `AI review PR #N` or
`Close AI CI remediation for PR #N`); an unattributable title keeps the full
sweep. They carry no trusted code or authorization. An hourly schedule is a
fallback for missed events, not the normal delivery path.

A confirmed conflict records the exact PR head and base in a trusted PR
comment and dispatches the existing bounded remediation route. That route
rechecks the marker and exact base before any draft transition, prepares text conflicts
for the agent, validates a restricted patch on fresh runners, and publishes a
normal merge commit with the original PR head and target as parents. The
result returns through consumer CI, adversarial review, and the same handover;
conflict resolution alone never authorises a merge. Unsupported
or unresolved conflicts stay draft for manual repair. Automatic conflict
remediation retries retain the original head/base and stop if either changes.
The target checkout is pinned to that authorised base; it cannot silently
follow a newer target commit.
Use the caller's manual
`remediation` dispatch for a retry after inspecting the PR status and current
head; attempt limits remain in force.

Roll out in an isolated consumer repository following protected central `main`.
Verify
draft creation, App-triggered CI, ready handover, clean base updates, a
deliberately conflicting update on a draft PR, cancellation after a passing
review, a failed handover retry with optional automatic merge, a recovered
checkpoint PR followed by base synchronization and fresh review. Inspect the
actual head, required checks, ancestry and merge commit, including a base move
during the merge window. Then update production callers to protected central
`main` together. Older callers can continue to
use the compatibility `draft` input while migrating, but ready publication
will now require the bounded review caller and App credentials.
