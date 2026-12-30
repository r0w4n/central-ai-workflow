# Central self-maintenance

This document defines how Central AI Workflow maintains itself. It records the
owner authorisation in [#237](https://github.com/r0w4n/central-ai-workflow/issues/237),
the trust boundaries, the staged rollout, the one-time setup and the recovery
path. It supersedes the earlier no-self-hosting decision recorded for
[#58](https://github.com/r0w4n/central-ai-workflow/issues/58) in
[automation-scope.md](automation-scope.md).

## Authorisation and scope

The product owner has authorised autonomous Central maintenance and protected
automatic merging **after independently enforced release gates**. This changes
the target policy, not the current protection of the bootstrap itself:

- The bootstrap pull request is still an ordinary protected Central change and
  requires owner approval.
- Automatic merging is enabled only behind the trusted gate, which revalidates
  exact head/base, review evidence, mandatory checks, trust-boundary owner
  approval and native protection immediately before merging. The first
  autonomous merge is still being validated on hosted runs.
- Authorisation never permits bypassing branch protection, disabling checks,
  broadening credentials, or letting candidate code approve or merge itself.

## Trust model

Central is both the consumer and the provider of its delivery automation. The
separation that makes self-maintenance safe is between the **trusted
orchestration revision** and the **candidate revision**:

| Concern | Trusted side | Candidate side |
| --- | --- | --- |
| Workflow and scripts | Default branch `main`, resolved by GitHub as `job.workflow_sha` | The `ai/issue-N` branch checked out for the agent |
| Trigger events | `issues`, `issue_comment`, `workflow_run`, `schedule`, `push`, `workflow_dispatch` - all run default-branch workflow code | Never `pull_request`/`pull_request_target` for an AI caller |
| Credentials | Authorisation, publication and merge jobs only | The agent workspace never receives a merge or release credential |
| Merge decision | Separate trusted gate after exact-head CI, independent review and native protection | No agent can approve its own work or merge |

Self-hosted callers reference reusable workflows with local paths
(`./.github/workflows/...`). Because every trigger that starts an AI caller runs
from the default branch, the reusable workflow is always the trusted `main`
revision. The agent then works in a separate checkout of the candidate branch.
Static tests in `tests/test_central_maintenance.py` reject a caller that adds a
candidate-ref trigger, a remote mutable reference, inherited secrets or
enables auto-merge outside the trusted review caller.

## Installed callers

The first bootstrap slice installs the same caller set documented for a
consumer in [onboarding.md](onboarding.md), with Central-specific filenames:

| Central caller | Reusable workflow | Purpose |
| --- | --- | --- |
| `central-ai-task.yml` | `opencode-ai-task.yml` | Issue implementation, PR revision and CI remediation |
| `central-ai-review.yml` | `bounded-review.yml` (+ advisory `adversarial-review.yml`) | Bounded independent review and revision chain |
| `central-ai-reconciliation.yml` | `reconcile-review.yml`, `sync-ready-prs.yml`, `delivery-watchdog.yml`, `delivery-watchdog-observer.yml`, `delivery-watchdog-recovery.yml` plus `scripts/central-maintenance/{schedule,admission,scheduler}.py` | The single reconciliation sweep: obligation view, backlog admission, base synchronisation, review reconciliation, bounded recovery and heartbeat observer |
| `central-ai-policy.yml` | `ai-policy.yml` | Event-driven exact-head `central-ai/ai-policy` publication |
| `central-ai-ci-remediation.yml` | `ci-remediation.yml`, `opencode-ai-task.yml`, `reconcile-review.yml` | CI-failure routing and green-episode closure |

The callers deliberately use different filenames from the reusable workflows
they call. `caller_workflow` and `review_router` inputs point at the central
caller names, not the reusable workflow names.

Reconciliation is event driven in the normal case. The sweep is the only
scheduled workflow, and its schedule is missed-event recovery for every
obligation type. See [reconciliation-sweep.md](reconciliation-sweep.md) for the
loop inventory, the before/after obligation mapping and the exception-register
rule for any new scheduled loop.

## Required checks

Every caller that declares check names uses the same list, and it must equal the
contexts required by the `Protect main - central workflow` ruleset:

```json
["review-policy", "OpenCode AI task security regression tests"]
```

`review-policy` runs the Python regression suite; `OpenCode AI task security
regression tests` runs the shell/actionlint suite. A change to either workflow
display name or job name requires updating the ruleset **and** all three
callers in one reviewed change; the static test catches caller drift, not a
stale ruleset.

## Trust-boundary protection

Autonomous merge is only safe if a candidate cannot change the rules that
authorise, admit, review, merge or recover it. Two independent layers protect
that narrow boundary:

- `.github/maintenance-trust-paths.txt` lists the gates, admission and
  selection code, merge and handover evidence, recovery authority and the
  callers that wire them. The trusted merge gate, running from `main`, refuses
  an automatic merge when a pull request changes one of those paths unless the
  owner's latest review approves the exact reviewed head. The list is read from
  trusted `main`, never from the candidate.
- `.github/CODEOWNERS` marks the same boundary as owner-owned. If the owner
  enables **Require review from Code Owners** on the main ruleset, native
  protection adds a second layer.

Ordinary Central work still merges through the trusted gate. An owner approval
on a trust-boundary pull request is a deliberate residual, not routine work.

## Staged rollout

| Stage | Deliverable | Gate to the next stage |
| --- | --- | --- |
| 1 (this slice) | Self-hosted delivery callers, review-only; no autonomous merge | Hosted issue -> draft PR -> CI -> independent review -> handover on a real Central issue |
| 2 | Backlog admission and bounded scheduler: claim exactly once, prioritise defects and dependencies, deduplicate against open issues/PRs | Deterministic selection and fault-injection tests; no duplicate or invented work across restarts |
| 3 | Independently enforced release validation and known-good promotion/recovery | A defective candidate cannot weaken its own gates; hosted recovery from an isolated environment |
| 4 | Liveness integration, evidence-backed maintenance admission and autonomous merge | Full hosted maintenance cycles across multiple issues; owner veto preserved |

Until stage 4 is validated, the owner still merges Central AI pull requests.
That residual manual step is an unmet acceptance criterion of #237, not a
claimed autonomous capability.

## One-time setup (authorised maintainer)

These are repository settings, not code:

1. **GitHub App.** Install the publication App on this repository with
   Contents (read/write), Pull requests (read/write), Issues (read/write) and
   Actions (read/write), then add `APP_ID` and `APP_PRIVATE_KEY` as repository
   secrets. `OPENCODE_GO_API_KEY` is already present. The App bot login used by
   the callers is `central-ai-publisher[bot]`; substitute it consistently if a
   different App is installed.
2. **Actions settings.** Confirm Actions are enabled and the repository's
   default `GITHUB_TOKEN` permission is least privilege. The App token, not the
   default token, performs publication and merge writes.
3. **Labels.** `ai-task` authorises implementation and `ai-no-merge` is the
   owner hold. Only the owner applies `ai-task` to an issue in this bootstrap.
4. **Protection.** Keep the `main` ruleset: pull request required, strict
   required checks, no force push or deletion, squash merge. Do not add an App
   bypass. Native auto-merge capability is not required while the trusted merge
   gate is used.
5. **Enablement.** Installing the reconciliation caller enables scheduled and
   event-driven admission for authorised work. A manual scheduler dispatch remains
   available for dry runs and controlled trials. Remove the caller to disable
   autonomous maintenance; no separate repository variable is required.
6. **Hosted trial.** Use a small owner-authored issue, inspect the exact head
   and base, check-run names, review acceptance record and handover. A green
   Actions run alone is not evidence of delivery.

## Operating model

During stage 1, the owner interaction is: author or select an issue, apply
`ai-task` once, and respond to an explicit review or product question. Central
creates the draft PR, implements, validates, reviews and hands over. The owner
merges under protection.

The target after stage 4 is that Central owns routine backlog management:
discover eligible issues, deduplicate, prioritise outages and reliability
defects, claim exactly once, and advance after completion or a recorded blocked
disposition. Explicit holds, vetoes and product decisions remain the owner's.

## Admission and backlog selection

Autonomous backlog ownership needs a trusted way for a bot to start work,
because `authorise.sh` deliberately rejects unsolicited bot dispatches. The
admission contract (`scripts/central-maintenance/admission.py`) provides it:

- A scheduler run on protected `main` posts one `github-actions[bot]` comment
  that binds the repository, issue number, issue snapshot (title, body, sorted
  labels), a bounded attempt number, creation/expiry times and the scheduler run.
- The task dispatch carries the exact comment id. The task workflow verifies
  that comment's author, issue URL, unedited state, payload digest, current
  issue snapshot, live `ai-task` label and expiry before authorising
  implementation.
- Editing the issue, removing the label, expiring the claim, forging the author
  or pointing at a different comment fails closed.

`scripts/central-maintenance/schedule.py` owns deterministic selection. Open
`ai-task` issues with no AI branch, open AI pull request, active claim,
exhausted attempt budget, open native dependency or unsatisfied title dependency
are ordered by severity (P0-P3 from the title or a priority label, default P2),
`bug` before other work, then oldest first and issue number. At most the
configured dispatch limit is selected; every other item is reported with its
state and reason, so blocked work is visible rather than dropped.

Both modules are pure and covered by
`tests/test_central_maintenance_admission.py`,
`tests/test_central_maintenance_scheduler.py` and
`tests/test_central_maintenance_scheduler_live.py`.

### Title dependency markers

The first square-bracket marker in an owner-authored title is priority. An
optional second marker immediately after it declares exactly one same-repository
dependency:

- `[P1] Limb independence 1/3: ...` - no dependency; existing behaviour.
- `[P1][#475] Limb independence 2/3: ...` - held until #475 is closed as
  completed.
- `[P0][#569] Consumer backfill follow-up: ...` - the same rule at P0.

Only an owner-authored issue may use the marker to affect admission,
consistent with priority-marker authorisation. A public-authored issue gains no
admission, priority or dependency behaviour from title markers. Exactly one
dependency is allowed; longer sequences are chains where each slice names the
previous slice. Slice numbering such as `2/3` is descriptive only and has no
sequencing semantics: the `[#<issue>]` marker is the machine-read dependency.
Native `blockedBy` remains an independent, working source, and sub-issue
hierarchy is organisational only.

An open dependency makes the issue ineligible: the sweep does not apply
`ai-task`, create a claim, branch or pull request, and selects the next eligible
issue for a free slot. A manually applied `ai-task` does not bypass the hold:
the trusted claim boundary re-resolves the marker before writing a new claim, so
a label event or recovery dispatch is held too. Only a dependency closed as
**completed** unblocks admission on the next sweep.
A dependency closed as not planned, duplicate or without a completed outcome
leaves the dependent issue held with a visible reason, because the work it
depended on was not delivered. Invalid markers fail visibly and never admit:
malformed second brackets that look like dependency attempts, missing or
non-existent issue numbers, self-dependency, dependency cycles (reported for
every member) and cross-repository references. There is no opt-in switch,
workflow input or repository variable for the convention.

The `scheduler` job of the reconciliation sweep collects authoritative state (open `ai-task` issues,
native dependencies, assignees, AI branches, open AI pull requests and admission
comments), selects from one severity-ordered queue up to the free admission
slots and, unless it is a dry run, posts a claim and dispatches
`central-ai-task.yml` with the claim id for each selected item. The task workflow
verifies that exact claim before the authorisation gate accepts the bot
dispatch. Scheduled and event-driven runs execute on the trusted default branch
without a second enablement gate; a manual dispatch defaults to a dry run.

An assignee is an explicit owner hold: the scheduler never starts work on an
assigned issue. Attempts are counted per issue snapshot, so editing the issue
resets the budget while reusing the same unchanged snapshot cannot retry
forever. A failed dispatch retains its claim and is reported visibly: a lost
response could mean GitHub accepted the dispatch. A sweep that admitted nothing
still fails; when another selected item was admitted, the scheduler records the
per-item failure, continues filling the remaining slots and lets the next sweep
reconcile the claim. It never deletes the attempt or replays the write.

The task caller includes the exact issue and admission comment ID in the
native workflow run title. On each sweep, the scheduler reads the bounded task
run index before reading open PRs. A terminal run (including a successful
no-op) without an open PR releases its claim immediately via an immutable
automation-authored issue comment. The task gate rejects a released grant,
while the scheduler retains it in the snapshot-bound attempt ledger. A
remaining stale AI branch is preserved and escalated, not reset or dispatched
again; otherwise the issue may retry up to the existing three-attempt limit.
The final release records the owner action when the budget is exhausted.
A live exact run retains its slot even if its grant expires. For old generic
run titles, the scheduler only releases early after the ten-minute visibility
grace and a covered run window with no potentially matching live dispatch;
unknown or incomplete evidence keeps the lease fallback. Central's own
recovery handler reports fresh issue intake as scheduler-owned rather than
independently minting claims that could bypass the cap and budget. Existing
PR continuations and consumer recovery are unchanged.

The frozen issue contract is bound to the admission that authorised it. Retries,
duplicate deliveries, revisions and reviews of one delivery reuse that claim.
A fresh admission writes a new immutable claim only after the previous
admission has a trusted release receipt and no `ai/issue-<n>` branch or open AI
pull request remains. Historical claims are never edited or deleted: a pull
request keeps reading the claim id and digest recorded in its description.
Issue edits, arbitrary labels and untrusted comments never replace an active
contract. A legacy claim without an admission identity is associated with an
admission by its frozen issue snapshot and that admission's time window; an
ambiguous association fails closed.

### Superseded owner requirements

An issue contract is not re-litigated when the owner has already decided. Before
selection, `scripts/central-maintenance/requirements.py` reconciles the issue's
requirement lines with authenticated owner decision comments and the trusted
policy revision. A decision is explicit and machine-readable:

```text
<!-- central-ai-owner-decision v=1 id=<id> supersedes=<target> outcome=<outcome> -->
Replacement: <one-line requirement>
Rationale: <why the earlier requirement is superseded>
```

`<target>` is `criterion:<sha256>` (a requirement line in the issue) or
`decision:<id>` (another decision, resolved transitively); `<outcome>` is
`keep`, `replace` or `withdraw`. Only an unedited comment authored by the
authorised owner (`User`) confers authority. Bot or foreign authors, edited
comments, malformed markers, unknown or reworded targets, a missing replacement
and two decisions that target one criterion without an explicit supersession
chain all fail closed. The item is reported as blocked with one reason-coded
message, stays unclaimed, and unrelated eligible work continues.

The owner does not have to compute a digest. A plain directive names the exact
criterion text (or `criterion:<sha256>` / `decision:<id>`) and optionally records
the issue or comment that authorised it:

```text
Owner decision: replace
Supersedes: <exact criterion text>
Replacement: <one-line requirement>
Rationale: <why the earlier requirement is superseded>
Source: comment:<n>
Authorised-by: issue:<n>
```

`python3 scripts/central-maintenance/requirements.py criteria ISSUE.json` prints
the numbered criterion identities, and
`python3 scripts/central-maintenance/requirements.py directive ISSUE.json
--criterion N --outcome replace --replacement ... --rationale ...
--authorised-by issue:529` renders a pasteable directive. A `Supersedes` text
must match one criterion exactly: rewording is a different, non-matching target.
`Source` records the owner amendment comment the decision resolves; it is
verified to exist in the live comment set and to be an authenticated owner
comment (a missing or foreign source blocks). `Authorised-by` is provenance
recorded in the effective record; it does not confer authority, which always
comes from the authenticated owner comment.

Requirement lines in an authenticated owner comment extend the contract, so an
amendment that adds acceptance criteria is not invisible to reconciliation.
Checkbox lines always count; other list items count only under an explicitly
labelled requirement or acceptance-criteria section. An owner comment's
`Findings:` or discussion bullets are context, not criteria, and do not change
the contract identity. A cross-issue decision is read through a bounded lookup:
only issues named as `#<n>` in authenticated owner text are fetched (at most
three), never the whole backlog, and a reference in bot or pull-request text is
ignored. An unedited owner comment there that begins
`Owner requirement <date>:` is authoritative only for the requirement naming
the same mechanism (an explicit code span or snake_case identifier such as
`pull_request_target`). It records the linked issue as provenance, replaces
that one requirement with the owner's exact text, and leaves unrelated
requirements untouched. The linked issue body is not authority by itself; a
linked issue authored by someone else is ordinary context unless it carries an
authenticated owner requirement comment, a linked pull request is not
requirement evidence, and a bot, foreign or edited requirement comment, or a
requirement that matches more than one criterion, fails closed. A linked issue
that cannot be read becomes one blocked reason for that item; it never aborts
the sweep or prevents unrelated eligible work from being selected. Any first line beginning `<!-- central-ai-owner-decision`
or `Owner decision:` that does not fully parse is unreadable evidence and blocks
instead of being ignored as ordinary prose.

### Local reference syntax

Owner text links a local decision with a bare `#N`. A reference to another
repository must be qualified (`owner/repo#N` or its `github.com` issue/pull
URL) or attributed (`Rudiment PR #608`, `in drum-converter issue #140`).
Markdown and HTML link text is bound to its target, so
`[#608](https://github.com/r0w4n/Rudiment/pull/608)` is foreign while a link to
this repository is local. Code spans, fenced blocks and indented blocks are
literals. One pure extractor (`local_references`) serves both scheduler
selection and claim/revalidation; foreign citations grant no authority even
when the same number exists locally, and ambiguous text grants nothing.

The reconciliation result is a deterministic effective record containing the
exact source issue/comment/criterion, decision identity, actor and provenance,
rationale, effective requirement text, superseded originals and the policy
revision. The owner decision comments and frozen issue history remain the
durable source; the record is recomputable from them. Its digest is carried in
the admission payload (`requirements_sha256`, `requirements_policy`). The claim boundary recomputes it from the live issue and
comments and refuses a stale, missing, tampered or superseded record, so the
admission-to-claim race cannot freeze an unchecked contract. A legacy admission
without requirement evidence is reconciled at that boundary too, and a known
policy advance invalidates the admission. The same check
runs for owner-label, status-change and recovery-dispatch claims that have no
admission payload: they have no bound policy revision and reconcile as
`unversioned`, but still refuse a blocked, contradictory or unreadable decision.
The frozen claim carries the effective record (not only the original issue
text). Independent review, handover, required policy and the merge gate load
that one record, validate its digest and include it in the shared context
digest, so a superseded criterion is history rather than scope to re-litigate.
The frozen claim still preserves the original issue history and owner comments:
a decision that arrives after a claim never rewrites it and must use the
existing clarification or a linked follow-up under the same governance.
Unchanged input is idempotent; changing the issue, the decision set or the
policy revision invalidates the record and requires a new admission.

Admission without a per-item owner label:

- An open issue authored by the authorised owner with an explicit P0-P3 marker
  (title `[P0]`-`[P3]` or a `P0`-`P3` / `priority: pN` label) is admitted by an
  explicit policy. Foreign-authored issues and issues without a priority marker
  are not.
- The scheduler applies the `ai-task` marker itself before claiming. The
  bot-authored label event is refused by the authorisation gate; the dispatched
  run is authorised by the admission claim, so this is bookkeeping, not
  duplicate work.
- Assigned issues, open dependencies, existing AI branches or pull requests,
  active claims and exhausted attempts still hold or skip an item.
- A trusted evidence issue - authored by `github-actions[bot]`, titled P0-P1,
  carrying a maintenance-evidence marker and links to successful default-branch
  runs of the reconciliation sweep and of the discovery workflow in this repository,
  created inside the discovery run's window, with fresh runs and an underlying
  obligation still open - is admitted as `trusted-evidence`. Issue text alone
  confers nothing; the recorded runs and the live obligation are re-read from
  GitHub. Degraded observability (P2) is owner triage, not automatic
  commissioning.
- The concurrent work-in-progress limit and the per-snapshot attempt budget
  bound the loop.

Admission is also limited by concurrent work in progress (WIP): at most
`max_concurrent_admissions` admitted items (1-5, default 1) may be active at
once, so the finite default admits one item at a time. The scheduler resolves
the limit from `--max-concurrent-admissions`, then the
`CENTRAL_MAX_CONCURRENT_ADMISSIONS` environment variable, then the repository
variable of the same name read through the GitHub API, and finally the default.
The decision output records `max_concurrent_source` (`argument`, `environment`,
`repository-variable`, `repository-variable-unreadable` or `default`), so a dry
run shows whether an owner-set repository variable was effective or whether the
finite default applied. A confirmed 404 is reported as `default` (genuinely
unset); a permission or transport failure is reported as
`repository-variable-unreadable`. In both cases the finite default of one
applies and the source is recorded, so admission never fails because of the
variable and the cap is never silently assumed.
There is no daily admission cap, so as soon as an item merges, closes or
otherwise leaves the active lifecycle, the next admission may proceed the same
day.

The same scheduler serves consumer repositories. The installed recovery caller
already names the repository's task workflow, so a confirmed recovery pass hands
fresh issue intake to the scheduler (one severity-ordered queue, native
`blockedBy` respected, every free WIP slot filled) instead of minting an
independent admission per issue. Installing that caller is the opt-in: there is
no separate switch, workflow input or repository variable gating admission. The
cap is read from the repository variable (or an explicit
`max_concurrent_admissions` value in the caller's `thresholds`); if it cannot be
read the finite default applies and the decision records
`max_concurrent_source=repository-variable-unreadable` (or `default` when the
variable is genuinely unset), so the effective cap is always visible and never
silently assumed. A consumer caller with no
task route keeps its previous recovery behaviour.

The hosted scheduler exports `GH_TOKEN` but not the `vars` context, so the
repository variable reaches it only through the API read above. Whether the
workflow token is allowed to read repository variables is not demonstrated by
this repository: treat the hosted override as unverified until a hosted dry run
reports `max_concurrent_source=repository-variable`, or the workflow exports the
variable explicitly. Passing `--max-concurrent-admissions` or exporting the
environment variable is authoritative, and Gate A/owner confirmation of the
`CENTRAL_MAX_CONCURRENT_ADMISSIONS` value is still required.

An admitted item - one with an unexpired admission claim, an AI branch or an
open AI pull request - is **active** unless it is parked awaiting the owner:

- an unexpired, unreleased claim is active; an observed live task retains its slot even after expiry;
- an explicit hold parks it: `ai-no-merge` on the issue or its pull request, or
  an assignee on the issue;
- a ready (non-draft) pull request stays active until it merges or closes;
- a draft pull request is active only while its latest observable activity -
  the newest admission or pull-request update - is within six hours; an idle
  draft is presumed parked awaiting owner disposition. Continuous branch
  synchronization does not update drafts merely because main advanced, so a
  draft's update reflects real work (revision pushes, review comments,
  conflict or required-refresh handling) rather than sync noise;
- a branch without a pull request is active only while its latest admission is
  within six hours and has not been released as a dead dispatch.

Continuous branch synchronization (default-branch pushes, schedules and
completion wake-ups) does not update a branch merely because main advanced
additively: the same shared refresh decision defers drafts, ready heads and
armed heads when the reviewed base remains an ancestor of the live base. It
also skips pull requests held with `ai-no-merge` or an owner draft conversion,
so held work keeps its branch and history. A genuine conflict or a native
up-to-date requirement is still examined and resolved with one expected-head
guarded update, because those are real delivery work rather than sync noise. A
manual `workflow_dispatch` and the explicit ready-for-review handover still
synchronise on demand, which keeps the landing lane updatable. A manual synchronization is an owner action, so its
refresh of the pull-request timestamp still counts as activity for the idle
lease above.

The six-hour idle lease is what keeps the existing stall - several escalated
drafts awaiting disposition - from deadlocking all later admissions; the owner
can park an item immediately with a hold. When the active count reaches the
limit, every otherwise-eligible item is reported as `wip` instead of being
silently skipped. The decision output records `active_admissions` and
`max_concurrent_admissions`, and the markdown summary prints the WIP count, so a
dry run shows the effective limit and why admission was held.

## Release review policy

Central self-maintenance uses the stricter release policy authorised by #237 and
audited in #241: actionable in-scope P0-P2 findings block revision and release,
and P3 findings must be assessed with a recorded disposition. Ordinary consumer
deliveries keep the #78 default where only P0/P1 findings and essential unmet
criteria block; P2/P3 findings stay advisory. `config/release-policy.conf` names
the Central repository, so the policy is selected by trusted repository identity
rather than a candidate-controlled input. The trusted merge and status paths
re-apply the policy to the immutable acceptance record. See
[bounded-review.md](bounded-review.md#release-review-policy).

## Holds, veto and failure handling

- `ai-no-merge` on the issue or PR is a live merge hold; remove it only when
  delivery is intended.
- An assignee on an issue is a scheduling hold: the scheduler never starts
  work on an assigned issue. Remove the assignment to release it.
- A draft PR, outstanding human change request, stale review, moved base or
  unresolved conflict keeps the PR unmerged.
- Repeated identical failures are bounded and escalated with evidence rather
  than retried forever.
- Invalid, missing, stale or forged evidence fails closed.

## Recovery and rollback

The known-good recovery authority is documented in
[release-recovery.md](release-recovery.md). Ordinary recovery:

1. **Stop the loop:** disable the affected caller workflow (`gh workflow
   disable <caller>`) or apply `ai-no-merge` / close the PR. Workflows on `main`
   remain the trusted revision.
2. **Inspect:** read the delivery status, the review claim and acceptance
   record, check runs on the exact head, and the linked issue timeline. The
   delivery watchdog reports orphaned or stalled obligations.
3. **Resume safely:** fix the reviewed input, synchronise the branch, or post a
   new owner command. Do not replay a coding handoff or bypass checks.
4. **Roll back:** revert the offending Central change through a reviewed PR.
   Consumers that pin an immutable Central SHA are unaffected until they
   update. Never force-push `main`.
5. **Recover the automation itself:** dispatch `central-ai-recovery.yml` with a
   validated `known-good/*` tag. It proves the tag matches the admin-owned
   `CENTRAL_KNOWN_GOOD_SHA` pin and is an ancestor of `main`, then dispatches
   the maintenance entry point at that revision (the sweep's scheduler job, or
   the legacy scheduler caller when the pinned tag predates the sweep). If
   `main` is unusable, dispatch the recovery
   workflow itself at the known-good tag, or use an independently operated
   maintainer.

## Observability

Each work item keeps its correlation identity (issue/PR number, exact head and
base, workflow run), current state, significant transitions, review and test
evidence, elapsed time, bounded recovery attempts, next action and terminal
reason. The existing delivery status, review handover and liveness watchdog
provide this evidence; this bootstrap adds no second state store.

Delivery-liveness reporting is one rolling alert, not one issue per stall. The
maintenance discovery workflow reuses the watchdog report: it opens or updates
the alert while an obligation is actionable or its state is unknown, and closes
it when the report is clear. Only an issue authored by the automation identity,
titled as the alert and starting with its exact marker is adopted, so a quoted
marker in a foreign issue can neither hijack nor suppress it. Reports filed by
the earlier per-stall reporter are closed automatically once their obligation
is verified resolved, and the resolving run is linked in the closing comment. Detection logic and thresholds
remain the watchdog's; a degraded observation or an unknown obligation keeps its
report open because unknown is not health.

## Operations runbook

### Normal operation

- The scheduler wakes on backlog issue events, default-branch pushes and task or
  review completion. Each run fills the free admission slots from one
  severity-ordered queue, within the concurrent WIP limit and the per-snapshot
  attempt budget.
- The concurrent admission limit is read from the
  `CENTRAL_MAX_CONCURRENT_ADMISSIONS` repository variable (default 1, maximum 5).
- The task workflow implements, validates and publishes a draft pull request. The
  bounded review chain reviews, revises at most twice and hands over. The trusted
  merge gate squash-merges only when its exact-head, review, check, protection and
  trust-boundary conditions hold.
- Native commit statuses `central-ai/engineering-review` and
  `central-ai/merge-eligibility`, the delivery status comment and the liveness
  report are the observable state.

### Owner controls

- **Hold one issue:** assign it to yourself (the scheduler skips assigned issues),
  or apply `ai-no-merge` to hold merging only. The merge gate re-reads the hold
  immediately before merging, so one added after review still prevents delivery;
  remove it only when delivery is intended.
- **Veto:** close the pull request or issue, or remove `ai-task`.
- **Pause autonomous admission:** disable the installed reconciliation workflow
  in GitHub Actions (this also pauses its reconciliation handlers); existing runs
  and pull requests are unaffected. Use an issue assignee for a per-issue hold.
- **Trust-boundary changes:** approve the exact reviewed head; the merge gate
  refuses automatic merge otherwise.

### Triage an escalation

1. Read the escalation comment: it names the blocker, the evidence and the
   smallest next step.
2. Decide whether the source must change, the issue contract must be amended (a
   product decision) or the candidate should be restarted. Post `/ai review` only
   after something changed; an unchanged blocker is not retried.
3. Merge or close the draft pull request. The scheduler treats an open AI pull
   request as work in progress.

### Recovery

- Known-good execution and promotion: [release-recovery.md](release-recovery.md).
- A defective merged change: revert it through a reviewed pull request.
- A looping caller: `gh workflow disable <caller>` and diagnose from the run.

### Evidence

Per-criterion status and hosted run links:
[central-maintenance-evidence.md](central-maintenance-evidence.md).

## Known limitations at this stage
- The first fully unattended merge (#263 -> PR #264, `d552d89`) has completed, but
  multi-item scheduler-driven sequencing still needs hosted evidence. The
  scheduler is the sole Central issue admission owner.
- `auto_merge` is enabled only in the trusted review caller; the merge gate
  enforces the trust boundary and owner approval for protected paths.
- A scheduler-driven candidate that misses an acceptance criterion is
  escalated, not merged (#228/PR #262), which leaves the owner a disposition.
- Evidence-backed admission of bot-reported consumer failures remains gated
  on the hosted safeguards.
- Native schedule delivery is sporadic and delayed, not dependable. Scheduled
  runs do occur but with gaps of many hours even for high-frequency crons; an
  earlier 20-minute probe saw none. Wake-ups are therefore event-driven (issue
  activity, default-branch pushes and workflow completion); the consolidation
  keeps one hourly sweep schedule as missed-event recovery, and detecting total
  silence needs an external monitor, as [delivery-liveness.md](delivery-liveness.md)
  already documents for scheduler-level outages. The operational scenario record
  is [delivery-liveness-validation.md](delivery-liveness-validation.md).
- Hosted end-to-end consumer validation and hosted known-good recovery are
  missing; local tests do not substitute for them.

Per-criterion evidence and status live in
[central-maintenance-evidence.md](central-maintenance-evidence.md).

### Stalled delivery slots (#621)

The scheduler derives slot ownership from live evidence, not `updatedAt`: an
active claim or live worker always holds its slot; with complete PR evidence a
slot is refreshed only by an actual content commit, an advancing or successful
required check, a current review or an actively armed native merge. A bot
status edit, a repeated failure or an unchanged dispatch receipt does not
extend the lease. Trusted PR worker evidence (accepted revision, review claim
or remediation record on the pull request) also holds the slot after the
admission claim ends; an unreadable worker lookup fails closed and keeps the
lease. Held, active, pending-retry and stalled slots are reported separately
in the scheduler output.

A stalled ready PR, non-progressing draft, empty draft or dead branch releases
its slot after the idle lease so eligible authorised work fills it. A terminal
empty draft with no content events is anchored by its verified PR creation
time, which the initial PR read requests. Trusted PR worker evidence includes
revision, review and remediation records, live Actions runs on the exact PR
head, and the exact base-branch receivers recorded by recovery. An outstanding
receiver reservation protects the slot during read-back. Unreadable or truncated
run evidence fails closed. For an open PR the scheduler re-reads the live issue, claims, head, hold
labels, progress and worker evidence before each write; it disarms unsafe
native auto-merge through the existing trusted App-token armer
(`disablePullRequestAutoMerge` with read-back confirmation), revalidates again,
then records exactly one `central-ai-slot-disposition` comment per evidence
snapshot with the preserved branch/head/attempt history and PR link. No branch,
commit or pull request is deleted, closed or force-pushed. Incomplete evidence,
a moved head, a new hold or worker, a failed disarm/write or an exhausted write
budget fails closed and keeps the slot occupied.

Slot dispositions and branch release receipts are trusted, unedited automation
comments bound to this issue, the preserved branch and the preserved head.
A forged, edited or mismatched receipt is ignored as resumption evidence.
An open-PR disposition revokes the specific previous admission as soon as it is
written, even if no replacement is ever admitted.

A corrected contract or recovered dependency reuses the preserved PR or branch
under a fresh admission claim exactly once. The new claim supersedes older
claims in admission verification and publication refuses a released or
superseded claim, so a stale writer holding an old claim ID cannot publish. The
claim transition accepts a fresh admission after a verified retirement receipt
bound to the preserved ref and head, keeping those refs intact. The task
lifecycle accepts a fresh verified admission to resume the preserved PR or
branch. A resumed ready PR goes back to draft through GitHub before work starts;
the normal gates review and hand over the new head. Active writers and
completed implementations remain blocked.
