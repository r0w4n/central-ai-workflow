# Native auto-merge armer

This is the armer, invalidation, bounded clean completion and
closure-verification policy for the native lifecycle migration. It is
implemented in `scripts/adversarial-review/auto_merge.py` and tested by
`tests/test_native_auto_merge.py`. Native auto-merge is the only automatic
delivery mechanism; the direct trusted merge executor is retired and there are
no cutover variables.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `AI_POLICY_CHECK_CONTEXT` | unset | Exact-head AI-policy check from the preceding stage; unset fails closed. |
| `AUTO_MERGE_TOKEN` | unset | App token used only for the GraphQL arm/disarm mutations and the bounded completion merge. |

No repository variable enables or disables arming. The handover hook always
checks for a previously armed request before a manual handover, and arms only
an authorised automatic handover.

## Arming

Arming requires a ready (non-draft), open, same-repository AI App PR whose
exact head matches the reviewed snapshot and whose reviewed base is still
contained in the live base, whose AI-policy check passed,
whose trusted review claim is current, which has no owner hold on the PR or
linked issue, no owner-declared manual acceptance, and which has no outstanding
`CHANGES_REQUESTED` human review. The GraphQL mutation is:

```graphql
enablePullRequestAutoMerge(input:{
  pullRequestId: $id, mergeMethod: SQUASH, expectedHeadOid: $oid
})
```

`expectedHeadOid` is the reviewed head. The result is re-read and must show a
`SQUASH` request on the same head and a live base that still contains the
reviewed base. An armed snapshot is recorded in a
trusted PR comment so later reconciliation can compare against what was
actually authorised.

## Bounded clean completion

GitHub refuses to enable auto-merge on an already-clean pull request. Because
the direct executor is retired, an already-clean reviewed AI PR would otherwise
wait for the owner. Instead, when (and only when) arming is refused solely
because the pull request is clean, the trusted gate may perform one immediate
squash merge. It reserves the attempt first, then re-reads and re-verifies
every condition once more immediately before the single merge call:

- the exact head still matches the reviewed handover snapshot, the reviewed
  base is still contained in the live base, and the live head is unchanged;
- GitHub reports the pull request mergeable and clean;
- `central-ai/ai-policy` is `success` on that exact head (a pending policy
  never completes; it keeps the native-arming path);
- the trusted bounded review claim is current and its handover authorises an
  automatic merge (`merge=1`);
- no `ai-no-merge` hold, owner draft hold, manual acceptance, outstanding
  change request, draft or trusted escalation for this head and base applies;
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

A pending policy is a wait, not an invalidation, but it must not wait forever.
Before the two-hour pending timeout disarms or escalates, the armer
re-evaluates the exact head through the one policy publisher. A valid frozen
claim, review, assessment and base containment republish the required context
as success without a new review. Recovery writes only success, so a changed
head, changed requirements, owner veto, hold or invalid assessment cannot be
converted into a pass. Two durable attempt records at least 30 minutes apart
bound the work; a restart or duplicate event cannot reset them. Recovery
respects the existing `AI_POLICY_SHADOW`/`publish_ai_policy_shadow` guard, so
a caller that has not enabled policy publication keeps the previous wait and
escalation behaviour. The timeout
receipt is operational: once the exact-head context succeeds, the armer,
required policy and recovery driver no longer treat it as an absorbing block.

## Veto representations and convergence limits

Every gate (armer, required AI policy, final handover and merge eligibility)
re-reads the same live hold and review state:

- an `ai-no-merge` label on the pull request or its linked issue;
- an owner draft conversion (owner draft hold); the bot never marks the pull
  request ready over it;
- a native GitHub `CHANGES_REQUESTED` review from a human user whose latest
  review state is still a change request (a later approval or dismissal by the
  same reviewer replaces it);
- owner-declared manual acceptance, which disables automatic merge;
- owner feedback or an authorised requirement amendment on the pull request or
  linked issue, which invalidates the dependent review evidence (fail closed).
  It is not an approval or a merge command;
- a newer independent review claim, including a `changes_required` verdict, or
  a newer non-passing handover status.

Arbitrary comment prose is never treated as a trusted approval or merge
command. A supported hold is a label, an owner draft conversion or a native
review verdict; automation-published draft state alone is not an owner hold, but
the armer never arms a draft. Discussion feedback can only revoke evidence.
Fresh independent review evidence restores eligibility only after the hold is
genuinely resolved.

Arming is not atomic with the reads that authorise it. The GraphQL
`enablePullRequestAutoMerge` call pins the expected head, but GitHub offers no
mutation that also compares review, label or discussion state. The armer
therefore revalidates before the mutation and again immediately after it,
disarms and declines when a veto appeared in between, and authoritative
reconciliation repairs a missed event. A veto that lands after the final read
can still race the native merge; GitHub's own branch protection remains the
atomic enforcement for required checks and formal review decisions. No
cross-API atomicity is claimed.

## Issue closure

After a native auto-merge, the fallback verifies that the merge actor is the
automation App. It authorises the merged PR's branch and claim without requiring
the PR to still be open. It does nothing when the consumer's completion policy
is deployment-based (#240), when the issue is already closed, or when a trusted
reservation already exists for this PR and head. Otherwise it records one
reservation before closing the issue and verifying the closed state.

## Rollback

There is no cutover flag to turn off. To stop automatic delivery, apply
`ai-no-merge` or record manual acceptance (a handover then disarms any armed
request), and disarm pending requests (`gh pr merge --disable-auto` or the
armer's disarm path). If no native auto-merge should run in the repository,
turn off GitHub's **Allow auto-merge** setting. To change the running
behaviour, pin or revert to a known-good Central revision
([release-recovery.md](release-recovery.md)). Never remove the required
AI-policy context while requests depend on it. A reserved
`central-ai-bounded-completion` marker is never replayed; inspect the pull
request state manually.
