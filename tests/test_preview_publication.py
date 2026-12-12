import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "preview", ROOT / "scripts/preview-publication/publish.py")
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)

HEAD = "a" * 40
BASE_ENV = {
    "GITHUB_REPOSITORY": "r0w4n/example",
    "PR_NUMBER": "42",
    "HEAD_SHA": HEAD,
    "PREVIEW_REPOSITORY": "r0w4n/example-previews",
    "PREVIEW_PREFIX": "pr-",
    "PAGES_BRANCH": "gh-pages",
    "PREVIEW_BASE_URL": "https://r0w4n.github.io/example-previews",
    "COMMENT_MARKER": "<!-- example-preview -->",
    "COMMENT_TOKEN": "comment-token",
    "GH_TOKEN": "app-token",
    "GITHUB_RUN_ID": "99",
}


class ArtifactValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "dist"
        (self.root / "public").mkdir(parents=True)
        (self.root / "index.html").write_text("<title>Example</title>")
        (self.root / "public" / "app.wasm").write_bytes(b"wasm")

    def validate(self, files=(), globs=(), forbidden=()):
        return preview.validate_artifact(self.root, list(files), list(globs), list(forbidden))

    def refused(self, pattern, **kwargs):
        with self.assertRaises(preview.Refused) as caught:
            self.validate(**kwargs)
        self.assertIn(pattern, str(caught.exception))

    def test_accepts_expected_bundle(self):
        self.assertEqual(self.validate(files=["index.html"], globs=["**/*.wasm"]), 3)

    def test_rejects_symlink(self):
        (self.root / "link").symlink_to("index.html")
        self.refused("symbolic link")

    def test_rejects_git_metadata(self):
        (self.root / ".git").mkdir()
        self.refused("Git metadata")

    def test_rejects_empty_and_missing_requirements(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        with self.assertRaises(preview.Refused):
            preview.validate_artifact(empty, [], [])
        self.refused("missing required file", files=["absent.js"])
        self.refused("missing required glob", globs=["**/*.map"])

    def test_rejects_forbidden_path(self):
        (self.root / "reference").mkdir()
        self.refused("forbidden path", forbidden=["reference"])

    def test_bounds_entry_count_and_size(self):
        with patch.object(preview, "MAX_FILES", 2):
            self.refused("more than")
        with patch.object(preview, "MAX_BYTES", 1):
            self.refused("exceeds")


class TargetAndSnapshotTests(unittest.TestCase):
    def test_target_validation(self):
        with patch.dict(os.environ, BASE_ENV, clear=True):
            self.assertEqual(preview.target(),
                             ("r0w4n/example-previews", "gh-pages", "pr-42"))
        for overrides in ({"PREVIEW_REPOSITORY": "../escape"},
                          {"PREVIEW_PREFIX": "../"},
                          {"PAGES_BRANCH": "bad branch"},
                          {"PR_NUMBER": "main"}):
            with patch.dict(os.environ, {**BASE_ENV, **overrides}, clear=True), \
                    self.assertRaises(preview.Refused):
                preview.target()

    def test_live_head_requires_open_exact_head(self):
        with patch.dict(os.environ, BASE_ENV, clear=True), \
                patch.object(preview, "api", return_value={"state": "open", "head": {"sha": HEAD}}):
            preview.live_head("42", HEAD)
        for pull in ({"state": "closed", "head": {"sha": HEAD}},
                     {"state": "open", "head": {"sha": "b" * 40}}):
            with patch.dict(os.environ, BASE_ENV, clear=True), \
                    patch.object(preview, "api", return_value=pull), \
                    self.assertRaises(preview.Refused):
                preview.live_head("42", HEAD)

    def test_comment_is_marker_owned_and_upserted(self):
        calls = []

        def api(endpoint, token, *args, method=None, pages=False):
            calls.append((endpoint, method))
            if pages:
                return [[{"id": 7, "body": "<!-- example-preview -->\nold"}]]
            return {}

        with patch.dict(os.environ, BASE_ENV, clear=True), patch.object(preview, "api", side_effect=api):
            preview.upsert_comment("new")
        self.assertIn(("repos/r0w4n/example/issues/comments/7", "PATCH"), calls)
        calls.clear()
        with patch.dict(os.environ, BASE_ENV, clear=True), \
                patch.object(preview, "api", side_effect=lambda endpoint, token, *a, method=None, pages=False:
                             calls.append((endpoint, method)) or ([] if pages else {})):
            preview.upsert_comment("new")
        self.assertIn(("repos/r0w4n/example/issues/42/comments", "POST"), calls)

    def test_publish_refuses_stale_head_before_any_write(self):
        with patch.dict(os.environ, BASE_ENV, clear=True), \
                patch.object(preview, "live_head", side_effect=preview.Refused("stale")), \
                patch.object(preview, "clone") as clone, \
                patch.object(preview, "commit_and_push") as push:
            with self.assertRaises(preview.Refused):
                preview.publish()
        clone.assert_not_called()
        push.assert_not_called()

    def test_cleanup_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = Path(tmp) / "pages"
            pages.mkdir()
            with patch.dict(os.environ, BASE_ENV, clear=True), \
                    patch.object(preview, "clone", return_value=True), \
                    patch.object(preview, "commit_and_push") as push, \
                    patch.object(preview, "upsert_comment") as comment:
                preview.cleanup()  # directory absent
            push.assert_not_called()
            comment.assert_not_called()  # never claim a removal that did not happen
            (pages / "pr-42").mkdir()
            with patch.dict(os.environ, BASE_ENV, clear=True), \
                    patch.object(preview, "clone", side_effect=lambda r, b, d, t: pages.rename(d) or True), \
                    patch.object(preview, "commit_and_push") as push, \
                    patch.object(preview, "upsert_comment") as comment:
                preview.cleanup()
            push.assert_called_once()
            comment.assert_called_once()

    def test_clone_distinguishes_missing_branch_from_remote_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = str(Path(tmp) / "pages")
            with patch.object(preview, "branch_exists", side_effect=preview.Refused("remote down")), \
                    self.assertRaises(preview.Refused):
                preview.clone("o/r", "gh-pages", directory, "token")
            with patch.object(preview, "branch_exists", return_value=False), \
                    patch.object(preview, "git") as git:
                self.assertFalse(preview.clone("o/r", "gh-pages", directory, "token"))
            git.assert_any_call("init", "-q", "-b", "gh-pages", cwd=directory, token="token")
            failed = unittest.mock.Mock(returncode=1, stderr="authentication failed")
            with patch.object(preview, "branch_exists", return_value=True), \
                    patch.object(preview.subprocess, "run", return_value=failed), \
                    self.assertRaises(preview.Refused):
                preview.clone("o/r", "gh-pages", directory, "token")

    def test_askpass_helper_stays_outside_the_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            worktree, scratch = Path(tmp) / "pages", Path(tmp) / "scratch"
            worktree.mkdir(); scratch.mkdir()
            subprocess.run(["git", "init", "-q", str(worktree)], check=True)
            with patch.dict(os.environ, {"RUNNER_TEMP": str(scratch)}, clear=True):
                preview.git("status", cwd=str(worktree), token="token")
            self.assertFalse((worktree / ".askpass.sh").exists())
            self.assertEqual(sorted(p.name for p in worktree.iterdir()), [".git"])
            self.assertTrue(list(scratch.glob("preview-askpass-*.sh")))

    def test_publish_keeps_publication_success_when_commenting_fails(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {**BASE_ENV, "ARTIFACT_DIR": tmp}, clear=True), \
                patch.object(preview, "live_head"), \
                patch.object(preview, "validate_artifact", return_value=1), \
                patch.object(preview, "clone", return_value=True), \
                patch.object(preview, "commit_and_push", return_value=True) as push, \
                patch.object(preview, "upsert_comment", side_effect=preview.Refused("HTTP 502")):
            (Path(tmp) / "index.html").write_text("ok")
            preview.publish()  # must not raise after a successful push
        push.assert_called_once()

    def test_failure_never_overwrites_a_newer_or_closed_preview(self):
        for pull in ({"state": "closed", "head": {"sha": HEAD}},
                     {"state": "open", "head": {"sha": "b" * 40}}):
            with patch.dict(os.environ, BASE_ENV, clear=True), \
                    patch.object(preview, "api", return_value=pull), \
                    patch.object(preview, "upsert_comment") as comment:
                preview.failure()
            comment.assert_not_called()
        with patch.dict(os.environ, BASE_ENV, clear=True), \
                patch.object(preview, "api", return_value={"state": "open", "head": {"sha": HEAD}}), \
                patch.object(preview, "upsert_comment") as comment:
            preview.failure()
        comment.assert_called_once()

    def test_workflow_wiring(self):
        text = (ROOT / ".github/workflows/pr-preview.yml").read_text()
        # The trusted job only downloads the artifact; it never checks out PR code.
        self.assertIn("actions/download-artifact@v8", text)
        self.assertIn("name: ${{ inputs.artifact_name }}", text)
        self.assertNotIn("ref: ${{ github.event.pull_request.head.sha }}", text)
        self.assertIn("repository: ${{ job.workflow_repository }}", text)
        # Scoped App credential, fresh runner, serialized target writes.
        self.assertIn("permission-contents: write", text)
        self.assertIn("repositories: ${{ inputs.preview_repository_name }}", text)
        self.assertEqual(text.count("group: pr-preview-pages-"), 2)
        self.assertIn("if: inputs.enabled && github.event.action != 'closed'", text)
        self.assertIn("if: inputs.enabled && github.event.action == 'closed'", text)
        self.assertIn("scripts/preview-publication/publish.py publish", text)
        self.assertIn("scripts/preview-publication/publish.py cleanup", text)
        for forbidden in ("npm run", "trunk build", "cargo", "OPENCODE"):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
