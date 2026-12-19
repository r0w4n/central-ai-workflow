Refs #541 (parent #535). This is the same-head policy recovery and truthful-diagnostics slice; it does not merge, label or touch another agent's branch.

## Problem

PR #523 had a valid passing handover on an exact head, but the required `central-ai/ai-policy` context stayed `pending`. The native request was armed, then the two-hour pending timeout disarmed it and recorded a terminal escalation that asked for a fresh review. The user-facing diagnostics only said "GitHub mergeability is not clean", and the legacy parity line claimed human acceptance or an auto-merge opt-in even though the standalone policy caller never receives that retired direct-executor input.

## What changed

- **Same-head recovery before escalation** (`auto_merge.py`, `policy_status.py`): when a current trusted handover exists and the required context is missing, failed, or still pending after the documented wait, the armer re-runs the one policy publisher for the exact head. Recovery only writes a **success**; it never writes pending/failure, so it cannot downgrade a newer authoritative result.
- **Fail-closed invalidation**: the publisher re-verifies the frozen claim, exact head, reviewed/current base containment, review supersession, owner feedback, holds, context digest and assessment. A changed head, changed requirements, owner veto or hold is not converted into success.
- **Bounded and restart-safe**: attempts are durable trusted comments (`central-ai-auto-merge-policy-recovery`), capped at two with a 30-minute interval. Duplicate/out-of-order events and process restarts neither reset nor multiply the bound.
- **Non-absorbing timeout**: the two-hour escalation is written only after recovery is exhausted. The armer, required policy and recovery driver now ignore a timeout receipt once the exact-head context is successful.
- **Truthful diagnostics** (`merge.py`, `policy_status.py`): deferred merges name the exact-head required-context state/description (with evidence link) instead of only aggregate mergeability; a legacy generic mergeability record is corrected in place once; the parity adapter reports `not-applicable` when the retired direct executor has no inputs.
- **Existing systems reused**: the existing sweep armer, exact-head publication concurrency, liveness projection and retry/backoff in `review.gh`. No new watchdog, schedule, full-repository scan or opt-in.
- Also fixes an uninitialised `limited` backoff variable exposed when a GitHub read times out with retries remaining.

## Test evidence

All local checks run from the branch head:

- `python3 -m unittest discover -s tests -p 'test_*.py'` -> **1064 tests, OK**
- `actionlint` (with the documented exclusions) on central and example workflows -> pass
- `python3 scripts/check-workflow-queues.py .github/workflows/*.yml` -> pass
- `python3 scripts/check-caller-compatibility.py examples/*.yml examples/integration-consumer/.github/workflows/*.yml` -> pass
- `python3 scripts/check-integration-catalogue.py integration/scenarios.json` -> pass
- Shell regression suites (`scripts/opencode-ai-task/test-*.sh`, `scripts/delivery-report/test-*.sh`, `scripts/ci-remediation/test-*.sh`) and `bash -n` -> pass
- `git diff --check` -> clean

New `tests/test_policy_recovery.py` exercises production claim verification, review context/digest, policy assessment, recovery bounds and publication with only the GitHub REST/GraphQL boundary faked. It covers missed/missing context, stale pending status, restart persistence, transient API failure, duplicate events, owner veto, changed requirements, changed head, timeout recovery before disarm, exhaustion-once, timeout non-absorption, long-description dedupe and mergeability diagnostics. Existing suites were extended for liveness progress and timeout sequencing.

## Dependencies and coordination

- Depends on the merged first-wave fixes #536, #537 and #538 (all present on main at the branch point).
- Reuses #471's targeted publication/concurrency model and #505's bounded API work; adds no event loop.
- Complements #532/#534: recovery is a bounded transition inside the existing sweep armer, with durable attempt records, so no failed-dispatch ledger or competing heartbeat is needed for this path.
- Compatible with #539/#540: recovery markers are idempotent and keyed by head/base/claim; base containment uses the existing loose-base predicate.

## Integration risks

- The armer now needs `statuses: write` (already required of every `reconcile-review.yml` caller) and the merge jobs need `statuses: read` for diagnostics. No new caller input or opt-in.
- Recovery publication and the policy matrix use different concurrency domains; both derive from the same live evidence and `publish` is idempotent, but a cross-job race is convergent rather than atomically serialised.
- Timeout bypass relies on the required context actually being successful; it does not override holds, supersession or changed snapshots.

## Known limitations

- Hosted end-to-end proof belongs to #520; this change is validated deterministically with mocked GitHub boundaries.
- If the recovery comment write itself fails, the attempt is not durable and a later sweep may re-evaluate; no status mutation is repeated because only a pass is written.
- A base divergence or genuinely dirty conflict still requires the existing bounded refresh/remediation path.
