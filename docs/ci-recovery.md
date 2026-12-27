# CI and revision recovery

The diagnostic guard still fails the local agent step if validation is incomplete. It is never relaxed or replaced with an AI declaration of success.

- Initial implementation keeps incomplete work off the pull-request branch. A validated checkpoint is preserved on `ai/checkpoint/issue-<n>`, the draft PR's trusted status comment records the reason and remaining work, and a bounded implementation continuation is dispatched immediately without waiting for consumer CI. Exhausted or non-advancing work becomes `blocked`; it does not request review or merge. Only a completed implementation updates the PR branch and starts the consumer's normal CI/review path.
- Focused validation is the agent's responsibility; comprehensive regression suites belong in independent consumer CI. Do not launch unnecessary full suites or background commands merely to prove the runner selects a test.
- Incomplete revisions and CI remediations that pass trusted structural and applicable scope validation are preserved on a create-only `ai/checkpoint/pr-<n>/<mode>/<run-id>-<run-attempt>` branch. They never update the existing PR, return a revision head, start the next bounded review round, or automatically dispatch another coding attempt. The workflow token is used for isolated pushes so these do not trigger ordinary Actions push runs. A failed revision or escalated remediation comment links the checkpoint and explicitly records that local validation is incomplete. The owner can inspect it and request a fresh revision against the current PR head; there is no automatic adoption or direct merge of the checkpoint. Older `checkpoint-pending-ci` records remain readable for compatibility. Initial implementation continuation is unchanged.
- If remediation finds no safe changes and leaves the exact pinned working tree clean, retain its diagnosis even for that narrow guard failure. Trusted orchestration may reserve one retry of the original failed pull-request CI run on that same head, after rechecking PR/run provenance, attempt number and the trusted status comment. A failed retry escalates; stale events while it runs are ignored. No second model call is needed solely for that retry. API failure or unavailable evidence escalates rather than silently treating CI as green.
- Existing permissions, diagnostic caps, sandbox, protected paths, exact-head publication lease and review/revision limits are unchanged. Neither a checkpoint nor a CI retry authorises an automatic merge. The Actions run may remain visibly failed due to the original local guard; the PR status provides the accurate publication outcome.

Consumer integration must be verified against a live PR. Rerun API permission and workflow-run event delivery are not established by unit tests.

## Remediation scope and attribution

A red check on a PR head is not, by itself, proof that the PR caused the failure.
The remediation agent receives the complete PR path diff and available exact-base
check outcomes as diagnostic evidence. It must establish attribution before
editing, leave unrelated or unproven failures unchanged, and recommend separate
follow-up work. A clean no-change diagnosis marked
`Remediation disposition: unrelated or unproven` escalates without another
automatic retry; it never turns a failing check green.

The trusted validator and the fresh publication runner independently enforce
the path boundary on the reconstructed candidate tree. By default remediation
may change only paths in the first completed implementation's diff. The trusted
implementation completion record and verified empty early-draft commit fix the
baseline; later revisions, branch synchronisation and remediation cannot expand it. An owner may explicitly
authorise additional exact repository-relative paths in the claimed issue body:

```text
Remediation allowed paths: ["tests/test_app.py", "src/app.py"]
```

No glob patterns, traversal, or agent-provided scope extensions are accepted.
A recognised explicit documentation-only restriction takes precedence: only
Markdown under `docs/` and the root `README.md`, `CHANGELOG.md` and
`CONTRIBUTING.md` are permitted. Renames are represented as both source and
destination paths. Scope violations stop publication and escalate without a
further automatic coding retry. Existing protected-path restrictions remain.

The boundary is deliberately conservative: an in-scope repair requiring a
previously unlisted file needs owner follow-up. Path membership is not proof of
semantic relevance, and free-form issue requirements cannot be fully enforced
by a path checker; independent review and required CI remain mandatory.
A missing, mismatched or ambiguous frozen claim blocks automated remediation;
removing a PR claim marker never falls back to the mutable issue body. Existing
claimed PRs without a verifiable implementation baseline must have explicit
frozen allowed paths or receive owner attention. Pre-claim legacy PRs require
owner attention. Initial implementation and manual revision policy are unchanged.

### Declarative QA registration extension

A remediation may need to register a test that the task itself added, or to
correct an existing registration that no longer matches the consumer's QA tree,
in a consumer QA manifest. This is not a blanket exception for protected or
unrelated paths. A consumer may declare exact manifest paths with the
`qa_registration_paths` caller input (JSON list of exact repository-relative
paths, default empty). Each declared manifest must be a declarative JSON
document:

```json
{"version": 1, "tests": ["tests/e2e/a.spec.ts"]}
```

Central reads the manifest from the exact Git objects at the start of
remediation and at the candidate, never from the working tree and never by
executing consumer code. The before/after comparison authorises a correction
only when it preserves runnable coverage:

- a registered entry that is still a regular file in the candidate may not be
  removed, and retained entries keep their relative order;
- an entry whose file no longer exists in the candidate is stale and may be
  corrected or replaced, but the number of registrations may not decrease, so
  a stale entry is replaced rather than merely dropped;
- every added entry must be a regular file in the exact candidate tree and a
  path the task already changed or was authorised to change.

Metadata changes, malformed documents, unassociated tests, and mixed
registration-plus-weakening edits are rejected. Every changed declared manifest
is validated, even when the original implementation already touched it. A
registered test that was runnable at the pull-request snapshot, or at the
target during conflict reconstruction, may not stay registered after its file
disappears: the manifest must be corrected with a validated replacement, even
when the manifest itself is unchanged. A
conflict reconstruction is additionally compared with the pull-request
snapshot: a registration for a test that is still a regular file in the
candidate may not disappear merely because the reconstructed branch is based on
the target, and a registration the pull request introduced relative to its
branch point must survive or be replaced by an entry new to both the pull
request and the target. Registrations that pre-dated the pull request remain
owned by the target and may be removed there. The
manifest path is removed from the out-of-scope set only after that validation;
every other out-of-scope path remains blocked. A consumer whose QA manifest is
executable JavaScript must expose an equivalent declarative manifest or obtain
owner follow-up; migrating a specific consumer is separate work.

## One authoritative agent loop per pull request

- An independent review claim that is in progress owns the PR; CI remediation waits for its verdict.
- An accepted revision owns the branch; remediation waits for its result.
- An in-progress remediation episode owns the branch; the bounded review defers until it completes.
- Only the bounded review final handover promotes the PR to ready. A green remediation episode closes the CI episode and reports the CI outcome; it never declares human readiness.
- Use the native `workflow_run: completed` event from both consumer CI and the green-remediation close run. A CI completion can precede the episode update; the second event lets the existing serialized reconciler observe the updated marker. Keep the workflow names and run title aligned with the examples. The title only filters jobs. No event payload, artifact or previous checkout supplies review evidence. The scheduled run remains a fallback.
- All branch writers still serialise through the existing per-PR concurrency queue. No second controller or polling infrastructure was added.

Install the caller change on its default branch. For an immutable Central pin,
coordinate the reviewed SHA across the task, reconcile and review callers using
the release guide. Roll back the caller trigger by restoring its previous
workflow list and condition. Verify both event orders in an isolated consumer
before expanding rollout. Include a duplicate wakeup, a superseded head and an
interrupted reconciliation with an existing durable review reservation.

## Remediation routing ownership

`ci-remediation.yml` is the generic Central router. The consumer keeps only its
native `workflow_run`/`workflow_dispatch` events, its permissions, its
application check names and the queued per-PR concurrency group; it passes the
automation identity, approved base and AI task workflow filename. Central
resolves the authorised open AI PR for the completed commit, re-verifies the
exact head, waits in a bounded way for concurrent checks, classifies failed
check runs and dispatches the consumer's AI task workflow in remediation mode.
It never runs pull-request code, posts a comment or merges.

The router's quiesce behaviour is an explicit policy. `QUIESCE_POLICY=wait`
(default) keeps the bounded poll-and-timeout fallback, so a pending check never
outlives the run silently. `QUIESCE_POLICY=reenter` exits immediately while
checks are pending and nothing has failed; it is only valid when the consumer
monitors **every** workflow that creates check runs on the head through
`workflow_run` and configures `queue: max` on its concurrency group, so the
final completion is guaranteed to wake the router instead of replacing a pending
wakeup. The default remains `wait` for consumers that cannot make that guarantee.
A draft that still carries the implementation-pending marker never queues the
green episode closure, because its skipped application checks are not
validation evidence.

In the Rudiment reference consumer this reduces `ai-ci-remediation.yml` from
274 lines to a thin caller and removes up to 18 minutes of avoidable waiting per
early green completion. Central gate deduplication, not router state, prevents
duplicate remediation agents.

Tests live with the mechanism: `scripts/ci-remediation/test-router.sh` runs the
real production script against a deterministic API stub covering authorisation,
forks, humans, stale heads, mixed and pending checks, pagination, API failures,
cancellation, dry run, manual recovery, the bounded wait and the deliberate
holds (`ai-no-merge`, owner assignment) that must stop an event-path dispatch.

## Recovery ownership

The router's authorisation paths, the remediation gate, the liveness
projection and the recovery driver share one ownership contract
(`recovery_policy.is_central_owned`): the automation author, a generated
`ai/issue-<n>` branch, a same-repository head, the approved base and the
generated-PR marker (both accepted marker forms). A pull request without
that provenance (for example local-agent work published by the owner) is not
remediated, receives no recovery episode and is never claimed by Central
(#677). The driver classifies such pull requests as `not-owned`, and a
cleanup pass releases any episode recorded before the gate with one
superseding `outcome=released` terminal record per key, bounded by the pass
write budget so a larger backlog drains over successive passes; the
originals stay as audit history. A dispatched recovery episode is a lease:
with no trusted mechanism record within 45 minutes the episode retries once
within its attempt cap and then escalates by name, never a silent no-op.

Deliberate holds stop the event path within its existing read scope: the
router reads the pull request's `ai-no-merge` label and owner assignment from
the pulls projection (never the issues API - the route job has no `issues`
scope) before the bounded quiesce wait and again after it, and fails closed
on an unreadable source. A hold on the linked ai-task issue is enforced by
the recovery driver and the liveness projection before their dispatches.

## Shared-failure correlation

A red head is remediated at most once for a given structured failure signature.
Before a new CI remediation attempt, the gate derives a bounded signature from
the already-redacted failing-check excerpts: a recognised test identity plus a
normalised failure mode. A check name alone is never a fingerprint, and
unrecognised evidence yields no signature (no correlation).

If another open AI pull request in the same repository has an active CI
remediation episode with the same signature, this PR records one observable
pause and does not start a second coding agent. The deferral is bounded: it ends
when the other episode completes, escalates, becomes stale or the head/signature
changes, and the next event evaluates normally. Remediation authorisations run
one at a time per repository, so simultaneous first events cannot both dispatch.
Correlation never marks checks green, merges, reuses validation or expands
scope. When correlation evidence is unavailable it falls back to normal
remediation: suppressing a legitimate repair is worse than a redundant bounded
run.

The signature is an optional `signature=` field on the existing remediation
record, with a bounded per-test `signatures=` set. Correlation compares the
per-test sets, so a PR with one shared and one unique failure defers only on the
shared part and keeps its unique failure actionable. Failures whose test file is
in the current PR's changed paths are excluded from correlation: they may be
PR-introduced regressions and must not be suppressed by a shared match. Missing
changed-file or log evidence skips correlation rather than guessing. Older
records remain valid and are simply not correlated. Tests live in
`tests/test_failure_signature.py`, `tests/test_remediation_correlation.py` and
`scripts/opencode-ai-task/test-remediation.sh`.
