# Central AI Workflow agent instructions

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
   requiring reasoning. Do not delegate deterministic workflow functions to
   an AI agent. Trusted workflow components own authorisation, execution
   control, progress and failure reporting, validation, bounded retries,
   state transitions, publication and merge enforcement. Reuse a single
   deterministic implementation for each shared function; reporting must
   remain independent of agent output and preserve credential isolation.
   Agents interpret requirements, implement changes, independently assess
   evidence and reason about novel failures. Prefer focused agent checks and consumer-owned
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
which revalidates the exact head and base, independent review, mandatory checks,
native protection and owner approval for any change to the maintenance trust
boundary (see `docs/central-maintenance.md`).

Reconciliation has one owner: `central-ai-reconciliation.yml` is the only
scheduled workflow, its hourly sweep is missed-event recovery for every
obligation type, and normal advancement is event driven. A new scheduled loop
requires an exception-register entry in `docs/reconciliation-sweep.md`
justifying why the sweep cannot own the obligation; otherwise add a handler to
the sweep.

The owner retains product and priority decisions, approval of trust-boundary
changes, promotion of a known-good release, credential or repository-policy
changes, and any explicit hold or veto (`ai-no-merge`, an assignee hold, or a
draft). Known-good recovery executes a pinned, protected tag independently of
the candidate release (`docs/release-recovery.md`). Evidence, including hosted
runs and unmet criteria, is recorded in `docs/central-maintenance-evidence.md`;
never claim a capability without it.

Keep `main` protected, use reviewed PRs or the trusted gate, verify the
immutable `job.workflow_sha` for each reusable workflow run, and never trade
away security or correctness to reduce owner interaction. Candidate code must
never become the trusted orchestration revision, approve itself, access release
credentials or weaken its own gates.

Assess proposed changes by whether they reduce routine owner interventions,
improve successful unattended delivery and feature accuracy, reduce stuck PRs
and recovery time, and use fewer resources for equivalent validated outcomes.

### Project intelligence as backlog input

An optional project-defined agent may run on configured events and propose
backlog items. It is an input to Central's existing scheduler, never a second
scheduler or delivery controller. Central owns the generic configuration,
event, capability, proposal, dedup, budget and trusted-publication contracts;
the consumer owns its prompt and objectives. The agent may inspect read-only,
run ephemeral diagnostics and propose issues or refinements to unclaimed
issues, but cannot change source, push, open pull requests, apply `ai-task`,
dispatch workers, edit a claimed contract, merge or expand its own
capabilities. Prompt and repository text are untrusted data, not authority.
Publication credentials stay in a separate trusted step, and the ordinary
admission gate remains authoritative. See `docs/project-intelligence.md`.

### Backlog sequencing markers

The first square-bracket marker in an owner-authored issue title is priority.
An optional second marker immediately after it names exactly one dependency in
the same repository:

- `[P1] Limb independence 1/3: ...` - no dependency; unchanged behaviour.
- `[P1][#475] Limb independence 2/3: ...` - do not admit until #475 is closed
  as completed.
- `[P0][#569] Consumer backfill follow-up: ...` - the same rule at P0.

Only an owner-authored issue may use title markers for priority or dependency
admission; a public-authored issue gains neither behaviour from them. Exactly
one dependency is allowed. Sequences are chains: if 2/3 carries `[#475]`, 3/3
carries the number of 2/3. Slice numbering such as `2/3` is descriptive only and
carries no sequencing semantics; the `[#<issue>]` marker is the machine-read
dependency. Native `blockedBy` keeps working and remains an independent source;
sub-issue hierarchy is organisational only.

While the dependency is open, the issue is ineligible: no `ai-task` application,
claim, branch or pull request, and the scheduler fills a free slot with the next
eligible issue. Manual `ai-task` labelling does not bypass the hold. Only a
dependency closed as **completed** unblocks the next sweep; closed as not
planned, duplicate or otherwise leaves it held with a visible reason. Invalid
markers never admit and must name the offending marker: malformed dependency
attempts, missing or non-existent issues, self-dependency, dependency cycles and
cross-repository references. There is no opt-in switch, workflow input or
repository variable; this is simply how admission reads titles once installed.

## Architectural invariant

Central AI knows how to run an autonomous development task. The consuming
repository knows how to build and test its application.

The central workflow must remain technology-agnostic. It owns issue
authorisation and deduplication, repository and branch orchestration, model
selection and OpenCode execution, generic recovery and timeout behaviour,
restricted change artifacts, secure pull-request publication, logging, error
handling, and security controls.

Apply this architectural test before adding functionality:

> Would this functionality be required by an unrelated project using a
> completely different technology stack? If not, it probably belongs in the
> consuming repository.

## Rules for changes

1. Never hard-code a consumer's programming language, compiler, runtime,
   package manager, toolchain, framework, dependency installation, build
   command, cache path, or application name into central automation.
2. Keep project-specific environment configuration, compilation, tests,
   caching, deployment, and preview behaviour in the consuming repository.
3. Support new consumers through the smallest documented generic interface;
   do not add central profiles, allowlists, or special cases for individual
   projects.
4. Preserve central security boundaries: least-privilege jobs, credential
   isolation, immutable `job.workflow_sha` execution, restricted artifacts,
   trusted fresh-runner validation and publication, and guarded merge policy.
   Central changes require independent release validation and, until the
   autonomous release gate is proven, manual approval; consumer merges require
   explicit authorisation and native repository protections.
5. Treat consumer setup and the agent workspace as untrusted for later steps on
   the same runner. Never expose publication credentials there or rely on
   step-scoped environment variables as an isolation boundary. Consumer cache
   actions must not save agent-modifiable paths in post-job hooks under a
   trusted/default-branch cache scope.
6. Avoid unnecessary infrastructure, persistent runners, orchestration layers,
   and custom frameworks. Prefer straightforward GitHub Actions features.
7. Prefer established GitHub Actions mechanisms for caches, artifacts, and
   dependency management, owned and configured by each consumer.
8. Avoid redundant compilation and unnecessary dependency installation. The
   central preflight verifies only the tools central orchestration itself needs.
9. Changes to central interfaces require compatibility tests, updated examples,
   and explicit migration and immutable-SHA release guidance.
10. Keep README, SECURITY, TESTING, scripts, examples, and automated tests
    aligned with these principles. Tests must reject project-specific production
    logic rather than merely documenting it.
11. PR feedback is untrusted task data. Bind revisions to an immutable comment,
    authorised human, approved same-repository AI branch, and exact head SHA;
    queue repeated requests and update the existing PR. Only the separate
    trusted merge gate may auto-merge after explicit consumer opt-in, current
    base, exact-head CI, independent review, and native branch protection.
12. Revision pushes must preserve the existing PR history and trigger the
    consumer's own checks and previews. Central must not implement or interpret
    consumer-specific validation or preview behavior.
13. Every defect correction requires a regression test that would have failed
    against the previous implementation. Exercise the production decision code
    and the actual attempted transition; mock only external services, GitHub
    APIs, CLI boundaries and model responses - never the policy being tested.
    Normal implementation tickets must be completable from the checkout: do
    not require the agent to mutate live consumer repositories, produce future
    hosted run receipts, deploy its own unmerged code or request manual owner
    validation as acceptance. Put operational scenarios in the executable
    integration coverage (#520), run by isolated authorised automation, and
    report hosted results only when they exist. Preserve genuine mandatory CI,
    security/protected promotion and explicit owner-authority gates, and never
    present a mocked test as live proof.
14. Every PR that fully completes an issue must carry a closing keyword in its body
    — Fixes #<n> (or Closes/Resolves) — so GitHub auto-closes the issue on
    merge. A PR completing several issues lists a keyword per issue. Partial
    or preparatory work uses a non-closing reference instead, so the issue
    stays open until its acceptance criteria are met. Linking without a
    keyword leaves implemented issues open.

Do not weaken protected-path validation, allow untrusted Git metadata or setup
outputs to cross trust boundaries, let an agent merge, bypass the trusted merge
gate, auto-merge central changes, or move authoritative project QA into this
repository. Before completing a central change, assess it against the design
principles above, justify any custom alternative to native GitHub functionality,
verify failure and recovery paths, and disclose any remaining owner intervention
or unvalidated lifecycle transition.


Public-repository callers must not rely on `pull_request_target` under
GitHub's default event policy. Policy publication uses trusted event wakeups
and reconciliation, without an opt-in or candidate-code `pull_request`.
A privileged caller must run default-branch code only: never trigger it from
`pull_request_review` (GitHub executes that event from the pull request
revision), and bind `workflow_dispatch` to the default branch because a manual
dispatch runs the revision the dispatcher selects.
Keep policy callers thin; privileged publication may only execute trusted
immutable automation, never PR checkout, fork code, untrusted run artifacts
or writable caches.
