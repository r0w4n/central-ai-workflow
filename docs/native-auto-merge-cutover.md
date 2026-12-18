# Native auto-merge cutover runbook (Stage 6, #363)

Executable preparation for the cutover. It changes no settings by itself.
The current status and the owner's decision are recorded on #363.

## Preconditions (verify live, quote IDs in the PR)

- `ACK-B: ruleset canary ready` and `ACK-C: cutover window open` on #357,
  authored by the owner, not withdrawn, covering this repository.
- Main ruleset requires `review-policy`, `OpenCode AI task security
  regression tests` and source-restricted `central-ai/ai-policy`.
- One eligible AI pull request on the exact head: passing bounded review,
  current claim, no hold, `central-ai/ai-policy` success.
- Armed-request inventory: `gh pr list --state open --json number,autoMergeRequest`
  shows the armed set before any change.
- Admissions frozen for the window (`CENTRAL_MAINTENANCE_ENABLED=false`).

## Sequence (never two merge mechanisms active)

1. **Native opt-in, executor still enabled (inert).**
   `gh variable set NATIVE_AUTO_MERGE_ENABLED --body true`
   The armer refuses while the executor is enabled, so nothing arms yet.
2. **Proof PR ready.** Confirm the eligible AI PR is on the exact reviewed
   head and not a draft.
3. **Disable the executor in the same window.**
   `gh variable set DIRECT_MERGE_EXECUTOR_DISABLED --body true`
   The armer becomes active for the proof PR. Reconciliation performs the
   arming pass for eligible PRs: it invalidates any stale request first, then
   arms the current head and base. Before arming, the armer writes a durable
   `central-ai-auto-merge-armed` record comment binding the head, base, policy,
   review decision and claim, so a crash or timeout after the mutation still
   leaves trusted evidence of what was armed.
   An already-clean reviewed AI PR cannot be armed (`Pull request is in clean
   status`). The trusted gate then performs one bounded squash merge instead
   (#477) instead of waiting for the owner. It reserves a
   `central-ai-bounded-completion` marker first, then re-verifies every
   condition immediately before merging: exact reviewed head/base, clean
   GitHub mergeability, `central-ai/ai-policy` success on that head, a current
   bounded review claim whose handover authorises `merge=1`, no hold/manual
   acceptance/change request/draft/trusted escalation, no bypass permission,
   no existing armed request, and the cutover flags. The reservation makes an
   ambiguous outcome unreplayable; a decline after it is sticky. A pending
   policy never completes this way: it keeps the native-arming path.
4. **Verify the hosted proof:** one native squash merge, linked issue
   closure, branch deletion, no direct-executor job involvement, and for the
   clean case the `central-ai-bounded-completion` marker recorded before the
   merge.
5. **Hold-conversion proof:** on a second armed PR, add `ai-no-merge` (or
   convert to draft) and confirm the request is disarmed and no merge occurs.
6. **Rollback drill (rehearsed in-window):** disarm all pending requests,
   restore the executor, then the ruleset. Never remove the required check
   while requests are armed.

## Rollback

1. `gh pr merge --disable-auto` for every armed PR (or the armer's disarm path).
2. `gh variable set DIRECT_MERGE_EXECUTOR_DISABLED --body false`
   Setting `DIRECT_MERGE_EXECUTOR_DISABLED=false` restores the direct executor.
   After #365 the direct executor is deleted, so rollback is a revert within an
   ACK-C window rather than a flag flip.
3. `gh variable set NATIVE_AUTO_MERGE_ENABLED --body false`
   This flag also gates bounded clean completion, so setting it false stops
   both mechanisms.
4. Only then adjust the ruleset if needed.

## Open decision

The executor flip waits until an eligible reviewed AI PR exists, per the
owner's "wait" decision on #363. Until then this runbook is preparation, not
completion.
