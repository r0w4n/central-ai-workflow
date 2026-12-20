# Automation scope and deferred experiments

This records the deliberate keep/remove/defer decisions after the reliability
review. The rule is measurable value first: no new agent loop, integration or
dependency without evidence that it improves unattended delivery.

## Removed

| Item | Where | Why | Rollback |
| --- | --- | --- | --- |
| Standalone Graphify caller | Consumer repository | Four enabled Central runs executed **zero** Graphify queries; the caller adds a workflow and build time without measured benefit. | Restore the small caller file and opt in again; Central's reusable workflow and `graphify` input remain. |
| Explicit `graphify: false` wiring | Consumer AI task caller | It is Central's default. Removing it reduces configuration noise. | Add `graphify: true` (plus the caller) to opt in. |

Central's `graphify.yml`, the `graphify` task input and the extraction/query
implementation are **kept** as an explicit, reversible opt-in. They stay off by
default. Re-enable only after a matched A/B shows fewer tokens or less time for
an equal delivery outcome; a graph build alone is not evidence of value.

## Deliberately kept or deferred

| Item | Decision | Reason |
| --- | --- | --- |
| Advisory AI statuses (`publish_native_statuses`) | Keep as opt-in; do not make required | They duplicate policy evaluation without replacing the trusted merge gate. Active consumers rely on them. Retire only after hosted invalidation, source restriction and ordering are proven. |
| Direct trusted merge executor | Retired | Native auto-merge, armed only behind the trusted merge gate, is the sole automatic delivery mechanism (#365, #452). Keep the armer and the AI-policy publisher; never add a second executor or merge queue. |
| Complexity metadata (`ai-task-config complexity`) | Keep | Every complexity currently selects the same approved model. Removing the parsed contract would break existing issues; make it meaningful only with a deliberate model-policy change and migration. |
| Legacy caller inputs (for example `draft`) | Keep | Existing consumer callers still pass them. Removal requires a deprecation window and coordinated caller updates. |
| Central Graphify opt-in | Keep, off by default | Reversible capability with documented cost; no rollout. |
| Self-hosting bootstrap (#58/#63) | Superseded by #237 | The owner authorised staged autonomous self-maintenance behind independently enforced release gates. #58/#63 remain historical evidence that self-hosting must not depend on the automation being repaired. See [central-maintenance.md](central-maintenance.md). |

## Not done

- No new workflow, agent, controller, polling loop or dependency.
- No Graphify rollout, no required AI status, no merge queue and no competing
  merge mechanism: native auto-merge behind the trusted gate is the single
  automatic delivery mechanism.
- No speculative rewrite of configuration that consumers may still use.
