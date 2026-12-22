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
import assessments
HEAD, BASE, NEW = "a" * 40, "b" * 40, "c" * 40
REPO = "owner/example"
PR = {"number": 42, "state": "open", "merged": False, "draft": False,
      "user": {"login": "central-ai-publisher[bot]"},
      "body": "<!-- central-ai-generated-pr -->",
      "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
      "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}}
ENV = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE": "main",
       "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]", "PR_NUMBER": "42",
       # Discovery reads the event that woke the workflow. These tests
       # simulate their own pull requests, so they must not inherit the
       # runner's real event and scope away from the fixtures. A manual
       # dispatch is a full, non-continuous scan: exactly the fixture rows are
       # considered and draft/continuous-update deferrals stay opt-in per test.
       "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_EVENT_PATH": ""}


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.real_busy = sync.busy
        self.real_base_tip = sync.base_tip
        tip = patch.object(sync, "base_tip", return_value=BASE)
        self.tip = tip.start()
        self.addCleanup(tip.stop)
        worker = patch.object(sync, "busy", return_value=False)
        self.busy = worker.start()
        self.addCleanup(worker.stop)

    def test_branch_writers_and_handover_share_queue(self):
        task = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        sync_workflow = (ROOT / ".github/workflows/sync-ready-prs.yml").read_text()
        review_workflow = (ROOT / ".github/workflows/bounded-review.yml").read_text()
        self.assertIn("group: central-ai-branch-${{ github.repository }}-${{ matrix.pr }}", sync_workflow)
        self.assertIn("group: central-ai-branch-${{ github.repository }}-${{ inputs.pr_number }}", review_workflow)
        self.assertIn("group: central-ai-branch-${{ github.repository }}-", task)
        self.assertIn("PR_DRAFT: 'true'", task)
        self.assertIn("Return ready PR to draft before agent work", task)
        self.assertIn("DRAFT_TOKEN: ${{ steps.draft-token.outputs.token }}", task)
        self.assertIn("Mint scoped draft-transition token", review_workflow)
        self.assertIn("DRAFT_TOKEN: ${{ steps.draft-token.outputs.token }}", review_workflow)
        self.assertIn("Dispatch bounded AI conflict remediation", sync_workflow)
        self.assertLess(review_workflow.index("  prepare1:"), review_workflow.index("  draft1:"))
        self.assertIn("needs.prepare1.outputs.comment_id != ''", review_workflow)
        recovery_workflow = (ROOT / ".github/workflows/reconcile-review.yml").read_text()
        self.assertIn("group: central-ai-branch-${{ github.repository }}-${{ matrix.pr }}", recovery_workflow)
        self.assertIn("handover.py recover", recovery_workflow)
        self.assertIn("merge.py", recovery_workflow)
        self.assertIn("merge_prs", recovery_workflow)
        self.assertIn("group: central-ai-merge-${{ github.repository }}-${{ inputs.approved_base }}", recovery_workflow)
        self.assertIn("if: always() && needs.discover_handover.result == 'success'", recovery_workflow)
        self.assertIn("conflict_head:$head,conflict_base:$base", task)
        self.assertIn("CONFLICT_TARGET_SHA: ${{ inputs.conflict_base }}", task)

    def test_example_uses_completion_wakeups_with_scheduled_fallback(self):
        caller = (ROOT / "examples/sync-ready-prs.yml").read_text()
        self.assertIn("workflows: [OpenCode AI task, Adversarial AI review routing]", caller)
        self.assertIn("types: [completed]", caller)
        self.assertIn("cron: '17 * * * *'", caller)
        self.assertIn("if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)", caller)

    def test_examples_avoid_blocked_pr_target_and_frequent_sweeps(self):
        for name in ("reconcile-review.yml", "sync-ready-prs.yml"):
            caller = (ROOT / "examples" / name).read_text()
            self.assertNotIn("pull_request_target:", caller)
        reconcile = (ROOT / "examples/reconcile-review.yml").read_text()
        self.assertIn("cron: '7 * * * *'", reconcile)
        self.assertNotIn("2-59/5", reconcile)
        self.assertIn("workflow_run:", reconcile)
        self.assertIn("workflow_dispatch:", reconcile)
        self.assertIn("push:", reconcile)

    def test_revision_draft_transition_rechecks_head_before_mutating(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "gh"
            calls = Path(tmp) / "calls"
            stub.write_text('#!/bin/sh\ncase "$2" in */git/ref/heads/*) printf "%s\\n" "$LIVE_BASE";; *) if [ "$1" = api ]; then cat "$PR_FIXTURE"; else echo "$GH_TOKEN $*" >> "$CALLS"; fi;; esac\n')
            stub.chmod(0o755)
            fixture = Path(tmp) / "pr.json"
            env = {**os.environ, **ENV, "EXPECTED_PR_AUTHOR": ENV["AUTOMATION_PR_AUTHOR"],
                   "EXPECTED_HEAD": HEAD, "EXPECTED_BASE": "main", "PR_FIXTURE": str(fixture),
                   "CALLS": str(calls), "DRAFT_TOKEN": "app-token",
                   "PATH": tmp + os.pathsep + os.environ["PATH"]}
            script = ROOT / "scripts/opencode-ai-task/return-to-draft.sh"
            fixture.write_text(json.dumps(PR))
            subprocess.run(["bash", str(script)], env=env, check=True)
            self.assertIn("app-token pr ready 42 --undo", calls.read_text())
            calls.write_text("")
            changed = copy.deepcopy(PR)
            changed["head"]["sha"] = NEW
            fixture.write_text(json.dumps(changed))
            self.assertNotEqual(subprocess.run(["bash", str(script)], env=env, capture_output=True).returncode, 0)
            self.assertEqual(calls.read_text(), "")
            fixture.write_text(json.dumps(PR))
            self.assertNotEqual(subprocess.run(["bash", str(script)],
                                               env={**env, "EXPECTED_BASE_SHA": NEW},
                                               capture_output=True).returncode, 0)
            self.assertEqual(calls.read_text(), "")
            # Stale PR base metadata is harmless when the authoritative ref
            # matches the exact confirmed conflict base.
            subprocess.run(["bash", str(script)],
                           env={**env, "EXPECTED_BASE_SHA": NEW, "LIVE_BASE": NEW},
                           check=True)
            self.assertIn("app-token pr ready 42 --undo", calls.read_text())

    def test_discovery_keeps_owner_holds_and_admits_automation_drafts(self):
        rows = [PR, {**PR, "number": 43, "draft": True},
                {**PR, "number": 47, "draft": True},
                {**PR, "number": 46, "labels": [{"name": "ai-no-merge"}]},
                {**PR, "number": 44, "head": {**PR["head"], "repo": {"full_name": "other/fork"}}},
                {**PR, "number": 45, "user": {"login": "other"}}]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {**ENV, "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main",
                   "GITHUB_OUTPUT": str(output)}
            # Continuous wake-ups admit automation drafts (they are not owner
            # holds) but still skip owner-converted drafts and merge holds.
            with patch.dict(os.environ, env), \
                    patch.object(sync.review, "pages", return_value=[rows]), \
                    patch.object(sync.review, "owner_draft_hold",
                                 side_effect=lambda p: p["number"] == 47):
                sync.discover()
            self.assertIn("prs=[42,43]", output.read_text())
            output.write_text("")
            # A manual dispatch can still update held work on demand, so the
            # landing lane remains reachable without continuous synchronization.
            with patch.dict(os.environ, {**env, "GITHUB_EVENT_NAME": "workflow_dispatch"}), \
                    patch.object(sync.review, "pages", return_value=[rows]), \
                    patch.object(sync.review, "owner_draft_hold",
                                 side_effect=lambda p: p["number"] == 47):
                sync.discover()
            self.assertIn("prs=[42,43,47,46]", output.read_text())
            output.write_text("")
            with patch.dict(os.environ, {**env, "GITHUB_EVENT_NAME": "pull_request_target",
                                      "EVENT_ACTION": "ready_for_review", "EVENT_BASE": "main", "EVENT_PR": "45"}), \
                    patch.object(sync.review, "pages", return_value=[rows]):
                sync.discover()
            self.assertIn("prs=[]", output.read_text())

            output.write_text("")
            with patch.dict(os.environ, {**env, "GITHUB_EVENT_NAME": "pull_request_target",
                                      "EVENT_ACTION": "ready_for_review", "EVENT_BASE": "main", "EVENT_PR": "43"}), \
                    patch.object(sync.review, "pages", return_value=[rows]):
                sync.discover()
            # An explicit ready-for-review handover is not a continuous wake-up.
            self.assertIn("prs=[43]", output.read_text())

    def test_active_draft_is_deferred_without_mutation(self):
        draft = {**PR, "draft": True}
        self.busy.return_value = True
        with patch.dict(os.environ, ENV), patch.object(sync, "current", return_value=draft), \
                patch.object(sync.review, "api", side_effect=[draft, {"status": "diverged"}]), \
                patch.object(sync.review, "gh") as gh:
            sync.run()
            gh.assert_not_called()

    def test_implementation_checkpoint_is_deferred_without_mutation(self):
        pending = {**PR, "draft": True,
                   "body": PR["body"] + "\n<!-- central-ai-implementation-pending -->"}
        comment = {"id": 1, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                   "body": f"<!-- central-ai-implementation issue=3 phase=checkpoint attempt=1 max=3 head={HEAD} checkpoint={HEAD} run=1 -->\n### status"}
        with patch.dict(os.environ, ENV), patch.object(sync, "current", return_value=pending), \
                patch.object(sync.review, "api", side_effect=[pending, {"status": "diverged"}]), \
                patch.object(sync.review, "pages", return_value=[[comment]]), \
                patch.object(sync.review, "gh") as gh:
            sync.run()
            gh.assert_not_called()

    def test_idle_draft_can_merge_without_promotion(self):
        draft = {**PR, "draft": True, "mergeable": True}
        updated = copy.deepcopy(draft)
        updated["head"]["sha"] = NEW
        with patch.dict(os.environ, ENV), patch.object(sync, "current", side_effect=[draft, draft, updated]), \
                patch.object(sync.review, "api", side_effect=[draft, {"status": "diverged"},
                                                               {"parents": [{"sha": HEAD}, {"sha": BASE}]}]), \
                patch.object(sync.review, "gh") as gh:
            sync.run()
            self.assertIn("expected_head_sha=" + HEAD, gh.call_args.args)
            self.assertTrue(updated["draft"])

    def test_stale_pr_base_never_claims_current(self):
        # The PR API may still describe an earlier base after main advances.
        stale = {**PR, "mergeable": True}
        merged = copy.deepcopy(stale)
        merged["head"]["sha"] = "d" * 40
        self.tip.return_value = NEW
        with patch.dict(os.environ, ENV), patch.object(sync, "current", side_effect=[stale, stale, merged]), \
                patch.object(sync.review, "api", side_effect=[stale, {"status": "diverged"},
                                                               {"status": "ahead"},
                                                               {"parents": [{"sha": HEAD}, {"sha": NEW}]}]) as api, \
                patch.object(sync.time, "sleep"), patch.object(sync.review, "gh") as gh:
            sync.run()
            self.assertIn(f"/compare/{NEW}...{HEAD}", api.call_args_list[1].args[0])
            self.assertIn("expected_head_sha=" + HEAD, gh.call_args.args)

    def test_two_rapid_base_advances_converge_without_rewriting_history(self):
        first = {**PR, "mergeable": True}
        middle = copy.deepcopy(first)
        middle["head"]["sha"] = "d" * 40
        final = copy.deepcopy(middle)
        final["head"]["sha"] = "e" * 40
        base = [BASE]
        self.tip.side_effect = lambda: base[0]

        def update(*args):
            if base[0] == BASE:
                base[0] = NEW
            return b""

        with patch.dict(os.environ, ENV), \
                patch.object(sync, "current", side_effect=[first, first, middle,
                                                            middle, middle, final]), \
                patch.object(sync.review, "api", side_effect=[
                    first, {"status": "diverged"},
                    {"parents": [{"sha": HEAD}, {"sha": BASE}]},
                    {"status": "diverged"},
                    {"status": "ahead"},
                    {"parents": [{"sha": middle["head"]["sha"]}, {"sha": NEW}]}
                ]) as api, patch.object(sync.review, "gh", side_effect=update) as gh:
            sync.run()
        self.assertEqual(gh.call_count, 2)
        self.assertIn("expected_head_sha=" + HEAD, gh.call_args_list[0].args)
        self.assertIn("expected_head_sha=" + middle["head"]["sha"], gh.call_args_list[1].args)
        self.assertIn(f"/compare/{NEW}...{middle['head']['sha']}", api.call_args_list[3].args[0])

    def test_authoritative_base_ref(self):
        with patch.dict(os.environ, ENV), patch.object(sync.review, "api", return_value={"object": {"sha": NEW}}) as api:
            self.assertEqual(self.real_base_tip(), NEW)
            api.assert_called_once_with(f"repos/{REPO}/git/ref/heads/main")

    def test_task_run_matching_is_attributable_only(self):
        for title in ("AI task issue #3", "AI task issue #3 claim 901", "AI task PR #42"):
            self.assertTrue(sync.active_task_for([{"display_title": title}], PR))
        for title in ("Close AI CI remediation for PR #42", "legacy run",
                      "AI task issue #42", "AI task PR #3"):
            with self.subTest(title=title):
                self.assertFalse(sync.active_task_for([{"display_title": title}], PR))

    def test_busy_reads_actions_using_caller_token(self):
        env = {**ENV, "CALLER_WORKFLOW": "opencode-ai-task.yml",
               "GH_TOKEN": "app-token", "ACTIONS_READ_TOKEN": "actions-token"}
        def pages(endpoint):
            self.assertEqual(os.environ["GH_TOKEN"], "actions-token")
            self.assertIn("/actions/workflows/", endpoint)
            return [{"workflow_runs": [{"display_title": "AI task issue #3"}]}]
        with patch.dict(os.environ, env), patch.object(sync.review, "pages", side_effect=pages):
            self.assertTrue(self.real_busy(PR))
            self.assertEqual(os.environ["GH_TOKEN"], "app-token")

    def test_unattributable_active_task_does_not_starve_other_prs(self):
        env = {**ENV, "CALLER_WORKFLOW": "opencode-ai-task.yml",
               "GH_TOKEN": "app-token", "ACTIONS_READ_TOKEN": "actions-token"}
        def pages(endpoint):
            if "opencode-ai-task.yml" in endpoint:
                return [{"workflow_runs": [{"display_title": "OpenCode AI task"}]}]
            return [{"workflow_runs": []}]
        with patch.dict(os.environ, env), patch.object(sync.review, "pages", side_effect=pages):
            self.assertFalse(self.real_busy(PR))

    def test_active_review_run_still_defers_synchronisation(self):
        env = {**ENV, "CALLER_WORKFLOW": "opencode-ai-task.yml",
               "GH_TOKEN": "app-token", "ACTIONS_READ_TOKEN": "actions-token"}
        def pages(endpoint):
            if "adversarial-review.yml" in endpoint:
                return [{"workflow_runs": [{"display_title": "AI review PR #42"}]}]
            return [{"workflow_runs": []}]
        with patch.dict(os.environ, env), patch.object(sync.review, "pages", side_effect=pages):
            self.assertTrue(self.real_busy(PR))

    def test_task_caller_run_names_are_attributable(self):
        for name in ("generic-opencode-ai-task.yml", "custom-environment-opencode-ai-task.yml"):
            text = (ROOT / "examples" / name).read_text()
            self.assertIn("AI task issue #", text)
            self.assertIn("AI task PR #", text)

    def test_completion_event_revisits_existing_prs(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, {**ENV, "GITHUB_EVENT_NAME": "workflow_run", "EVENT_ACTION": "completed", "GITHUB_OUTPUT": str(output)}), \
                    patch.object(sync.review, "pages", return_value=[[PR]]):
                sync.discover()
            self.assertIn("prs=[42]", output.read_text())

    def test_completion_event_targets_only_the_finished_branch(self):
        other = copy.deepcopy(PR)
        other["number"] = 43
        other["head"]["ref"] = "ai/issue-4"
        rows = [PR, other]
        cases = [
            ("AI review PR #43", "prs=[43]"),
            ("AI task PR #42", "prs=[42]"),
            ("Close AI CI remediation for PR #43", "prs=[43]"),
            ("AI task issue #3", "prs=[42]"),
            # An unattributable title keeps the conservative full sweep.
            ("Some consumer workflow", "prs=[42,43]"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            event = Path(tmp) / "event.json"
            env = {**ENV, "GITHUB_EVENT_NAME": "workflow_run", "EVENT_ACTION": "completed",
                   "GITHUB_OUTPUT": str(output), "GITHUB_EVENT_PATH": str(event)}
            for title, expected in cases:
                with self.subTest(title=title):
                    output.write_text("")
                    event.write_text(json.dumps({"workflow_run": {"display_title": title}}))
                    with patch.dict(os.environ, env), \
                            patch.object(sync.review, "pages", return_value=[rows]):
                        sync.discover()
                    self.assertIn(expected, output.read_text())
            output.write_text("")
            event.write_text("{not json")
            with patch.dict(os.environ, env), \
                    patch.object(sync.review, "pages", return_value=[rows]):
                sync.discover()
            self.assertIn("prs=[42,43]", output.read_text())

    def test_recent_conflict_reservation_and_escalation_suppress_dispatch(self):
        from datetime import datetime, timezone
        url = f"https://api.github.com/repos/{REPO}/issues/42"
        now = datetime.now(timezone.utc).isoformat()
        identity = "d" * 64
        c = {"id": 1, "issue_url": url, "created_at": now, "updated_at": now,
             "user": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"},
             "body": f"<!-- central-ai-sync-dispatch pr=42 head={HEAD} base={BASE} identity={identity} attempt=1 -->\nReserved bounded conflict remediation dispatch."}
        terminal = {"id": 2, "issue_url": url, "created_at": now, "updated_at": now,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "body": f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=3 max=3 status=escalated run=9 head={HEAD} kind=conflict identity={identity} -->\nRemediation paused."}
        with patch.dict(os.environ, ENV), patch.object(sync.review, "gh") as gh:
            self.assertFalse(sync.reserve_conflict(PR, [c], BASE, identity)[0])
            self.assertFalse(sync.reserve_conflict(PR, [terminal], BASE, identity)[0])
            gh.assert_not_called()

    def test_ci_escalation_never_pauses_conflict_recovery(self):
        from datetime import datetime, timezone
        url = f"https://api.github.com/repos/{REPO}/issues/42"
        now = datetime.now(timezone.utc).isoformat()
        identity = "d" * 64
        ci = {"id": 2, "issue_url": url, "created_at": now, "updated_at": now,
              "user": {"login": "github-actions[bot]", "type": "Bot"},
              "body": f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=3 max=3 status=escalated run=9 head={HEAD} -->\nRemediation paused."}
        with patch.dict(os.environ, ENV), patch.object(sync.review, "gh", return_value=b"") as gh:
            dispatched, _, _ = sync.reserve_conflict(PR, [ci], BASE, identity)
            self.assertTrue(dispatched)
            self.assertIn(f"identity={identity} attempt=1", gh.call_args.args[-1])

    def test_changed_conflict_identity_reopens_dispatch_but_identical_does_not(self):
        from datetime import datetime, timezone
        url = f"https://api.github.com/repos/{REPO}/issues/42"
        now = datetime.now(timezone.utc).isoformat()
        old, new = "d" * 64, "e" * 64
        terminal = {"id": 2, "issue_url": url, "created_at": now, "updated_at": now,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "body": f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=3 max=3 status=escalated run=9 head={HEAD} kind=conflict identity={old} -->\nRemediation paused."}
        with patch.dict(os.environ, ENV), patch.object(sync.review, "gh", return_value=b"") as gh:
            self.assertFalse(sync.reserve_conflict(PR, [terminal], BASE, old)[0])
            self.assertTrue(sync.reserve_conflict(PR, [terminal], BASE, new)[0])
            self.assertEqual(gh.call_count, 1)

    def test_duplicate_conflict_events_reuse_one_reservation(self):
        from datetime import datetime, timezone
        url = f"https://api.github.com/repos/{REPO}/issues/42"
        now = datetime.now(timezone.utc).isoformat()
        identity = "d" * 64
        with patch.dict(os.environ, ENV), patch.object(sync.review, "gh", return_value=b"") as gh:
            self.assertTrue(sync.reserve_conflict(PR, [], BASE, identity)[0])
            posted = {"id": 5, "issue_url": url, "created_at": now, "updated_at": now,
                      "user": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"},
                      "body": gh.call_args.args[-1].split("body=", 1)[1]}
            self.assertFalse(sync.reserve_conflict(PR, [posted], BASE, identity)[0])
        self.assertEqual(gh.call_count, 1)

    def test_conflict_dispatch_budget_is_bounded_per_identity_and_head(self):
        from datetime import datetime, timezone, timedelta
        url = f"https://api.github.com/repos/{REPO}/issues/42"
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=2000)).isoformat()
        def row(i, base, identity, attempt):
            return {"id": i, "issue_url": url, "created_at": stamp, "updated_at": stamp,
                    "user": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"},
                    "body": f"<!-- central-ai-sync-dispatch pr=42 head={HEAD} base={base} identity={identity} attempt={attempt} -->\nReserved."}
        identity = "d" * 64
        with patch.dict(os.environ, ENV), patch.object(sync.review, "gh", return_value=b"") as gh:
            self.assertFalse(sync.reserve_conflict(PR, [row(1, BASE, identity, 3)], BASE, identity)[0])
            exhausted = {"id": 9, "issue_url": url, "created_at": stamp, "updated_at": stamp,
                         "user": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"},
                         "body": gh.call_args.args[-1].split("body=", 1)[1]}
            gh.reset_mock()
            self.assertFalse(sync.reserve_conflict(PR, [row(1, BASE, identity, 3), exhausted], BASE, identity)[0])
            gh.assert_not_called()
            rows = [row(i, f"{i:040x}", f"{i:064x}", 1) for i in range(1, 7)]
            self.assertFalse(sync.reserve_conflict(PR, rows, BASE, identity)[0])

    def test_conflict_identity_changes_only_with_conflict_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], env=env).decode().strip()
            git("init", "-q", "-b", "main")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.com")
            (root / "f").write_text("a\nb\nc\n")
            (root / "other").write_text("x\n")
            git("add", ".")
            git("commit", "-qm", "original")
            git("switch", "-qc", "feature")
            (root / "f").write_text("a\nfeature\nc\n")
            git("commit", "-qam", "feature")
            head = git("rev-parse", "HEAD")
            git("switch", "-q", "main")
            (root / "f").write_text("a\nupstream\nc\n")
            git("commit", "-qam", "upstream")
            first = git("rev-parse", "HEAD")
            (root / "other").write_text("y\n")
            git("commit", "-qam", "unrelated")
            second = git("rev-parse", "HEAD")
            # Issue #213: unrelated edits in the SAME file, outside the
            # conflicting section and line shifts, must not change identity.
            (root / "f").write_text("a\nupstream\nc\nunrelated trailing\n")
            git("commit", "-qam", "unrelated same-file append")
            same_file = git("rev-parse", "HEAD")
            (root / "f").write_text("shifted\na\nupstream\nc\nunrelated trailing\n")
            git("commit", "-qam", "unrelated same-file line shift")
            shifted = git("rev-parse", "HEAD")
            (root / "f").write_text("a\nupstream changed\nc\n")
            git("commit", "-qam", "touches conflict")
            third = git("rev-parse", "HEAD")
            one = sync.pinned_conflict_identity(tmp, head, first, env)
            self.assertRegex(one, r"^[0-9a-f]{64}$")
            self.assertEqual(one, sync.pinned_conflict_identity(tmp, head, second, env))
            self.assertEqual(one, sync.pinned_conflict_identity(tmp, head, same_file, env))
            self.assertEqual(one, sync.pinned_conflict_identity(tmp, head, shifted, env))
            self.assertNotEqual(one, sync.pinned_conflict_identity(tmp, head, third, env))

    def test_conflict_section_identity_is_structural_and_conservative(self):
        first = b"<<<<<<< a\nleft\n=======\nright\n>>>>>>> b\n"
        relabelled = b"<<<<<<< other\nleft\n=======\nright\n>>>>>>> label\nclean context\n"
        self.assertEqual(sync.conflict_identity_content(first),
                         sync.conflict_identity_content(relabelled))
        self.assertNotEqual(sync.conflict_identity_content(first),
                            sync.conflict_identity_content(first.replace(b"right", b"changed")))
        two = first + b"middle\n" + first
        self.assertNotEqual(sync.conflict_identity_content(first),
                            sync.conflict_identity_content(two))
        self.assertNotEqual(sync.conflict_identity_content(two),
                            sync.conflict_identity_content(first + b"middle\n" + first.replace(b"left", b"L")))
        # Ambiguous, unterminated and binary content fall back to full content.
        for blob in (b"<<<<<<< a\nleft\n", b"\x00<<<<<<< a\nleft\n=======\nright\n>>>>>>> b\n",
                     b"<<<<<<< a\nleft\n=======\nright\n=======\nmore\n>>>>>>> b\n"):
            self.assertIsNone(sync.conflict_sections(blob))
            self.assertTrue(sync.conflict_identity_content(blob).startswith(b"unparsed\0"))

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

    def test_confirmed_draft_conflict_dispatches_without_updating_branch(self):
        dirty = {**PR, "draft": True, "mergeable": False, "mergeable_state": "dirty"}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(Path(tmp) / "out")}), \
                    patch.object(sync, "current", side_effect=[dirty, dirty, dirty]), \
                    patch.object(sync.review, "api", side_effect=[dirty, {"status": "diverged"}]), \
                    patch.object(sync.review, "pages", return_value=[[]]), \
                    patch.object(sync, "probe_conflict", return_value="d" * 64), \
                    patch.object(sync.review, "gh", return_value=b"" ) as gh:
                sync.run()
                self.assertNotIn("update-branch", str(gh.call_args))
                self.assertIn("conflict=true", (Path(tmp) / "out").read_text())

    def test_conflict_dispatch_is_blocked_with_a_specific_reason(self):
        from datetime import datetime, timezone
        dirty = {**PR, "draft": True, "mergeable": False, "mergeable_state": "dirty"}
        identity = "d" * 64
        url = f"https://api.github.com/repos/{REPO}/issues/42"
        now = datetime.now(timezone.utc).isoformat()
        terminal = {"id": 2, "issue_url": url, "created_at": now, "updated_at": now,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "body": f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=3 max=3 status=escalated run=9 head={HEAD} kind=conflict identity={identity} -->\nRemediation paused."}
        marker = {"id": 1, "issue_url": url, "created_at": now, "updated_at": now,
                  "user": {"login": ENV["AUTOMATION_PR_AUTHOR"], "type": "Bot"},
                  "body": f"<!-- central-ai-sync-conflict pr=42 head={HEAD} base={BASE} identity={identity} -->\nConflict confirmed."}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(output)}), \
                    patch.object(sync, "current", side_effect=[dirty, dirty, dirty]), \
                    patch.object(sync.review, "api", side_effect=[dirty, {"status": "diverged"}]), \
                    patch.object(sync.review, "pages", return_value=[[marker, terminal]]), \
                    patch.object(sync.review, "gh", return_value=b""):
                sync.run()
            text = output.read_text()
            self.assertIn("action=blocked", text)
            self.assertIn("escalated for this exact conflict", text)
            self.assertIn("owner", text.lower())
            self.assertNotIn("conflict=true", text)

    def test_continuous_update_can_be_disabled_without_losing_conflict_routing(self):
        clean = {**PR, "draft": True, "mergeable": True, "mergeable_state": "clean"}
        self.tip.return_value = NEW
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(output),
                                        "CONTINUOUS_UPDATE": "false"}), \
                    patch.object(sync, "current", return_value=clean), \
                    patch.object(sync.review, "api",
                                 side_effect=[clean, {"status": "behind"},
                                              {"status": "ahead"}]), \
                    patch.object(sync.review, "gh") as gh:
                sync.run()
            self.assertNotIn("update-branch", " ".join(str(c) for c in gh.call_args_list))
            self.assertIn("continuous synchronization disabled", output.read_text())

    def test_stale_dirty_base_after_native_rejection_uses_exact_probe(self):
        clean = {**PR, "draft": True, "mergeable": True, "mergeable_state": "clean"}
        dirty = {**clean, "mergeable": False, "mergeable_state": "dirty"}
        self.tip.return_value = NEW
        rejected = subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 422")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(output)}), \
                    patch.object(sync, "current", side_effect=[clean, clean, dirty, dirty]), \
                    patch.object(sync.review, "api", side_effect=[clean, {"status": "diverged"},
                                                                   {"status": "ahead"}]), \
                    patch.object(sync.review, "pages", return_value=[[]]), \
                    patch.object(sync, "probe_conflict", return_value="d" * 64) as probe, \
                    patch.object(sync.review, "gh", side_effect=[rejected, b"", b""]) as gh:
                sync.run()
            probe.assert_called_once_with(HEAD, NEW)
            self.assertIn("conflict=true", output.read_text())
            self.assertIn("base=" + NEW, output.read_text())
            self.assertEqual(sum("update-branch" in str(call) for call in gh.call_args_list), 1)
            self.assertIn("base=" + NEW, str(gh.call_args_list[-1]))

    def test_stale_dirty_but_clean_exact_merge_never_dispatches(self):
        dirty = {**PR, "mergeable": False, "mergeable_state": "dirty"}
        self.tip.return_value = NEW
        with patch.dict(os.environ, ENV), patch.object(sync, "current", return_value=dirty), \
                patch.object(sync.review, "api", side_effect=[dirty, {"status": "diverged"}]), \
                patch.object(sync.review, "pages", return_value=[[]]), \
                patch.object(sync, "probe_conflict", return_value=None), \
                patch.object(sync, "report_conflict") as report, \
                patch.object(sync.review, "gh", side_effect=subprocess.CalledProcessError(1, ["gh"])):
            with self.assertRaisesRegex(ValueError, "exact snapshot merges cleanly"):
                sync.run()
            report.assert_not_called()

    def test_changed_head_during_exact_probe_never_dispatches_stale_pair(self):
        dirty = {**PR, "mergeable": False, "mergeable_state": "dirty"}
        moved = copy.deepcopy(dirty)
        moved["head"]["sha"] = "d" * 40
        self.tip.return_value = NEW
        with patch.dict(os.environ, ENV), \
                patch.object(sync, "current", side_effect=[dirty, dirty, moved, moved]), \
                patch.object(sync.review, "api", side_effect=[dirty, {"status": "diverged"}, {"status": "ahead"}]), \
                patch.object(sync.review, "pages", return_value=[[]]), \
                patch.object(sync, "probe_conflict", return_value="d" * 64), \
                patch.object(sync, "report_conflict") as report, \
                patch.object(sync.review, "gh", side_effect=subprocess.CalledProcessError(1, ["gh"])):
            sync.run()
            report.assert_not_called()

    def test_real_git_exact_conflict_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], env=env).decode().strip()
            git("init", "-q", "-b", "main")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.com")
            (root / "source").write_text("original\n")
            git("add", ".")
            git("commit", "-qm", "original")
            original = git("rev-parse", "HEAD")
            git("switch", "-qc", "feature")
            (root / "source").write_text("feature\n")
            git("commit", "-qam", "feature")
            head = git("rev-parse", "HEAD")
            git("switch", "-q", "main")
            (root / "source").write_text("upstream\n")
            git("commit", "-qam", "upstream")
            base = git("rev-parse", "HEAD")
            self.assertTrue(sync.pinned_merge_conflict(root, head, base, env))
            self.assertFalse(sync.pinned_merge_conflict(root, head, original, env))
            self.assertEqual(git("rev-parse", "HEAD"), base)
            self.assertEqual(git("status", "--porcelain"), "")
            with self.assertRaises(ValueError):
                sync.pinned_merge_conflict(root, "f" * 40, base, env)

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
               "EXPECTED_REQUEST_ID": "7", "EXPECTED_CLAIM_ID": "8",
               "EXPECTED_ROUND": "1", "EXPECTED_CONTEXT_DIGEST": "d" * 64,
               "EXPECTED_AUTO_MERGE": "0", "AUTO_MERGE_TOKEN": "app-token",
               "REQUIRED_CHECKS": '["CI"]', "HANDOVER_TOKEN": "app-token", "CENTRAL_SHA": "f" * 40}
        issue_url = f"https://api.github.com/repos/{REPO}/issues/42"
        request = {"id": 7, "issue_url": issue_url, "created_at": "2026-12-06T09:00:00Z",
                   "updated_at": "2026-12-06T09:00:00Z",
                   "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "body": f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={HEAD} base={BASE} -->\nIndependent review requested by the trusted workflow."}
        claim = {"id": 8, "issue_url": issue_url,
                 "user": {"login": "github-actions[bot]", "type": "Bot"},
                 "body": f"<!-- central-ai-advisory-review comment=7 -->\n### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n```text\nCoverage: 1 file\n<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={'d'*64} merge=0 -->"}
        status = {"id": 9, "issue_url": issue_url, "created_at": "2026-12-06T09:05:00Z",
                  "updated_at": "2026-12-06T09:05:00Z",
                  "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "body": f"<!-- central-ai-chain-status run=11 -->\n<!-- central-ai-handover-pending head={HEAD} base={BASE} request=7 claim=8 round=1 digest={'d'*64} merge=0 -->"}
        obj = {"requirements": [{"requirement": "Preserve behaviour", "source": "issue #3",
                                  "status": "met", "evidence": "a.py", "correction": ""}],
               "findings": [], "verdict": "pass", "coverage": ["a.py"], "limitations": []}
        assessment = {**status, "id": 11, "body": assessments.record(
            obj, "8", HEAD, BASE, "d" * 64, env["CENTRAL_SHA"], "1" * 40,
            {"a.py": "2" * 40}, chain_ready=True)}
        rows = [request, claim, status, assessment]
        def api(endpoint):
            return {f"repos/{REPO}/issues/comments/7": request,
                    f"repos/{REPO}/issues/comments/8": claim}[endpoint]
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", side_effect=[draft, draft, draft, PR]), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[rows]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.review, "review_context", return_value={}), \
                patch.object(handover.review, "context_digest", return_value="d" * 64), \
                patch.object(handover.review, "required_checks_green", return_value=True), \
                patch("auto_merge.native", return_value={"autoMergeRequest": None}), \
                patch.object(handover.subprocess, "check_call") as ready:
            handover.handover()
            ready.assert_called_once()
            self.assertEqual(ready.call_args.kwargs["env"]["GH_TOKEN"], "app-token")
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[rows]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.review, "review_context", return_value={}), \
                patch.object(handover.review, "context_digest", return_value="d" * 64), \
                patch.object(handover.review, "required_checks_green", return_value=True), \
                patch.object(handover.review, "owner_draft_hold", return_value=True), \
                patch("auto_merge.native", return_value={"autoMergeRequest": None}), \
                patch.object(handover.subprocess, "check_call") as ready:
            handover.handover()
            ready.assert_not_called()
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[rows]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.review, "review_context", return_value={}), \
                patch.object(handover.review, "context_digest", return_value="e" * 64), \
                patch.object(handover.subprocess, "check_call") as ready:
            with self.assertRaisesRegex(ValueError, "discussion changed"):
                handover.handover()
            ready.assert_not_called()
        with patch.dict(os.environ, {**env, "CENTRAL_SHA": "e" * 40}), \
                patch.object(handover.assessments, "review_policy_identity", return_value=None), \
                patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[rows]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.review, "review_context", return_value={}), \
                patch.object(handover.review, "context_digest", return_value="d" * 64), \
                patch.object(handover.subprocess, "check_call") as ready:
            with self.assertRaisesRegex(ValueError, "acceptance record is missing or stale"):
                handover.handover()
            ready.assert_not_called()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            with patch.dict(os.environ, {**env, "CENTRAL_SHA": "e" * 40, "GITHUB_OUTPUT": str(output)}), \
                    patch.object(handover.assessments, "review_policy_identity", return_value=None), \
                    patch.object(handover.review, "pages", side_effect=[[[draft]], [rows]]):
                handover.candidates()
            self.assertEqual(output.read_text(), "prs=[]\nmerge_prs=[]\n")
        with patch.dict(os.environ, {**env, "CENTRAL_SHA": "e" * 40}), \
                patch.object(handover.assessments, "review_policy_identity", return_value=None), \
                patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "pages", return_value=[rows]), \
                patch.object(handover, "handover") as retry:
            handover.recover()
            retry.assert_not_called()
        owner_command = {"id": 10, "created_at": "2026-12-06T09:03:00Z",
                         "user": {"login": "r0w4n", "type": "User"}, "body": "/ai review"}
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[rows + [owner_command]]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.subprocess, "check_call") as ready:
            with self.assertRaisesRegex(ValueError, "superseded"):
                handover.handover()
            ready.assert_not_called()
        with patch.dict(os.environ, env), patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "check_pr", return_value={"body": "issue"}), \
                patch.object(handover.review, "pages", return_value=[rows]), \
                patch.object(handover.review, "api", side_effect=api), \
                patch.object(handover.review, "review_context", return_value={}), \
                patch.object(handover.review, "context_digest", return_value="d" * 64), \
                patch.object(handover.review, "required_checks_green", return_value=False), \
                patch.object(handover.subprocess, "check_call") as ready:
            with self.assertRaisesRegex(ValueError, "Required checks"):
                handover.handover()
            ready.assert_not_called()

    def test_review_draft_transition_requires_authorised_origin(self):
        reviewed = {**PR, "draft": True}
        request = {"body": f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={HEAD} base={BASE} -->\nIndependent review requested by the trusted workflow.",
                   "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": f"https://api.github.com/repos/{REPO}/issues/42"}
        env = {**ENV, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "11",
               "DRAFT_TOKEN": "app-token", "GH_TOKEN": "read-token",
               "EXPECTED_HEAD": HEAD, "EXPECTED_BASE": BASE, "REVIEW_REQUEST_ID": "7"}
        with patch.dict(os.environ, env), \
                patch.object(sync.review, "pr", side_effect=[PR, reviewed]), \
                patch.object(sync.review, "check_pr"), \
                patch.object(sync.review, "assert_chain_origin"), \
                patch.object(sync.review, "api", return_value=request), \
                patch.object(sync.review, "pages", return_value=[[]]), \
                patch.object(sync.review.subprocess, "check_call") as draft:
            sync.review.draft_for_review()
            draft.assert_called_once()
            self.assertEqual(draft.call_args.kwargs["env"]["GH_TOKEN"], "app-token")
        with patch.dict(os.environ, env), \
                patch.object(sync.review, "pr", return_value=PR), \
                patch.object(sync.review, "check_pr"), \
                patch.object(sync.review, "assert_chain_origin", side_effect=ValueError("untrusted")), \
                patch.object(sync.review.subprocess, "check_call") as draft:
            with self.assertRaises(ValueError):
                sync.review.draft_for_review()
            draft.assert_not_called()
        with patch.dict(os.environ, {**env, "EXPECTED_HEAD": NEW}), \
                patch.object(sync.review, "pr", return_value=PR), \
                patch.object(sync.review, "check_pr"), \
                patch.object(sync.review, "assert_chain_origin"), \
                patch.object(sync.review.subprocess, "check_call") as draft:
            with self.assertRaisesRegex(ValueError, "snapshot changed"):
                sync.review.draft_for_review()
            draft.assert_not_called()
        # An already-draft PR needs no transition, so a base moved since the
        # chain was pinned is a no-op rather than a failed review.
        with patch.dict(os.environ, {**env, "EXPECTED_HEAD": NEW}), \
                patch.object(sync.review, "pr", return_value={**PR, "draft": True}), \
                patch.object(sync.review, "check_pr"), \
                patch.object(sync.review, "assert_chain_origin"), \
                patch.object(sync.review.subprocess, "check_call") as draft:
            sync.review.draft_for_review()
            draft.assert_not_called()

    def test_failed_handover_is_discovered_and_retried_from_trusted_status(self):
        draft = {**PR, "draft": True}
        status = {"id": 9, "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                  "created_at": "2026-12-06T09:05:00Z", "updated_at": "2026-12-06T09:05:00Z",
                  "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "body": f"<!-- central-ai-chain-status run=11 -->\n<!-- central-ai-handover-pending head={HEAD} base={BASE} request=7 claim=8 round=1 digest={'d'*64} merge=0 -->"}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(output)}), \
                    patch.object(handover.review, "pages", side_effect=[[[draft]], [[status]]]):
                handover.candidates()
            self.assertEqual(output.read_text(), "prs=[42]\nmerge_prs=[]\n")
            ready_claim = {"id": 8, "issue_url": status["issue_url"],
                           "user": status["user"],
                           "created_at": "2026-12-06T09:06:00Z",
                           "updated_at": "2026-12-06T09:06:00Z",
                           "body": f"<!-- central-ai-advisory-review comment=7 -->\n### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n```text\nCoverage: 1 file\n```\n<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={'d'*64} merge=1 -->"}
            output.write_text("")
            with patch.dict(os.environ, {**ENV, "GITHUB_OUTPUT": str(output)}), \
                    patch.object(handover.review, "pages", side_effect=[[[PR]], [[ready_claim]]]):
                handover.candidates()
            self.assertEqual(output.read_text(), "prs=[42]\nmerge_prs=[42]\n")
            with patch.dict(os.environ, ENV), \
                    patch.object(handover.review, "pr", return_value=draft), \
                    patch.object(handover.review, "pages", return_value=[[ready_claim]]), \
                    patch.object(handover, "handover") as retry:
                handover.recover()
                retry.assert_called_once()
                self.assertEqual(os.environ["EXPECTED_AUTO_MERGE"], "1")
        with patch.dict(os.environ, ENV), \
                patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "pages", return_value=[[status]]), \
                patch.object(handover, "handover") as retry:
            handover.recover()
            retry.assert_called_once()
            self.assertEqual(os.environ["EXPECTED_CONTEXT_DIGEST"], "d" * 64)
            self.assertEqual(os.environ["EXPECTED_HEAD"], HEAD)
        with patch.dict(os.environ, ENV), \
                patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "pages", return_value=[[{**status, "user": {"login": "other", "type": "User"}}]]), \
                patch.object(handover, "handover") as retry:
            with self.assertRaisesRegex(ValueError, "No trusted pending"):
                handover.recover()
            retry.assert_not_called()

    def test_stale_handover_discovery_is_a_noop_not_a_failure(self):
        draft = {**PR, "draft": True}
        status = {"id": 9, "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
                  "created_at": "2026-12-06T09:05:00Z", "updated_at": "2026-12-06T09:05:00Z",
                  "user": {"login": "github-actions[bot]", "type": "Bot"},
                  "body": f"<!-- central-ai-chain-status run=11 -->\n<!-- central-ai-handover-pending head={HEAD} base={BASE} request=7 claim=8 round=1 digest={'d'*64} merge=0 -->"}
        moved = {**status, "body": status["body"].replace(HEAD, "1" * 40)}
        with patch.dict(os.environ, ENV), \
                patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "pages", return_value=[[moved]]), \
                patch.object(handover, "handover") as retry:
            handover.recover()
            retry.assert_not_called()
        malformed = {**status, "body": status["body"].replace("d" * 64, "short")}
        with patch.dict(os.environ, ENV), \
                patch.object(handover.review, "pr", return_value=draft), \
                patch.object(handover.review, "pages", return_value=[[malformed]]), \
                patch.object(handover, "handover") as retry:
            with self.assertRaisesRegex(ValueError, "No trusted pending"):
                handover.recover()
            retry.assert_not_called()

    def test_review_completion_title_narrows_to_its_pull_request(self):
        # The real Central review run name must scope the sync, not fan out.
        for title, expected in (("Central AI review PR #42", {"prs": {42}, "issues": set()}),
                                ("AI review PR #7", {"prs": {7}, "issues": set()}),
                                ("AI task issue #9 claim 3", {"prs": set(), "issues": {9}}),
                                ("Central AI task", None)):
            with self.subTest(title=title), tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False) as handle:
                json.dump({"workflow_run": {"display_title": title}}, handle)
                path = handle.name
            try:
                with patch.dict(os.environ, {"GITHUB_EVENT_PATH": path}):
                    self.assertEqual(sync.completion_target(), expected)
            finally:
                os.unlink(path)

    def test_final_review_records_recoverable_handover_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {**ENV, "GITHUB_RUN_ID": "11", "GITHUB_OUTPUT": str(output),
                   "FINAL_HEAD": HEAD, "FINAL_BASE": BASE, "FINAL_DECISION": "ready",
                   "FINAL_RESULT": "success", "FINAL_REQUEST_ID": "7",
                   "FINAL_CLAIM_ID": "8", "FINAL_ROUND": "1",
                   "FINAL_CONTEXT_DIGEST": "d" * 64, "REQUIRED_CHECKS": '["CI"]'}
            with patch.dict(os.environ, env), patch.object(sync.review, "pr", return_value=PR), \
                    patch.object(sync.review, "check_pr"), \
                    patch.object(sync.review, "assert_chain_origin"), \
                    patch.object(sync.review, "required_checks_green", return_value=True), \
                    patch.object(sync.review, "pages", return_value=[[]]), \
                    patch.object(sync.review, "gh") as gh:
                sync.review.final_chain()
            self.assertIn("handover=true", output.read_text())
            self.assertIn("context_digest=" + "d" * 64, output.read_text())
            self.assertIn("central-ai-handover-pending", gh.call_args.args[-1])



class ReadyHeadStability(unittest.TestCase):
    """#614: compatible additive base movement must not churn a ready PR."""

    def setUp(self):
        self.tip = patch.object(sync, "base_tip", return_value=NEW)
        self.tip.start()
        self.addCleanup(self.tip.stop)
        worker = patch.object(sync, "busy", return_value=False)
        worker.start()
        self.addCleanup(worker.stop)
        self.ready = {**PR, "draft": False, "mergeable": True,
                      "mergeable_state": "clean"}
        self.updated = copy.deepcopy(self.ready)
        self.updated["head"]["sha"] = NEW

    def run_sync(self, event, pr, api_steps, currents=None):
        env = {**ENV, "GITHUB_EVENT_NAME": event, "GITHUB_EVENT_PATH": ""}
        with patch.dict(os.environ, env), \
                patch.object(sync, "current",
                             side_effect=currents or [pr]), \
                patch.object(sync.review, "api", side_effect=api_steps), \
                patch.object(sync.time, "sleep"), \
                patch.object(sync.review, "gh") as gh:
            sync.run()
        return gh

    def test_continuous_additive_advance_defers_a_ready_head(self):
        # The reviewed base is an ancestor of the live base, so the shared
        # refresh decision must keep a ready head stable: no update-branch,
        # CI restart, draft transition or new review obligation.
        for event in ("push", "schedule", "workflow_run"):
            with self.subTest(event=event):
                gh = self.run_sync(event, self.ready,
                                  [self.ready, {"status": "diverged"},
                                   {"status": "ahead"}],
                                  currents=[self.ready] * 4)
                gh.assert_not_called()

    def test_armed_head_retains_state_across_additive_advances(self):
        # An armed ready PR keeps its valid arming: the deferral touches
        # neither the head nor any lifecycle marker, so no re-arm, draft
        # transition or review request is created.
        armed = copy.deepcopy(self.ready)
        armed["auto_merge"] = {"enabled": True, "merge_method": "squash"}
        gh = self.run_sync("push", armed,
                           [armed, {"status": "diverged"}, {"status": "ahead"}],
                           currents=[armed] * 4)
        gh.assert_not_called()

    def test_two_additive_advances_then_a_genuine_change(self):
        # Two consecutive compatible advances defer; the third wake sees a
        # force-pushed base that no longer contains the reviewed base and
        # performs exactly one guarded update.
        mid, other = "d" * 40, "e" * 40
        self.tip.return_value = mid
        gh = self.run_sync("push", self.ready,
                           [self.ready, {"status": "diverged"}, {"status": "ahead"}],
                           currents=[self.ready] * 4)
        gh.assert_not_called()
        self.tip.return_value = NEW
        gh = self.run_sync("schedule", self.ready,
                           [self.ready, {"status": "diverged"}, {"status": "ahead"}],
                           currents=[self.ready] * 4)
        gh.assert_not_called()
        self.tip.return_value = other
        gh = self.run_sync("push", self.ready,
                           [self.ready, {"status": "diverged"},
                            {"status": "diverged"},
                            {"parents": [{"sha": HEAD}, {"sha": other}]},
                            {"status": "ahead"}],
                           currents=[self.ready, self.ready, self.updated])
        self.assertIn("expected_head_sha=" + HEAD, gh.call_args.args)

    def test_head_movement_during_refresh_restarts_the_decision(self):
        # A head move between the pinned read and the deferral must restart
        # the loop rather than acting on the stale identity.
        moved = copy.deepcopy(self.ready)
        moved["head"]["sha"] = NEW
        env = {**ENV, "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": ""}
        with patch.dict(os.environ, env), \
                patch.object(sync, "current", side_effect=[self.ready, moved, moved]), \
                patch.object(sync.review, "api",
                             side_effect=[self.ready, {"status": "diverged"},
                                          {"status": "identical"}]), \
                patch.object(sync.time, "sleep"), \
                patch.object(sync.review, "gh") as gh:
            sync.run()
        # The moved head contains the new base; nothing is mutated.
        gh.assert_not_called()

    def test_manual_dispatch_still_updates_a_ready_head_on_request(self):
        gh = self.run_sync("workflow_dispatch", self.ready,
                           [self.ready, {"status": "diverged"},
                            {"status": "ahead"},
                            {"parents": [{"sha": HEAD}, {"sha": NEW}]}],
                           currents=[self.ready, self.ready, self.updated])
        self.assertIn("expected_head_sha=" + HEAD, gh.call_args.args)

    def test_native_up_to_date_rule_still_updates_once(self):
        behind = {**self.ready, "mergeable_state": "behind"}
        gh = self.run_sync("push", behind,
                           [behind, {"status": "diverged"},
                            {"parents": [{"sha": HEAD}, {"sha": NEW}]}],
                           currents=[behind, behind, self.updated])
        self.assertIn("expected_head_sha=" + HEAD, gh.call_args.args)

    def test_base_divergence_still_updates_once(self):
        # The live base no longer contains the reviewed base: one guarded
        # native update is required, not deferral.
        gh = self.run_sync("push", self.ready,
                           [self.ready, {"status": "diverged"},
                            {"status": "diverged"},
                            {"parents": [{"sha": HEAD}, {"sha": NEW}]}],
                           currents=[self.ready, self.ready, self.updated])
        self.assertIn("expected_head_sha=" + HEAD, gh.call_args.args)


if __name__ == "__main__":
    unittest.main()
