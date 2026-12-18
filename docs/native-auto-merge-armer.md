# Native auto-merge armer

This is the armer, invalidation, bounded clean completion and
closure-verification policy for the native lifecycle migration. It is
implemented in `scripts/adversarial-review/auto_merge.py` and tested by
`tests/test_native_auto_merge.py`. It is active only behind the owner-controlled
cutover flags; native auto-merge remains the default delivery mechanism and the
direct trusted merge executor is retired.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `NATIVE_AUTO_MERGE_ENABLED` | unset (off) | Explicit opt-in to arming native auto-merge. |
| `DIRECT_MERGE_EXECUTOR_DISABLED` | unset (executor on) | The single cutover flag. Arming is refused unless it is `true`. |
| `AI_POLICY_CHECK_CONTEXT` | unset | Exact-head AI-policy check from the preceding stage; unset fails closed. |
| `AUTO_MERGE_TOKEN` | unset | App token used only for the GraphQL arm/disarm mutations and the bounded completion merge. |

With the opt-in off, the handover hook returns before doing any work. With both
the native opt-in and the direct executor enabled, the armer declines with
`executor-enabled`; it never leaves two automatic merge mechanisms active.

## Arming

Arming requires a ready (non-draft), open, same-repository AI App PR whose
exact head and base match the reviewed snapshot, whose AI-policy check passed,
whose trusted review claim is current, which has no owner hold on the PR or
linked issue, no owner-declared manual acceptance, and which has no outstanding
`CHANGES_REQUESTED` human review. The GraphQL mutation is:

```graphql
enablePullRequestAutoMerge(input:{
  pullRequestId: $id, mergeMethod: SQUASH, expectedHeadOid: $oid
})
```

`expectedHeadOid` is the reviewed head. The result is re-read and must show a
`SQUASH` request on the same head and base. An armed snapshot is recorded in a
trusted PR comment so later reconciliation can compare against what was
actually authorised.

## Bounded clean completion

GitHub refuses to enable auto-merge on an already-clean pull request. Because
the direct executor is retired, an already-clean reviewed AI PR would otherwise
wait for the owner. Instead, when (and only when) arming is refused solely
because the pull request is clean, the trusted gate may perform one immediate
squash merge. It reserves the attempt first, then re-reads and re-verifies
every condition once more immediately before the single merge call:

- the exact head and base still match the reviewed handover snapshot, and the
  live head is unchanged;
- GitHub reports the pull request mergeable and clean;
- `central-ai/ai-policy` is `success` on that exact head (a pending policy
  never completes; it keeps the native-arming path);
- the trusted bounded review claim is current and its handover authorises an
  automatic merge (`merge=1`);
- no `ai-no-merge` hold, owner draft hold, manual acceptance, outstanding
  change request, draft or trusted escalation for this head and base applies;
- the cutover flags authorise it: `NATIVE_AUTO_MERGE_ENABLED=true` and
  `DIRECT_MERGE_EXECUTOR_DISABLED=true`;
- GitHub reports no bypass permission and no already-armed auto-merge request.

A reservation comment (`<!-- central-ai-bounded-completion head=... base=...
claim=... -->`) is written before the mutation. It distinguishes bounded
completion from native auto-merge (the armed record) and from the retired
direct executor (the historical merge-attempt marker), and it prevents replay
after an ambiguous outcome. Any failing condition leaves the pull request to
reconciliation or the owner exactly as before.

## Invalidation

A head push (trusted or not), base change, base switch, draft conversion,
owner draft hold, hold label, manual-acceptance change, review-verdict change,
policy-check loss or claim loss invalidates an armed request. A hold or draft
conversion applied after arming disarms the request. The bot disarms
rather than overriding an owner draft conversion. Because webhook delivery can
be missed, reconciliation compares the durable armed record with live state
for each open PR; an unreadable PR is disarmed rather than assumed eligible.
An armed request without a durable trusted record is disarmed as `unrecorded`
instead of being guessed from live state. A merged PR is terminal and is left
for closure verification.

## Issue closure

After a native auto-merge, the fallback verifies that the merge actor is the
automation App. It authorises the merged PR's branch and claim without requiring
the PR to still be open. It does nothing when the consumer's completion policy
is deployment-based (#240), when the issue is already closed, or when a trusted
reservation already exists for this PR and head. Otherwise it records one
reservation before closing the issue and verifying the closed state.

## Rollback

Set `NATIVE_AUTO_MERGE_ENABLED=false`: it gates both arming and bounded
completion. Disarm pending requests (`gh pr merge --disable-auto` or the
armer's disarm path) before restoring any other merge mechanism, and never
remove the required AI-policy context while requests depend on it. A reserved
`central-ai-bounded-completion` marker is never replayed; inspect the pull
request state manually.
