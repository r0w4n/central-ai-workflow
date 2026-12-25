# Testing

The check inventory, merge-gating status, per-suite disposition and
cross-repository ownership are recorded in
[docs/testing-strategy.md](docs/testing-strategy.md).

Run the complete local suite from the repository root:

```sh
for test_file in scripts/opencode-ai-task/test-*.sh scripts/delivery-report/test-*.sh scripts/ci-remediation/test-*.sh; do
  bash "$test_file"
done
```

Also run:

```sh
bash -n scripts/opencode-ai-task/*.sh
bash -n scripts/delivery-report/*.sh
python3 scripts/check-workflow-queues.py .github/workflows/*.yml
actionlint \
  -ignore 'property "workflow_(repository|sha|ref)" is not defined' \
  -ignore 'invalid activity type "status_changed" for "issues" Webhook event' \
  -ignore 'unexpected key "queue" for "concurrency" section' \
  .github/workflows/*.yml examples/*.yml
python3 scripts/check-caller-compatibility.py examples/*.yml examples/integration-consumer/.github/workflows/*.yml
python3 scripts/consumer-config/footprint.py --central-only examples
git diff --check
```

The integration consumer fixture is actionlint-checked separately:```sh
actionlint \
  -ignore 'property "workflow_(repository|sha|ref)" is not defined' \
  examples/integration-consumer/.github/workflows/*.yml
```

These narrow actionlint exceptions exist because actionlint 1.7.12 does not yet
model GitHub's documented `job.workflow_repository`, `job.workflow_sha`, and
`job.workflow_ref` properties, the issue status event, or queued concurrency.
The queue validator checks the latter's enum and cancellation constraint.

Hosted integration drills are on demand in `r0w4n/central-integration`; there
is no standing scenario catalogue or status file to validate. The runbook is
[docs/integration-testing.md](docs/integration-testing.md).
`tests/test_integration_runbook.py` keeps the retirement honest: the catalogue
stays absent, the runbook documents re-pinning, drilling, findings and cleanup,
and central docs do not resurrect stale scenario IDs or status claims.

The regression suite covers authorisation, duplicate prevention, restricted
artifact export, checksum and metadata integrity, protected paths, symlinks,
submodules, traversal, malicious hooks and credential helpers, publication and
preservation/reconciliation after uncertain publication, failure notifications, diagnostic redaction, version drift,
complexity/model selection, rejected models/configuration, central-versus-target
checkout isolation, the optional consumer setup contract, the no-setup default,
absence of project-specific production logic, and target repositories with
different structures.

The publication safety suite also exercises a second hosted-style run that
successfully verifies a previously published checkpoint without changing it.
The real capture, export, fresh validation, revalidation and publication
scripts preserve its exact commit SHA. Empty patch directories are removed to
simulate artifact transport. Unauthorised, mismatched, failed and empty-draft
resumes remain rejected, as do zero-count artifacts carrying patches.
Hosted validation still requires a real successful unchanged-checkpoint run.

`test-checkpoint.sh` covers successful completion on the fifth local attempt,
exhaustion after five attempts, early success and unchanged-diagnostic stopping.
It also simulates a timed-out agent on a detached checkout with
tracked and new files. It verifies that a checkpoint commit exports as a patch
artifact, passes the fresh-base validator, and refuses an unexpected branch.
`test-implementation-lifecycle.sh` exercises the early draft PR state machine
offline: fresh/resume/duplicate/blocked decisions, checkpoint-branch ancestry,
attempt exhaustion, owner-only retry of a blocked task, revision ownership,
legacy checkpoint recovery, the initial status facts, checkpoint remaining-work
reporting, and that review is released only by a completed status on the exact
head. `test-workflow.sh` checks the 60-minute agent cap, recovery-step ordering,
the prepare-before-implement ordering, checkpoint-branch isolation, bounded
continuation dispatch, artifact gating, fresh validation, and forced draft
status for recovery PRs.
`tests/test_delivery_report.py` exercises the shared deterministic delivery
reporter: state round trips, idempotent rendering, duplicate events, stale and
concurrent updates, bounded pruning, PR association, workflow/job links,
cancellation and timeout mapping, partial execution failure, API failure
isolation and the authoritative run reconciliation.
`scripts/delivery-report/test-delivery-status.sh` verifies the stable shell
interface, the no-PR no-op and that a reporting failure cannot fail delivery.
`tests/test_validation_eligibility.py` pins the shared consumer validation
eligibility policy (see [docs/validation-eligibility.md](docs/validation-eligibility.md)):
only a verified empty same-repository automation draft on an `ai/issue-<n>`
branch is deferred, every other event or missing metadata runs validation, a
completed push is validated even with the pending marker still present, and the
workflow stays a metadata-only wrapper around the tested policy. Promotion
coverage pins exact head/base reuse through primary `synchronize` markers,
same-run/suite association, concurrent promotion siblings, and conservative
fallback for changed snapshots, failed/cancelled/skipped/missing checks,
ambiguous or foreign markers and unmarked same-named rows; a contract test binds
the workflow's marker name to the parser.
Consumer CI remains responsible for the full application test suite; the agent
runs only focused checks while implementing.

Revision coverage uses realistic GitHub REST and event payloads.
`test-revision.sh` exercises authorised feedback, empty/malformed commands,
unauthorised and bot authors, provenance, fork/base/branch checks, closed or
merged PR rejection, linked-issue status checks, and audit comments. It
includes the exact Rudiment PR #44
comment that the historical line-based protocol rejected with "revision
feedback is empty" and asserts the complete classification → authorisation
pipeline accepts it with the full feedback preserved, and that multiline
unknown commands keep the key=value deny protocol single-line.
`test-revision-publish.sh` proves two consecutive comments add commits to one
existing PR branch, no second PR is created, and a concurrent head update is
refused without overwriting it. It also verifies that a resolved conflict is
published as a two-parent merge retaining the original PR head and target.
`test_branch_lifecycle.py` checks draft transition after a pinned request,
exact-snapshot handover and owner discussion freshness,
draft and ready PR discovery, native update preconditions and confirmed-conflict
handoff, stale REST base metadata after a native update rejection, a real
Git merge-tree clean/conflicting pair, a conflict identity that survives
unrelated base churn but changes with the conflict content, CI/conflict
escalation isolation, duplicate reservation reuse, and refusal when the head
changes during probing. The remediation gate fixture verifies the live target
and trusted exact conflict marker (including its content identity), per-kind
sticky records, rejection of changed refs and untrusted markers, and that a CI
escalation neither suppresses nor resets conflict recovery, while an identical
conflict escalation stays stopped and a changed identity reopens a bounded
episode. Hosted verification still requires a real conflicting consumer PR.
The suite verifies that trusted draft transitions use the scoped App token
after reading the PR with the Actions token. Static checks cover event routing,
per-PR concurrency, App publication, protected paths, failure status, the absence of
consumer build logic, and that the revision task spec receives the complete
unmodified comment. `test-consumer-setup-actions.sh` exercises a revision head
that predates its local setup action, nested local action resolution, exact
restoration of an older head's action files, and failure when the caller has no
setup action.

For a hosted branch-sync trial, capture the authoritative target ref before
and after the run. For every eligible open PR, verify that the target commit is
an ancestor of the resulting head. Check the per-PR outcome in the job log:
`updated` must name a two-parent merge commit, `current` must name the live
target, and `deferred` or `conflicted` must be followed by the relevant
completion event or bounded remediation. Rerun the controller on the same
target and confirm it makes no new branch commits. A green workflow alone is
not evidence that its PR branches became current.

Before release, exercise the new lifecycle in an isolated consumer repository:
create a draft AI PR, pass CI and bounded review, observe App-authored ready
handover, simulate cancellation after a passing claim and a failed ready
operation and verify reconciliation retries without another AI review,
including an opted-in native merge, complete a checkpoint remediation and
verify review discovery after branch synchronization, advance the base for
both a clean merge and a text conflict on draft and ready PRs, and
verify exact-head CI/review, branch protection and any required human approval
on the resulting merge commits. Opted-in native auto-merge must still reject
stale review, moving-base and human-veto cases.
Generate several overlapping CI completions while a review is active and
confirm the reconciliation queue coalesces wake-ups, then verify a later
completion resumes the exact-head merge after ready-for-review checks finish.
Inspect the PR state, branch ancestry, latest required checks, review claim,
and merge commit rather than relying on a green workflow conclusion alone.
Local tests simulate the GitHub API and Git history; they do not prove hosted
event delivery or branch-protection behavior.
For native statuses, inspect both contexts on the exact PR head after a
passing review and after an unmet criterion. Repeat with advisory-only
findings, manual acceptance, a PR/issue `ai-no-merge` label, a human veto,
changed issue text, changed PR head/base, and a cancelled review. For a new
claimed PR, a later issue edit must leave the reviewed contract unchanged;
for a legacy PR it must invalidate the review. Confirm the
reconciliation caller updates same-head statuses without another model run.
Convert a ready PR back to draft as the owner; handover recovery must leave
it draft and the merge gate must reject it until the owner marks it ready.
Verify the status source and ensure a status publication never triggers the
review router or queries GitHub's aggregate merge readiness. Required consumer
CI must still be enforced by protection and the separate merge gate, even when
AI policy statuses pass. The gate must still reject stale evidence when an
earlier status remains green before an event is delivered. On a hosted
App squash merge, check the issue's actual closed event and the merged head
branch state; a closing keyword or mocked API response alone is insufficient.
`tests/test_ai_policy.py` covers the Stage 3 universal shadow check: the full
provenance matrix, fork decision, frozen-claim trust, head-bound review validity
across additive base drift, hold handling, untrusted same-name context,
publisher source pinning, opt-in, universal discovery and parity explanations.
Hosted coverage of every PR class and of source restriction still requires the
protected workflow wiring; see [docs/ai-policy-check.md](docs/ai-policy-check.md).

The implementation trigger has dedicated coverage. `test-authorise.sh` pins
the trigger policy: the authorised owner's `ai-task` label starts an agent and
the live label must still be present; a verified checkpoint resume dispatched
by the approved automation may continue from any reporting status; manual
dispatch recovery still requires Todo or In progress. Other users, closed
issues, pull-request issues, empty descriptions and stale or redelivered label
events are refused. `test-callers.sh` pins the label routing in the supported
examples. `test-implementation-gate.sh` covers the network gate with
GitHub-shaped stubs: live-issue revalidation, assignment-timeline correlation
(a fresh assignment blocks, an old assignment does not), explicit API
diagnostics that are never converted into decisions, and the lifecycle status
updates of `set-issue-status.sh`. `test-workflow.sh` asserts that the reusable
workflow starts implementation on `labeled` events and requires the `ai-task`
label; `test-callers.sh` pins the same routing in every supported example.

Feedback classification and automated remediation have dedicated coverage.
`test-feedback-classify.sh` pins the classifier contract: explicit
`/ai revise` commands (single-line and multiline, with bullets and code
blocks), malformed commands such as `/ai assist` and bare `/ai revise`, ordinary
actionable feedback, vague comments and bare discussion questions (acknowledged
rather than executed), polite requests phrased as questions (executed as
feedback), leading/trailing whitespace and blank lines, pleasantries, emoji
reactions, automation markers and blank comments (ignored silently). It also
pins the structured protocol: the classifier emits exactly one JSON object
whose feedback value preserves multiline content, quotes and backslashes —
multiline feedback can no longer be truncated by a key=value line protocol.
`test-remediation.sh` covers the remediation policy and its network gate:
first-failure episodes, attempt accounting across pushed corrections, fresh
episodes on unrelated heads, in-progress deduplication and self-recheck, stale
takeover, configurable attempt limits, escalation after the limit,
`checks-passed` episode closure, trigger-actor policy, fork refusal, and the
persistent status comment marker and lifecycle (in progress, completed, failed,
escalated, ready for review). A green check-run page can no longer close a
conflicted PR: mergeability must be verified by GitHub (an unknown state is
pending verification, never success), an in-flight revision run blocks the
ready-for-review declaration, a fresh in-progress remediation run blocks it,
and a head change between the PR read and the check-run listing aborts the gate
with an explicit stale-evaluation diagnostic — while a conflicted PR may still
receive remediation for real failures. `test-remediation-context.sh` covers
failing-check retrieval, redacted log excerpts, per-job degradation with
explicit API diagnostics, and `test-remediation-decision.sh` covers the
episode-state wiring: a close-episode decision updates the status comment to
ready-for-review with the verified head recorded and never reaches an agent
run, escalation stops the loop with the diagnosis, remediate decisions write
the in-progress comment, and dry runs change nothing.
`test-workflow.sh` additionally asserts that remediation is gated to router
events, silent feedback is never answered publicly, and retry dispatch depends
on the caller workflow input.

Recent additions also cover the workspace-root preflight (`test-preflight.sh`: the
Git root must resolve to `$GITHUB_WORKSPACE` and missing central tools fail
closed), the generic local-action interface and its fresh-runner security
boundary (`test-workflow.sh`), and the publication-permission preflight
(`test-check-publish-permissions.sh`: read-only tokens and disabled
Actions-created pull requests fail with remediation, unverifiable APIs warn
and continue).

The dedicated CI workflow
`.github/workflows/opencode-ai-task-tests.yml` runs shell syntax, actionlint, and
every `test-*.sh` file on every pull request and on `main`.

Run `python3 -m unittest discover -s tests -p 'test_*.py'` for review and queue
policy regressions. `scripts/check-workflow-queues.py` validates the documented
`concurrency.queue` enum and its cancellation constraint, which actionlint
1.7.12 does not support (upstream issue #657). The CI exception suppresses only
that unknown-key diagnostic, after the dedicated validation has passed.
`test_assessments.py` covers stable acceptance IDs, identical evidence,
correction of an erroneous prior assessment, requirement and source
invalidation, actionable unverified revision, manual acceptance, no-progress
escalation and malformed history. It also covers stable identity across faithful
rewording (explicit `prior_id`), retained findings despite line and impact
changes, explicit finding resolution, precise omitted-ID diagnostics, v1 record
compatibility, base synchronisation, and the isolated repair-pass preview of the
acceptance-history transition. `test_reconcile_status.py` covers active and
completed worker observation, stale terminal status repair, and idempotence.
The PR #281 scenario is represented by generic repeated-boundary and
nonadjacent/early-event criteria; no consumer language, test command or file
path is embedded in production policy. The exact-tree review skip is
intentionally conservative: changed source trees receive a full review even
when a filename-level comparison suggests the base update is unrelated.
Recovery tests cover newer snapshots after historical completed handoffs;
publication tests cover lost PR-create responses without branch deletion;
revision tests reject edited comments and pin their body digest. Generic CI
context tests reject assumptions about consumer-specific report artifacts.

`test_lifecycle_invariants.py` drives the real obligation projection and the
bounded recovery boundary with generated delivery interleavings, duplicate and
lost events, virtual time and uncertain writes. [docs/lifecycle-invariants.md](docs/lifecycle-invariants.md)
maps each safety and conditional-liveness invariant to production functions and
deterministic regression tests, and records the remaining gaps. Hosted drills
are on demand and are not mapped there.

`test_review_event_recovery.py` exercises the real discovery/observation loop
with fault-injected GitHub responses and a simulated clock, including lost POST
responses, dispatches that create no run, failed workers, persisted reservations,
duplicate events, CI and remediation completing in either order, stale check
SHAs, exact-head/base invalidation, eventual check visibility and
bounded outages. It makes no claim about hosted GitHub event delivery or model
execution. [REVIEW-RECOVERY.md](REVIEW-RECOVERY.md) records the root cause and the
required live unattended acceptance gates; YAML validation, a dispatch response,
or manual `/ai review` alone cannot close that incident.

The reviewer tests also execute the workflow's packaging step and load the
validator with only the staged files available. They check that a valid
candidate passes, a malformed field yields a safe field-level diagnostic and
missing trusted input is reported as a validator failure.

The held Rudiment [issue #298](https://github.com/r0w4n/Rudiment/issues/298) and
[PR #299](https://github.com/r0w4n/Rudiment/pull/299) verified the claim-time
issue snapshot on 11 December 2026: a post-claim edit did not enter the task
context, the PR changed documentation only, and exact-head consumer CI passed.
Three bounded independent-review runs then returned malformed responses; the PR
stayed draft and unmerged. The reviewer now reports missing fixed top-level
schema keys and the count of unexpected keys without logging model fields or
values. A missing top-level verdict is derived from validated evidence and can
never default to approval; other fixed keys remain required. The bounded repair
passes keep the same selected model (currently Beam Contributor) and are
always validated against the original rejected report: there is no
automatic paid fallback without explicit owner authorisation. Each attempt emits
`CENTRAL_REVIEW_ATTEMPT`, which `compare-ai-delivery.py` aggregates per model.
Fixture-based tests prove the contract, not a hosted improvement; record actual
hosted sample sizes and incomplete rates before claiming one. Re-run the held
consumer review after this central change is merged, and verify a valid verdict,
draft hold and exact `job.workflow_sha`.

`test-ci-retry.sh` also covers a successful source event waking remediation for
a different failed workflow. Actual retry candidates come from paginated live
exact-head runs; foreign repositories/branches/PRs, stale heads, successful or
pending runs, and prior reruns are rejected. The sticky retry reservation remains
single-use and records the actual failed run, not the source event's diagnostic ID.

`test-graphify-context.sh` uses a fixture CLI with the real extraction sandbox to check default-off behavior, clean checkout provenance, read-only extraction, model-secret exclusion, bounded query arguments, dirty-tree and changed-commit refusal, checkpoint regeneration and failure invalidation. It does not prove the pinned upstream package runs successfully; exercise an opt-in hosted consumer run and check the Graphify build duration, query count, existing diagnostics and normal QA before release. Compare matched enabled/disabled tasks using provider-reported token usage when available and end-to-end duration; do not treat a graph build alone as proof of agent benefit.

OpenRouter launch and redaction tests run in normal unittest discovery. To also
verify the real pinned OpenCode CLI against a local streaming HTTP fixture:

```sh
OPENCODE_TEST_BIN=/absolute/path/to/opencode python3 -m unittest discover -s tests -p test_openrouter_provider.py -v
```

This exercises preset model IDs, high reasoning, tool-result continuation and
auxiliary title calls. It does not contact OpenRouter or prove live routing,
quota fallback, credential validity or model quality.
