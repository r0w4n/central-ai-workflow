# Rudiment PR #400 reconstruction (partial)

Status: **partial and unverified for hosted recovery**. This note separates
retained facts, hypotheses and missing evidence. Nothing below is
reconstructed from memory as if it were logged fact.

## What is recoverable (facts)

- The retained issue evidence is the #400 PR link, its delivery-status comment,
  three workflow job links and the preserved checkpoint
  `24cf8ff3e52d170055f6efd4767b624f0dee42bc`.
- This checkout has no network or remote access and contains no Rudiment job
  logs, artifacts or agent transcripts. The job links are URLs only; their
  content was never captured.
- Therefore the exact head/base and the Central execution revision used for
  #400 **cannot be read**. The base of this Central PR
  (`acccdefd4da6a4ee3dc1632a8059245f35349a15`) is not evidence of the #400
  revision and must not be substituted for it.

## Central revision check

The required comparison ("was #400 on an older Central revision?") is
**unverified**. The only way to obtain the revision is the run/checkout metadata
behind the linked jobs, which is unavailable here. No conclusion is drawn from
the current revision being newer.

The defects that can be checked locally were checked against two named
revisions: the current base `acccdef` and the current PR head `dc7bb0b`.

## Per-defect reproduction status

| Suspected defect | Named revision | Result |
| --- | --- | --- |
| A skipped-success run advances the liveness progress clock | `acccdef` | **Reproduced**: with a command at 11:00 and a skipped success at 11:55, `progress_time` returned 11:55. |
| Same defect after the fix | `dc7bb0b` | **Not reproduced**: `progress_time` returned 11:00. Covered by `test_success_with_every_job_skipped_is_not_progress`. |
| Repeated sync resets the durable attempt budget | `dc7bb0b` | **Not reproduced** at policy level: base advances and duplicate reservations keep the same used/total budget (`RepeatedSyncTests`). No #400 log was available to reproduce the original stall. |
| Duplicate remediation workers are counted as separate workers | `dc7bb0b` | **Not reproduced**: a fresh record owns the branch, a stale record does not, and duplicate reservations do not add attempts. |
| A task-associated correction of an existing QA registration is rejected | `dc7bb0b` | **Reproduced**: replacing an existing registration entry with an associated, existing test file is rejected with "did not preserve every existing entry in order". |
| A preserved checkpoint resumes only with fresh exact-snapshot validation | `dc7bb0b` | **Policy-level only**: after a base/head advance the old completed status and the old passing review are not accepted; a fresh status and review are required (`CheckpointFreshValidationTests`). No hosted resume was demonstrated. |
| Diagnostic fingerprint `4cc64a66...595e` is stale, superseded or forged | - | **Unverified**: the fingerprint is the SHA-256 of the changed source tree (`diagnostic-evidence.py`). Correlating it needs that tree, which is not retained. No guard fixture could be added because the resolution logic is shell in `scripts/opencode-ai-task/`, which this task may not modify. |
| Hosted recovery of a representative #400 scenario | - | **Not run**. No hosted run or independent hosted validation exists. It is unverified, not passed. |

## Existing work from overlapping issues

These local-history revisions are all ancestors of the current base
`acccdef`:

- #239 (checkpoint recovery and liveness): `a97bd2f`
- #242 (causal diagnostics): `fe66efa`
- #243 (lifecycle regression coverage): `6db5dd0`
- #187 (additive QA registration): `856f730`

No exact revision for #86 could be identified from the local history; the
diagnostic-guard commits found there are not labelled with that issue. Their
combined behaviour for #400 is **not** verified by hosted evidence.

## QA registration correction restriction

`enforce_registrations` in `scripts/opencode-ai-task/remediation-scope.py`
(lines 147-167) treats every existing entry as immutable: it requires
`after[:len(before)] == before`, then rejects any change without an addition.
A correction therefore fails either "did not preserve every existing entry in
order" or "changed without adding a test".

This task's execution contract forbids modifying
`scripts/opencode-ai-task/`, so the correction policy and its positive fixture
**cannot be implemented here**. The negative behaviour is recorded above and
the open requirement stays with #303. The change must go through the
protected-change process tracked by #319; #187 owns the additive registration
contract that a correction policy must preserve.

## Owner revision response (comment 7797785515)

The owner is right that the liveness fix alone does not deliver #303. Each
remaining point is either implemented here or explicitly routed; none is
declared complete by this note.

1. **Diagnostic guard / stale-diagnostic resolution.** Not fixed. The guard is
   `scripts/opencode-ai-task/diagnostic-guard.sh`, which this task may not
   modify. It is routed to the protected-change process (#319), with #242
   owning causal diagnostics. This PR does not close #303 around it.
2. **QA-registration corrections.** Not fixed. Central owns only the
   remediation scope policy in `scripts/opencode-ai-task/`, also protected and
   routed to #319. Consumer QA files remain consumer-owned; #187 owns the
   additive contract.
3. **Checkpoint resume.** Policy-level regression coverage exists
   (`CheckpointResumeTests`, `CheckpointFreshValidationTests`), but no hosted
   resume and delivery is demonstrated. #239 owns checkpoint recovery and
   liveness, and this remains unverified rather than passed.
4. **Escalation is never a silent terminal state.** Review-recovery
   escalations already publish a specific smallest next step, and a work-state
   stop is now re-evaluated by a trusted policy revision instead of being
   cached forever. CI-remediation exhaustion is still decided by protected
   scripts and is routed to #319; #228 owns livelock/no-progress bounds.
5. **Already-escalated PRs are re-evaluated after a fix.** Implemented at
   policy level for work-state review escalations: an escalation recorded
   under another Central revision is re-read under the current revision
   (`PolicyRevisionReevaluationTests`). Re-evaluation never resets the durable
   attempt budget, so an exhausted obligation is re-escalated under the new
   revision rather than dispatched. Scope-cap and ambiguous-handoff stops stay
   terminal. CI-remediation re-dispatch for PRs such as Rudiment #446 is owned
   by the protected remediation path (#319); hosted re-dispatch is **not
   demonstrated** here.

## Residual gaps

- Diagnostic stale/superseded distinction: #242, protected change via #319.
- Checkpoint recovery and liveness: #239.
- Livelock and no-progress bounds: #228.
- Lifecycle regression coverage: #243.
- QA registration corrections: #187 owns the additive contract; the correction
  policy needs an authorised protected change via #319.

## Closure status

#303 is **not** closed by this change. Hosted recovery evidence, the
diagnostic-guard resolution, the QA correction policy and already-escalated
CI-remediation re-dispatch are still outstanding. The PR must not claim that
it closes the issue.
