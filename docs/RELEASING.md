# Releasing and updating consumers

1. Develop central changes on a branch, open a PR, run shell syntax checks,
   actionlint and the regression suite, and review trust boundaries and
   permissions. Merge only after the required central checks pass.
2. Keep central `main` protected. Consumers that follow `@main` receive only
   reviewed central changes. GitHub resolves each reusable workflow run to an
   immutable `job.workflow_sha`; central verifies that checkout before using
   its scripts.
3. For a changed central interface, merge central first, then update the thin
   consumer caller in its own reviewed PR. Update the AI task, review,
   reconciliation and branch-sync callers together. The consumer retains its
   own setup, CI, caches and preview workflows. A caller permission change is
   part of the interface: grant any newly required scope (for example the
   `issues: read` addition to `ci-remediation.yml`'s `route` job, #677) in the
   same reviewed consumer PR that adopts the revision, and run
   `scripts/check-caller-compatibility.py` against the consumer first — an
   un-migrated caller either fails GitHub's static permission validation at
   startup or fails closed at the new read.
4. Run a controlled live end-to-end trial. Confirm the resolved central SHA,
   exact PR head and base, required consumer checks, passing independent
   review claim, branch ancestry, and native merge outcome. A green Actions
   run alone does not establish that delivery completed.
5. For an immutable release, record the reviewed 40-character `main` commit
   SHA and change all related consumer `uses:` references to that SHA in one
   reviewed consumer PR. Never pin to an unmerged central branch or mutable
   tag. To migrate back, change all related callers to protected `@main`
   together and repeat the live trial.
6. When adopting checkpoint recovery, test a controlled failure and confirm
   restricted-artifact validation opens a draft recovery PR only. A separate
   exact-head CI and independent review must pass before an opted-in merge.

An auto-merge opt-in belongs in the consumer's bounded-review caller. Central
does not replace consumer CI or bypass native branch protection. A human veto,
stale review, moving base or unresolved conflict keeps the PR unmerged.

## Compatibility and rollback

The caller interface (inputs, secrets, permissions, outputs) is recorded in
[compatibility.md](compatibility.md). Before merging a central interface
change, run:

```sh
python3 scripts/check-caller-compatibility.py examples/*.yml
python3 scripts/check-caller-compatibility.py --central-root . /path/to/consumer/.github/workflows/*.yml
```

For a quick rollback, pin all related consumer callers to the previous reviewed
central commit SHA in one PR. Tags are optional human-readable anchors only;
never treat a mutable tag as an immutable release. Reverting central `main`
through a reviewed PR is the alternative, never a force push.

Central's own self-hosted callers follow the staged rollout in
[central-maintenance.md](central-maintenance.md). Do not enable `auto_merge` for
them without its hosted gate and recovery evidence.
