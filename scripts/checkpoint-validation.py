#!/usr/bin/env python3
"""Validate a preserved checkpoint before escalating it to the owner.

The checkpoint is checked out into a throwaway Git worktree, a bounded set of
tests runs there, and the worktree is removed again. Nothing is pushed and the
authorised branch is never modified. Child processes receive a sanitised
environment without GitHub or model credentials, so this stays usable from the
same unprivileged sandbox as the implementation agent.

Input is a small JSON test manifest::

    {"tests": [
      {"name": "checkpoint regression",
       "command": "bash scripts/opencode-ai-task/test-checkpoint.sh",
       "timeout": 120}
    ]}

A command may be a shell string or an argv list. Each test is recorded as
``pass``, ``fail`` or ``unrunnable`` (missing command, timeout, setup error or
exhausted total budget), together with the checkpoint run id and exact head.
The rendered escalation text says whether to resume the checkpoint.

Exit status: 0 validated, 1 rejected (a test failed), 2 not validated
(unrunnable or no tests).
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
MAX_TESTS = 50
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 300
MAX_TOTAL_SECONDS = 900
MAX_OUTPUT = 4000
# How long a killed test may keep its output pipes open before they are closed.
DRAIN_SECONDS = 5
SHA = re.compile(r"^[0-9a-f]{40}$")
# Credentials that must never reach checkpoint code. The validator itself does
# not use them either; it only reads Git objects from the pinned repository.
SENSITIVE_ENV = {
    "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH",
    "OPENCODE_API_KEY", "OPENAI_API_KEY", "ACTIONS_RUNTIME_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_URL",
    "PUBLISH_TOKEN", "APP_PRIVATE_KEY",
}
# Environment variables that identify a job holding publication authority.
TRUSTED_CREDENTIAL_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "PUBLISH_TOKEN",
                          "APP_PRIVATE_KEY")


def clean_text(value, limit=MAX_OUTPUT):
    """One bounded printable string; never copied raw log noise."""
    text = " ".join(str(value or "").split())
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:limit]


def sanitized_env(base=None):
    """Child environment without publication or model credentials."""
    source = dict(os.environ if base is None else base)
    for key in list(source):
        if key in SENSITIVE_ENV or key.startswith("GITHUB_") and key.endswith("_TOKEN"):
            source.pop(key, None)
    source.setdefault("GIT_TERMINAL_PROMPT", "0")
    source.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return source


def git_env(base=None):
    """Sanitised environment for every Git subprocess the validator starts.

    System and global Git configuration is ignored so a repository or agent
    workspace cannot contribute helpers, and no credential is inherited.
    """
    env = sanitized_env(base)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_ATTR_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def trusted_credentials_present(base=None):
    """GitHub credentials that mean this is not the credential-free sandbox."""
    source = os.environ if base is None else base
    return sorted(key for key in TRUSTED_CREDENTIAL_ENV if source.get(key))


def manifest_count(manifest):
    """Original test count before bounding, for honest truncation reporting."""
    rows = manifest.get("tests") if isinstance(manifest, dict) else manifest
    return len(rows) if isinstance(rows, list) else 0


def normalize_tests(manifest):
    """Validate and bound the caller's test manifest."""
    if isinstance(manifest, dict):
        rows = manifest.get("tests")
    else:
        rows = manifest
    if not isinstance(rows, list):
        raise ValueError("test manifest must contain a 'tests' list")
    tests = []
    for index, row in enumerate(rows[:MAX_TESTS]):
        if not isinstance(row, dict):
            raise ValueError(f"test {index} is not an object")
        name = clean_text(row.get("name"), 200)
        if not name:
            raise ValueError(f"test {index} has no name")
        command = row.get("command")
        if isinstance(command, str):
            command = command.strip()
        elif isinstance(command, list) and command and all(
                isinstance(part, str) for part in command):
            command = list(command)
        else:
            raise ValueError(f"test {index} has no valid command")
        if not command:
            raise ValueError(f"test {index} has an empty command")
        timeout = row.get("timeout", DEFAULT_TIMEOUT)
        if type(timeout) is not int or timeout <= 0:
            raise ValueError(f"test {index} has an invalid timeout")
        tests.append({"name": name, "command": command,
                      "timeout": min(timeout, MAX_TIMEOUT)})
    return tests


def filter_overrides(repo, env):
    """Neutralise repository-configured smudge/clean/process filter drivers.

    A checkpoint repository is agent-writable, so its local config or a
    global config it can influence may define a filter command that Git would
    otherwise execute while checking the worktree out.
    """
    probe = subprocess.run(
        ["git", "-C", str(repo), "config", "--get-regexp",
         r"^filter\..*\.(smudge|clean|process)$"],
        capture_output=True, text=True, env=env)
    drivers = set()
    for line in probe.stdout.splitlines():
        match = re.match(r"^filter\.(.*)\.(?:smudge|clean|process)(?:\s|$)", line)
        if match:
            drivers.add(match.group(1))
    overrides = []
    for driver in sorted(drivers):
        overrides += ["-c", f"filter.{driver}.smudge=cat",
                      "-c", f"filter.{driver}.clean=cat",
                      "-c", f"filter.{driver}.process="]
    return overrides


def git_base(repo, env):
    """Git invocation with hooks, fsmonitor and checkout filters disabled."""
    return ["git", "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false",
            "-c", "core.attributesFile=/dev/null",
            *filter_overrides(repo, env), "-C", str(repo)]


def prepare_worktree(repo, head, base=None, root=None):
    """Check out exactly ``head`` in a disposable worktree and return it."""
    repo = Path(repo).resolve()
    if not SHA.match(str(head or "")):
        raise ValueError("checkpoint head must be a full 40-character commit SHA")
    env = git_env()
    git = git_base(repo, env)
    probe = subprocess.run(git + ["rev-parse", "--git-dir"],
                           capture_output=True, text=True, env=env)
    if probe.returncode != 0:
        raise RuntimeError(clean_text(probe.stderr) or f"not a Git repository: {repo}")
    if base:
        if not SHA.match(str(base)):
            raise ValueError("checkpoint base must be a full 40-character commit SHA")
        descent = subprocess.run(git + ["merge-base", "--is-ancestor", base, head],
                                 env=env)
        if descent.returncode != 0:
            raise ValueError("checkpoint head does not descend from the pinned base")
    holder = tempfile.mkdtemp(prefix="checkpoint-validation-", dir=root)
    worktree = Path(holder) / "checkpoint"
    added = subprocess.run(git + ["worktree", "add", "--detach", str(worktree), head],
                           capture_output=True, text=True, env=env)
    if added.returncode != 0:
        shutil.rmtree(holder, ignore_errors=True)
        raise RuntimeError(clean_text(added.stderr) or "could not create checkpoint worktree")
    return worktree, holder


def remove_worktree(repo, worktree, holder):
    """Remove only the disposable worktree created by prepare_worktree."""
    env = git_env()
    git = git_base(Path(repo).resolve(), env)
    subprocess.run(git + ["worktree", "remove", "--force", str(worktree)],
                   capture_output=True, text=True, env=env)
    subprocess.run(git + ["worktree", "prune"],
                   capture_output=True, text=True, env=env)
    shutil.rmtree(holder, ignore_errors=True)


def _result(name, status, reason, exit_code=None, output="", duration_ms=0):
    return {"name": name, "status": status, "reason": clean_text(reason),
            "exit_code": exit_code, "output": clean_text(output),
            "duration_ms": duration_ms}


def run_test(spec, cwd, env):
    """Run one bounded test and classify pass/fail/unrunnable."""
    command = spec["command"]
    argv = ["bash", "-c", command] if isinstance(command, str) else command
    started = time.monotonic()

    def elapsed():
        return int((time.monotonic() - started) * 1000)

    try:
        process = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True)
    except FileNotFoundError:
        return _result(spec["name"], "unrunnable",
                       f"command not found: {argv[0]}", 127, "", elapsed())
    except OSError as error:
        return _result(spec["name"], "unrunnable", f"could not start: {error}",
                       None, "", elapsed())
    try:
        stdout, stderr = process.communicate(timeout=spec["timeout"])
    except subprocess.TimeoutExpired:
        # The child owns a new session; kill the whole group so a test cannot
        # leave helpers running past the bounded validation budget.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = process.communicate(timeout=DRAIN_SECONDS)
        except subprocess.TimeoutExpired:
            # A descendant that detached from the killed group can keep the
            # output pipes open. Close them instead of blocking forever.
            for pipe in (process.stdout, process.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=DRAIN_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            stdout, stderr = "", ""
        return _result(spec["name"], "unrunnable",
                       f"timed out after {spec['timeout']}s", None,
                       (stdout or "") + (stderr or ""), elapsed())
    output = (stdout or "") + (stderr or "")
    if process.returncode == 0:
        return _result(spec["name"], "pass", "exit 0", 0, output, elapsed())
    detail = clean_text(output.splitlines()[0] if output.strip() else "", 200)
    reason = f"exit {process.returncode}" + (f": {detail}" if detail else "")
    return _result(spec["name"], "fail", reason, process.returncode, output,
                   elapsed())


def validate_checkpoint(repo, head, run_id, tests, base=None, work_root=None):
    """Apply a checkpoint in a disposable worktree and run the bounded tests."""
    if not str(run_id or "").strip():
        raise ValueError("checkpoint run id is required")
    if not SHA.match(str(head or "")):
        raise ValueError("checkpoint head must be a full 40-character commit SHA")
    if base and not SHA.match(str(base)):
        raise ValueError("checkpoint base must be a full 40-character commit SHA")
    repo = str(Path(repo).resolve())
    supplied = manifest_count(tests)
    tests = normalize_tests(tests)
    result = {
        "schema": SCHEMA,
        "checkpoint_run_id": clean_text(run_id, 100),
        "checkpoint_head": str(head),
        "checkpoint_base": str(base or ""),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tests": [],
        "summary": {"total": 0, "passed": 0, "failed": 0, "unrunnable": 0},
        "outcome": "unrunnable",
        "reason": "",
        "truncated": False,
    }
    if not tests:
        result["reason"] = "no tests were supplied"
        return result
    worktree, holder = prepare_worktree(repo, head, base, work_root)
    env = sanitized_env()
    deadline = time.monotonic() + MAX_TOTAL_SECONDS
    try:
        for spec in tests:
            remaining = int(deadline - time.monotonic())
            if remaining <= 0:
                result["tests"].append(_result(
                    spec["name"], "unrunnable", "total validation budget exhausted"))
                continue
            bounded = dict(spec, timeout=min(spec["timeout"], remaining))
            result["tests"].append(run_test(bounded, worktree, env))
    finally:
        remove_worktree(repo, worktree, holder)
    rows = result["tests"]
    result["summary"] = {
        "total": len(rows),
        "passed": sum(row["status"] == "pass" for row in rows),
        "failed": sum(row["status"] == "fail" for row in rows),
        "unrunnable": sum(row["status"] == "unrunnable" for row in rows),
    }
    result["truncated"] = supplied > MAX_TESTS
    if result["summary"]["failed"]:
        result["outcome"] = "rejected"
        first = next(row for row in rows if row["status"] == "fail")
        result["reason"] = f"{first['name']}: {first['reason']}"
    elif result["summary"]["unrunnable"]:
        result["outcome"] = "unrunnable"
        first = next(row for row in rows if row["status"] == "unrunnable")
        result["reason"] = f"{first['name']}: {first['reason']}"
    else:
        result["outcome"] = "validated"
        result["reason"] = "all affected tests passed"
    return result


def render_escalation(result):
    """Owner-facing text naming the run, exact head and per-test outcome."""
    summary = result["summary"]
    lines = [
        "### Checkpoint validation",
        "",
        f"- Checkpoint run: `{result['checkpoint_run_id']}`",
        f"- Checkpoint head: `{result['checkpoint_head']}`",
        (f"- Outcome: **{result['outcome']}** "
         f"({summary['passed']} passed, {summary['failed']} failed, "
         f"{summary['unrunnable']} unrunnable)"),
    ]
    if result.get("truncated"):
        lines.append(f"- Only the first {MAX_TESTS} tests were recorded.")
    if result["tests"]:
        lines += ["", "| Test | Result | Detail |", "| --- | --- | --- |"]
        for row in result["tests"]:
            lines.append(f"| {row['name']} | {row['status']} | {row['reason']} |")
    lines.append("")
    if result["outcome"] == "validated":
        lines.append("Checkpoint validated, resume it.")
    elif result["outcome"] == "rejected":
        first = next(row for row in result["tests"] if row["status"] == "fail")
        lines.append(
            "Checkpoint rejected, here is the failing test and reason: "
            f"`{first['name']}` - {first['reason']}. Do not resume it unchanged.")
    else:
        first = next((row for row in result["tests"]
                      if row["status"] == "unrunnable"), None)
        detail = (f"`{first['name']}` - {first['reason']}"
                  if first else result["reason"])
        lines.append(
            "Checkpoint not validated: the affected tests could not run "
            f"({detail}). Inspect the checkpoint before resuming.")
    return "\n".join(lines) + "\n"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True,
                        help="pinned repository containing the checkpoint commit")
    parser.add_argument("--head", required=True, help="exact checkpoint commit SHA")
    parser.add_argument("--base", help="pinned base the checkpoint must descend from")
    parser.add_argument("--run-id", required=True, help="checkpoint workflow run id")
    parser.add_argument("--tests", required=True,
                        help="JSON test manifest path, or '-' for stdin")
    parser.add_argument("--output", help="optional JSON result path")
    parser.add_argument("--work-root", help="parent for the disposable worktree")
    args = parser.parse_args(argv[1:])
    credentials = trusted_credentials_present()
    if credentials:
        print("checkpoint-validation: refusing to run with trusted GitHub "
              f"credentials ({', '.join(credentials)}); use the isolated "
              "implementation sandbox", file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.read() if args.tests == "-" else Path(args.tests).read_text(
            encoding="utf-8")
        manifest = json.loads(raw)
        result = validate_checkpoint(args.repo, args.head, args.run_id, manifest,
                                     base=args.base, work_root=args.work_root)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError,
            json.JSONDecodeError) as error:
        print(f"checkpoint-validation: {error}", file=sys.stderr)
        return 2
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                     encoding="utf-8")
    print(render_escalation(result), end="")
    return {"validated": 0, "rejected": 1}.get(result["outcome"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
