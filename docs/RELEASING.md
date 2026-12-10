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
   own setup, CI, caches and preview workflows.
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
