# Test ownership and traceability

Central owns orchestration contracts; consumers own application validation.
This map records where each assertion lives after the architecture programme
and why no coverage is lost. `docs/testing-strategy.md` keeps the per-suite
inventory; this document covers cross-repository moves.

## Ownership rule

A test belongs with the mechanism it verifies. A consumer test may assert that
it wires a Central interface correctly (permissions, inputs, triggers, local
toolchain), but the generic behaviour is tested in Central.

## Traceability

| Assertion | Owner after the programme | Disposition | Evidence |
| --- | --- | --- | --- |
| CI remediation routing (PR resolution, provenance, exact head, quiesce, classification, dispatch, pagination, API errors, dry run, manual recovery) | Central | **Moved** from Rudiment in #124 | `scripts/ci-remediation/test-router.sh` (47 assertions) |
| Validation eligibility predicate (full metadata truth table) | Central | **Moved/consolidated** from an untested inline expression in #123 | `tests/test_validation_eligibility.py` |
| Merge gate rejects skipped/duplicate check runs | Central | **Extended** in #123 | `tests/test_adversarial_review_chain.py` |
| Caller/interface compatibility: inputs, permissions, secrets, outputs, protected refs | Central | **Extended** in #127 | `scripts/check-caller-compatibility.py`, `tests/test_caller_compatibility.py` |
| Consumer configuration agreement and ruleset divergence | Central tool, consumer values | **New** in #125 | `scripts/consumer-config/check.py`, `tests/test_consumer_config.py` |
| Preview artifact validation, target scoping, stale/closed refusal, idempotent cleanup | Central mechanism, consumer artifact contract | **Moved** from Rudiment in #126 | `scripts/preview-publication/`, `tests/test_preview_publication.py` |
| Rudiment caller wiring: Central workflow references, inputs, read/write boundaries, native triggers, concurrency, green-close/reconcile | Rudiment | **Retained** (integration only) | `Rudiment/scripts/test-ai-task-environment.sh` |
| Required check names, browser scope, application build/test/perf/e2e/a11y | Rudiment | **Retained** | Rudiment QA and Playwright suites |
| Rust/WASM toolchain, setup action, preview build | Rudiment | **Retained** | Rudiment workflows and tests |
| Graphify opt-in context | Central | **Retained** | `test-graphify-context.sh` |
| Agentic Workflow experiments | Central archive | **Relocated/retired** in #128 | `experiments/agentic-workflows/` |
| Delivery reporting state machine | Central | **Retained** | `tests/test_delivery_report.py`, `test-delivery-status.sh` |

No consumer-specific application assertion was moved into Central and no
generic policy assertion remains only in a consumer. The Graphify experiment is
the only opt-in central capability with no production consumer caller.

## Removed as proven duplicates

- `Rudiment/scripts/test-ai-ci-remediation-router.sh`: the router moved to
  Central, so keeping a second extracted-script harness would have tested the
  same policy twice. Its scenarios were ported, with the additions listed above.

## Measured runtime

Measured on 12 December 2026 on the development host (wall clock, warm):

| Suite | Runtime |
| --- | --- |
| Central Python suite (258 tests) | 5.9 s |
| Central CI remediation router suite (47 assertions) | 2.0 s |
| Rudiment automation suite (41 checks after the move) | 0.8 s |

The Rudiment automation suite no longer runs the 47 router assertions; they run
in Central's PR checks on the same mechanisms. Hosted runner cost therefore
moves from every Rudiment PR to Central changes that touch the router.

## Hosted integration consumer

`examples/integration-consumer/` provides a minimal Python consumer with
seconds-long validation and the shared eligibility gate. Creating the hosted
repository, installing the App and setting its secrets are owner actions
documented in that README; no hosted lifecycle evidence is claimed until those
actions exist.
