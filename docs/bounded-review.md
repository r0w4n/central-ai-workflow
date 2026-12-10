# Bounded independent AI review

Opt in by using `.github/workflows/bounded-review.yml` from an approved base-branch caller (see `examples/bounded-review.yml`). The consumer supplies the names of its mandatory CI checks, approved PR author/base and optional setup action. No consumer-specific build/test policy is embedded here.

- A same-repository ready AI PR opened by the approved publication App starts the chain; the owner can also explicitly comment `/ai review` to start it on an existing PR, including a draft. `/ai review <full SHA>` remains an advisory-only command in the example.
- Trusted orchestration waits for all configured required checks to succeed on the exact head, records the review request as a PR comment, then invokes the existing independent reviewer. The reviewer has no write credentials and does not run tests.
- Validated findings are P0 (critical), P1 (high), P2 (medium), P3 (low). Only P0/P1 findings and unmet blocking acceptance criteria enter automatic revision. P2/P3 findings remain visible as advisory. Supporting diagnostic logs, repetition artifacts and other nonessential evidence gaps may be reported as advisory requirements when functional acceptance is independently verified. Missing functionality, essential evidence, required tests, security and data integrity must not be classified as advisory. Incomplete coverage, unverified functional requirements and essential limitations prevent readiness. The next review verifies fixes and reports remaining findings; advisory items do not trigger another agent call.
- The handoff is a trusted bot PR comment bound to the same Actions run, attempt, round, head and base. The existing revision pipeline revalidates it, edits in the restricted workspace and publishes through the existing trusted Git pipeline. No agents push code.
- At most two automatic revision calls and three independent reviews are possible in one chain. Each successful revision is followed by fresh required CI validation and independent review of the resulting head; a no-change revision still requires independent review. Outstanding blocking findings at the final round, unresolved disagreements, invalid evidence or failed jobs prevent clean handover and automatic merge and are reported for human disposition. Competing head updates invalidate the chain. A rerun does not start another chain; use a new owner command after examining the outcome.
- Existing CI-failure remediation is separate. A competing head update makes this chain stale; do not silently adopt the new commit. The owner can restart explicitly.
- **Auto-merge is disabled by default.** After validating the review loop, explicitly opt in from the trusted consumer caller with `auto_merge: true`. A separate, fresh trusted runner alone can perform a native squash merge. Drafts and advisory reviews never auto-merge. The existing two-revision/three-review ceiling is unchanged.

This feature deliberately does not claim that successful CI or an AI review proves correctness. Keep the existing repository rulesets and required checks.


## Optional automatic squash merge

Only the latest successful bounded review can supply a candidate. The separate gate validates the final bot-authored review request and published pass comment, unchanged issue and owner-authored requirement/feedback digest, authorised same-repository AI App provenance, exact head and base, and all configured required checks on that head. A later owner review command or independent review claim supersedes the candidate even if the head is unchanged. It rejects drafts, the `ai-no-merge` hold label on either the pull request or its authorised original issue (checked live at both merge validations), outstanding human change requests, non-clean/unknown merge state and reruns. No agent receives the merge credential.

Before opting in, configure native branch protection/rulesets to require all of the caller's mandatory checks with **Require branches to be up to date before merging** enabled. The publication App must not have a protection bypass. The gate independently checks native strict protection and the App's GitHub-reported ability to bypass rules. It requires the reviewed base to be an ancestor of the reviewed head and still be the current branch tip. Native GitHub squash merge uses the exact reviewed head SHA and still enforces repository rules. No direct push to the protected branch, no fake approving reviews, no admin merge, no retry on refusal. Using the scoped App token rather than the default Actions token permits ordinary push-triggered deployment workflows.

GitHub's native merge API atomically guards the head, not the base or discussion. The gate re-reads these, human vetoes, and native protection immediately before merging, serialises automation merges per target branch with GitHub's bounded pending queue, and requires strict native checks to protect against a concurrent base update. It cannot atomically guard human comment/label changes in that final API interval. A newer base requires fresh CI and independent review on an updated branch; this version does not automatically rebase, bypass or silently adopt it. GitHub's queue allows up to 100 pending merges; a larger burst can cancel additional jobs and requires manual recovery. API permission/protection failures stop and report for manual review. Verify actual repository protection and App compatibility before enabling; no settings are modified by this workflow.

## Issue closure and rollout

The direct merge, merge recovery, and issue-closure recovery paths use a
separate App installation token scoped to the consumer repository with
**Issues: Read and write**. The token used for native merge keeps its existing
permissions; consumer workflow tokens do not need Issues write. Failure to
mint or use the closure token cannot prevent an otherwise eligible native
merge, but verified closure failures are reported separately.

1. In the publication App's settings on GitHub, open **Permissions &
   events → Repository permissions → Issues**, select **Read and write**,
   and save. The installation owner must approve the permission update
   through GitHub's approval prompt or email. Verify the installation
   includes the consumer repository. See [GitHub's App update guide](https://docs.github.com/en/apps/maintaining-github-apps/modifying-a-github-app-registration).
2. After normal review and merge, consumers following protected central main
   pick up the change on new runs. Consumers using immutable refs should
   update the bounded-review and reconciliation callers to the reviewed
   full central SHA. Do not grant Issues write to the consumer workflow token.
3. To verify on a live consumer, observe the next authorized auto-merge:
   confirm the PR landed on the default branch and its linked issue was
   closed as completed. For a prior eligible merge, use the existing
   scheduled reconciliation or have the repository owner run the consumer's
   reconciliation workflow manually with handover recovery enabled. Verify
   that the recovery job closed the issue against the existing merge commit,
   without a new native merge or implementation run. A changed issue body,
   deliberate reopening, or missing trusted merge evidence still blocks
   closure.
