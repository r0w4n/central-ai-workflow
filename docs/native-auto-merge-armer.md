# Native auto-merge armer (Stage 4)

This is the dormant armer, invalidation and closure-verification policy for the
native lifecycle migration. It is implemented in
`scripts/adversarial-review/auto_merge.py` and tested by
`tests/test_native_auto_merge.py`. No caller enables it, and the direct trusted
merge executor remains the only active merge mechanism.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `NATIVE_AUTO_MERGE_ENABLED` | unset (off) | Explicit opt-in to arming native auto-merge. |
| `DIRECT_MERGE_EXECUTOR_DISABLED` | unset (executor on) | The single cutover flag. Arming is refused unless it is `true`. |
| `AI_POLICY_CHECK_CONTEXT` | unset | Exact-head AI-policy check from the preceding stage; unset fails closed. |
| `AUTO_MERGE_TOKEN` | unset | App token used only for the GraphQL arm/disarm mutations. |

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

Revert the change. Nothing was armed in any real repository, so no pending
native auto-merge request depends on it.
