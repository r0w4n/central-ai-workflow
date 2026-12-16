# Project intelligence agents (#251)

Project intelligence lets a registered project run a project-defined,
event-driven agent that feeds the existing Central backlog. It is an **input**
to Central's scheduler, not a second scheduler: the agent cannot claim work,
decide readiness, start a delivery worker or change a claimed contract.

This is the offline-validated contract increment. It defines the generic
configuration, event, invocation-state, prompt-binding, sandbox-plan, proposal,
publication and trust contracts and the deterministic implementation in
[`scripts/central-maintenance/intelligence.py`](../scripts/central-maintenance/intelligence.py).
It does not claim a hosted invocation: the reusable hosted caller, durable
store location, browser diagnostic, credential-isolation proof and end-to-end
evidence remain acceptance work for follow-ups, and must be recorded in
[central-maintenance-evidence.md](central-maintenance-evidence.md) when they
exist. Local tests are fixtures, not hosted proof.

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
caller owns durability (an artifact, a state issue or a committed document);
Central owns the shape and transitions:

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

A separate trusted publisher applies the plan with least-privilege credentials
on a fresh runner. The agent and diagnostic workspace never receive those
credentials. Created issues then enter the ordinary backlog: the existing
scheduler may select them only under its normal authorisation, priority,
dependency, hold and budget policy. A project agent may recommend priority or
dependencies; it cannot decide readiness.

Deduplication uses a content fingerprint over kind, target, normalised title and
acceptance criteria. It is checked against open issues carrying the provenance
marker and within one assessment. Only the leading provenance line of an issue
body is trusted, and only for the same project: untrusted proposal text is
escaped when rendered, so it cannot inject a marker and poison deduplication.
Repeated events are deduplicated by `event_key` and terminal run state. An
unchanged finding never creates a second issue.

## Capabilities, isolation and cost controls

The hosted execution reuses Central's existing runner and agent sandbox:

- the workspace is ephemeral, pinned to an approved revision and discarded;
- scratch edits, local builds, test servers and experimental artifacts are
  allowed inside the sandbox only;
- no durable source write, production mutation, repository/PR write, worker
  dispatch or unapproved external side effect is permitted;
- browser automation uses a real headless browser in the sandbox; its content is
  untrusted;
- network access is restricted to the configured domains and bounded by the
  runtime budget;
- publication credentials live only in the separate trusted step;
- runtime, proposal, run and issue budgets bound the work, and a no-op consumes
  no further agent call.

The capability contract is a policy layer, not a security boundary by itself.
The sandbox, least-privilege tokens and separate publication step provide the
isolation; the validator provides fail-closed policy checking.
`execution_plan()` exposes the same contract as machine-readable data so the
hosted caller does not have to reinterpret configuration itself.

## Operational validation status (#379)

Issue #379 separates implementation acceptance (#339, commit `acccdef`) from
hosted operational validation. A demonstration counts only when it is real
hosted execution in a consumer repository. The unit tests in
[`tests/test_central_maintenance_intelligence.py`](../tests/test_central_maintenance_intelligence.py)
are fixtures and never upgrade a demonstration, however comprehensive they are.

| Required hosted demonstration | Evidence that would establish it | Current outcome |
| --- | --- | --- |
| At least one real event-triggered invocation, distinguished from synthetic fixtures | A consumer event delivery starts a hosted intelligence run: run URL, delivery id and derived event key | **FAIL - not demonstrated.** No hosted caller is wired, so no such run exists. |
| Durable state recovery across invocations | Hosted runs sharing a persisted state document: a replay is a no-op, an interrupted reservation retries only after its deadline, and a terminal outcome is not replayed | **FAIL - not demonstrated.** The transitions are implemented and tested with a state file, but no hosted invocation used a durable store. |
| Read-only repository inspection and ephemeral diagnostics | A hosted run reads the pinned revision, runs a bounded diagnostic in the ephemeral workspace and discards it, with the log and plan showing no durable write | **FAIL - not demonstrated.** |
| Full cycle: event -> analysis/diagnostic -> evidence-backed proposal -> trusted backlog publication/admission -> Central delivery | One linked chain from a hosted event to a published issue and then to Central admission and delivery, with run, issue and PR URLs for every link | **FAIL - not demonstrated.** The trusted publisher is specified but not wired to a workflow. |
| Scope limits and credential isolation hold (no privileged writes from the agent; deduplicated proposals; bounded runs) | Hosted logs or artifacts showing the assessment step holds no publication credential, denies the listed operations, deduplicates a repeated proposal and stops at its runtime, run and issue budgets | **FAIL - not demonstrated.** Only the offline policy contract and its tests exist. |

Outcome: none of the required demonstrations has passed, so **#251's capability
cannot be declared complete**. The implementation contract is accepted;
operational validation is still open. This record adds no infrastructure and
changes no workflow, protection or credential configuration. When hosted
evidence exists, record the exact candidate revision and run links in
[central-maintenance-evidence.md](central-maintenance-evidence.md) and update a
row only then.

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

- No hosted caller, durable *store location*, browser diagnostic,
  credential-isolation proof or end-to-end event-to-delivery evidence is
  included; those require hosted runs and workflow wiring under protected
  `.github/` changes. The durable state transition and prompt-protection
  verification exist as deterministic contracts only. The per-demonstration
  outcome is recorded in [Operational validation status](#operational-validation-status-379)
  and remains incomplete.
- The trusted publisher is specified and planned here, not wired to a workflow.
- A consumer must add its own prompt path protection and supply its patterns to
  `verify_prompt_protection()`; Central can verify coverage but cannot configure
  a consumer repository's ruleset.
- An owner-created issue already uses the same delivery mechanism; it needs no
  special intelligence path.
