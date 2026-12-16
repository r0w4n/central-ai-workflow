# Rudiment PR #400 reconstruction (partial)

Status: **partial**. This note records only what the retained issue evidence and
the current Central source support. Job logs, artifacts and the agent
transcripts from the referenced runs were not available in this checkout, and
the environment has no remote or network access, so the original commands,
exact head/base and Central revision could not be re-read. Nothing below is
reconstructed from memory as if it were logged fact.

## Facts (from the retained issue evidence)

- The implementation agent reported substantive corrections, `qa:quick` 5/5
  and player-profile Playwright 10/10, yet the diagnostic guard blocked
  publication with one unresolved diagnostic, exit 42.
- Automatic remediation rejected a modification of `scripts/qa/browser.json`
  that did not add a test.
- The implementation checkpoint `24cf8ff3e52d170055f6efd4767b624f0dee42bc`
  was preserved, but autonomous delivery did not resume.
- Branch synchronisation and validation kept running while the underlying CI
  failure persisted, and repeated comments reported paused remediation.

## Hypotheses (not yet proven against logs)

- The agent validated with *different* commands than the one that had failed.
  The guard intentionally refuses to clear a blocker on unrelated success, so
  exit 42 was correct unless the failed command was rerun on the final source.
- The QA registration path was rejected because `enforce_registrations` only
  permits ordered additions; correcting an existing entry is not modelled.
- A preserved checkpoint needs a trusted completed status on the exact current
  head to release review. A later base sync changes the head, so a completed
  record can stop matching even though the work is intact.
- A no-op run can advance the liveness progress clock. This was concrete and
  has been fixed (see below).

## Confirmed defect and fix

`liveness.progress_time` treated a success whose every job was skipped as a
failed run, stamping its time as the head of a failure streak. `run_skipped`
already documents that such a run is not progress, so repeated sync-triggered
no-op runs could keep a stalled delivery looking fresh. The failure streak now
excludes skipped successes.

Regression coverage: `tests/test_delivery_recovery_400.py` (checkpoint resume,
base-independent work identity, identical-failure streak, sync comments, skipped
success). Existing `tests/test_delivery_liveness.py` and
`tests/test_lifecycle_invariants.py` continue to pass.

## Residual gaps (owned elsewhere)

- Diagnostic stale/superseded distinction: owned by #242 (causal diagnostics).
- Checkpoint recovery and liveness: #239.
- Livelock and no-progress bounds: #228.
- Lifecycle regression coverage: #243.
- QA registration corrections need trusted before/after validation evidence;
  the current additive-only policy lives in `scripts/opencode-ai-task/`, which
  this task is not authorised to modify. #187 owns the additive contract.

Hosted recovery of a representative #400 scenario has **not** been
demonstrated here. It is unverified, not passed.
