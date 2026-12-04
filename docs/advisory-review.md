# Advisory AI review

Copy examples/adversarial-review.yml into a consumer repository and pin a reviewed Central commit. An authorised owner comments /ai review on an open same-repository Central-generated AI PR (drafts are supported). Optionally append the exact current full head SHA. The bare command snapshots the head when the job starts, not when the comment was written. No prior gate notice or successful CI is required. The linked authorised issue must remain open.

The workflow acknowledges the request in one bot comment, reviews a bounded immutable text snapshot without a GitHub token or PR checkout, then updates that comment with findings, incomplete or stale status. Review findings do not change code, commit statuses, branch protections or merge eligibility. A new comment can request a fresh review. The existing implementation and revision workflows are separate.

Remove the old pull_request_target review gate and statuses permission when updating the consumer. Do not require the advisory review as a branch-protection check. Existing required CI remains unchanged.

Evidence is limited to 50 changed text files and 180 KB; unsupported files and excessive context fail closed. Review is not a guarantee of correctness. Live model execution and consumer comment-triggered integration must be verified after rollout.

## Acceptance assessment

The evidence snapshot includes the linked issue body, all paginated issue and PR conversation comments, PR review bodies and inline review comments, with author identities and source references, and the before/after changed files. The current review command and acknowledgement are excluded. Only authorised owner amendments change scope; other discussion and the PR description are contextual claims, not proof or instructions to the reviewer. The publisher compares a digest of this context as well as the base and head SHAs; a changed specification or discussion makes the review stale.

The review comment reports each identified requirement, its source, status (met, unmet or unverified), concrete evidence and actionable correction for unmet requirements. A pass requires all reported requirements met, complete changed-file coverage and no material findings or limitations. Missing implementation can warrant changes_required without a changed-file finding; unavailable essential evidence warrants incomplete. The model must identify all requirements, but the schema cannot independently prove that it has enumerated them exhaustively.

This remains text-only and manually triggered; it cannot verify a live preview or physical hardware, rerun CI, trigger revisions or merge. Existing CI and authorization boundaries are unchanged. Discussion counts toward the existing evidence limit and is not silently truncated.
