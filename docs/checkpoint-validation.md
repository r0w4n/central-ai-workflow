# Checkpoint validation before escalation

When an implementation or revision run fails after preserving a checkpoint, the
owner should not be asked to inspect unvalidated work. `scripts/checkpoint-validation.py`
turns a preserved checkpoint into bounded evidence: it checks the exact
checkpoint commit out into a throwaway Git worktree, runs the affected tests
there, records one result per test, and renders the escalation text.

It is deliberately outside `.github/` and `scripts/opencode-ai-task/`: the
engine is ordinary testable automation, while wiring it into the trusted
lifecycle touches owner-protected paths.

## Contract

- **Input:** a pinned repository, the exact checkpoint head, the pinned base it
  must descend from, the checkpoint workflow run id, and a JSON test manifest.
- **Isolation:** the checkpoint is applied only in a temporary worktree created
  from the pinned repository. The authorised branch is never modified, nothing
  is pushed, and the worktree is removed afterwards.
- **No credentials:** child processes receive an environment without
  `GH_TOKEN`, `GITHUB_TOKEN`, `PUBLISH_TOKEN`, `APP_PRIVATE_KEY`,
  `OPENCODE_API_KEY`, `OPENAI_API_KEY`, Actions runtime tokens or workflow
  files. Every Git subprocess the validator starts uses that sanitised
  environment with system/global configuration ignored, hooks and `fsmonitor`
  disabled and repository-configured smudge/clean/process filters neutralised,
  so checkpoint-controlled Git configuration cannot execute with inherited
  credentials. The command-line entry point also refuses to run when
  `GH_TOKEN`, `GITHUB_TOKEN`, `PUBLISH_TOKEN` or `APP_PRIVATE_KEY` is present,
  so it cannot silently execute in a trusted publication job. Environment
  inspection cannot see every credential form (an SSH agent socket or a
  credential file, for example), so it must still be invoked only from the same
  unprivileged sandbox as the implementation agent.
- **Bounds:** at most 50 tests, 300 seconds per test, 900 seconds in total,
  4000 characters of output per test. Excess tests are reported as truncated,
  not silently accepted. A timed-out test has its process group killed and its
  output pipes drained for at most 5 seconds, so a detached descendant cannot
  hang the validator.
- **Per-test result:** `pass`, `fail` or `unrunnable` (missing command, timeout,
  setup error or exhausted total budget), with exit status, a short reason and
  bounded output.
- **Escalation:** the rendered text names the checkpoint run, the exact head and
  every test outcome, and ends with one of:
  - `Checkpoint validated, resume it.`
  - `Checkpoint rejected, here is the failing test and reason: ...`
  - `Checkpoint not validated: the affected tests could not run ...`
- **Exit status:** `0` validated, `1` rejected, `2` not validated (unrunnable or
  no tests).

## Manifest

The consumer owns its test selection. A manifest names the focused checks that
cover the checkpoint's change:

```json
{
  "tests": [
    {
      "name": "coach explanations spec",
      "command": "npm test -- --run tests/coach-explanations.spec.ts",
      "timeout": 180
    },
    {
      "name": "unit suite",
      "command": ["bash", "scripts/run-unit-tests.sh"]
    }
  ]
}
```

`command` is a shell string (run with `bash -c`) or an argv list. `timeout` is
optional and capped at 300 seconds.

## Invocation

```sh
python3 scripts/checkpoint-validation.py \
  --repo "$GITHUB_WORKSPACE" \
  --base "$BASE_SHA" \
  --head "$CHECKPOINT_HEAD" \
  --run-id "$GITHUB_RUN_ID" \
  --tests "$RUNNER_TEMP/checkpoint-tests.json" \
  --output "$RUNNER_TEMP/checkpoint-validation.json"
```

`--work-root` keeps the disposable worktree under an explicit directory (for
example `$RUNNER_TEMP`). The rendered escalation is written to stdout.

## Lifecycle placement

A checkpoint is only eligible for automatic resume when the result is
`validated`; `rejected` keeps it for inspection with the failing test named, and
`unrunnable` must be reported as unverified rather than as a pass. Existing
checkpoint capture and diagnostic reporting stay authoritative.

This engine is not yet invoked by the trusted lifecycle. The caller has to be
added to `.github/workflows/opencode-ai-task.yml` and/or
`scripts/opencode-ai-task/`, which are owner-protected paths, so
`Report isolated incomplete checkpoint` still says "Local validation is
unverified" and the owner must apply and test the checkpoint by hand. The
intended ordinary wiring needs no new input, switch or repository variable:

1. **Validate in the implementation sandbox, never in a privileged job.** The
   `implement` job already runs untrusted checkpoint code and creates the
   checkpoint commit (`Checkpoint interrupted agent work` ->
   `scripts/opencode-ai-task/checkpoint-on-failure.sh`). Run the validator after
   that step succeeds and before `Export changes as restricted artifact`. The
   `publish` and `escalate` jobs hold `GH_TOKEN`/App credentials, where the
   validator's credential refusal would (correctly) stop it.
2. **Pass the pinned context.** `--repo "$GITHUB_WORKSPACE"`,
   `--base "$BASE_SHA"`, `--head "$(git rev-parse HEAD)"` (the checkpoint commit
   just created), `--run-id "$GITHUB_RUN_ID"`, `--work-root "$RUNNER_TEMP"` and
   `--tests` pointing at the consumer-owned manifest.
3. **Carry the rendered text into the escalation.** Expose the rendered
   escalation (and the JSON result) as `implement` job outputs and include them
   in the `Report isolated incomplete checkpoint` reason. A `validated`
   checkpoint may be described as resumable, `rejected` names the failing test
   and reason, and `unrunnable` stays "unverified".
4. **Name both heads.** The validated commit is the local checkpoint; the
   `publish` job re-applies the restricted artifact on a fresh runner and
   creates a different commit SHA for the isolated checkpoint branch. The
   escalation must therefore name the validated checkpoint run id and head as
   well as the published head, or validate the published tree in a separate
   unprivileged job after publication. A published checkpoint must not be
   called validated merely because its patch came from a validated commit.
5. **Keep the authority boundary.** Validation is evidence for the owner. It
   must not push, widen the agent's authority, make the checkpoint mergeable or
   replace the protected-path validation of the published patch.

## Tests

`tests/test_checkpoint_validation.py` covers a passing checkpoint, a failing
checkpoint and an unrunnable checkpoint, plus base ancestry, worktree cleanup,
credential stripping and refusal, Git filter hardening, timeouts (including a
detached descendant), bounds and the CLI exit statuses. Git is real; only the
test commands are stand-ins.
