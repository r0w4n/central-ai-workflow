"""Policy tests for draft handover and native ready-branch synchronization."""
import copy
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("branch_sync", ROOT / "scripts/branch-sync/sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
spec = importlib.util.spec_from_file_location("trusted_handover", ROOT / "scripts/adversarial-review/handover.py")
handover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handover)
HEAD, BASE, NEW = "a" * 40, "b" * 40, "c" * 40
REPO = "owner/example"
PR = {"number": 42, "state": "open", "merged": False, "draft": False,
      "user": {"login": "central-ai-publisher[bot]"},
      "body": "<!-- central-ai-generated-pr -->",
      "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}}
ENV = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
       "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "PR_NUMBER": "42"}


class Lifecycle(unittest.TestCase):
    def test_branch_writers_and_handover_share_queue(self):
        task = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        sync_workflow = (ROOT / ".github/workflows/sync-ready-prs.yml").read_text()
        review_workflow = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        self.assertIn("group: central-ai-branch-${{ github.repository }}-${{ matrix.pr }}", sync_workflow)
        self.assertIn("group: central-ai-branch-${{ github.repository }}-${{ inputs.pr_number }}", review_workflow)
        self.assertIn("group: central-ai-branch-${{ github.repository }}-", task)
        self.assertIn("PR_DRAFT: 'true'", task)
        self.assertIn("Return ready PR to draft before agent work", task)
        self.assertIn("Dispatch bounded AI conflict remediation", sync_workflow)

    def test_revision_draft_transition_rechecks_head_before_mutating(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "gh"
            calls = Path(tmp) / "calls"
            stub.write_text('#!/bin/sh\nif [ "$1" = api ]; then cat "$PR_FIXTURE"; else echo "$*" >> "$CALLS"; fi\n')
            stub.chmod(0o755)
            fixture = Path(tmp) / "pr.json"
            env = {**os.environ, **ENV, "EXPECTED_PR_AUTHOR": ENV["AUTOMATION_PR_AUTHOR"],
                   "EXPECTED_HEAD": HEAD, "EXPECTED_BASE": "main", "PR_FIXTURE": str(fixture),
                   "CALLS": str(calls), "PATH": tmp + os.pathsep + os.environ["PATH"]}
            script = ROOT / "scripts/opencode-ai-task/return-to-draft.sh"
            fixture.write_text(json.dumps(PR))
            subprocess.run(["bash", str(script)], env=env, check=True)
            self.assertIn("--undo", calls.read_text())
            calls.write_text("")
            changed = copy.deepcopy(PR)
            changed["head"]["sha"] = NEW
            fixture.write_text(json.dumps(changed))
            self.assertNotEqual(subprocess.run(["bash", str(script)], env=env, capture_output=True).returncode, 0)
            self.assertEqual(calls.read_text(), "")

    def test_discovery_excludes_drafts_forks_and_other_authors(self):
        rows = [PR, {**PR, "number": 43, "draft": True},
                {**PR, "number": 44, "head": {**PR["head"], "repo": {"full_name": "other/fork"}}},
                {**PR, "number": 45, "user": {"login": "other"}}]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {**ENV, "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main",
                   "GITHUB_OUTPUT": str(output)}
            with patch.dict(os.environ, env), patch.object(sync.review, "pages", return_value=[rows]):
                sync.discover()
            self.assertIn("prs=[42]", output.read_text())
            output.write_text("")
            with patch.dict(os.environ, {**env, "GITHUB_EVENT_NAME": "pull_request_target",
                                      "EVENT_ACTION": "ready_for_review", "EVENT_BASE": "main", "EVENT_PR": "45"}), \
                    patch.object(sync.review, "pages", return_value=[rows]):
                sync.discover()
            self.assertIn("prs=[]", output.read_text())

    def test_clean_merge_uses_exact_head_and_verifies_parents(self):
        clean = {**PR, "mergeable": True, "mergeable_state": "clean"}
        updated = copy.deepcopy(clean)
        updated["head"]["sha"] = NEW
        states = [clean, clean, clean, updated]
        with patch.dict(os.environ, ENV), patch.object(sync, "current", side_effect=states), \
                patch.object(sync.review, "api", side_effect=[clean, {"status": "diverged"},
                                                               {"parents": [{"sha": HEAD}, {"sha": BASE}]}]), \
                patch.object(sync.review, "gh", return_value=b"" ) as update:
            sync.run()
            self.assertIn("expected_head_sha=" + HEAD, update.call_args.args)

    def test_confirmed_conflict_never_updates_branch(self):
        dirty = {**PR, "mergeable": False, "mergeable_state": "dirty"}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(Path(tmp) / "out")}), \
                    patch.object(sync, "current", side_effect=[dirty, dirty]), \
                    patch.object(sync.review, "api", side_effect=[dirty, {"status": "diverged"}]), \
                    patch.object(sync.review, "pages", return_value=[[]]), \
                    patch.object(sync.review, "gh", return_value=b"" ) as gh:
                sync.run()
                self.assertNotIn("update-branch", str(gh.call_args))
                self.assertIn("conflict=true", (Path(tmp) / "out").read_text())

    def test_unknown_mergeability_does_not_invoke_ai(self):
        unknown = {**PR, "mergeable": None, "mergeable_state": "unknown"}
        with patch.dict(os.environ, ENV), patch.object(sync, "current", return_value=unknown), \
                patch.object(sync.review, "api", side_effect=[unknown, {"status": "diverged"}]), \
                patch.object(sync.time, "sleep"), patch.object(sync.review, "gh") as gh:
            with self.assertRaises(ValueError):
                sync.run()
            gh.assert_not_called()

    def test_stale_head_before_update_reconciles_without_write(self):
        clean = {**PR, "mergeable": True}
        moved = copy.deepcopy(clean)
        moved["head"]["sha"] = NEW
        with patch.dict(os.environ, ENV), patch.object(sync, "current", side_effect=[clean, moved, moved]), \
                patch.object(sync.review, "api", side_effect=[clean, {"status": "diverged"},
                                                               {"status": "ahead"}]), \
                patch.object(sync.review, "gh") as gh:
            sync.run()
            gh.assert_not_called()

    def test_handover_requires_exact_snapshot_and_green_checks(self):
        draft = {**PR, "draft": True}
        env = {**ENV, "EXPECTED_HEAD": HEAD, "EXPECTED_BASE": BASE,
               "REQUIRED_CHECKS": '["CI"]'}
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", side_effect=[draft, PR]), \
                patch.object(handover.review, "check_pr"), \
                patch.object(handover.review, "required_checks_green", return_value=True), \
                patch.object(handover.subprocess, "check_call") as ready:
            handover.handover()
            ready.assert_called_once()
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "check_pr"), \
                patch.object(handover.review, "required_checks_green", return_value=False), \
                patch.object(handover.subprocess, "check_call") as ready:
            with self.assertRaises(ValueError):
                handover.handover()
            ready.assert_not_called()

    def test_review_draft_transition_requires_authorised_origin(self):
        reviewed = {**PR, "draft": True}
        with patch.dict(os.environ, {**ENV, "GITHUB_RUN_ATTEMPT": "1"}), \
                patch.object(sync.review, "pr", side_effect=[PR, reviewed]), \
                patch.object(sync.review, "check_pr"), \
                patch.object(sync.review, "assert_chain_origin"), \
                patch.object(sync.review.subprocess, "check_call") as draft:
            sync.review.draft_for_review()
            draft.assert_called_once()
        with patch.dict(os.environ, {**ENV, "GITHUB_RUN_ATTEMPT": "1"}), \
                patch.object(sync.review, "pr", return_value=PR), \
                patch.object(sync.review, "check_pr"), \
                patch.object(sync.review, "assert_chain_origin", side_effect=ValueError("untrusted")), \
                patch.object(sync.review.subprocess, "check_call") as draft:
            with self.assertRaises(ValueError):
                sync.review.draft_for_review()
            draft.assert_not_called()


if __name__ == "__main__":
    unittest.main()
