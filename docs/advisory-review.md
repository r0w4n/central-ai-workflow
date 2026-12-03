# Advisory AI review

Copy examples/adversarial-review.yml into a consumer repository and pin a reviewed Central commit. An authorised owner comments /ai review on an open same-repository Central-generated AI PR (drafts are supported). Optionally append the exact current full head SHA. The bare command snapshots the head when the job starts, not when the comment was written. No prior gate notice or successful CI is required. The linked authorised issue must remain open.

The workflow acknowledges the request in one bot comment, reviews a bounded immutable text snapshot without a GitHub token or PR checkout, then updates that comment with findings, incomplete or stale status. Review findings do not change code, commit statuses, branch protections or merge eligibility. A new comment can request a fresh review. The existing implementation and revision workflows are separate.

Remove the old pull_request_target review gate and statuses permission when updating the consumer. Do not require the advisory review as a branch-protection check. Existing required CI remains unchanged.

Evidence is limited to 50 changed text files and 180 KB; unsupported files and excessive context fail closed. Review is not a guarantee of correctness. Live model execution and consumer comment-triggered integration must be verified after rollout.
