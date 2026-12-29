# Overnight ledger — 2026-12-28

Goal: a stalled delivery either heals itself or explains itself on the PR.

Worktree: `overnight-20261228` (branches per slice from `origin/main`).

## Slice 1 — Legibility (#691) — DONE (PR opened)

- `read-central-model-variables.py`: when no App credentials are supplied, it
  now emits `central_models_status=unavailable` and a visible
  `central_models_warning` naming the missing secrets and variables, plus an
  Actions warning. No silent fallback remains.
- `adversarial-review.yml` + `review.py`: the model-variable read status and
  warning flow to authorise and publication. Every finished review comment
  names the model that actually ran (including a fallback model) and prints
  the wiring warning when the variable read was skipped.
- `failure-evidence.py` + review/revision workflows: failed review and revision
  attempts record and publish typed failure evidence (model, outcome, exit
  reason/code, error events, stream completeness, step counts) instead of
  "no typed failure evidence". Recovery policy parses the typed line.
- `opencode-ai-task.yml`: the task authorise job fails loudly with the missing
  secret names when the variable read was skipped; revision failure comments
  include model and typed evidence.
- Tests run: `tests/test_central_model_variables.py`,
  `tests/test_failure_evidence.py`, `tests/test_adversarial_review.py`,
  `tests/test_adversarial_review_recovery.py`, `tests/test_policy_recovery.py`,
  `scripts/opencode-ai-task/test-revision.sh`,
  `scripts/opencode-ai-task/test-review-model-selection.sh`,
  `scripts/opencode-ai-task/test-workflow.sh` (all green); `bash -n` and
  `py_compile` green.
- Not verified: live hosted review/runtime behaviour (checkout tests only);
  consumer-side secret wiring is out of scope (#684).

## Slice 2 — Redrive (#681) — pending

## Slice 3 — Checkpoint validation and resume (#598, #616) — pending

## Slice 4 — Exhausted-chain handoff (#601) — pending

## Slice 5 — Escalation model (#682) — pending

## Slice 6 — Review-loop cost cap (#683) — pending

## Slice 7 — Model-ID telemetry (#687) — pending

## Slice 8 — Spend guardrails (#685) — pending
