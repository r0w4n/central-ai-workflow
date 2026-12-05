# Bounded independent AI review

Opt in by using `.github/workflows/bounded-review.yml` from an approved base-branch caller (see `examples/bounded-review.yml`). The consumer supplies the names of its mandatory CI checks, approved PR author/base and optional setup action. No consumer-specific build/test policy is embedded here.

- A same-repository ready AI PR opened by the approved publication App starts the chain; the owner can also explicitly comment `/ai review` to start it on an existing PR, including a draft. `/ai review <full SHA>` remains an advisory-only command in the example.
- Trusted orchestration waits for all configured required checks to succeed on the exact head, records the review request as a PR comment, then invokes the existing independent reviewer. The reviewer has no write credentials and does not run tests.
- Validated findings are P0 (critical), P1 (high), P2 (medium), P3 (low). Only P0/P1 findings and demonstrably unmet mandatory requirements enter the automatic revision handoff. Unverified requirements, limitations and incomplete coverage prevent a readiness verdict. P2/P3 findings remain visible but advisory.
- The handoff is a trusted bot PR comment bound to the same Actions run, attempt, round, head and base. The existing revision pipeline revalidates it, edits in the restricted workspace and publishes through the existing trusted Git pipeline. No agents push code.
- At most two automatic revision calls and three independent reviews are possible in one chain. A no-change revision still requires independent review. Changed heads, invalid evidence, unresolved blockers or failed jobs stop the chain and are reported. A rerun does not start another chain; use a new owner command after examining the outcome.
- Existing CI-failure remediation is separate. A competing head update makes this chain stale; do not silently adopt the new commit. The owner can restart explicitly.
- **Auto-merge is disabled by default.** After validating the review loop, explicitly opt in from the trusted consumer caller with `auto_merge: true`. A separate, fresh trusted runner alone can perform a native squash merge. Drafts and advisory reviews never auto-merge. The existing two-revision/three-review ceiling is unchanged.

This feature deliberately does not claim that successful CI or an AI review proves correctness. Keep the existing repository rulesets and required checks.


## Optional automatic squash merge

Only the latest successful bounded review can supply a candidate. The separate gate validates the final bot-authored review request and published pass comment, unchanged issue/PR discussion digest, authorised same-repository AI App provenance, exact head and base, and all configured required checks on that head. It rejects drafts, the `ai-no-merge` hold label, outstanding human change requests, non-clean/unknown merge state and reruns. No agent receives the merge credential.

Before opting in, configure native branch protection/rulesets to require all of the caller's mandatory checks with **Require branches to be up to date before merging** enabled. The publication App must not have a protection bypass. The gate independently checks native strict protection and the App's GitHub-reported ability to bypass rules. It requires the reviewed base to be an ancestor of the reviewed head and still be the current branch tip. Native GitHub squash merge uses the exact reviewed head SHA and still enforces repository rules. No direct push to the protected branch, no fake approving reviews, no admin merge, no retry on refusal. Using the scoped App token rather than the default Actions token permits ordinary push-triggered deployment workflows.

GitHub's native merge API atomically guards the head, not the base or discussion. The gate re-reads these immediately before merging, serialises automation merges per target branch, and requires strict native checks to protect against a concurrent base update. It cannot atomically guard human comment/label changes in that final API interval. A newer base requires fresh CI and independent review on an updated branch; this version does not automatically rebase, bypass or silently adopt it. API permission/protection failures stop and report for manual review. Verify actual repository protection and App compatibility before enabling; no settings are modified by this workflow.
