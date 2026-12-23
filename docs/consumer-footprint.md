# Consumer footprint audit

Central owns delivery logic. A consumer repository should contain thin callers:
native event and schedule triggers, the static permissions GitHub requires, the
project-specific inputs and secrets, and its own application CI. Routing,
classification, retries, recovery, state transitions and permission unions
belong in the Central reusable workflows.

This audit records what is actually resident in the two active consumers and
separates what GitHub forces them to keep from what can move back to Central.
It is evidence for a reduction, not a claim that every reduction is already
implemented.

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
| `ci-remediation.yml` | 50 | 1 | 1 | 0 | actions:w, checks:r, contents:r, pull-requests:r | thin |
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

## What can move

1. **Rudiment green-episode handover (highest value).** In
   `ai-ci-remediation.yml`, `close_green_episode` calls the AI task workflow in
   remediation mode and `reconcile_after_remediation` calls the local
   `ai-review-reconciliation.yml`. This is two consumer jobs, a local router and
   a hand-maintained permission union. Central's `ci-remediation.yml` already
   owns the green episode; it can close the episode and request reconciliation
   itself. The consumer would keep only its trigger and the `route` job.
2. **Rudiment recovery duplication.** `ai-review-reconciliation.yml` contains a
   `recover` job that calls `delivery-watchdog-recovery.yml` after its
   `reconcile` job. The same recovery obligation can be a Central reconcile
   outcome (`reconcile-and-recover.yml`), removing one consumer job and its
   permission block; `watchdog_workflow` and `reconciler_workflow` stay
   explicit where consumers use non-default names.
3. **Route-name configuration.** `dispatch_workflow`, `driver_routes`,
   `watchdog_workflow` and `reconciler_workflow` are repeated consumer literals.
   Where Central can derive them from the installed caller filenames, do so;
   otherwise keep them explicit rather than adding an opt-in switch.
4. **drum-converter handover.** Its `ci-remediation.yml` is already the minimal
   shape; keep the green-episode handover commented out until Central owns it.
   It is the reference for the reduction above, not a reason to add a local
   close job.

Items 1 and 2 change Central reusable workflows and then consumer callers, so
they need coordinated Central and consumer pull requests. This audit does not
change `.github/` here; the central implementation must land first, then each
consumer removes its local jobs.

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

Each reduction below is a contract, not a delivered change. It needs a
Central implementation and a consumer caller edit released together; this
audit changes neither. No reduction is claimed as delivered.

| Reduction | Central-side implementation | Equivalence fixture | Held because |
| --- | --- | --- | --- |
| Rudiment green-episode handover | `ci-remediation.yml` closes the episode and requests reconciliation itself, removing the consumer's `close_green_episode` and `reconcile_after_remediation` jobs | A fixture caller with only the trigger and `route` job must produce the same episode closure and one reconciliation request | Central reusable workflow change plus consumer `.github/` edit |
| Rudiment recovery duplication | `review-reconciliation` slice implemented as the Central `reconcile-and-recover.yml` reusable (sequencing `reconcile-review.yml` then `delivery-watchdog-recovery.yml` with nested narrower permissions), plus `examples/reconcile-and-recover.yml` | Fixture callers matching both installed consumer shapes validate statically, and the combined workflow forwards every nested input with identical defaults while recovery still runs after reconciliation with `always()` | Central implementation and regression tests landed; canary validation, consumer caller migration and live delivery evidence remain separate authorised installation work |
| Route-name configuration | Central derives route filenames from the installed caller filenames where possible | Fixture with non-default filenames must route without new inputs | Needs a Central interface decision; no opt-in switch allowed |

A partial grant cannot cover these: the original criterion stays mapped to the
held reduction until a valid separate contract exists.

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
- The reduction items are recommendations until the coordinated Central and
  consumer changes exist. No reduction is claimed as delivered here.
