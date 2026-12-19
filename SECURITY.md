# Security design

## Threat model

Issue titles, PR descriptions, and comments are untrusted and may contain
prompt injection or shell metacharacters. The OpenCode process and everything
it writes are untrusted. It
may attempt to replace validation scripts, create Git hooks, configure
credential helpers, craft malicious patches, or expose credentials. The GitHub
write token must never be available to the model process.

## Controls

- Central scripts are checked out separately from the caller repository using
  `job.workflow_repository` and `job.workflow_sha`. Consumers may follow
  protected central `main` or use a reviewed full SHA; GitHub resolves either
  reference to an immutable workflow SHA for the run. The verifier checks the
  checkout's actual `HEAD`. Implement snapshots these scripts before the agent runs.
- Only trusted jobs receive the publication App token for draft transitions.
  They verify the exact PR snapshot with the Actions token before using the
  App token for the state change. The agent runner never receives that token.
- Operational delivery reporting runs only in trusted jobs that already hold
  a pull-request write token. The shared reporter writes one marker-owned
  status comment from native Actions evidence. It receives no model
  credential, cannot edit authoritative review/revision/remediation records,
  and has no merge or dispatch capability. The agent runner never invokes it,
  including in steps after the agent.
- Authorisation completes before any model or model secret is used. The
  `r0w4n` author/trigger policy is centrally owned. Implementations start only
  on an explicit Backlog -> Todo move, an authorised `ai-task` label event, or
  an explicit manual dispatch. Assignments and automatic GitHub status
  transitions are refused, with assignment-driven transitions correlated
  through the issue-event timeline and refused fail-closed.
- Revision authorisation is repeated from GitHub API state inside the trusted
  workflow. It binds an immutable comment ID to an authorised human, open
  same-repository PR created by the configured automation bot, approved base,
  `ai/issue-<n>` head, authorised linked issue in an active status, and pinned
  head SHA. Ordinary
  comments are classified by a pure, local classifier before anything is
  executed; bot comments, automation status updates, pleasantries and
  unauthorised feedback are ignored without spawning an agent.
- Automatic CI remediation is bound to the PR head that actually exists when
  the remediation runs: failing checks are read from the current head commit,
  stale events for superseded commits are dropped, and publication reuses the
  exact expected-head lease. Remediation attempts are counted per failure
  episode in one persistent status comment, bounded by
  `remediation_max_attempts`, and exhausting the limit escalates to a human
  instead of looping. Failed attempts dispatch bounded retries only through
  the caller's own workflow; the retry is reauthorised from scratch. Manual
  revisions and automatic remediation share one per-PR concurrency queue.
  Remediation never touches check configuration, and an escalated or
  ready-for-review episode cannot be re-run automatically. Callers must grant
  `actions: write`: the notify job statically requests it for bounded retry
  dispatch, and a nested job may never request more than its caller grants.
  Failing-check verification additionally requires `checks: read` (Checks
  API) and `actions: read` (job logs); the gate aborts with an explicit API
  diagnostic when check runs cannot be listed, so a permission failure is
  never silently treated as a green or empty result. A ready-for-review
  status is only published when the gate independently verifies that no
  checks are pending and at least one completed check run passes, that GitHub
  reports the pull request mergeable (an unknown or unverified mergeability
  state is pending verification, never success), that the head whose checks
  were evaluated is still the current head, and that no revision or remediation
  run is still in flight.
  Remediation log excerpts are untrusted CI output: they are redacted before
  entering the agent context and withheld entirely when redaction cannot
  verify them.
- Comment feedback is never used for model selection and cannot alter workflow
  permissions, secrets, protected paths, or publication policy. Status comments
  do not begin with `/ai revise`, preventing bot-comment loops.
- Only trusted authorise, publish, and notify jobs can write PR timeline status
  comments. Their `pull-requests: write` grants stay separate from the read-only
  implementation and validation jobs. A PR comment POST can fail with HTTP 403
  under `issues: write` alone, despite the REST documentation listing that
  permission as sufficient.
- Only pinned trusted review and reconciliation jobs may publish the
  `central-ai/engineering-review` and `central-ai/merge-eligibility` commit
  statuses. Their `statuses: write` grant never enters the agent workspace or
  the tokenless reviewer. The latter status checks live AI authorisation
  without minting a merge token or querying GitHub's aggregate mergeability;
  the gate never trusts a historical status result.
  New PR descriptions have one canonical closing footer derived from trusted
  issue provenance, and the merge gate rejects manipulated closing references.
- A separate bounded-review wake job may dispatch the configured policy caller
  with `actions: write` after the final review job completes successfully. It runs pinned trusted
  automation only, has no status or merge write, and the dispatched run
  revalidates live PR state and the exact head before publishing
  `central-ai/ai-policy`; the PR number is a wake hint, never authority.
- A successful implementation resumed from a separately pinned checkpoint may
  export zero incremental patches only if the exact checkpoint has real linear
  changes ahead of the pinned draft PR head. Fresh validation and publication
  receive checkpoint authority from trusted workflow outputs, not artifact
  metadata, and recheck ancestry, full checkpoint protected paths and file
  modes. Publication verifies the live draft and checkpoint refs and promotes
  the existing commit, never fabricating a new commit to satisfy capture.
  Failed or initial no-change implementations cannot use this exception.
  Only the trusted native merge jobs request Issues write alongside Contents
  and Pull requests write on the repository-scoped merge App token, so GitHub
  can attempt native closure as the merge actor. The separate closure recovery
  token remains Issues-only; no additional permission is granted to the
  consumer Actions token, agent, reviewer or untrusted runner.
- OpenCode receives `OPENCODE_API_KEY`, but no `GH_TOKEN`, `GITHUB_TOKEN`,
  persisted checkout credential, or repository write permission.
- An optional consumer-owned `.github/actions/setup-ai-task` action runs only
  in the read-only implementation job, before the model credential is placed
  in a step environment. It is checked out from the immutable caller revision
  rather than the potentially older AI PR head, and its files are removed from
  the agent checkout after setup. Step-scoped variables are not treated as isolation:
  setup can leave processes running, alter `PATH`, replace tools, or modify the
  checkout before later steps. The whole remaining runner is therefore
  considered consumer-controlled. It never receives publication credentials
  or repository write permission; fresh validation and publication jobs never
  execute consumer setup. The reviewed base repository is part of the trust
  base for the model API key already required to run project tooling. Consumer
  cache actions must also disable post-job saves of agent-modifiable paths (or
  save before setup returns), preventing an implementation run on the default
  ref from poisoning caches later restored by trusted jobs.
- A trusted preflight runs after optional consumer setup and before the model: it
  fails closed unless `git rev-parse --show-toplevel` resolves to
  `$GITHUB_WORKSPACE` and every central orchestration tool is present. The automation
  checkout is removed from the workspace before the agent starts, so the agent
  sees a single clean repository.
- Initial implementation uses a trusted-created branch at the authorised base,
  removes all local Git remotes, and launches OpenCode in a bubblewrap
  mount/PID namespace with the target Git metadata mounted read-only. The
  trusted workflow captures file changes after the agent exits, including
  interrupted checkpoints. A missing or unusable sandbox fails closed.
  This is a Git-state integrity boundary, not a complete hostile-code or
  network sandbox: public GitHub network reads are not blocked, and the
  implementation runner remains untrusted. A conflict is prepared in the
  tokenless agent snapshot; the trusted publisher turns its validated resolved
  tree into a normal merge commit preserving the original PR history.
- Only numbered binary `format-patch` files, bounded text metadata, and a
  checksum manifest cross the implementation boundary. No repository or Git
  directory is uploaded.
- A failed or timed-out agent may leave a dirty tree. The trusted checkpoint
  step creates a local commit and exports it through the same restricted
  artifact path. It has no publication credential. A checkpoint is never
  trusted because it was committed; fresh-runner validation applies every
  protected-path, mode, integrity, and pinned-base check before publication.
  An incomplete initial implementation is preserved on a separate checkpoint
  branch and never updates the draft PR branch. Only a completed implementation
  does, after which a later independent-review handover may use the separate
  trusted merge gate after caller opt-in.
- Validation uses a fresh pinned target checkout and trusted central script.
  It disables hooks and credential helpers before applying patches, performs
  text and resulting-tree checks, and regenerates the validated artifact.
- `.github/`, `.githooks/`, `.gitmodules`, Git-internal paths, the legacy
  `scripts/opencode-ai-task/` path and the shared `scripts/delivery-report/`
  path are protected. Symlinks, submodules, path
  traversal, malformed patches, unexpected merge commits in the patch series,
  and metadata mismatches fail closed. A separate trusted publication step
  creates the validated conflict-resolution merge commit.
- Publication holds narrowly scoped `contents: write`, `issues: write`, and
  `pull-requests: write` permissions. It revalidates before authentication and
  supplies its token through `GIT_ASKPASS`. Revision mode requires App
  credentials and uses a non-force push after proving the new head
  descends from the pinned head; a concurrent update therefore fails instead
  of being overwritten. Initial mode creates or reuses one early draft PR; a
  completed implementation updates it, while an incomplete checkpoint is
  pushed only to its separate checkpoint branch. It
  preserves the validated branch after an uncertain PR-create response. It
  reconciles an already-created PR before reporting failure; it never deletes
  a branch merely because an API response failed.
  A preflight in the authorise stage checks the repository's Actions workflow
  permissions and fails closed before implementation when they would reject
  publication; when the API is unverifiable, it warns instead so manual
  verification instructions are shown without inventing access.
- Diagnostics contain only a redacted log tail and filename/status lists. A
  failed redaction prevents upload.
- Failure notification has issue-write permission only and is best-effort, so
  notification errors cannot conceal the original failure.
- Native per-PR concurrency uses `queue: max` with cancellation disabled.
  GitHub's default single pending slot is not a durable feedback queue. A
  comment-ID marker prevents duplicate implementation and records accepted,
  completed, failed, or rejected status. Failed requests can be retried
  explicitly; completed requests cannot be replayed.

Manual revision comments must have matching creation/update timestamps. Their
body digest is pinned at authorisation and rechecked before execution and push.
Review freshness includes owner requirements and amendments, not changing bot
status messages or third-party discussion. A completed historical review handoff
does not suppress an independent review of a newer head or base.
Acceptance history is an immutable trusted PR comment, bound to the reviewed
snapshot, authorised requirements digest and central workflow SHA. The
credential-free reviewer reads prior assessments as untrusted context; only
the fresh trusted publisher can accept a changed assessment after an explicit
reason or reuse a passing assessment when the complete Git tree and PR diff
file blobs are identical. A new exact-head CI pass is still mandatory. A
malformed or edited history record cannot authorise a review skip.

Draft state marks agent ownership; the bounded review final job marks a
verified PR ready using a scoped App token. An owner conversion back to draft
is read from the PR timeline and blocks
automatic handover and the current direct merge until the owner marks it
ready again. The final timeline read and ready transition are separate API
operations, so a simultaneous owner conversion still needs reconciliation.
The passing review claim records the exact snapshot, context digest, and caller merge opt-in atomically with
the verdict. The scheduled recovery job may retry handover from that claim
or an immutable trusted pending record, after
revalidating the exact head/base, passing review claim, claimed issue contract,
owner PR discussion digest and required checks under the per-PR queue.
Review preparation confirms work
is needed before changing a ready PR to draft. Initial publication, automatic
revision and conflict remediation cannot publish a ready PR. The task, handover
and branch-sync jobs share a per-repository/per-PR queue. Branch synchronization
rechecks open, same-repository AI provenance, including drafts, under that queue and uses
GitHub's native update-branch operation with the expected head. Only a
confirmed dirty mergeability state for the live base dispatches conflict
remediation. After a native update rejection with stale dirty metadata, a
bounded exact-SHA Git merge-tree probe in an isolated bare repository can
independently confirm conflict. It fetches using the caller token with Contents read
scope, never checks out or executes consumer files, and exposes no App
publication credential to Git. Only the transport subprocess receives the
caller token; the merge calculation has neither token. Uncertain probes do not dispatch. The exact
App-authored conflict marker and authoritative live target ref are checked
again by the remediation gate before agent work or draft transition. The App-authored update wakes the
consumer's CI and review obligations, while branch protection and human
protection and exact-head consumer checks remain authoritative.
Only a recorded caller opt-in permits recovered automatic merge. It uses the
same fresh-runner native merge gate, protection checks and separate merge
queue. A trusted pre-merge attempt marker prevents replay after an ambiguous
merge result.
Conflict remediation retry dispatches preserve the original authorised
head/base; a changed snapshot fails its gate before target pinning or agent
execution. Conflict recovery keeps a bounded episode record separate from CI
remediation: each lifecycle has its own sticky record, so a CI escalation
cannot suppress or overwrite a conflict episode and the reverse also holds. A
conflict episode is identified by a digest of the exact conflicted paths'
merged content, with conflict-marker commit labels removed: unrelated target
churn and identical conflict content do not spend another attempt, while a
materially changed conflict starts a new bounded episode. Dispatch reservations
are deduplicated by that identity and bounded per conflict and per head. When a
handoff pauses, the PR delivery status records the specific reason and owner
action instead of a generic waiting state. Historical checkpoint markers
do not permanently suppress review after a trusted completion status.

Automatic review discovery runs from the trusted default branch after CI
workflow completion or a base push, with cron as a supplement. Completion
payloads are wake-up signals: no preceding workflow code, caches, or artifacts
are executed. Live PR provenance, active owner issue, exact head/base and all
configured checks are verified before reserving and dispatching. The controller
has no App/model secrets or contents-write permission. It observes the durable
per-episode attempt budget, the scope-wide safety cap and the cached-escalation
revalidation; incomplete read-only workers can retry before any revision
handoff, and an accepted verdict closes its episode. It never replays an
ambiguous revision publication. The default public-repository
`pull_request_target` event policy remains intact.

A remediation source run ID is diagnostic, never authority to rerun CI. The
trusted notifier discovers the actual failed first-attempt workflow run on the
authorised PR's exact head and branch, verifies its repository and PR/base
association, and reserves it once before retrying only failed jobs. Successful
wake-up events cannot redirect that retry, and a source event need not itself
have failed to recover an independently verified CI failure.

## Central versus project policy

Projects control their code, `AGENTS.md`, issue specifications, and QA
workflows, including their optional environment setup, dependency caches, and
build commands. They do not control protected-path validation, authorisation,
credential isolation, model allowlisting, artifact validation, publication, or
central version verification. Changes to those boundaries require review in
this repository and a reviewed central-main release or immutable caller pin.

Report suspected vulnerabilities privately to the repository owner. Do not
exercise a live exploit against production repositories or credentials.


### Optional Graphify agent context

Graphify is disabled unless a consumer explicitly opts in. The pinned CLI is installed before the model-secret step. Extraction runs with a cleared environment, isolated process/network namespaces and a read-only checkout; generated data and the CLI remain in runner scratch space, read-only to the coding agent. No Graphify hook or plugin is installed; no graph is published with implementation artifacts. Queries use bounded output and a cleared environment, and graph data is advisory and untrusted. A failed build or changed checkout cannot silently reuse the previous graph. Query-count telemetry is advisory and does not authorise any operation. Existing validation, publication and independent review controls are unchanged.
