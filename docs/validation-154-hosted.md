# Hosted validation report for #154

Candidate: PR #155, tested revision `7478dfa56727b1142971f2ba45b2a167cb9fe22d`
(the revision pinned by the integration consumer). The eligibility paths below
are byte-identical at the current candidate head after merging `main`; verify
with:

```sh
git diff 7478dfa HEAD -- .github/workflows/validation-eligibility.yml \
  scripts/validation-eligibility examples/integration-consumer \
  tests/test_validation_eligibility.py tests/test_consumer_config.py \
  scripts/consumer-config docs/validation-eligibility.md
```

## Hosted positive lifecycle

Consumer: [r0w4n/central-integration](https://github.com/r0w4n/central-integration),
PR [#4](https://github.com/r0w4n/central-integration/pull/4), branch
`ai/issue-2`, base `21a9a20ff578e0a3a9029943d90502bd42922db2`.

| Step | Evidence |
| --- | --- |
| App-authored draft PR | Author `app/central-ai-publisher`; ready-for-review actor `central-ai-publisher[bot]` at 2026-12-13T10:59:54Z |
| Implementation head | `803132dd85167d68eb7b30bc7209a200e605b56f` |
| Primary synchronize QA | run [49100923373](https://github.com/r0w4n/central-integration/actions/runs/49100923373), suite `132739065042`, eligibility check `151038614290`, `Integration tests` check `151038664960` |
| Primary synchronize secondary | run [49100923375](https://github.com/r0w4n/central-integration/actions/runs/49100923375), suite `132739065049`, eligibility check `151038614303`, `Secondary integration tests` check `151038672641` |
| Primary markers | `validation-eligibility / eligibility evidence v1 pr=4 base=21a9a20ff578e0a3a9029943d90502bd42922db2 event=synchronize` |
| Primary test execution | The real `python -m unittest discover -s tests -v` step ran in both synchronize runs (5 tests) |
| Independent review | Round 1 `changes_required` at `c6580165` (committed `__pycache__`); revision `803132dd`; round 2 pass |
| Promotion QA | run [49101250842](https://github.com/r0w4n/central-integration/actions/runs/49101250842), suite `132739956864`, eligibility `151039679066`, `Integration tests` check `151039729582` |
| Promotion secondary | run [49101250820](https://github.com/r0w4n/central-integration/actions/runs/49101250820), suite `132739956819`, eligibility `151039678943`, `Secondary integration tests` check `151039729460` |
| Promotion markers | `... pr=4 base=21a9a20ff578e0a3a9029943d90502bd42922db2 event=ready_for_review` |
| Promotion decision | Both logs: `Deferring validation: exact head and base already validated by every required check` |
| No redundant execution | Step-level: `Reuse exact-head validation` success; checkout, setup and the unittest step all `skipped` in both runs |
| Concurrent promotion | The two promotion runs overlapped. Each saw the sibling `ready_for_review` marker and pending required check and still reused the primary evidence |
| Native protection | Ruleset `29408682` requires `Integration tests` and `Secondary integration tests` with strict up-to-date policy; head and base did not change across promotion |

The `central-ai/merge-eligibility` status is a failure by design in this
fixture: auto-merge is disabled, so the gate reports "Human acceptance or
explicit auto-merge opt-in required" and the trusted squash-merge job is
skipped. Engineering review reported success. `central-ai/merge-eligibility`
is not evidence of promotion failure.

## Hosted negative lifecycle

Scratch PRs were used and closed without merging.

| Scenario | Evidence | Outcome |
| --- | --- | --- |
| Human promotion of a green draft | PR [#5](https://github.com/r0w4n/central-integration/pull/5) (closed), head `b5f5fe537040c5b8ba43bd1decec288be92eac6a`, promotion runs `49101722140`/`49101722084` | `Running validation: not a verified automation promotion`; real tests executed in both |
| Empty promotion | PR [#6](https://github.com/r0w4n/central-integration/pull/6) (closed), head `478f1bcbb460d1078a62fa277da4839cdb3b650a`, promotion runs `49101850053`/`49101849998` | `Refusing promotion: promotion of an empty implementation`; required jobs failed, eligibility jobs succeeded |

The remaining negative cases cannot be staged as a native App promotion
without impersonating the publishing App or fabricating check evidence. They
were exercised with the real `decide.py` against the real hosted check-run data
of PR #4 at `803132dd`, mutating one dimension per case. 14/14 behaved as
required:

- baseline unchanged snapshot: reuse (`false`);
- changed head, changed base value, live base moved: run validation;
- primary required check failure, cancellation, skip: run validation;
- sibling promotion required check failure, missing required check: run validation;
- primary marker missing, ambiguous marker events in one suite, marker bound to
  another run: run validation;
- concurrent promotion sibling pending: reuse (`false`);
- same-named check from an unmarked run: run validation.

This harness is supplementary: its event metadata is synthetic even though the
check rows and API responses are real hosted data.

## Local validation at the merged candidate

- `python3 -m unittest discover -s tests -p 'test_*.py'`: 296 tests, OK.
- Shell suites pass except four that require Linux-only facilities absent on
  this macOS host: `test-checkpoint.sh` and `test-graphify-context.sh` (GNU
  `timeout`), `test-diagnostic-guard.sh` (`flock`), `test-snapshot-agent.sh`
  (snapshot sandbox). These are environment limitations, not observed code
  failures; the Ubuntu CI suite remains authoritative.
- `actionlint` (documented exclusions), workflow-queue check, caller
  compatibility check, `bash -n` and `git diff --check`: pass.

## Consumer compatibility

Rudiment PR [#368](https://github.com/r0w4n/Rudiment/pull/368) at
`21a7615475b6f9f2a0a8c3ed009678fec348868b`: Central's consumer-config checker
reports `Consumer configuration OK for 11 workflow file(s)`, with
`required_checks` via `vars.AI_REQUIRED_CHECKS` matching native protection.

## Outstanding risks and limitations

- Hosted reuse was proven for the tested revision. Later candidate commits are
  documentation-only for the eligibility decision paths, as shown by the diff
  command above.
- The negative harness is not a native App promotion for the adversarial
  states; those states are prevented by the trusted automation itself.
- The fixture has auto-merge disabled, so end-to-end merge was not exercised
  and remains a consumer policy decision.
- The `ai-task` label trigger standardisation is tracked separately in
  [issue #158](https://github.com/r0w4n/central-ai-workflow/issues/158) to keep
  this change independently reviewable.

## Merge-readiness assessment

The unchanged-snapshot promotion reuse required by #154 was observed natively
with both required checks green, real test steps skipped, full marker/suite
association, and concurrent promotion workflows. Negative behaviour is
conservative in native and supplementary evidence. The change is ready for
independent review; central merge still requires explicit human approval.
