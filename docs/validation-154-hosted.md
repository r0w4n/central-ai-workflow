# Hosted validation report for #154

Candidate: PR #155, tested revision `7478dfa56727b1142971f2ba45b2a167cb9fe22d`
(the revision pinned by the integration consumer). The executed decision
implementation is byte-identical at the current candidate head after merging
`main`; documentation and tests added afterwards do not change what the hosted
runs executed. Verify with:

```sh
git diff 7478dfa HEAD -- .github/workflows/validation-eligibility.yml \
  scripts/validation-eligibility scripts/consumer-config/check.py \
  examples/integration-consumer/.github/workflows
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
| Primary test execution | The real `python -m unittest discover -s tests -v` step ran in both synchronize runs (5 tests at the implementation head: the fixture's 2 plus 3 subtract tests added by the PR) |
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
- A caller's reuse step is gated only by `run_validation`; a stale or partial
  `required_checks` list could skip a job whose own name is absent. Native
  protection comparison by the consumer-config checker is the intended
  control, and callers must include each required job's name.
- The eligibility marker is a name-based convention inside the protected
  workflow boundary, not a cryptographic attestation. Protected-path
  validation of workflow files remains the trust anchor.
- The `ai-task` label trigger standardisation is tracked separately in
  [issue #158](https://github.com/r0w4n/central-ai-workflow/issues/158) to keep
  this change independently reviewable.
- A fresh independent review of the final diff found no P0-P2 defect. Its P3
  items (marker-template contract test, supporting documentation alignment,
  required-check migration note and report reproducibility) were addressed in
  this revision.

## Merge-readiness assessment

The unchanged-snapshot promotion reuse required by #154 was observed natively
with both required checks green, real test steps skipped, full marker/suite
association, and concurrent promotion workflows. Negative behaviour is
conservative in native and supplementary evidence. The change is ready for
independent review; central merge still requires explicit human approval.

## Appendix: negative-case harness

The supplementary matrix was produced by importing the real
`scripts/validation-eligibility/decide.py`, fetching the real check runs of
integration PR #4 at `803132dd` with `gh`, and mutating one dimension per case.
Save the script below as `negative-harness.py` and run it with a Central
checkout path:

```sh
python3 negative-harness.py /path/to/central-ai-workflow
```

<details>
<summary>negative-harness.py</summary>

```python
#!/usr/bin/env python3
"""Exercise decide.py against real hosted check-run data for Central #154."""
import copy
import importlib.util
import json
import subprocess
import sys

CENTRAL = sys.argv[1] if len(sys.argv) > 1 else "."
spec = importlib.util.spec_from_file_location(
    "eligibility", f"{CENTRAL}/scripts/validation-eligibility/decide.py")
eligibility = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eligibility)

REPO = "r0w4n/central-integration"
HEAD = "803132dd85167d68eb7b30bc7209a200e605b56f"
BASE = "21a9a20ff578e0a3a9029943d90502bd42922db2"
NAMES = ["Integration tests", "Secondary integration tests"]
SYNC_RUN = "49100923375"
PROMO_RUN = "49101250820"
CURRENT_RUN = "49101250842"

raw = subprocess.check_output(
    ["gh", "api", "--paginate", "--slurp",
     f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&filter=all"], text=True)
ROWS = [row for page in json.loads(raw) for row in page.get("check_runs", [])]

ENV = {
    "EVENT_NAME": "pull_request", "EVENT_ACTION": "ready_for_review",
    "PR_STATE": "open", "PR_DRAFT": "false",
    "PR_AUTHOR": "central-ai-publisher[bot]",
    "PR_HEAD_REPOSITORY": REPO, "PR_HEAD_REF": "ai/issue-2",
    "PR_HEAD_SHA": HEAD, "PR_BASE_SHA": BASE, "PR_BASE_REF": "main",
    "PR_NUMBER": "4", "EVENT_SENDER": "central-ai-publisher[bot]",
    "PR_CHANGED_FILES": "2", "REPOSITORY": REPO,
    "RUN_ID": CURRENT_RUN, "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
    "REQUIRED_CHECKS": json.dumps(NAMES),
}


def decide(rows, fetch_base=lambda env: BASE, **overrides):
    env = {**ENV, **overrides}
    return eligibility.decide(env, fetch=lambda sha: rows, fetch_base=fetch_base)[0]


def run_of(row):
    return row["details_url"].split("/runs/")[1].split("/")[0]


def marker_for(rows, row):
    return next(m for m in rows if m["check_suite"]["id"] == row["check_suite"]["id"]
                and "eligibility evidence" in m["name"])


def required_row(rows, name, run):
    return next(r for r in rows if r["name"] == name and run_of(r) == run)


def marker(run, event, suite=None):
    return {"name": f"Consumer validation eligibility / eligibility evidence v1 pr=4 "
                    f"base={BASE} event={event}",
            "status": "completed", "conclusion": "success", "head_sha": HEAD,
            "app": {"slug": "github-actions"},
            "check_suite": {"id": suite or int(run)},
            "details_url": f"https://github.com/{REPO}/actions/runs/{run}/job/1"}


def check(name, run, status="completed", conclusion="success", suite=None):
    return {"name": name, "status": status, "conclusion": conclusion,
            "head_sha": HEAD, "app": {"slug": "github-actions"},
            "check_suite": {"id": suite or int(run)},
            "details_url": f"https://github.com/{REPO}/actions/runs/{run}/job/2"}


cases = []
cases.append(("baseline: native unchanged snapshot", copy.deepcopy(ROWS), {}, False))
cases.append(("changed head", copy.deepcopy(ROWS),
              {"PR_HEAD_SHA": "c65801654553b15afbe376825b1736d646a56e76"}, True))
cases.append(("changed base value", copy.deepcopy(ROWS),
              {"PR_BASE_SHA": "7209c2ba0e5bd4e8a8f4ee1e0d0f3a3d6e3a5b1c"}, True))
cases.append(("live base moved", copy.deepcopy(ROWS),
              {"__fetch_base": lambda env: "7209c2ba0e5bd4e8a8f4ee1e0d0f3a3d6e3a5b1c"}, True))

for conclusion in ("failure", "cancelled", "skipped"):
    rows = copy.deepcopy(ROWS)
    required_row(rows, "Integration tests", SYNC_RUN)["conclusion"] = conclusion
    cases.append((f"primary required check {conclusion}", rows, {}, True))

rows = copy.deepcopy(ROWS)
required_row(rows, "Secondary integration tests", PROMO_RUN)["conclusion"] = "failure"
cases.append(("sibling promotion required check failure", rows, {}, True))

rows = [r for r in copy.deepcopy(ROWS) if r["name"] != "Secondary integration tests"]
cases.append(("required check missing", rows, {}, True))

rows = copy.deepcopy(ROWS)
rows.remove(marker_for(rows, required_row(rows, "Integration tests", SYNC_RUN)))
cases.append(("primary marker missing", rows, {}, True))

rows = copy.deepcopy(ROWS)
victim = marker_for(rows, required_row(rows, "Integration tests", SYNC_RUN))
dup = copy.deepcopy(victim)
dup["name"] = dup["name"].replace("event=synchronize", "event=ready_for_review")
rows.append(dup)
cases.append(("ambiguous marker events in one suite", rows, {}, True))

rows = copy.deepcopy(ROWS)
marker_for(rows, required_row(rows, "Integration tests", SYNC_RUN))["check_suite"]["id"] += 999
cases.append(("marker associated with wrong workflow run", rows, {}, True))

rows = copy.deepcopy(ROWS) + [marker("999001", "ready_for_review"),
                             check("Integration tests", "999001", status="queued", conclusion=None)]
cases.append(("concurrent promotion sibling pending", rows, {}, False))

rows = copy.deepcopy(ROWS) + [check("Integration tests", "999002")]
cases.append(("same-named check from unmarked run", rows, {}, True))

failed = 0
for label, rows, overrides, expected in cases:
    fetch_base = overrides.pop("__fetch_base", lambda env: BASE)
    actual = decide(rows, fetch_base=fetch_base, **overrides)
    ok = actual is expected
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}\t{label}\texpected={expected} actual={actual}")
print(f"\n{len(cases) - failed}/{len(cases)} negative cases behaved as required")
sys.exit(1 if failed else 0)
```

</details>
