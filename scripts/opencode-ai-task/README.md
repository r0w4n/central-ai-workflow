# Trusted automation scripts

These scripts implement the reusable workflow's security-sensitive gates. They
were extracted from Rudiment commit
`1722fe880607367c3dc694a3fc65d0a8e5b4cfa7` and generalized without changing
the four-stage patch-artifact architecture.

- `preflight.sh` runs from the trusted snapshot in the implementation job
  before the agent starts. It fails closed when the Git root does not resolve
  to `$GITHUB_WORKSPACE` or a required tool is missing, and logs the working
  directory, Git checkout, and tool versions.
- `check-publish-permissions.sh` runs in the authorise job. It checks the
  repository Actions settings that gate publication (`GET /repos/{owner}/
  {repo}/actions/permissions/workflow`) and fails closed with remediation
  before implementation; an unverifiable API warns and continues.
- `implementation-gate.sh` fetches the live issue for an implementation
  request, correlates `issues.status_changed` events with the issue-event
  timeline so GitHub's automatic assignment transitions never start an agent,
  and delegates the pure trigger policy to `authorise.sh`. API failures exit
  with explicit diagnostics and are never converted into decisions.
- `authorise.sh` is the pure policy: only an explicit Backlog -> Todo move by
  the authorised human (or an explicit manual dispatch on an active issue)
  starts an agent; labels, assignments and every automatic transition are
  refused, and the live issue status must still be Todo at decision time.
- `set-issue-status.sh` records the implementation lifecycle on the issue
  (an accepted implementation moves it to In progress; GitHub moves a linked
  issue to In review on PR publication and to Done on merge). Failures are
  warnings, not authorisation failures, and never re-trigger anything.
- `dedup-check.sh` is the low-level duplicate guard retained for compatibility:
  an existing task branch with an open PR skips quietly; a branch without a PR
  fails loudly. The workflow's implementation-lifecycle state machine now owns
  the richer decision (resume, duplicate, blocked), so this script alone never
  authorises a new agent run.
- `revision-gate.sh` re-reads the PR, immutable comment, and linked issue;
  `authorise-revision.sh` applies the pure generic policy. The gate is repeated
  before agent execution, and publication performs a final head check.
- `feedback-classify.sh` is a pure local classifier for PR comments. It maps
  explicit `/ai revise` commands (including multiline feedback), ordinary
  actionable feedback, polite requests phrased as questions, vague comments and
  bare discussion questions, malformed `/ai` commands, pleasantries, and
  automation markers to acknowledgement classes so the gate never spawns an
  agent on noise and never silently ignores a recognised command from the
  authorised user. It emits one JSON object (`{"class":...,"feedback":...}`)
  whose feedback value preserves the complete multiline comment; the key=value
  protocol that previously truncated feedback at the first line is gone.
- `remediation-gate.sh` re-reads the PR, linked issue, persistent remediation
  state and the failing check runs of the current head, and re-verifies the
  head after listing check runs so a concurrent push cannot make the decision
  stale; `remediation-authorise.sh` applies the pure episode policy (attempt
  bounds, deduplication, stale takeover, escalation). A CI-close
  additionally requires verified mergeability (an unknown state is pending
  verification) and no in-flight independent review, revision or remediation
  run. The gate is repeated before agent execution, and publication performs
  the same final head check as revisions.
- `remediation-status.sh` maintains one persistent remediation status comment
  per PR carrying the episode marker, failing checks, attempt/limit, summaries
  and workflow links, including the ready-for-review and human-intervention
  outcomes.
- `fetch-remediation-context.sh` lists failing check runs of the current head
  and collects redacted, size-capped log excerpts as agent context. It is
  read-only, degrades gracefully without `actions: read`, and treats CI logs
  as untrusted data.
- `revision-status.sh` maintains one audit comment per initiating comment ID.
  It records acceptance, completion/commit, rejection, or failure and gives
  the manual retry inputs without producing a bot-trigger loop.
- `checkpoint-on-failure.sh` commits non-ignored work left by a failed or
  timed-out agent so the existing restricted exporter can preserve it. The
  checkpoint is still untrusted until fresh-runner validation succeeds; it is
  then preserved on a checkpoint branch, not pushed to the pull-request branch.
- `implementation-lifecycle.sh` owns the early draft pull request and durable
  implementation state. It creates or recovers `ai/issue-<n>` and its draft PR
  (using one empty marker commit as the smallest native way to open a PR before
  code exists), maintains one trusted sticky status comment with the model,
  run link, phase and bounded attempt budget, and records checkpoint,
  completion or a blocker. Incomplete checkpoints live on
  `ai/checkpoint/issue-<n>`; only a completed implementation updates the PR
  branch, so consumer CI, previews and independent review are not run for
  unfinished work.
- `publish-pr.sh` uses the same validated artifact path for all modes. Initial
  mode creates one draft PR; revision and remediation modes append to the
  existing branch only when the remote still equals the pinned base and never
  open another PR. A resolved target conflict is published as a normal merge
  commit whose first parent is the existing PR head.
- `return-to-draft.sh` rechecks a pinned, authorised AI PR before an accepted
  revision or remediation returns it to draft. The bounded review final stage
  performs the sole ready-for-review handover.

Scripts that run after the model are either snapshotted before model execution
or freshly checked out from the central commit identified by
`job.workflow_sha`. Behavioral tests use only disposable local repositories,
stubbed GitHub commands, and dummy credentials.

Do not move validation into the caller repository, execute an artifact-provided
script, pass target Git metadata between jobs, expose GitHub credentials to the
model step, or add a model identifier without validating and allowlisting it.
Project-specific setup, dependency caches, and builds belong in the consumer's
optional `.github/actions/setup-ai-task` action and pull-request workflows, not
in these trusted scripts.
`consumer-setup-actions.sh` stages that action from the immutable caller
revision for older PR heads, then restores the target files before the agent.

See the repository [README](../../README.md), [security design](../../SECURITY.md),
and [testing guide](../../TESTING.md).


### Diagnostic continuation evidence

The diagnostic guard fingerprints changed tracked and non-ignored untracked
source against the pinned base, including file content and executable or
symlink state. Committing an equivalent checkpoint does not reset the
fingerprint. A different source fingerprint permits a new focused attempt.
Only the same successful diagnostic on stable source resolves its own
pending record; unrelated project checks cannot clear it. Records and
summaries expose fingerprints and guard-generated reason/exit status,
not raw command text. After a continuation with unchanged source and
unchanged unresolved diagnostic identity, stop further model retries,
retain the checkpoint and let the existing trusted validation/CI flow
or a human determine next steps. Mandatory PR CI remains authoritative.
