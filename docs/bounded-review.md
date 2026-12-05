# Bounded independent AI review

Opt in by using `.github/workflows/bounded-review.yml` from an approved base-branch caller (see `examples/bounded-review.yml`). The consumer supplies the names of its mandatory CI checks, approved PR author/base and optional setup action. No consumer-specific build/test policy is embedded here.

- A same-repository ready AI PR opened by the approved publication App starts the chain; the owner can also explicitly comment `/ai review` to start it on an existing PR, including a draft. `/ai review <full SHA>` remains an advisory-only command in the example.
- Trusted orchestration waits for all configured required checks to succeed on the exact head, records the review request as a PR comment, then invokes the existing independent reviewer. The reviewer has no write credentials and does not run tests.
- Validated findings are P0 (critical), P1 (high), P2 (medium), P3 (low). Only P0/P1 findings and demonstrably unmet mandatory requirements enter the automatic revision handoff. Unverified requirements, limitations and incomplete coverage prevent a readiness verdict. P2/P3 findings remain visible but advisory.
- The handoff is a trusted bot PR comment bound to the same Actions run, attempt, round, head and base. The existing revision pipeline revalidates it, edits in the restricted workspace and publishes through the existing trusted Git pipeline. No agents push code.
- At most two automatic revision calls and three independent reviews are possible in one chain. A no-change revision still requires independent review. Changed heads, invalid evidence, unresolved blockers or failed jobs stop the chain and are reported. A rerun does not start another chain; use a new owner command after examining the outcome.
- Existing CI-failure remediation is separate. A competing head update makes this chain stale; do not silently adopt the new commit. The owner can restart explicitly.
- **No automatic merge**. The final trusted job rechecks the exact reviewed head/base and mandatory CI before announcing readiness for human merge review. Drafts remain drafts. A separate merge policy will be introduced only after the loop has been proven.

This feature deliberately does not claim that successful CI or an AI review proves correctness. Keep the existing repository rulesets and required checks.
