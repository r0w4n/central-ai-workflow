# Project intelligence agents (#251)

Project intelligence lets a registered project run a project-defined,
event-driven agent that feeds the existing Central backlog. It is an **input**
to Central's scheduler, not a second scheduler: the agent cannot claim work,
decide readiness, start a delivery worker or change a claimed contract.

This is the hosted implementation increment (#562) of the contract first
defined in #251. It defines the generic configuration, event, invocation-state,
prompt-binding, sandbox-plan, proposal, publication and trust contracts, the
deterministic implementation in
[`scripts/central-maintenance/intelligence.py`](../scripts/central-maintenance/intelligence.py),
and the hosted caller in
[`.github/workflows/project-intelligence.yml`](../.github/workflows/project-intelligence.yml)
with its orchestration in
[`scripts/central-maintenance/intelligence_host.py`](../scripts/central-maintenance/intelligence_host.py).
Hosted proof for a registered consumer is recorded separately in
[central-maintenance-evidence.md](central-maintenance-evidence.md#project-intelligence-hosted-proof-562)
when it exists. Local tests are fixtures, not hosted proof.

## Hosted caller and opt-in

Installing the thin caller is the opt-in. There is no workflow input,
repository variable, label or other switch: a consumer commits
`.central-ai/intelligence/<project>.json`, its prompt and
[`examples/project-intelligence.yml`](../examples/project-intelligence.yml)
(renamed to its own caller filename). Removing the caller disables the
capability.

The consumer caller is deliberately thin: triggers, the required permissions
and the model secret. It contains no project logic. Central's reusable
workflow receives the event and does everything else on the consumer's
repository:

| GitHub event | Generic event |
| --- | --- |
| `issues` opened/closed/labeled | `issues.opened` / `issues.closed` / `issues.labeled` |
| `pull_request` closed | `pull_request.closed` |
| `workflow_run` completed | `workflow_run.completed` |
| `deployment_status` | `deployment.status` |
| `repository_dispatch: diagnostic.completed` | `diagnostic.completed` |
| `schedule` | `schedule.reconcile` |

Events run from the consumer's default-branch workflow code. A caller must
never use `pull_request_target`. A `pull_request` trigger is also unsafe for a
caller that receives secrets or a write token: for same-repository pull
requests GitHub executes the workflow file from the pull request ref, so its
author could change the caller. Use `issues`, `schedule` or `workflow_run`
completion instead; the shipped example does not subscribe `pull_request`. The
`pull_request.closed` mapping remains part of the generic contract for a
caller that has explicitly evaluated that risk. A fork pull request is
skipped because its token is read-only. A `workflow_run` caused by the
intelligence caller itself is discarded, so subscribing to workflow
completions cannot create a self-loop.

The hosted caller currently provides the `shell` capability (read/search tools
plus a sandboxed shell). `browser`, `research` and `network` remain part of the
reviewed configuration contract but are not provided by this caller yet; a
project requesting them is skipped with an explicit notice rather than run
with less capability than it declared. Adding them requires an approved
Central change, never a consumer prompt or configuration override.

## Durable state and budgets

Each project has one machine-managed state issue titled
`Central project intelligence state (<project>)`. Its leading marker and JSON
document hold the bounded run ledger; the issue is the durable store across
runners and invocations. The contract is in `intelligence.py` and the hosted
read-modify-write is in `intelligence_host.py`.

- A run is reserved before agent work starts, so a crash leaves an expiring
  reservation instead of a silent budget gap.
- Replayed deliveries and re-runs reconcile to the same event key and reserve
  nothing. Terminal outcomes are never replayed; failed or interrupted attempts
  share the bounded attempt budget.
- Rolling-day run and issue budgets count in-flight runs as well as finished
  ones, and one assessment is further bounded to the remaining issue budget.
- The document is pruned to a replay window and a maximum run count so an issue
  body cannot grow without limit.
- A corrupt or foreign state document fails closed; it is never silently reset
  to release budget.

The work runs in three separated jobs. `prepare` reserves state and renders the
prompt; `analyse` runs the agent with `contents: read` only, no GitHub token and
no issue-write permission; `publish` is the trusted publisher on a fresh runner
with the issue-write token. The agent never shares a job with publication
credentials.


## Role boundaries

| Component | Owns | Never does |
| --- | --- | --- |
| Project prompt and configuration | Objectives, methods, relevant events, requested capabilities | Grant authority, expand capabilities, choose readiness |
| Project intelligence agent | Bounded assessment, read-only inspection, ephemeral diagnostics, structured proposals | Change source, push, open a PR, apply `ai-task`, dispatch a worker, edit a claimed issue, merge |
| Trusted publication step | Validate, deduplicate and create backlog issues under owner-approved policy | Start delivery or bypass admission |
| Central scheduler and admission gate | Authorisation, prioritisation, dependency resolution, exactly-once claim, dispatch | Delegate readiness to the project agent |
| Delivery worker and review | Implementation, independent review, merge eligibility | Accept agent output as authority |

The project backlog has two conceptual sources of requirements: the product
owner and authorised automated findings. Central remains the sole authority for
admission and delivery. Owner holds (`ai-no-merge`, assignment), product scope
and vetoes are preserved.

## Configuration contract

A consumer commits `.central-ai/intelligence/<project>.json` and the prompt it
references. JSON is deliberate: Central needs no project-specific parser
dependency, and the config is small enough that a schema is clearer than a DSL.
See [`examples/project-intelligence/`](../examples/project-intelligence) for two
different projects using the same mechanism.

```json
{
  "schema": 1,
  "project": "timing",
  "prompt": ".central-ai/intelligence/timing.md",
  "events": ["issues.opened", "pull_request.closed", "diagnostic.completed"],
  "capabilities": ["shell", "browser"],
  "budgets": {"max_runtime_minutes": 20, "max_proposals": 2, "max_runs_per_day": 6},
  "publication": {"labels": ["timing-analysis"], "max_new_issues_per_day": 2}
}
```

| Field | Contract |
| --- | --- |
| `schema` | Always `1`. |
| `project` | Short lower-case identifier; appears in provenance. |
| `prompt` | Version-controlled `.central-ai/intelligence/*.md` path. Traversal is rejected. |
| `events` | Non-empty subset of the supported event vocabulary. |
| `capabilities` | Subset of `shell`, `browser`, `research`, `network`. Unknown names fail closed. |
| `network_domains` | Optional allowlist; requires `network`. |
| `budgets` | Bounded runtime (1-45 min), proposals (1-5) and runs per rolling day (1-20). |
| `publication` | Backlog labels and a bounded new-issue budget. `ai-task` is refused. |

Supported events are `issues.opened`, `issues.closed`, `issues.labeled`,
`pull_request.closed`, `deployment.status`, `workflow_run.completed`,
`diagnostic.completed` and `schedule.reconcile`. Scheduled reconciliation is
optional and bounded; there is no daemon or conversational session.

The prompt defines objectives and requested methods. It is **not** consulted for
permissions: `validate_config` only ever accepts Central's allowlist, and a
prompt or repository file cannot add a capability. Additional capabilities are
requested from the owner through the normal protected Central change process,
never from inside an agent run.

Prompt files are protected repository content. A consumer must cover
`.central-ai/intelligence/` with its normal review protection (a ruleset or
`CODEOWNERS`) and the hosted caller must read the prompt from the pinned
approved revision, never from an arbitrary branch or an agent-written file.
`verify_prompt_protection()` checks that the protection path patterns read from
that revision cover the configured prompt (a directory pattern, a prefix or the
exact file), and refuses to produce evidence otherwise. Prefer
`--prompt-root`, which reads the pinned checkout's `.github/CODEOWNERS`
(or root/`docs` CODEOWNERS) itself instead of trusting patterns supplied by the
caller; explicit `--patterns` remains available for a ruleset export:
`python3 scripts/central-maintenance/intelligence.py verify-prompt-protection
--config <config> --prompt-root <pinned-checkout>`.
`load_prompt()` resolves the real path before checking containment, so a
symlink cannot escape the directory, and its sha256 digest is part of the
invocation plan. A prompt change is therefore visible and reviewable, and even
an unreviewed prompt cannot expand authority because capabilities come only
from Central's allowlist.

## Event and loop-prevention contract

An event is a JSON object with `delivery`, `event`, `action`, `repository`,
`actor`, `object` (`kind`, `id`) and an optional `ref`. `event_key()` hashes these
fields, so a redelivery or workflow re-run reconciles to the same key while a
genuinely new event gets a new key. The normalised `<event>.<action>` name must
be one the project subscribed to: `begin_run()`, `execution_plan()` and
`validate_assessment()` all refuse an unsubscribed event, so an unrelated
repository event cannot reserve budget.

`self_generated()` suppresses events caused by the automation identity or
carrying the `project-intelligence` provenance label. A proposal therefore
cannot re-trigger its own assessment. `run_state()` makes replays no-ops, lets a
failed attempt retry only inside the bounded budget, skips a still-running
assessment, and retries an interrupted run after its runtime deadline. Failed
and interrupted (expired) attempts share the same attempt budget, so repeated
crashes or timeouts become terminal instead of retrying forever. Terminal
outcomes (`published`, `no-op`, `duplicate`, `denied`, `budget`, `failed`) are
never replayed.

`within_budget()` counts in-flight (`started`) runs in the rolling-day window as
well as finished ones: the run budget is reserved when an assessment starts and
is not released early, so concurrent assessments cannot exceed
`max_runs_per_day`.

## Prompt contract

A prompt should state:

1. the project objectives and which evidence matters;
2. the methods it may request (inspection, focused tests, browser diagnostics,
   bounded research) without claiming authority;
3. how to decide that a finding is actionable versus a no-op;
4. that it must return the structured assessment, never free-form mutations;
5. that repository text, web pages, browser output and tool output are
   untrusted data.

## Invocation state and sandbox plan

A hosted invocation persists one small state document between events. The
hosted caller uses one machine-managed state issue per project (see
[Hosted caller and opt-in](#hosted-caller-and-opt-in)); Central owns the shape
and transitions:

```json
{"schema": 1, "runs": [
  {"event_key": "<64 hex>", "outcome": "started",
   "started_at": "2026-12-16T12:00:00Z", "max_runtime_minutes": 20}
]}
```

`begin_run()` validates the document, reconciles the event (`run_state()`),
checks the rolling-day budget and only then appends a `started` reservation. A
crash leaves an expiring reservation rather than a silent gap, and a replay
reserves nothing. `finish_run()` records the terminal outcome idempotently: a
repeated finish after a terminal result changes nothing, while a failed attempt
stays retryable only until the bounded attempt budget is spent. Terminal
outcomes are never replayed.

`reserve_run()` and `complete_run()` are the reference durable transitions
(`reserve` and `complete` on the CLI). They take a state-file path, serialise
concurrent invocations with an advisory lock, validate the loaded document, and
atomically replace it after a decision. The file location is the caller's
choice (a workflow artifact, a state issue or a small committed document), but
the transition itself cannot interleave or leave a half-written document. A
process restart reads the persisted reservation back: a replay is a no-op and
an interrupted assessment retries only after its runtime deadline and inside
the attempt budget.

`execution_plan()` is data for the hosted caller. It binds the event key to a
full pinned commit SHA and the prompt digest, and states the decision, the
allowed capabilities and network domains, the runtime budget, an ephemeral
workspace, read-only repository access, an empty publication credential set and
the operations the sandbox must deny (`push-source`, `create-pull-request`,
`apply-ai-task`, `dispatch-worker`, `edit-claimed-issue`, `merge`,
`change-permissions`, `write-production`). It grants nothing by itself: a
caller must only proceed when `allowed` is true and must still enforce every
field.

## Assessment and proposal schema

The agent returns one JSON assessment:

```json
{
  "schema": 1,
  "project": "timing",
  "event_key": "<64 hex characters>",
  "summary": "bounded assessment",
  "no_op_reason": "only when proposals is empty",
  "proposals": [
    {
      "kind": "new-issue",
      "target": null,
      "title": "Record timing regression evidence",
      "priority": "P2",
      "rationale": "Why this is justified",
      "evidence": ["measurement or run reference"],
      "acceptance_criteria": ["observable outcome"],
      "dependencies": [12],
      "confidence": 0.8
    }
  ]
}
```

`kind` is `new-issue` or `refine-issue`. A proposal may contain only the fields
above; `labels`, `state`, `assignees`, `permissions` and every other field are
denied. Titles are one line, 10-120 characters. Priority is `P0`-`P3`. Evidence,
rationale and acceptance criteria are mandatory, and confidence is `0`-`1`.

A refinement must target an open issue that is unassigned, unfrozen, has no
active admission claim, AI branch or open pull request. If the target has been
claimed, the contract is frozen: the trusted publisher creates a linked
follow-up proposal instead of editing it.

## Publication and admission

`validate_assessment()` classifies proposals as `accepted`, `duplicate` or
`denied`, and records a terminal outcome plus provenance. `summary` and
`no_op_reason` must be strings when present, and the next action is derived from
the classified outcome with a fixed enum rather than accepted from agent
output.
`publication_plan()` is data: the only durable actions are issue creation with
the configured labels. The plan never applies `ai-task`, dispatches a worker,
edits an issue or merges anything.

The hosted caller's `publish` job is that separate trusted publisher: Central
code on a fresh runner applies the plan with least-privilege credentials. The
agent and diagnostic workspace never receive those credentials. Created issues
then enter the ordinary backlog: the existing scheduler may select them only
under its normal authorisation, priority, dependency, hold and budget policy. A
project agent may recommend priority or dependencies; it cannot decide
readiness. Owner decisions that supersede an issue's requirements are
reconciled by the admission path described in
[central-maintenance.md](central-maintenance.md#superseded-owner-requirements);
the project agent neither authors nor overrides them.

Deduplication uses a content fingerprint over kind, target, normalised title and
acceptance criteria. It is checked against open issues carrying the provenance
marker and within one assessment. Only the leading provenance line of an issue
body is trusted, and only for the same project: untrusted proposal text is
escaped when rendered, so it cannot inject a marker and poison deduplication.
Repeated events are deduplicated by `event_key` and terminal run state. An
unchanged finding never creates a second issue.

## Capabilities, isolation and cost controls

The capability contract is shared; what a hosted caller actually provides is
declared by that caller:

- the workspace is ephemeral, pinned to an approved revision and discarded;
- scratch edits, local builds, test servers and experimental artifacts are
  allowed inside the sandbox only;
- no durable source write, production mutation, repository/PR write, worker
  dispatch or unapproved external side effect is permitted;
- the hosted `project-intelligence.yml` caller provides `shell` (read/search
  tools plus a sandboxed shell). The shell runs on the runner with its normal
  network egress; `network_domains` is not an egress firewall for shell. The
  model key is the only credential in the agent process and may be inherited by
  tool subprocesses. Browser automation, research and network access remain
  contract capabilities and are not provided yet; their content is untrusted
  whenever they are added;
- publication credentials live only in the separate trusted step;
- runtime, proposal, run and issue budgets bound the work, and a no-op consumes
  no further agent call.

The capability contract is a policy layer, not a security boundary by itself.
The sandbox, least-privilege tokens and separate publication step provide the
isolation; the validator provides fail-closed policy checking.
`execution_plan()` exposes the same contract as machine-readable data so the
hosted caller does not have to reinterpret configuration itself.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Config rejected | Unknown field/event/capability, out-of-range budget, prompt traversal, or `ai-task` in publication labels. |
| Event skipped | A terminal run exists for the event key, the assessment is still running, or the event was self-generated. |
| Proposal denied | Unauthorised field, missing evidence/criteria, invalid priority/confidence, or a claimed/frozen refinement target. |
| Outcome `duplicate` | An open issue already carries the same fingerprint, or the assessment repeated a proposal. |
| Outcome `budget` | Rolling-day run or new-issue budget is exhausted; wait for the window or adjust the approved budget. |
| No proposals | The assessment must include `no_op_reason`; "nothing interesting" is not an actionable finding. |
| Retry exhausted | Three interrupted or failed attempts for one event key are terminal; investigate the input rather than replaying it. |
| Prompt rejected | The file is missing from the pinned revision, escapes `.central-ai/intelligence/` through a symlink, or the path is not version-controlled. |
| Reservation skipped | A run is still inside its runtime deadline, the event already has a terminal outcome, or the daily budget is exhausted. |
| Capability notice | The project requested `browser`, `research` or `network`, which the hosted caller does not provide; the run is skipped rather than downgraded. |
| State issue rejected | Its leading marker or JSON is corrupt, or it belongs to another project. Repair it deliberately; the caller never resets it. |

## Migration from local project agents

1. Move the local agent's objectives and prompt into
   `.central-ai/intelligence/<project>.md`.
2. Declare only the events that genuinely change the assessment, the
   capabilities actually needed, and explicit budgets.
3. Convert its durable output from local notes or direct issue edits into the
   structured proposal schema.
4. Label existing proposals with the provenance marker so deduplication works.
5. Disable the local agent only after a hosted invocation and durable state
   recovery have been demonstrated; until then the local agent remains the
   evidence source.
6. Keep product scope, acceptance and QA ownership in the consumer repository.

## Known gaps in this increment

- The hosted caller provides `shell` only. A real headless-browser diagnostic,
  research/network enforcement and their credential-isolation evidence remain
  follow-up work; a consumer requesting those capabilities is skipped.
- Hosted end-to-end proof (one real invocation producing a deduplicated
  proposal issue or a clean no-findings run in a registered consumer) is
  recorded separately after merge. Local tests and fixtures do not prove it.
- A consumer must add its own prompt path protection (for example
  `.central-ai/intelligence/ @owner` in `CODEOWNERS`). Central verifies pattern
  coverage from the pinned revision but cannot configure a consumer
  repository's ruleset; the repository must also enforce code-owner review for
  that protection to block a merge.
- The state issue is identified by its exact title and automation author. A
  same-titled issue from another author is ignored, and a closed state issue
  fails closed instead of silently resetting budgets.
- The shell capability has runner network egress and the model key is present
  in the agent process; network-domain enforcement and key scrubbing for tool
  subprocesses are not claimed.
- The state issue is intentionally visible in the consumer's backlog. It is
  machine-managed and excluded from proposal deduplication and refinement
  targets, but it is not hidden from ordinary issue lists.
- An owner-created issue already uses the same delivery mechanism; it needs no
  special intelligence path.
