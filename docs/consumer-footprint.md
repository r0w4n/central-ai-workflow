# Consumer footprint audit

Central owns delivery logic. A consumer repository should contain thin callers:
native event and schedule triggers, the static permissions GitHub requires, the
project-specific inputs and secrets, and its own application CI. Routing,
classification, retries, recovery, state transitions and permission unions
belong in the Central reusable workflows.

This audit records what is actually resident in the two active consumers and
separates what GitHub forces them to keep from what can move back to Central.
It is evidence for a reduction, not a claim that every reduction is already
implemented. The accepted #522 architecture decisions (2026-12-24) are recorded
under [Accepted decisions](#accepted-decisions-522); consumer migrations that
remain are tracked separately under
[Outstanding consumer migrations](#outstanding-consumer-migrations-separate-release-work).

## Classification

| Class | Meaning |
| --- | --- |
| **Unavoidable** | GitHub requires the file, trigger, permission declaration or project value in the consumer. |
| **Thin** | A job that only delegates to a Central reusable workflow; keep it small. |
| **Movable** | Consumer-resident routing, recovery, handover or permission repair that a Central reusable workflow can own. |
| **Consumer CI** | Application build, test, preview and required-check publication owned by the consumer. |

A caller permission block is unavoidable even when it merely mirrors a Central
interface: GitHub validates the caller's grant statically for every called
workflow, including nested calls and skipped jobs. The reduction is to remove
extra consumer jobs, not to hide the permission declaration.

## Method and reproducibility

The snapshot was read on 2026-12-22 from the default branches, without checking
out or changing either repository:

- `r0w4n/Rudiment` at `0b8885716cdadbe3a2c4f7cb82a7c6f91a523698`
- `r0w4n/drum-converter` at `7f53849a60092480f198cf570f76950f53fda35c`

The inventory is reproducible from a consumer checkout with the read-only tool:

```sh
python3 scripts/consumer-config/footprint.py --central-only \
  /path/to/consumer/.github/workflows
python3 scripts/consumer-config/footprint.py --json --central-only \
  /path/to/consumer/.github/workflows
```

`--central-only` excludes ordinary workflow files that never call Central.
`--json` emits the machine-readable inventory. `--fail-on-movable` exits
non-zero when local reusable routing is present, for a consumer that wants to
reject new fat wiring in its own CI. The tool never writes, dispatches or calls
the network.

Line count is every line in the file, including comments and blank lines; it is
a footprint measure, not a logic measure. Permissions are each job's effective grant (a job-level block overrides the
workflow-level one), merged across jobs by the tool.

## Snapshot

| Repository | Workflow files | All workflow lines | Central-calling files | Lines in those files | Central calls | Local calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `r0w4n/Rudiment` | 16 | 1445 | 14 | 1310 | 19 | 1 |
| `r0w4n/drum-converter` | 11 | 673 | 9 | 503 | 11 | 0 |
| **Total** | **27** | **2118** | **23** | **1813** | **30** | **1** |

Every Central reference in both repositories currently follows `@main`; there
is no mixed-release drift in this snapshot. The single local call is Rudiment's
`ai-ci-remediation.yml` -> `ai-review-reconciliation.yml`, the router involved
in Rudiment #492.

## Rudiment inventory

| File | Lines | Jobs | Central | Local | Permissions (union) | Class |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| `adversarial-review.yml` | 65 | 2 | 2 | 0 | actions:w, checks:r, contents:w, issues:w, pull-requests:w, statuses:w | thin |
| `ai-branch-sync.yml` | 33 | 1 | 1 | 0 | actions:w, contents:r, issues:r, pull-requests:w | thin |
| `ai-ci-remediation.yml` | 119 | 3 | 2 | 1 | actions:w, checks:r, contents:w, issues:w, pull-requests:w, statuses:w | local routing |
| `ai-policy.yml` | 62 | 1 | 1 | 0 | actions:w, contents:r, issues:r, pull-requests:r, statuses:w | thin |
| `ai-pr-preview.yml` | 139 | 4 | 3 | 0 | checks:r, contents:r, pull-requests:w | caller + CI |
| `ai-review-reconciliation.yml` | 75 | 2 | 2 | 0 | actions:w, checks:r, contents:r, issues:w, pull-requests:w, statuses:w | thin |
| `codeql.yml` | 69 | 2 | 1 | 0 | checks:r, contents:r, security-events:w | caller + CI |
| `delivery-watchdog-observer.yml` | 30 | 1 | 1 | 0 | actions:r, contents:r, issues:w, pull-requests:r, statuses:r | thin |
| `delivery-watchdog-recovery.yml` | 39 | 1 | 1 | 0 | actions:w, checks:r, contents:r, issues:w, pull-requests:r | thin |
| `delivery-watchdog.yml` | 28 | 1 | 1 | 0 | actions:r, contents:r, issues:r, pull-requests:r | thin |
| `opencode-ai-task.yml` | 131 | 1 | 1 | 0 | actions:w, checks:r, contents:w, issues:w, pull-requests:w | thin |
| `performance.yml` | 86 | 3 | 1 | 0 | checks:r, contents:r | caller + CI |
| `project-intelligence.yml` | 36 | 1 | 1 | 0 | contents:r, issues:w, pull-requests:r | thin |
| `quality.yml` | 398 | 6 | 1 | 0 | checks:r, contents:r | caller + CI |

`r` is read and `w` is write.

## drum-converter inventory

| File | Lines | Jobs | Central | Local | Permissions (union) | Class |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| `adversarial-review.yml` | 66 | 2 | 2 | 0 | actions:w, checks:r, contents:w, issues:w, pull-requests:w, statuses:w | thin |
| `ai-policy.yml` | 56 | 1 | 1 | 0 | actions:w, contents:r, issues:r, pull-requests:r, statuses:w | thin |
| `ci-remediation.yml` | 50 | 1 | 1 | 0 | actions:w, checks:r, contents:r, issues:r, pull-requests:r | thin |
| `delivery-watchdog-observer.yml` | 26 | 1 | 1 | 0 | actions:r, contents:r, issues:w | thin |
| `delivery-watchdog-recovery.yml` | 38 | 1 | 1 | 0 | actions:w, checks:r, contents:r, issues:w, pull-requests:r | thin |
| `delivery-watchdog.yml` | 28 | 1 | 1 | 0 | actions:r, contents:r, issues:r, pull-requests:r | thin |
| `opencode-ai-task.yml` | 126 | 1 | 1 | 0 | actions:w, checks:r, contents:w, issues:w, pull-requests:w | thin |
| `reconcile-review.yml` | 80 | 2 | 2 | 0 | actions:w, checks:r, contents:r, issues:w, pull-requests:w, statuses:w | thin |
| `sync-ready-prs.yml` | 33 | 1 | 1 | 0 | actions:w, contents:r, issues:r, pull-requests:w | thin |

## Triggers, call targets and check identities

The inventory records structure; this table records what each file actually
routes. A "check identity" is the caller job name, because that is the status
context GitHub publishes for a reusable-workflow job. Application CI contexts
listed here are consumer-owned; the required set itself lives in the consumer's
branch protection, not in Central.

### Rudiment (`0b88857`)

| File | Trigger(s) | Jobs (check identities) | Central call (job -> workflow@ref) |
| --- | --- | --- | --- |
| `adversarial-review.yml` | issue_comment, workflow_dispatch | chain, advisory | chain -> bounded-review.yml@main; advisory -> adversarial-review.yml@main |
| `ai-branch-sync.yml` | push, schedule, workflow_dispatch, workflow_run | sync | sync -> sync-ready-prs.yml@main |
| `ai-ci-remediation.yml` | workflow_dispatch, workflow_run | evaluate, close_green_episode, reconcile_after_remediation | evaluate -> ci-remediation.yml@main; close_green_episode -> opencode-ai-task.yml@main |
| `ai-policy.yml` | issue_comment, issues, push, workflow_dispatch, workflow_run | policy | policy -> ai-policy.yml@main |
| `ai-pr-preview.yml` | pull_request | validation-eligibility, build, publish, cleanup | validation-eligibility -> validation-eligibility.yml@main; publish/cleanup -> pr-preview.yml@main |
| `ai-review-reconciliation.yml` | push, schedule, workflow_call, workflow_dispatch, workflow_run | reconcile, recover | reconcile -> reconcile-review.yml@main; recover -> delivery-watchdog-recovery.yml@main |
| `codeql.yml` | pull_request, push, schedule | validation-eligibility, analyze | validation-eligibility -> validation-eligibility.yml@main |
| `delivery-watchdog-observer.yml` | schedule, workflow_dispatch | observe | observe -> delivery-watchdog-observer.yml@main |
| `delivery-watchdog-recovery.yml` | workflow_dispatch | recover | recover -> delivery-watchdog-recovery.yml@main |
| `delivery-watchdog.yml` | schedule, workflow_dispatch | audit | audit -> delivery-watchdog.yml@main |
| `opencode-ai-task.yml` | issue_comment, issues, workflow_dispatch | ai-task | ai-task -> opencode-ai-task.yml@main |
| `performance.yml` | pull_request, schedule, workflow_dispatch | validation-eligibility, fast, extended | validation-eligibility -> validation-eligibility.yml@main |
| `project-intelligence.yml` | issues, schedule | intelligence | intelligence -> project-intelligence.yml@main |
| `quality.yml` | pull_request, schedule, workflow_dispatch | validation-eligibility, build, code-and-unit, browser, accessibility, browser-and-accessibility | validation-eligibility -> validation-eligibility.yml@main |

### drum-converter (`7f53849`)

| File | Trigger(s) | Jobs (check identities) | Central call (job -> workflow@ref) |
| --- | --- | --- | --- |
| `adversarial-review.yml` | issue_comment, workflow_dispatch | chain, advisory | chain -> bounded-review.yml@main; advisory -> adversarial-review.yml@main |
| `ai-policy.yml` | issue_comment, issues, push, workflow_dispatch, workflow_run | policy | policy -> ai-policy.yml@main |
| `ci-remediation.yml` | workflow_dispatch, workflow_run | route | route -> ci-remediation.yml@main |
| `delivery-watchdog-observer.yml` | schedule, workflow_dispatch | observe | observe -> delivery-watchdog-observer.yml@main |
| `delivery-watchdog-recovery.yml` | workflow_dispatch | recover | recover -> delivery-watchdog-recovery.yml@main |
| `delivery-watchdog.yml` | schedule, workflow_dispatch | audit | audit -> delivery-watchdog.yml@main |
| `opencode-ai-task.yml` | issue_comment, issues, workflow_dispatch | ai-task | ai-task -> opencode-ai-task.yml@main |
| `reconcile-review.yml` | push, schedule, workflow_dispatch, workflow_run | reconcile, recover | reconcile -> reconcile-review.yml@main; recover -> delivery-watchdog-recovery.yml@main |
| `sync-ready-prs.yml` | push, schedule, workflow_dispatch, workflow_run | synchronize | synchronize -> sync-ready-prs.yml@main |

## What is unavoidable

- **Triggers.** Each caller owns its native `on:` events and schedules. Central
  cannot receive a consumer's `workflow_run`, `push`, `schedule` or
  `issue_comment` event without a consumer file.
- **Static permissions.** The caller job must grant at least the maximum any
  reachable Central job requests. That is a GitHub platform rule, not logic
  Central can remove.
- **Project values.** Required-check names, route filenames, the automation App
  login, preview artifact contracts (Rudiment `ai-pr-preview.yml`), QA
  registration paths and the local setup action are consumer-specific.
- **Consumer CI.** `quality.yml`, `codeql.yml`, `performance.yml`, the preview
  build and drum-converter's `ci.yml` are application work. Central must not
  learn their toolchains.
- **Secrets.** The caller passes the model and App credentials; Central cannot
  read a consumer secret by itself.

## Accepted decisions (#522)

The owner-approved disposition of the three #522 slices is:

| Slice | Disposition | Why |
| --- | --- | --- |
| 1. Rudiment green-episode closure + reconciliation | **Retain** `ai-ci-remediation.yml` as installed | Least privilege, credential isolation and operational continuity take precedence over reducing consumer YAML. |
| 2. Review reconciliation + bounded recovery | **Centralised** in `reconcile-and-recover.yml` (PR #659, `50f4868`); consumer migrations are separate release work | Central owns the sequencing, inputs, defaults, nested permission narrowing and the close-run guard; the caller's permission union is unchanged. |
| 3. Route-name configuration | **Retain explicit** `dispatch_workflow`, `driver_routes`, `watchdog_workflow`, `reconciler_workflow` | Auto-discovery from caller filenames is ambiguous and unreliable; dispatch-payload validation is owned by #623. No opt-in switch is introduced. |

## Disposition of candidate reductions

1. **Rudiment green-episode handover - retained by owner decision.** In
   `ai-ci-remediation.yml`, `close_green_episode` calls the AI task workflow in
   remediation mode and `reconcile_after_remediation` calls the local
   `ai-review-reconciliation.yml`. Moving those jobs into Central's
   `ci-remediation.yml` would require every existing caller to grant
   `contents`/`issues`/`pull-requests`/`statuses` write and pass model plus App
   secrets, or add a forbidden opt-in switch; a new lifecycle orchestrator still
   needs all consumer close and reconciliation values and reaches GitHub's
   four-level reusable nesting limit; and dispatching `workflow_dispatch` from
   `GITHUB_TOKEN` is attributed to the bot, so the actor-gated reconciler skips
   while adding polling races where native `needs:` is deterministic. The
   closure decisions and review logic remain Central-owned; the consumer keeps
   native event/needs wiring, project values and static permission ceilings.
2. **Review reconciliation + bounded recovery - Central implementation landed,
   consumer migrations pending.** Central `reconcile-and-recover.yml` sequences
   `reconcile-review.yml` and `delivery-watchdog-recovery.yml` with exact input
   and default forwarding, nested narrower permissions and the same six-scope
   union the installed two-job routers already granted. Central owns the
   green-episode close guard on its nested `reconcile` job so non-close
   `OpenCode AI task` completions still wake bounded recovery via
   `needs: reconcile` + `if: always()`; the caller job stays unconditional.
   Equivalence and interface coverage lives in
   `tests/test_review_recovery_orchestrator.py`, with
   `examples/reconcile-and-recover.yml` as the migration shape.
3. **Route-name configuration - retained explicit.** `dispatch_workflow`,
   `driver_routes`, `watchdog_workflow` and `reconciler_workflow` are consumer
   literals because caller filenames are not canonical across consumers:
   inferring them by filename is ambiguous when multiple callers share a target,
   and a wrong inference fails closed or routes to the wrong workflow. #623 owns
   dispatch-payload validation; Central keeps the existing explicit inputs
   rather than adding discovery logic or an opt-in switch.
4. **drum-converter handover - retained.** Its `ci-remediation.yml` keeps the
   green-episode handover disabled under the same least-privilege decision; no
   local close job is added.

This audit does not change `.github/` here; the Central orchestrator landed
first, and each consumer migration is a separate coordinated release.

## Not movable / justified

- Rudiment's `ai-pr-preview.yml` application build (139 lines) is large but
  consumer-owned; only the three Central calls and the artifact contract are
  interface.
- The long `opencode-ai-task.yml` callers (131 and 126 lines) are mostly
  declared `workflow_dispatch` inputs that mirror Central's interface plus
  project-specific values. Deleting an input the router dispatches causes HTTP
  422; keep them aligned with Central.
- `ai-policy.yml` event lists are consumer-owned triggers. Central owns the
  publication logic, not the events.
- Per-caller permission blocks stay, even after reductions, because each
  remaining Central call still needs its static grant.
- Rudiment's `ai-ci-remediation.yml` (119 lines, three jobs) is retained by
  owner decision on 2026-12-24. Its `close_green_episode` job calls Central's
  `opencode-ai-task.yml` with the model and App secrets, and its
  `reconcile_after_remediation` job calls the local router via
  `workflow_call` to keep the live event and owner actor context. Consolidating
  those jobs into Central either expands permissions and secrets for unrelated
  callers, adds a forbidden opt-in switch, reaches GitHub's four-level reusable
  nesting limit on hosts that enforce it, or replaces deterministic `needs:`
  with bot-attributed dispatch and polling. Least privilege, credential
  isolation and operational continuity take precedence over the line reduction.
- Explicit route names (`dispatch_workflow`, `driver_routes`,
  `watchdog_workflow`, `reconciler_workflow`) stay in consumer callers because
  installed caller filenames are not canonical across consumers. Central
  validates the dispatch payload (#623) rather than guessing filenames.

## Live compatibility gaps

Running the static checker against the same snapshot found caller grants below
the current Central interface. These are consumer-side startup-failure risks
(GitHub validates statically, even for a skipped job), not Central defects, and
they are not fixed by this audit:

| Repository | Caller job | Gap |
| --- | --- | --- |
| `r0w4n/Rudiment` | `delivery-watchdog-recovery.yml::recover` | `pull-requests: read < write` |
| `r0w4n/drum-converter` | `delivery-watchdog-observer.yml::observe` | `pull-requests: none < read`, `statuses: none < read` |
| `r0w4n/drum-converter` | `delivery-watchdog-recovery.yml::recover` | `pull-requests: read < write` |

Each needs a small consumer PR (or a coordinated Central change), not an opt-in
switch. The Rudiment nested router is currently compatible; that is why the
chain check matters, because the local permission repair can regress silently.

## Reduction contract mapping

Each reduction is now dispositioned against its acceptance contract. Central
code for slice 2 is landed; consumer installation is tracked separately below.
No consumer migration is claimed as delivered here.

| Reduction / criterion | Central-side implementation or decision | Equivalence evidence | Disposition |
| --- | --- | --- | --- |
| Rudiment green-episode handover (slice 1) | Retained `ai-ci-remediation.yml` with documented least-privilege, credential-isolation and `needs:` ordering justification | Owner approval on 2026-12-24; assessment in the external repair-programme ledger outside this repository (`~/central-repair-programme/slices/522-slice1-retention-assessment.md`) | **Accepted retention** - no Central or consumer change; not a defect |
| Review reconciliation + bounded recovery (slice 2) | Central `reconcile-and-recover.yml` (PR #659, `50f4868`) sequencing `reconcile-review.yml` then `delivery-watchdog-recovery.yml` with nested narrower permissions, exact input/default forwarding, close-run guard on the nested `reconcile` job, and `examples/reconcile-and-recover.yml` | `tests/test_review_recovery_orchestrator.py` validates both installed caller shapes, per-job input specs/types/defaults, exact six-scope union, secrets, local refs, guard placement and recovery independence (`needs` + `always()`); independent review APPROVE recorded on PR #659 | **Central implementation delivered**; canary validation, consumer caller migration and live delivery evidence are separate release work |
| Route-name configuration (slice 3) | Retain explicit `dispatch_workflow`, `driver_routes`, `watchdog_workflow`, `reconciler_workflow`; Central validates dispatch payloads under #623 | Assessment in the external repair-programme ledger outside this repository (`~/central-repair-programme/slices/522-slice3-route-config-assessment.md`); `docs/delivery-liveness.md` documents route overrides and loud failure for unroutable mechanisms | **Accepted retention** - no Central interface change or opt-in switch |

A partial grant cannot cover the held migrations: each original criterion stays
mapped to its consumer installation until valid canary and live evidence exist.

## Outstanding consumer migrations (separate release work)

Migrating installed callers to `reconcile-and-recover.yml` is **not** part of
the accepted-architecture close-out; it is tracked as separate coordinated
Central + consumer release work:

| Order | Repository / file | Migration scope |
| --- | --- | --- |
| 1 (canary) | `r0w4n/central-integration` (`README` pin + `ai-review-reconciliation.yml`) | Bump the Central full-SHA pin consistently across cross-repo reusable calls, replace the two-job reconcile + recover sequence with one `reconcile-and-recover.yml` call carrying installed values, and validate hosted workflow-job/rerun-reuse behaviour before any consumer edit. |
| 2 | `r0w4n/Rudiment` `.github/workflows/ai-review-reconciliation.yml` | Replace the two local jobs with one Central orchestrator call carrying the installed `sync_before_review`, `publish_ai_policy_shadow`, `required_checks`, `reconciler_workflow`, `dispatch_workflow` and `driver_routes` values, leaving unset inputs at Central's defaults; keep native triggers, `workflow_call`, App secrets and the unchanged six-scope permission union. |
| 3 | `r0w4n/drum-converter` `.github/workflows/reconcile-review.yml` | Same replacement with its installed values; preserve wakeups for non-close `OpenCode AI task` completions via Central's nested close-run guard, and keep required check identities and permission union unchanged. |

Each migration must be reviewed and tested independently, pass
`scripts/check-caller-compatibility.py --central-root <central-checkout>` against
the Central revision being installed and inventory the modified caller with
`scripts/consumer-config/footprint.py --central-only`, keep application CI and
native events, add no new consumer logic, permissions, secrets or opt-in
switches, and record live delivery/recovery evidence after installation before
its slice is closed.

## Validation

`scripts/check-caller-compatibility.py` validates a caller's inputs, secrets,
outputs, protected ref and effective permissions against every Central reusable
workflow it calls. It now follows the locally resolvable chain: a consumer
router that looks compatible at its own boundary is still rejected when one of
its jobs under-grants the workflow it calls. That is the Rudiment #492 failure
shape, and `tests/test_caller_compatibility.py` keeps a regression fixture for
it.

Run it against a consumer checkout together with the footprint audit:

```sh
python3 scripts/check-caller-compatibility.py --central-root /path/to/central \
  /path/to/consumer/.github/workflows/*.yml
python3 scripts/consumer-config/footprint.py --central-only \
  /path/to/consumer/.github/workflows
```

## Limitations

- The snapshot is a point in time and will drift; rerun the tool rather than
  trusting the line counts.
- The checker reads the Central checkout supplied by `--central-root`, not the
  exact SHA a consumer pinned. Validate a pinned consumer against the matching
  Central revision.
- The inventory classifies structure, not intent. A reviewer still decides
  whether a consumer job is justified.
- The accepted decisions above are architectural dispositions, not installation
  receipts. The Central slice 2 implementation is landed, but the canary and
  consumer migrations remain separate release work; no consumer migration is
  claimed as delivered here.
