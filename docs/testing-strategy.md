# Testing strategy and check inventory

Central owns orchestration contracts. Consumers own application build, browser,
preview and deployment checks. This inventory records what each central check
proves, where it runs, whether it gates a merge, and its disposition after the
reliability programme.

## GitHub pull-request checks

| Check | Workflow | Merge-gating | What it proves | Disposition |
| --- | --- | --- | --- | --- |
| `review-policy` | `adversarial-review-tests.yml` | **Required** by the central ruleset | The Python contract/regression suite plus the feedback-classifier smoke checks | Retain |
| `OpenCode AI task security regression tests` | `opencode-ai-task-tests.yml` | **Required** by the central ruleset | Pinned actionlint with documented exclusions, queue-policy validation, shell syntax and 35 shell regression suites on Ubuntu | Retain |

Both required checks are consumer-neutral: they run only central code and
fixtures. No browser, Playwright, preview or application build runs in Central.
The four shell suites that fail on a macOS developer host (`test-checkpoint`,
`test-diagnostic-guard`, `test-graphify-context`, `test-snapshot-agent`) depend
on Linux tools or sandbox setup (`flock`, `timeout`, `bwrap`) and pass on the
Ubuntu runner; they are host limitations, not flakes.

## Python suite

| File | Contract covered | Disposition |
| --- | --- | --- |
| `test_adversarial_review.py` | Reviewer schema, prompt and read-only boundary, repair, publication, stale evidence | Retain |
| `test_adversarial_review_chain.py` | Bounded review DAG, revision handoff, manual acceptance, merge separation | Retain |
| `test_adversarial_review_merge.py` | Trusted merge gate, policy declines, protection, issue closure | Retain |
| `test_adversarial_review_recovery.py` | Durable recovery budget, episode closure by an accepted verdict, scope safety cap, failure classes, ownership markers, terminal outcomes | Retain |
| `test_adversarial_review_stream.py` | Reviewer event-stream parsing and failure handling | Retain |
| `test_assessments.py` | Acceptance history, frozen requirements, exact/base-only reuse, no-progress | Retain |
| `test_branch_lifecycle.py` | Branch sync, draft/ready, handover, conflict reservation, token scoping | Retain |
| `test_loose_base_semantics.py` | One loose-base snapshot contract across review, handover, policy, arming, status and recovery: additive advance, divergence, dirty conflict, policy-version advance, racing base changes and one bounded refresh | Retain |
| `test_delivery_observability.py` | Metric parsing, missing data, per-model review validity | Retain |
| `test_issue_contract.py` | Claim-time issue freezing and downstream binding | Retain |
| `test_native_status.py` | Advisory engineering/delivery statuses, never GitHub merge readiness | Retain |
| `test_reconcile_status.py` | Stale worker status reconciliation | Retain |
| `test_review_event_recovery.py` | Real controller loop under fault injection (lost POST, failed worker, duplicates, base/head changes) | Retain |
| `test_validation_eligibility.py` | Shared validation-eligibility metadata truth table, completed-push safety, promotion evidence (exact head/base, marker/suite/run association, concurrent siblings, fail-closed negatives), marker-template contract and YAML wiring boundary | Retain |
| `test_consumer_config.py` | Consumer configuration ownership: agreement across callers, variable fallbacks, malformed values and native ruleset divergence | Retain |
| `test_caller_compatibility.py` | Caller interface compatibility: inputs, secrets, outputs, protected refs, effective permissions and nested consumer routers | Retain |
| `test_consumer_footprint.py` | Read-only consumer inventory: thin callers, local routing, permission unions, version drift and the movable-wiring gate | Retain |
| `test_preview_publication.py` | Preview artifact validation (symlinks, Git metadata, bounds, required/forbidden paths), target allowlisting, exact-head/closed refusal, comment ownership, idempotent cleanup and workflow wiring | Retain |
| `test_workflow_queues.py` | Concurrency queue enum and cancellation constraints | Retain |

## Shell suites (34 files)

They cover the same trusted boundaries at the process level:

- **Authorisation and provenance:** `test-authorise`, `test-callers`,
  `test-revision`, `test-dependabot-*`, `test-remediation-*`.
- **Secure publication:** `test-publish-safety`, `test-publication-recovery`,
  `test-revision-publish`, `test-export-changes`, `test-validate-changes`,
  `test-verify-trusted-checkout`, `test-trusted-version`.
- **Workspace, checkpoint and conflict:** `test-conflict-handoff`,
  `test-checkpoint`, `test-snapshot-agent`, `test-implementation-gate`.
- **Diagnostics and redaction:** `test-diagnostic-guard`, `test-redact`,
  `test-feedback-classify`, `test-notify-failure`.
- **Model, setup and Graphify:** `test-model-selection`, `test-consumer-setup-actions`,
  `test-repository-independence`, `test-workflow`, `test-ci-retry`,
  `test-graphify-context`.
- **Delivery reporting:** `tests/test_delivery_report.py` and
  `test-delivery-status` cover the sticky status state machine, stale and
  concurrent merges, authoritative run reconciliation, API failure isolation
  and the stable shell interface.
- **CI remediation routing:** `scripts/ci-remediation/test-router.sh` runs the
  production router against a deterministic API stub for authorisation, forks,
  humans, stale heads, mixed/pending checks, pagination, API failures,
  cancellation, dry run, manual recovery and the bounded quiesce wait.

Disposition: retain. The real-world Rudiment PR #44 comment remains an explicit
historical regression fixture in `test-feedback-classify` and `test-revision`.
Generic repository names in other fixtures were neutralised so no central test
implies Rudiment-specific behaviour. Graphify remains an opt-in central test
suite; no consumer caller is required for it.

## Cross-repository ownership

| Check | Owner | Disposition |
| --- | --- | --- |
| Application unit/integration tests, browser and accessibility checks, preview builds | Consumer (Rudiment) | Kept in the consumer; never moved into Central |
| Consumer caller permissions, event wiring and required-check names | Consumer | Documented central interface; updated in coordinated consumer PRs |
| Reusable workflow contracts, trusted publication, review/recovery policy, merge gate | Central | Covered here |
| Graphify opt-in | Central capability, consumer chooses | Off by default; consumer caller removed until a matched A/B shows benefit |
| Hosted conflict recovery and live event delivery | Central + consumer environment | Not reproducible on an isolated environment in this workspace; tracked by #61 and REVIEW-RECOVERY.md |

## Portability

`test-repository-independence` and the workflow contract tests reject
consumer-specific production logic. Examples are syntax-checked by actionlint.
A minimal non-browser consumer is represented by the generic examples and the
Rudiment callers, which pass no browser or application test command to Central.

## Measured cost

Recent central PR runs: `review-policy` about 8-10 seconds and the security
regression job about 35-65 seconds on Ubuntu. The number of required checks and
workflow files is unchanged by the reliability programme. Runtime is dominated
by checkout, actionlint installation and the shell suites, not by duplicated
application QA.

## Hosted gaps

- Conflict recovery has deterministic coverage but no hosted end-to-end run
  (#61).
- Live GitHub event delivery, App permissions and branch-protection behaviour
  are validated in a consumer, not by local tests.
- Per-model review validity has a measurement mechanism, but hosted samples are
  still required before claiming an incomplete-rate improvement.
