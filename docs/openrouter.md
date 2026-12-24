# OpenRouter preset integration

Central uses `openrouter/@preset/central#high` for unlabelled implementation,
revision, remediation and independent review. The HTTP model field remains
`@preset/central`; model order and provider selection stay in OpenRouter.
OpenCode's auxiliary title, summary and compaction agents use the same preset.
There is no embedded GLM/DeepSeek model list or custom routing proxy.

## Account setup

1. Create `@preset/central` in the account/workspace owning the API keys.
2. Select compatible reasoning models supporting text and JSON tool calls.
   Central sends `reasoning.effort=high`, and uses conservative client limits
   of 65,536 context tokens and 8,192 output tokens. Keep all preset members
   compatible with these limits. High reasoning is a request, not proof of the
   physical model's reasoning behavior. Do not put application instructions
   in the preset; Central supplies the task and review policies.
3. Configure the ordered free-first/paid-fallback model list in OpenRouter.
   Review provider sorting alongside fallback order; do not assume cheapest
   provider sorting proves model order in every API request.
4. Add a distinct `OPENROUTER_API_KEY` Actions secret to each consumer and
   Central. Keys can have separate spending limits but share account credit
   and free-model quotas. Credits are not a subscription; top-up settings and
   key limits are controlled in OpenRouter, not by this patch.

The launcher rejects a missing selected credential before invoking the model.
It removes unused provider credentials from the model process. Existing Go
and Codex issue-label overrides remain available with their own keys. The
separate trusted review recovery can switch an explicit reviewer override to
the preset on its final fresh attempt; each attempt selects its credential
again. Diagnostics redact the literal OpenRouter key before upload.

## Coordinated release

Prepare caller PRs for Central, Rudiment and drum-converter. Central Integration
is excluded from this rollout. Do not merge a consumer caller passing a new
secret into an old reusable workflow that does not declare it.

1. Validate and review the Central change under the existing protected release
   policy. Central's owner retains any required release approval.
2. Use the reviewed immutable Central commit SHA in each consumer caller;
   pass `OPENROUTER_API_KEY` into task, review and CI-remediation entry points,
   and any installed project-intelligence caller. Check nested caller
   compatibility with `scripts/check-caller-compatibility.py`.
3. Run one bounded live task with the repository's own secret, and inspect
   OpenRouter activity to establish that `@preset/central` resolved, tools and
   continuations worked, and independent review completed. Keep the old
   credentials for explicit overrides and rollback.
4. Check paid fallback separately with an owner-controlled test preset or a
   temporary saved preset change. Do not deliberately burn the free quota.
   Restore the approved preset configuration after the test. Record actual
   selected model, request outcome and spend; a successful first-model call
   does not establish fallback behavior.
5. Resume the normal queue only after those checks. Existing running jobs keep
   their previously pinned automation and model selection.

Local tests use a streaming HTTP fixture and dummy keys. They prove the
pinned CLI preserves the preset reference and sends tool results back to it;
they do not prove OpenRouter's actual failure routing. Exhausted account-level
free quotas, provider/model outages and timeouts can differ. A preset is no
guarantee of free capacity, a successful task or low intervention rates.

## Rollback

Restore the previous reviewed Central SHA in coordinated caller PRs and restore
the prior model configuration. Do not overwrite the Go secret with an
OpenRouter key. Keep native required checks, review and publication protections.
