# Reusing application build and validation evidence

Investigation for #129. Decision: **do not implement a cross-workflow reuse
mechanism; recommend closing the issue after this evidence.**

## Measured baseline

Reference consumer (Rudiment), representative successful runs on
12 December 2026. Job and step durations are GitHub Actions wall time on
`ubuntu-24.04`, already including dependency caches. Run IDs are linked so every
number can be re-read from the Actions UI.

| Workflow (event) | Run | Job | Job time | Recorded steps |
| --- | --- | --- | --- | --- |
| Quality assurance (PR) | [48994957295](https://github.com/r0w4n/Rudiment/actions/runs/48994957295) | Code quality, unit tests, and build | 4.2 min | setup 36 s, qa:quick 66 s, qa:unit 61 s, production build 74 s |
| | | Browser correctness and accessibility | 10.4 min | browser suite dominates |
| Performance regression checks (PR) | [48994957208](https://github.com/r0w4n/Rudiment/actions/runs/48994957208) | fast | 2.7 min | qa:performance 111 s |
| AI PR preview (PR) | [48994957254](https://github.com/r0w4n/Rudiment/actions/runs/48994957254) | build | 1.9 min | setup 37 s, preview compilation 65 s |
| | | publish (trusted) | 0.3 min | - |
| Pages release (`push` to main) | [48993843067](https://github.com/r0w4n/Rudiment/actions/runs/48993843067) | build | 12.7 min | qa:quick 56 s, qa:unit 52 s, production build 67 s, browser 490 s, a11y 17 s, release performance 35 s |
| | | deploy | 0.2 min | - |

A single PR head is compiled by four independent jobs (quality build, browser
build, performance build, preview build), and the merged `main` snapshot is
compiled a fifth time for release. The PR critical path is dominated by browser
QA (10.4 min), not by duplicated compilation.

## Snapshot identity

The workflows do not all validate the same object under `pull_request`:

- `quality.yml` and `performance.yml` use the default `actions/checkout`, which
  checks out GitHub's synthetic merge ref (`refs/pull/<n>/merge`) for
  `pull_request`;
- `ai-pr-preview.yml` explicitly checks out `github.event.pull_request.head.sha`;
- `pages.yml` runs on the merged `main` commit after push.

The PR head and its merge commit are distinct commit identities, but their Git
**trees may be equal** (a clean merge can reproduce the head tree). Equivalence
must therefore be *proven* by comparing the exact tree plus the build inputs and
environment - never assumed from a matching PR number or a green check. The
post-merge release gate remains mandatory regardless, because a later base
advance changes the merge tree after any PR evidence was produced.

## What safe reuse would require

Evidence may only be reused when **all** of the following are identical or
provably equivalent:

- the exact source tree (Git tree object), not merely the PR number;
- the snapshot identity: PR head, PR merge commit, and post-merge `main`;
- the base commit, because a changed base changes the merge tree and dependency
  resolution;
- dependency lockfiles and the toolchain (Rust/Cargo, node/npm, browser);
- build flags, public URL, feature flags and the environment the tests assume;
- artifact integrity and provenance: who produced it, from which commit, with
  which flags, and that it was not modified afterwards.

A successful PR check never proves that a later production merge snapshot is
valid: the merge commit contains a different tree whenever the base advanced.

## Native capabilities and existing mechanisms

- GitHub artifacts are **run-scoped by default**, but
  `actions/download-artifact` natively supports downloading from another
  workflow run with `run-id` and `github-token` (cross-run read, no custom
  downloader required). The producing run, its exact commit, its flags and the
  artifact digest still have to be verified by the consumer before any
  privileged use; that trust decision - not the download mechanism - is the
  real cost.
- The consumer already reuses a build **within** one run where it is safe: the
  release workflow builds once and runs browser, accessibility and performance
  gates with `--skip-build`, recording provenance with
  `scripts/qa/build-provenance.mjs`.
- Dependency and toolchain caches already remove most repeated download and
  compilation cost; the remaining time is application-specific work.

## Assessment

| Candidate | Expected saving | Verdict |
| --- | --- | --- |
| Browser job reuses the quality job's build (same run) | derived estimate 1-2 min, but serialises two parallel jobs and changes test-build assumptions | Not justified without hosted equivalence proof |
| Performance/preview download a PR-head build from another run | derived estimate 2-4 min per PR | Unsafe by default: merge-ref vs head tree, different flags, and a provenance/trust check would be needed before any privileged use; the saving does not outweigh that boundary |
| Release reuses PR validation | ~13 min on main | **Unsafe**: different merge snapshot; would remove mandatory release assurance |
| Keep PR caches and within-run `--skip-build` | already realised | Retain |

The savings estimates above are **derived from the job durations, not measured
from a trial implementation**, and are marked unverified. No optimisation
delivers a demonstrable, safe benefit for the cost of the trust boundary it
would require. Removing mandatory checks because they are expensive is out of
scope.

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
