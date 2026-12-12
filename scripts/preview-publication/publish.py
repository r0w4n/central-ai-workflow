#!/usr/bin/env python3
"""Trusted publication and cleanup of per-PR previews.

The consumer builds the preview from untrusted PR code and uploads it as an
artifact. A fresh trusted job then runs this script: it validates the artifact
as data, checks the live PR snapshot, writes only this PR's directory on the
preview repository's Pages branch and maintains one sticky comment.

The script never executes artifact content and never receives the model
credential. Credentials are only the scoped preview App token and the caller's
pull-request comment token.

Commands:
  publish   validate the artifact and publish it for the open PR at HEAD_SHA
  cleanup   remove this PR's directory and retire the comment (idempotent)
  validate  validate an artifact directory only

Environment:
  GITHUB_REPOSITORY   consumer repository (owner/name)
  PR_NUMBER           pull request number
  HEAD_SHA            exact pull request head the artifact was built from
  ARTIFACT_DIR        downloaded artifact directory (publish/validate)
  PREVIEW_REPOSITORY  target owner/name serving GitHub Pages
  PREVIEW_PREFIX      per-PR directory prefix (default "pr-")
  PAGES_BRANCH        target branch (default "gh-pages")
  PREVIEW_BASE_URL    public base URL used in the comment
  COMMENT_MARKER      sticky comment marker
  COMMENT_TITLE       short human title (default "Preview")
  REQUIRED_FILES      newline-separated exact files that must exist
  REQUIRED_GLOBS      newline-separated globs of which at least one must match
  GH_TOKEN            scoped token for the preview repository (publish/cleanup)
  COMMENT_TOKEN       token for the consumer pull-request comment (optional;
                      defaults to GH_TOKEN only when the caller has that scope)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PREFIX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MAX_FILES = 5000
MAX_BYTES = 200 * 1024 * 1024


class Refused(Exception):
    """A safe no-op or an explicit policy refusal."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def env(name, default=""):
    return os.environ.get(name, default) or default


def lines(name):
    return [line.strip() for line in env(name).splitlines() if line.strip()]


def validate_artifact(root, required_files, required_globs, forbidden_paths=()):
    """Treat the artifact strictly as data; return the checked entry count."""
    root = Path(root)
    require(root.is_dir(), f"artifact directory is missing: {root}")
    entries = sorted(root.rglob("*"))
    require(entries, "artifact is empty")
    require(len(entries) <= MAX_FILES, f"artifact has more than {MAX_FILES} entries")
    total = 0
    for entry in entries:
        relative = entry.relative_to(root)
        require(not entry.is_symlink(), f"artifact contains a symbolic link: {relative}")
        require(".git" not in relative.parts, f"artifact contains Git metadata: {relative}")
        require(".." not in relative.parts, f"artifact contains a traversal path: {relative}")
        require(not relative.is_absolute(), f"artifact contains an absolute path: {relative}")
        if entry.is_file():
            total += entry.stat().st_size
    require(total <= MAX_BYTES, f"artifact exceeds {MAX_BYTES} bytes")
    for name in required_files:
        require((root / name).is_file(), f"artifact is missing required file: {name}")
    for pattern in required_globs:
        require(any(root.glob(pattern)), f"artifact is missing required glob: {pattern}")
    for name in forbidden_paths:
        require(not (root / name).exists(), f"artifact contains forbidden path: {name}")
    return len(entries)


def git(*args, cwd, token):
    # The helper lives outside the cloned worktree: `git add -A` must never
    # stage publication plumbing as part of a PR's preview directory.
    scratch = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    askpass = scratch / f"preview-askpass-{os.getpid()}.sh"
    askpass.write_text("#!/bin/sh\ncase \"$1\" in Username*) echo x-access-token ;; "
                       "*) echo \"${PREVIEW_TOKEN}\" ;; esac\n")
    askpass.chmod(0o700)
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True,
                          env={**os.environ, "GIT_ASKPASS": str(askpass),
                               "GIT_TERMINAL_PROMPT": "0", "PREVIEW_TOKEN": token},
                          capture_output=True)


def api(endpoint, token, *args, method=None, pages=False):
    command = ["gh", "api", *(["--paginate", "--slurp"] if pages else []), endpoint, *args]
    if method:
        command += ["-X", method]
    result = subprocess.run(command, text=True, capture_output=True,
                            env={**os.environ, "GH_TOKEN": token})
    if result.returncode:
        raise Refused(f"GitHub API request failed ({endpoint}): {result.stderr.strip()}")
    if not result.stdout.strip():
        return []
    return json.loads(result.stdout)


def comment_body(marker, title, text):
    return f"{marker}\n## 🧪 {title}\n\n{text}"


def upsert_comment(text):
    """Create or update the one marker-owned comment; best effort on failure."""
    marker, token = env("COMMENT_MARKER"), env("COMMENT_TOKEN") or env("GH_TOKEN")
    if not marker or not token:
        print("No comment marker/token; comment skipped.")
        return
    repository, number = env("GITHUB_REPOSITORY"), env("PR_NUMBER")
    body = comment_body(marker, env("COMMENT_TITLE", "Preview"), text)
    pages = api(f"repos/{repository}/issues/{number}/comments?per_page=100", token, pages=True)
    existing = next((c for page in pages for c in page
                     if (c.get("body") or "").startswith(marker)), None)
    if existing:
        api(f"repos/{repository}/issues/comments/{existing['id']}", token, "-f", f"body={body}", method="PATCH")
        print(f"Updated preview comment {existing['id']}.")
    else:
        api(f"repos/{repository}/issues/{number}/comments", token, "-f", f"body={body}", method="POST")
        print("Created preview comment.")


def live_head(number, head):
    pull = api(f"repos/{env('GITHUB_REPOSITORY')}/pulls/{number}", env("COMMENT_TOKEN") or env("GH_TOKEN"))
    require(pull.get("state") == "open", f"PR #{number} is not open; stale preview publication refused")
    require((pull.get("head") or {}).get("sha") == head,
            f"PR #{number} head moved; stale preview publication refused")


def target():
    repository = env("PREVIEW_REPOSITORY")
    require(REPOSITORY.fullmatch(repository) and
            all(part not in (".", "..") for part in repository.split("/")),
            "PREVIEW_REPOSITORY must be owner/name")
    prefix = env("PREVIEW_PREFIX", "pr-")
    require(PREFIX.fullmatch(prefix), "PREVIEW_PREFIX is unsafe")
    branch = env("PAGES_BRANCH", "gh-pages")
    require(PREFIX.fullmatch(branch), "PAGES_BRANCH is unsafe")
    number = env("PR_NUMBER")
    require(number.isdigit() and int(number) > 0, "PR_NUMBER must be numeric")
    return repository, branch, f"{prefix}{number}"


def branch_exists(url, branch):
    """True/False for the remote branch; refusal on an unreadable remote."""
    result = subprocess.run(["git", "ls-remote", "--heads", url, branch],
                            text=True, capture_output=True,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if result.returncode:
        raise Refused(f"could not read {url} ({result.stderr.strip() or 'no detail'}); "
                      "cleanup did not run")
    return bool(result.stdout.strip())


def clone(repository, branch, directory, token):
    """Clone the Pages branch, or initialise it only when it provably exists not."""
    url = f"https://github.com/{repository}.git"
    exists = branch_exists(url, branch)
    if exists:
        result = subprocess.run(["git", "clone", "--depth", "1", "--branch", branch,
                                 url, directory], text=True, capture_output=True,
                                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if result.returncode:
            raise Refused(f"could not clone {repository}#{branch} "
                          f"({result.stderr.strip() or 'no detail'}); cleanup did not run")
        return True
    Path(directory).mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", branch, cwd=directory, token=token)
    git("remote", "add", "origin", url, cwd=directory, token=token)
    return False


def commit_and_push(directory, message, token):
    git("add", "-A", cwd=directory, token=token)
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=directory)
    if diff.returncode == 0:
        print("Preview already up to date; nothing to commit.")
        return False
    git("-c", "user.name=central-ai-preview", "-c",
        "user.email=central-ai-preview@users.noreply.github.com",
        "commit", "-q", "-m", message, cwd=directory, token=token)
    git("push", "-q", "origin", f"HEAD:{env('PAGES_BRANCH', 'gh-pages')}", cwd=directory, token=token)
    return True


def publish():
    repository, branch, path = target()
    number, head = env("PR_NUMBER"), env("HEAD_SHA")
    require(bool(SHA.fullmatch(head)), "HEAD_SHA must be a full commit SHA")
    live_head(number, head)
    count = validate_artifact(env("ARTIFACT_DIR"), lines("REQUIRED_FILES"),
                              lines("REQUIRED_GLOBS"), lines("FORBIDDEN_PATHS"))
    token = env("GH_TOKEN")
    require(bool(token), "GH_TOKEN for the preview repository is required")
    with tempfile.TemporaryDirectory() as tmp:
        directory = str(Path(tmp) / "pages")
        clone(repository, branch, directory, token)
        destination = Path(directory) / path
        shutil.rmtree(destination, ignore_errors=True)
        shutil.copytree(env("ARTIFACT_DIR"), destination, symlinks=False)
        (destination / "preview.json").write_text(json.dumps(
            {"head": head, "pull_request": int(number), "run": env("GITHUB_RUN_ID")}, indent=2) + "\n")
        # The PR may have moved or closed while the artifact was being prepared.
        live_head(number, head)
        changed = commit_and_push(directory, f"Publish PR #{number} preview at {head}", token)
    try:
        upsert_comment(
            f"**Preview URL:** {env('PREVIEW_BASE_URL')}/{path}/\n\n"
            f"Built from commit `{head}`. Updated automatically for every new commit and "
            "removed when this PR is closed or merged. Production is never affected by previews.")
    except Refused as exc:
        # The preview is already live; a comment failure must not turn a
        # successful publication into a reported deployment failure.
        print(f"::warning::Preview published for {head}, but the PR comment failed: {exc}")
    print(f"Preview {'published' if changed else 'unchanged'} for PR #{number} at {head} ({count} entries validated).")


def cleanup():
    repository, branch, path = target()
    number = env("PR_NUMBER")
    token = env("GH_TOKEN")
    removed = False
    with tempfile.TemporaryDirectory() as tmp:
        directory = str(Path(tmp) / "pages")
        if token and clone(repository, branch, directory, token):
            destination = Path(directory) / path
            if destination.exists():
                shutil.rmtree(destination)
                commit_and_push(directory, f"Remove PR #{number} preview", token)
                removed = True
            else:
                print(f"No preview directory {path} to remove.")
        elif token:
            print("Preview branch does not exist; nothing to clean up.")
        else:
            print("No preview token provided; directory cleanup skipped.")
    if removed:
        try:
            upsert_comment(f"This PR was closed or merged; its preview at "
                           f"`{env('PREVIEW_BASE_URL')}/{path}/` has been removed.")
        except Refused as exc:
            print(f"::warning::Preview removed, but the PR comment failed: {exc}")
    else:
        # Never claim a removal that did not happen or retire another run's marker.
        print("No preview was removed; the sticky comment is left unchanged.")
    print(f"Preview cleanup checked for PR #{number}.")


def failure():
    """Report a publication failure only for the live head of an open PR."""
    number, head = env("PR_NUMBER"), env("HEAD_SHA")
    try:
        live_head(number, head)
    except (Refused, KeyError, ValueError) as exc:
        print(f"Preview status left unchanged: {exc}")
        return
    upsert_comment("⚠️ **Preview deployment failed.** Inspect the workflow logs for the "
                   f"actionable error: {env('RUN_URL')}\n\nProduction is unaffected; this "
                   "only skips the preview for this commit. Push a fix or rerun the workflow to retry.")


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if command == "publish":
            publish()
        elif command == "cleanup":
            cleanup()
        elif command == "failure":
            failure()
        elif command == "validate":
            count = validate_artifact(env("ARTIFACT_DIR"), lines("REQUIRED_FILES"),
                                      lines("REQUIRED_GLOBS"), lines("FORBIDDEN_PATHS"))
            print(f"Preview artifact valid ({count} entries).")
        else:
            raise Refused("usage: publish.py publish|cleanup|failure|validate")
    except Refused as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
