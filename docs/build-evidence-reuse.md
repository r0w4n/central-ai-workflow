# Reusing application build and validation evidence

Investigation for #129. Decision: **do not implement a cross-workflow reuse
mechanism; recommend closing the issue after this evidence.**

## Measured baseline

Reference consumer (Rudiment), representative successful runs on
12 December 2026. Job durations are the GitHub Actions job wall time at
`ubuntu-24.04`; they already include dependency caches.

| Workflow (event) | Job | Duration |
| --- | --- | --- |
| Quality assurance (PR) | validation-eligibility | 0.1 min |
| | Code quality, unit tests, and build | 4.2 min |
| | Browser correctness and accessibility | 10.4 min |
| Performance regression checks (PR) | fast | 2.7 min |
| AI PR preview (PR) | build | 1.9 min |
| | publish (trusted) | 0.3 min |
| Pages release (`push` to main) | build (comprehensive QA + production build) | 12.7 min |
| | deploy | 0.2 min |

A single PR head is therefore compiled by four independent jobs (quality,
browser, performance, preview), and the merged `main` snapshot is compiled a
fifth time for release. The PR wall clock is dominated by the browser job, not
by duplicated compilation.

## What safe reuse would require

Evidence may only be reused when **all** of the following are identical or
provably equivalent:

- the exact source tree (commit SHA and Git tree), not merely the PR number;
- the snapshot identity: PR head, PR merge commit (head merged into current
  base), and the post-merge `main` commit are different trees;
- the base commit, because a changed base changes the merge tree and the
  dependency resolution;
- dependency lockfiles and the toolchain (Rust/Cargo, node/npm, browser);
- build flags, public URL, feature flags and the environment the tests assume;
- artifact integrity and provenance: who produced it, from which commit, with
  which flags, and that it was not modified afterwards.

A successful PR check never proves that a later production merge snapshot is
valid: the merge commit contains a different tree. Production release
validation must run on the merged snapshot.

## Native capabilities and existing mechanisms

- GitHub artifacts are **run-scoped**. There is no native artifact handoff
  between the independent quality, performance and preview workflow runs.
  Cross-run reuse would need an API downloader in a privileged job, an
  explicit provenance check and a trust decision about the producing run.
- The consumer already reuses a build **within** one run where it is safe:
  the release workflow builds once and runs browser, accessibility and
  performance gates with `--skip-build`, and records provenance with
  `scripts/qa/build-provenance.mjs`.
- Dependency and toolchain caches already remove most repeated download and
  compilation cost; the remaining time is application-specific work.
- Sharing the quality build with the browser job inside one run would
  serialise two currently parallel jobs and the browser suite assumes its own
  test build, so the saving is small and the correctness risk is real.

## Assessment

| Candidate | Expected saving | Verdict |
| --- | --- | --- |
| Browser job reuses the quality job's build (same run) | ~1-2 min, but serialises jobs and changes test build assumptions | Not justified without hosted equivalence proof |
| Performance/preview reuse a PR-head build from another run | ~2-4 min per PR | Unsafe: run-scoped artifacts, different flags, needs a provenance broker and a new trust boundary |
| Release reuses PR validation | ~13 min on main | **Unsafe**: different merge snapshot; would remove mandatory release assurance |
| Keep PR-level caches and within-run `--skip-build` | already realised | Retain |

No optimisation delivers a demonstrable, safe benefit for the cost of the new
trust boundary it would require. Removing mandatory checks merely because they
are expensive is explicitly out of scope.

## Security review and rollback (if revisited later)

Any future implementation must keep untrusted artifacts out of privileged
deployment jobs as executable code, verify the producing run/commit/flags and
artifact digest, fail closed on mismatch, and keep release validation on the
merged snapshot. Rollback is deleting the reuse path and restoring the
independent job; no state migration is involved.

## Central versus consumer ownership

Central owns only the generic exact-snapshot evidence policy stated above. The
consumer owns build flags, toolchain, test selection, provenance records and
the decision to reuse. No Central change is required, and this document adds no
automation.
