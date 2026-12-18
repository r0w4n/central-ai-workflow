# Native auto-merge cutover runbook (historical record, Stage 6, #363)

> **Historical record, not an instruction.** This runbook documented the
> temporary cutover from the direct trusted merge executor to native
> auto-merge. The cutover repository variables were removed in #484: native
> auto-merge is now the only automatic merge mechanism and no consumer creates
> a cutover variable. Current operation is documented in
> [native-auto-merge-armer.md](native-auto-merge-armer.md) and
> [native-auto-merge-consumer-migration.md](native-auto-merge-consumer-migration.md).

## What the cutover covered

The runbook prepared owner-executed repository settings changes; it changed no
settings by itself and no workflow logic. Its preconditions were the owner
acknowledgements `ACK-B` (ruleset canary ready) and `ACK-C` (cutover window
open) on #357, a main ruleset requiring the policy and security contexts, one
eligible AI pull request on an exact head (passing bounded review, current
claim, no hold, AI-policy success), an inventory of already armed requests,
and frozen admissions for the window.

## Sequence as recorded in the runbook

1. **Native armer enabled while the executor was still active (inert).** The
   armer refused while the direct executor was enabled, so nothing armed.
2. **Proof pull request confirmed** on the exact reviewed head, not a draft.
3. **Direct executor disabled in the same window.** Reconciliation then
   invalidated stale requests and armed the current head and base. Before
   arming, the armer wrote a durable `central-ai-auto-merge-armed` record
   comment binding the head, base, policy, review decision and claim, so a
   crash or timeout after the mutation still left trusted evidence.
   An already-clean reviewed AI pull request could not be armed
   (*Pull request is in clean status*). The trusted gate then performed one
   bounded squash merge instead (#477): it reserved a
   `central-ai-bounded-completion` marker first, then re-verified every
   condition immediately before merging (exact head/base, clean mergeability,
   AI-policy success, current claim with `merge=1`, no hold/manual
   acceptance/change request/draft/escalation, no bypass permission, no
   existing armed request). A pending policy never completed this way; it kept
   the native-arming path.
4. **Hosted proof to verify:** one native squash merge, linked issue closure,
   branch deletion, no direct-executor job involvement and, for the clean
   case, the bounded-completion marker recorded before the merge.
5. **Hold-conversion proof:** on a second armed pull request, `ai-no-merge`
   (or draft conversion) disarms the request and no merge occurs.
6. **Rollback drill:** disarm all pending requests, restore the executor, then
   the ruleset. The required check is never removed while requests are armed.

## Rollback after #484

There is no flag to flip. Disarm every armed request, apply `ai-no-merge` or
manual acceptance to stop automatic delivery, turn off GitHub's **Allow
auto-merge** repository setting if no native auto-merge should run, and pin or
revert to a known-good Central revision
([release-recovery.md](release-recovery.md)). Only then adjust the ruleset or
required contexts.

## Open decision at the time

The executor flip waited until an eligible reviewed AI pull request existed,
per the owner's "wait" decision on #363. That decision was later superseded by
the owner decision of 2026-12-18 (#484): both mechanisms and their switches are
gone, with native auto-merge as the only mechanism.
