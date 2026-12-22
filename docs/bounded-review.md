# Bounded independent AI review

Opt in by using `.github/workflows/bounded-review.yml` from an approved base-branch caller (see `examples/bounded-review.yml`). The consumer supplies the names of its mandatory CI checks, approved PR author/base and optional setup action. No consumer-specific build/test policy is embedded here.

- A same-repository ready AI PR opened by the approved publication App starts the chain; the owner can also explicitly comment `/ai review` to start it on an existing PR, including a draft. `/ai review <full SHA>` remains an advisory-only command in the example.
- Trusted orchestration waits for all configured required checks to succeed on the exact head, records the review request as a PR comment, then invokes the existing independent reviewer. The reviewer has no write credentials and does not run tests.
- Validated findings are P0 (critical), P1 (high), P2 (medium), P3 (low). Only P0/P1 findings and unmet blocking acceptance criteria enter automatic revision. P2/P3 findings remain visible as advisory. Supporting diagnostic logs, repetition artifacts and other nonessential evidence gaps may be reported as advisory requirements when functional acceptance is independently verified. Missing functionality, essential evidence, required tests, security and data integrity must not be classified as advisory. Incomplete coverage, unverified functional requirements and essential limitations prevent readiness. The next review verifies fixes and reports remaining findings; advisory items do not trigger another agent call.
- The handoff is a trusted bot PR comment bound to the same Actions run, attempt, round, head and base. The existing revision pipeline revalidates it, edits in the restricted workspace and publishes through the existing trusted Git pipeline. No agents push code.
- At most two automatic revision calls and three independent reviews are possible in one chain. Each successful revision is followed by fresh required CI validation and independent review of the resulting head; a no-change revision still requires independent review. A later round that repeats the same blocking findings or actionable criteria with unchanged evidence is escalated instead of spending another revision; a genuinely resolved or reclassified finding is progress. A subjective or ambiguous criterion that no evidence can settle is reported as `owner_clarification_required` with one concrete question: that is a terminal non-passing outcome asking the owner, not a revision task, not a manual-acceptance declaration and never a merge candidate. Outstanding blocking findings at the final round, unresolved disagreements, invalid evidence or failed jobs prevent clean handover and automatic merge and are reported for human disposition with the stage, blocking counts, evidence link and smallest next step. Competing head updates invalidate the chain. A rerun does not start another chain; use a new owner command after examining the outcome.
- Existing CI-failure remediation is separate. A competing head update makes this chain stale; do not silently adopt the new commit. The owner can restart explicitly.
- **Auto-merge is disabled by default.** After validating the review loop, explicitly opt in from the trusted consumer caller with `auto_merge: true`. A separate, fresh trusted runner alone can perform a native squash merge. Drafts and advisory reviews never auto-merge. The existing two-revision/three-review ceiling is unchanged.

This feature deliberately does not claim that successful CI or an AI review proves correctness. Keep the existing repository rulesets and required checks.

## Release review policy

The ordinary consumer policy above is the default and is unchanged. Central
self-maintenance applies a stricter, independently enforced release policy from
[#237](https://github.com/r0w4n/central-ai-workflow/issues/237): actionable
in-scope P0, P1 and P2 findings block revision and release, and every P3 finding
must be assessed with a recorded disposition (its evidence, impact and
correction stay in the immutable acceptance record). P3 remains advisory and
does not alone trigger another revision.

The policy is selected from trusted run identity only: `config/release-policy.conf`
names the Central repository, and the reviewed `GITHUB_REPOSITORY` must match it.
A consumer run executes the same Central checkout but reviews a different
repository, so it keeps the consumer default. Candidate code cannot set the
repository identity, and no arbitrary environment value selects a policy. The
isolated reviewer stages only trusted `.py` files, so authorisation also stages
this trusted policy file beside them; without it local validation would silently
fall back to the consumer default while publication re-derived the Central
policy. Pure review helpers default to the consumer policy; the production
review and merge paths pass the selected policy explicitly. The trusted merge and status paths
re-apply it to the recorded findings, so a passing claim produced under the
consumer default cannot release a Central candidate with a blocking P2 or an
undisposed P3.

## Evidence-pending verification

A published assessment that is `incomplete` only because an acceptance
criterion is `unverified` with no correction, or because the review recorded an
explicit limitation, is **evidence-pending** - not a crashed, timed-out or
failed reviewer. Source reading cannot produce live hosted evidence, so a
further review or coding revision over the same evidence cannot change the
outcome.

- The bounded chain records the decision `verify`, names every outstanding
  criterion ID with its source and evidence gap, states that the assessment was
  published successfully, and does not hand over, merge or ask the owner for a
  decision while an authorised hosted scenario or explicit manual acceptance
  can establish the evidence.
- Recovery classifies the state as `evidence-pending` rather than an unknown
  execution failure. It publishes one deduplicated obligation record
  (`central-ai-verification-obligation`) and returns `awaiting-verification`
  instead of spending review attempts or escalating. Repeated sweeps, duplicate
  events and elapsed time over unchanged evidence are no-ops.
- A trusted hosted-verification receipt (`central-ai-verification-evidence
  obligation=<digest> scenario=<slug> result=passed head=<sha> base=<sha>
  run=<id>`, published by trusted automation) wakes at most one re-evaluation
  of the exact snapshot. Only receipts for the exact obligation, head and base
  with `result=passed` qualify; partial, failing, stale, mismatched, untrusted
  or fabricated receipts never wake a review and never authorise a pass or
  merge themselves. The independent reviewer still assesses the evidence.
- Receipts are bounded separately (three distinct scenario/run receipts per
  obligation) from the review episode budget, and a receipt is only meaningful
  after its obligation was published. Obligation identity is the exact snapshot
  plus criterion identities, not evidence prose: a reworded gap in a later
  assessment never mints a second obligation or resets the bound. A published
  obligation that receives no trusted receipt for 24 hours (or exhausts the
  receipt allowance) becomes one accurate missing-capability escalation that
  names the criteria and the owner decision - provide or authorise the hosted
  scenario, declare manual acceptance, or waive the criterion - instead of
  waiting forever or claiming a reviewer crash. Genuine execution/validation/transport failures keep their
  bounded recovery, actionable `unverified` criteria with a correction still
  route to revision, owner clarification and manual acceptance keep their
  terminal gates, and owner holds always win.

The operational hosted proof for #460/#482 remains tracked hosted work: these
unit regressions prove the routing and deduplication, not live GitHub event
delivery or mutations.

## Out-of-scope findings

The independent reviewer may report up to five structured P0-P2 defects that are
outside the authorised task in the optional `out_of_scope` array: title,
severity, repository, exact paths, evidence, impact, scope rationale and
suggested action. Only the current repository is eligible, and a path the pull
request changed is rejected, so a possible PR-introduced regression cannot be
deferred as out of scope.

The trusted publisher records fresh findings once in a deduplicated PR comment
keyed by stable fingerprints. When the caller supplies the publication App
credentials, it also creates or reuses exactly one follow-up issue per
fingerprint **in the current repository**, using a least-privilege
`issues: write` installation token that no agent receives. Issues carry no
labels - never `ai-task` - so they cannot trigger implementation. The body
carries the fingerprint, origin PR, reviewed head and Central policy for
traceability. Identity uses the repository and sorted exact paths, not title,
severity, impact, evidence or run-specific prose. This deliberately groups
out-of-scope obligations covering the same paths; different affected path sets
stay separate. A direct paginated inventory read over open **and closed**
issues recognises both new and legacy trusted markers, avoiding the search
index's visibility delay: a closed follow-up remains the durable record of its
obligation instead of causing a second issue, and a record published under an
older fingerprint formula is recognised by its exact rendered path set.
A repository-wide publication job queue serialises issue lookup and creation
across PRs. The existing issue remains the owner-triage location. Without
the credential, or on API failure, the PR record states the exact non-creation
reason and a later review retries. Owner triage decides any follow-up work.
A duplicate delivery or rerun of the publication job is a no-op once the
immutable claim carries the final verdict for its exact snapshot: it never
reposts an assessment or finding record and never overwrites the verdict.
Only an in-progress or failed claim is retried, and a genuinely new review
always has a new claim.

Coding agents (implementation, revision and remediation) may include the same
block with the `central-ai-agent-out-of-scope` marker in their summary. Trusted
publication validates it with the same contract against the exact candidate
changed paths, records at most one deduplicated PR comment and never creates an
issue or applies a label from this path. A malformed optional block is surfaced
as a warning and never blocks delivery; it is untrusted data, not instructions.

## Acceptance-history continuity

Each trusted acceptance record carries a stable `AC-` identity per criterion and a stable `F-` identity per finding.

Each trusted acceptance record carries a stable `AC-` identity per criterion and a stable `F-` identity per finding. The identity is first derived from the attributed source and exact requirement text (or finding path and impact). A later review that faithfully clarifies wording, splits a criterion or refines a finding claims the prior identity with `prior_id` instead of silently minting a new one. Every prior identity must be accounted for exactly once: retained by exact text, claimed by `prior_id`, or, for findings, explicitly resolved with `Finding resolved: F-...` and evidence. A changed criterion text requires a `Criterion updated:` reason; a changed status or finding severity requires `Assessment changed:`. The trusted validator rejects missing, duplicate or unsupported claims and names the affected IDs. The reviewer's bounded repair pass runs the same transition preview before publication, so it can correct an omission rather than repeat it; publication still revalidates the authoritative history and rejects a history that changed during review. Records remain readable across the v1 (content-derived only) and v2 (stable identity plus derived identity) formats. The automatic revision handoff carries prior-attempt rows as context only: every canonical prior status is preserved (a previously met criterion may regress to unmet), but each historical row must map by validated identity to a current actionable requirement, so history never authorises work or overrides a current manual or owner decision.

Recovery reads a claim's verdict only from its trusted prefix: the verdict heading and the reviewed commit line published by trusted orchestration. Model-authored text inside the rendered evidence block can never close a review episode, suppress failure recovery or satisfy a passing-state check.

A review invalidated by newer discussion or a head change is supersession, not
a human escalation. Its final status says so and points to bounded automatic
re-drive; it does not ask the owner for a command. Recovery episodes are keyed
by the requirements scope and the verified content identity of the review
policy: an unrelated Central deployment keeps the same budget and terminal stop,
while a material policy change opens exactly one fresh exact-head review.
Duplicate events for one identity remain no-ops.


## Schema repair and diagnostic evidence

Deterministic normalisation runs before any model repair: an optional `prior_id`
that is empty claims no identity and is dropped, a missing optional `correction`
is filled only for statuses that permit it, and a repair candidate that omits
rows is completed from the original rejected report when the rows it returned
are an ordered subset. Non-empty invalid identity claims, changed retained
fields and unrelated, reordered or duplicate rows still fail closed: no prior
identity is fabricated and no verdict is promoted. Evidence is frozen as well,
with one exception: a repair may append the documented continuity reason
(`Criterion updated:` or `Assessment changed:`) that a rejected transition
asked for, while keeping the original evidence as an exact prefix. Replacing or
paraphrasing evidence is rejected. A repair that cannot be reconciled with the
original report is never guessed; after bounded repairs do not converge, one
fresh bounded review runs with the original task before the chain fails closed.

When validation and repair still fail, the review job uploads one short-lived
artifact containing only the bounded untrusted model output (`result.json`,
`previous-result.json`, `rejected-result.json`). It excludes the review
context, workspace, credentials and telemetry, keeps GitHub's one-day
retention, and inherits repository Actions read permission. Treat it as inert
data for diagnosis only: never execute or interpolate its contents, and do not
retain it beyond the investigation.

## Optional automatic squash merge

Only the latest successful bounded review can supply a candidate. The separate gate validates the final bot-authored review request and published pass comment, the claimed issue contract and current owner PR feedback digest, authorised same-repository AI App provenance, exact head, a reviewed base still contained in the live base, and all configured required checks on that head. Legacy PRs without a claim retain live issue invalidation. A later owner review command or independent review claim supersedes the candidate even if the head is unchanged. The current direct gate rejects drafts, the `ai-no-merge` hold label on either the pull request or its original issue (checked live at both merge validations), outstanding human change requests, non-clean/unknown merge state and reruns. No agent receives the merge credential.

Before opting in, configure native branch protection/rulesets to require all of the caller's mandatory checks. Under the owner-approved loose-check decision (#356/#366) strict freshness may be off; otherwise **Require branches to be up to date before merging** stays enabled. The publication App must not have a protection bypass. The gate independently checks native strict protection and the App's GitHub-reported ability to bypass rules. It requires the reviewed base to be an ancestor of the reviewed head and, if the base has advanced, still contained in the live base. Native GitHub squash merge uses the exact reviewed head SHA and still enforces repository rules. No direct push to the protected branch, no fake approving reviews, no admin merge, no retry on refusal. Using the scoped App token rather than the default Actions token permits ordinary push-triggered deployment workflows.

GitHub's native merge API atomically guards the head, not the base or discussion. The gate re-reads these, human vetoes, and native protection immediately before merging, serialises automation merges per target branch with GitHub's bounded pending queue, and relies on either native strict checks or its own ancestry revalidation to protect against a concurrent base update. It cannot atomically guard human comment/label changes in that final API interval. A newer base is accepted only while the reviewed base remains contained in it and native mergeability is clean; a diverged base or a conflict uses the existing bounded branch-update and fresh-review path rather than a continuous resync. GitHub's queue allows up to 100 pending merges; a larger burst can cancel additional jobs and requires manual recovery. API permission/protection failures stop and report for manual review. Verify actual repository protection and App compatibility before enabling; no settings are modified by this workflow.

## Issue closure and rollout

The trusted publisher places exactly one canonical `Closes #N` footer in a new
AI PR description. `N` comes from the authorised issue number and validated
artifact, not the agent summary. Closing keywords in the agent summary are
changed to non-closing issue references. The merge gate rejects a missing,
edited, duplicate, or different-issue closing reference before squash merging,
and writes the same trusted reference into the squash commit message. GitHub
can therefore close the issue natively when its default-branch merge event
processes the reference.

The verified closure fallback is retained pending hosted verification of native closure. On 10 December 2026,
Rudiment PR #289 was App-merged at 21:18 UTC with `Closes #286` in both the PR
description and squash commit, yet issue #286 remained open until a later
manual closure at 23:07 UTC. A native reference alone is not a verified
replacement for the existing fallback with this App configuration. The
fallback checks the merged PR, authorised issue, unchanged requirements and
post-merge reopening timeline; it never closes deliberately reopened issues.
After a confirmed merge, the gate gives GitHub up to six seconds to close the
issue before invoking the fallback; scheduled recovery does not wait.
The scheduled recovery path handles an interrupted closure without remerging.
After a hosted App merge demonstrably closes issues natively, the fallback can
be reduced in a separate reviewed change. Both central and Rudiment already
have GitHub's **Automatically delete head branches** setting enabled; no
central branch-deletion job is used. Confirm the consumer setting when adding
another repository.

The direct merge, merge recovery, and issue-closure recovery paths use a
separate App installation token scoped to the consumer repository with
**Issues: Read and write**. Both trusted native merge paths now also request
Issues write on the merge token itself, in addition to Contents and Pull
requests write, to test whether the merge actor's token can trigger GitHub's
native issue closure. Consumer workflow tokens do not need Issues write.
An installation without approved Issues write permission will fail to mint
the merge token before merging; approve the permission before rollout.
Failure to mint or use the separate fallback token does not itself prevent a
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
   closed as completed. Record the merge job's exact trusted Central SHA,
   successful merge-token mint, PR and issue timeline. The native closure
   test passes only if the post-merge report says `already closed` (the
   fallback PATCH was not called) and the timeline attributes the closure to
   the merge/closing reference rather than a manual or explicit issue update.
   A report of `closed as completed` proves fallback closure, not native
   closure. Do not remove the fallback until hosted evidence confirms native
   behaviour. For a prior eligible merge, use the existing
   scheduled reconciliation or have the repository owner run the consumer's
   reconciliation workflow manually with handover recovery enabled. Verify
   that the recovery job closed the issue against the existing merge commit,
   without a new native merge or implementation run. For claimed PRs, later
   issue edits do not change the closing contract; legacy PRs still require
   an unchanged body. Deliberate reopening or missing trusted merge evidence
   blocks closure.
4. If the merge token cannot be minted, approve the updated installation
   permissions before starting a fresh review/merge run; do not bypass the
   gate. If the separate closure token cannot be minted (HTTP 422 or a refused issue update),
   the gate records one `central-ai-closure-capability` notice on the PR and
   exits successfully; the merge is preserved and never replayed. The notice
   suppresses further token probes for six hours. Grant the permission, then
   wait for the next probe or delete the notice to retry immediately. A
   transient API error is not treated as a capability failure and remains
   retryable. Held/draft/manual-acceptance/human-veto/stale merges likewise
   publish one structured decline and succeed instead of failing repeatedly.

## Native review and delivery statuses

Trusted jobs publish `central-ai/engineering-review` and
`central-ai/merge-eligibility` as commit statuses on the current PR head. The
first requires a current passing bounded review, the immutable acceptance
record, unchanged claimed issue and owner PR context, and the reviewed head and base.
Advisory P2/P3 findings can pass; missing or stale evidence
cannot. A manual acceptance criterion leaves engineering green with an
explicit description while delivery is blocked. The second reuses the trusted
AI authorisation policy, including live `ai-no-merge` labels, manual acceptance,
human vetoes, trusted provenance and the reviewed head and base. Neither status
assesses aggregate GitHub mergeability, conflicts, branch protection or current
CI. GitHub owns those checks; the existing merge job independently rechecks
them immediately before its protected squash merge. A historical green status
is never the merge gate's authority.

The bounded review publishes statuses after its final handover. The existing
reconciliation workflow republishes them on consumer CI completion, base
push, schedule, issue/PR edits and label changes, review decisions and
discussion changes. Event-specific scans target the affected AI PR; scheduled
scans repair missed events. Publication runs on pinned central code with a
`statuses: write` Actions token; the read-only reviewer and consumer setup
receive no status credential. Status publication does not mint a merge App
token. These status writes do not dispatch another
AI review. The status contexts are informational during this stage; do not
add `central-ai/merge-eligibility` as a required check or enable native
auto-merge until hosted invalidation, source restriction, and check ordering
have been validated. Event delivery is asynchronous, so the separate merge
gate remains necessary during this migration.
This interface is opt-in for compatibility: set `publish_native_statuses:
true` in both the bounded-review and reconciliation callers, grant those
caller jobs `statuses: write`, and route the metadata events shown in
`examples/reconcile-review.yml`. Callers that omit the input retain their
previous behavior and permissions. When pinning an immutable release, update
both callers to the same reviewed central SHA; do not point one caller at an
unreleased feature branch. Keep the consumer CI contexts required in native
protection: a green AI status no longer implies passing CI or conflict-free
mergeability, and the trusted direct merge gate remains authoritative.

### Central revision changes and review recovery

The immutable Central workflow SHA remains the conservative policy identity.
A passing assessment from another SHA cannot authorise handover or merge.
When a trusted, parsed passing assessment is bound to the exact pending
handover and consumer snapshot but its Central SHA differs, reconciliation
classifies it as stale policy, not a permanent terminal verdict. The existing
bounded recovery reservation and episode budget allow a new independent review;
handover discovery skips the stale record. A later incomplete review does not
hide the historical stale assessment; only the latest current assessment can
authorise delivery. An unknown or unparseable assessment
does not authorise delivery and is not assumed to be a policy mismatch.
An unfinished coding handoff, owner clarification and existing safety holds
retain their authority.

When an accepted assessment leaves only an owner clarification - no blocking
findings and no unmet criteria - an authorised owner answer is new requirement
context, not automatically a coding request. The recovery driver requests one
fresh independent review of the exact current snapshot instead of minting a
revision and churning the head; a reassessment that finds a real gap then routes
back through the ordinary revision mechanism. An explicit `/ai revise`, or
mixed feedback that still carries objective blockers, keeps the bounded
revision. An unanswered clarification remains the owner's terminal decision,
and a hold or veto always wins over either command.

The third and final chain round hands a blocking assessment to the recovery
driver instead of declaring a human escalation. The driver's durable episode
budget is the single owner of any further bounded revision, so the chain never
asks the owner to post `/ai review` while safe automatic revision remains; the
recovery record carries the reason code for the dispatched revision, the
deferred review obligation or the terminal escalation. A repeated assessment
with unchanged blocking evidence still stops rather than looping.

An authenticated owner PR review is requirement input: it has one identity in
both the review context and the recovery requirements digest, so an owner
approval cannot make a pinned review stale without also changing the recovery
scope.

A revision that failed at a named handoff validation sub-check (provenance,
reservation, base containment, ...) never produced a patch. Its handoff is
retryable feedback rather than an abandoned coding chain: the recovery driver
dispatches a fresh bounded independent review instead of escalating on the first
rejection. Every superseded rejected handoff stays retryable, not only the
newest one, so a second rejection cannot silently absorb the PR. The failed
revision status names the sub-check and remains in the PR
conversation the next review reads. Recovery preserves the full structured
diagnostic (sub-check plus expected and actual values) in the retry and
escalation text whenever the trusted status carries it, and maps the static
scope-rejection line to the named `scope_validation` sub-check. Recovery keeps
the whole trusted rejection line, including any offending paths and
expected/actual values, rather than truncating it to a short static prefix.
The next handoff's first actionable correction also carries that exact named
rejection (bounded and clearly delimited), so the revision agent receives the
diagnostic directly instead of having to rediscover the failed status in the
conversation; the trusted handoff validator still accepts the payload.

The remediation scope gate's bounded rejection (the offending paths; it does
not emit expected/actual scope values - that remainder is tracked by #596) is
now durable in the `central-ai-remediation` status Diagnosis section, and
recovery reads that record too, not only `central-ai-revision` statuses. The offending paths
therefore survive into the retry/escalation text and into the next revision
handoff's first actionable correction. Both status comments are reused and
updated in place, so supersession is ordered by the status's latest update
time, not by its immutable creation id: a rejection written after a
later-created handoff or review claim is still current feedback. What remains is that the workflow still
escalates an out-of-scope remediation instead of driving a narrower candidate
from that feedback inside the same bounded episode; that automatic retry needs
further changes in `.github/workflows/opencode-ai-task.yml` and
`scripts/opencode-ai-task/` and is not completed here. Criterion
`AC-1233d38a0cda` is therefore not
complete, the remainder is the explicit #596 re-admission, and #575 must stay
open until #596 is verified. The pull request body records `Part of #575` and
names #596 for the remainder, so merging this pull request cannot silently
close the re-admission. The durable recovery reservation budget
bounds the retries; once it is exhausted the one escalation names the final
rejection. A revision failure without a named rejection keeps the existing
ambiguous-handoff escalation.

For an exhausted remediation, the escalation republishes only a known static
rejection line from the trusted status Diagnosis section (for example the scope
gate's rejection). Failing-check names and agent-authored findings are never
treated as policy evidence. The scope gate's offending paths are part of that
trusted Diagnosis line, so they are preserved rather than truncated.

The Rudiment PR #517 investigation resolves to the same remediation scope gate,
not the handoff provenance gate: its durable status comment (issue comment
7887580595) records "Trusted scope validation rejected the candidate; no patch
was published." It therefore shares the missing offending-path feedback, while
the #570 revision failure was a separate handoff validation failure.

A narrower compatibility fingerprint is deliberately deferred: proving all
review-policy inputs and their transitive trusted dependencies are equivalent
is necessary before accepting evidence from different workflow revisions.
No native mergeability or required-check protection is relaxed.

The merge stage records a successful delivery only when the native merge API
confirms the merge. A successful workflow exit following a deferral, decline
or no-op is reported as waiting, blocked or skipped, respectively. Issue
closure remains a separate post-merge obligation.
