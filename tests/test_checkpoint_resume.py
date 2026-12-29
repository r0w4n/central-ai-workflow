"""Checkpoint validation/resume (#598/#616) and continuation handoff (#601)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import assessments  # noqa: E402
import recovery_driver as driver  # noqa: E402
import watchdog  # noqa: E402
from recovery_policy import first  # noqa: E402

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
REPO = "r0w4n/Rudiment"
OWNER = "r0w4n"
AUTHOR = "central-ai-publisher[bot]"
HEAD, BASE = "a" * 40, "b" * 40
POLICY = "c" * 40


def comment(body, cid, login="github-actions[bot]", kind="Bot", minutes_ago=10):
    stamp = (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")
    return {"id": cid, "body": body, "user": {"login": login, "type": kind},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
            "created_at": stamp, "updated_at": stamp,
            "html_url": f"https://github.com/{REPO}/pull/42#issuecomment-{cid}"}


def check(name, conclusion="success", head=HEAD):
    return {"name": name, "status": "completed", "conclusion": conclusion,
            "head_sha": head, "updated_at": "2026-12-28T10:00:00Z",
            "html_url": "https://github.com/r0w4n/Rudiment/actions/runs/1/job/2"}


def observation():
    return {"repository": REPO, "owner": OWNER, "automation_author": AUTHOR,
            "required_checks": ["review-policy"], "approved_base": "main",
            "policy_context": "central-ai/ai-policy",
            "now": "2026-12-28T12:00:00Z"}


def pr():
    return {"number": 42, "state": "open", "merged": False, "draft": True,
            "owner_draft_hold": False,
            "user": {"login": AUTHOR, "type": "Bot"},
            "body": "<!-- central-ai-generated-pr -->",
            "head": {"sha": HEAD, "ref": "ai/issue-7",
                     "repo": {"full_name": REPO}},
            "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
            "mergeable": True, "mergeable_state": "clean",
            "checks": [check("review-policy")],
            "statuses": [{"context": "central-ai/ai-policy", "state": "success",
                          "head_sha": HEAD, "updated_at": "2026-12-28T10:00:00Z"}],
            "reviews": [], "runs": [], "labels": []}


def review_claim(cid=610):
    return comment(
        f"<!-- central-ai-advisory-review comment={cid} -->\n"
        "### Independent AI review: changes_required\nReviewed commit: `" + HEAD + "`.",
        cid, minutes_ago=60)


def assessment(cid=901):
    obj = {"requirements": [{"requirement": "R", "source": "issue #7",
                            "status": "unmet", "evidence": "a.py",
                            "correction": "finish it"}],
           "findings": [{"severity": "high", "path": "a.py", "line": 1,
                         "evidence": "bad", "impact": "breaks delivery",
                         "correction": "fix it"}],
           "verdict": "changes_required", "coverage": ["a.py"], "limitations": []}
    body = assessments.record(obj, "610", HEAD, BASE, "f" * 64, POLICY,
                              "0" * 40, {"a.py": "1" * 40})
    return comment(body, cid)


def revision_status(cid, marker_id=951, status="failed", validation="passed"):
    extra = ""
    if validation == "passed":
        extra = ("\nCheckpoint validation: passed (base " + BASE + " head " +
                 "e" * 40 + " commits 1; no protected paths, symlinks, "
                 "submodules, or conflict markers).\n")
    elif validation == "failed":
        extra = "\nCheckpoint validation: failed\nReason: modified protected paths: .github/workflows/x.yml\n"
    return comment(
        f"<!-- central-ai-revision comment={marker_id} status={status} run={cid} -->\n"
        "### Central AI revision failed\n\nIncomplete work preserved.\n" + extra, cid)


class FailedRevisionTests(unittest.TestCase):
    def classify(self, rows):
        return driver.classify(pr(), rows, observation(), NOW, policy_revision=POLICY)

    def test_validated_checkpoint_resumes_within_bound(self):
        row = self.classify([review_claim(), assessment(), revision_status(980)])
        self.assertEqual(row["class"], "revision")
        self.assertEqual(row["reason"], "validated-checkpoint-resume")
        self.assertEqual(row["checkpoint_validation"], "passed")
        self.assertEqual(row["mechanism_attempt"], 1)
        self.assertEqual(row["attempt_budget"], 3)

    def test_invalid_checkpoint_escalates_before_owner_retry(self):
        row = self.classify(
            [review_claim(), assessment(), revision_status(980, validation="failed")])
        self.assertEqual(row["class"], "escalated")
        self.assertEqual(row["reason"], "checkpoint-invalid")
        self.assertIn("failed trusted validation", row["detail"])

    def test_legacy_failed_revision_without_validation_is_not_resumed(self):
        row = self.classify(
            [review_claim(), assessment(),
             revision_status(980, validation="legacy")])
        self.assertEqual(row["class"], "escalated")
        self.assertEqual(row["reason"], "checkpoint-unvalidated")
        self.assertFalse(row["dispatchable"])
        self.assertIn("no explicit passed checkpoint validation", row["detail"])

    def test_third_failed_revision_escalates_instead_of_looping(self):
        rows = [review_claim(), assessment(),
                revision_status(980, marker_id=951, validation="passed"),
                revision_status(981, marker_id=952, validation="passed"),
                revision_status(982, marker_id=953, validation="passed")]
        row = self.classify(rows)
        self.assertEqual(row["class"], "escalated")
        self.assertEqual(row["reason"], "revision-exhausted")
        self.assertIn("3 of 3", row["detail"])

    def test_continuation_handoff_is_written_and_dispatched(self):
        rows = [review_claim(), assessment(), revision_status(980)]
        pull = {**pr(), "comments": rows}
        classification = driver.classify(pull, rows, observation(), NOW,
                                         policy_revision=POLICY)
        decision = driver.episode_decision(classification, rows, pull)
        store = list(rows)

        def read():
            return list(store)

        def write(body):
            row = comment(body, 1200)
            store.append(row)
            return row

        calls = []

        def dispatch(request):
            calls.append(request)
            return {"workflow": request["workflow"]}

        result = driver.execute_episode(pull, classification, decision,
                                        read, write, dispatch)
        self.assertTrue(result["dispatched"])
        handoff = str(result["record"]["id"])
        self.assertEqual(calls[0]["inputs"]["continuation_handoff_id"], handoff)
        self.assertEqual(calls[0]["inputs"]["comment_id"], handoff)
        adapted = watchdog.driver_inputs(calls[0])
        self.assertEqual(adapted["continuation_handoff_id"], handoff)
        self.assertEqual(adapted["comment_id"], handoff)

    def test_revision_gate_verifies_continuation_marker(self):
        gate = (ROOT / "scripts/opencode-ai-task/revision-gate.sh").read_text()
        self.assertIn("CONTINUATION_HANDOFF_ID", gate)
        self.assertIn("central-ai-recovery-episode", gate)
        self.assertIn("GATE_AUTO_HANDOFF_VERIFIED=true", gate)
        workflow = (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
        self.assertIn("continuation_handoff_id:", workflow)
        self.assertIn("CONTINUATION_HANDOFF_ID: ${{ inputs.continuation_handoff_id }}",
                      workflow)
        recheck = workflow.split("id: recheck", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("CONTINUATION_HANDOFF_ID: ${{ inputs.continuation_handoff_id }}",
                      recheck)
        wrapper = (ROOT / ".github/workflows/central-ai-task.yml").read_text()
        self.assertIn("continuation_handoff_id: ${{ inputs.continuation_handoff_id || '' }}",
                      wrapper)

    def test_revision_gate_accepts_verified_continuation_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gh = root / "bin" / "gh"
            gh.parent.mkdir()
            pr_data = {
                "number": 42, "state": "open", "merged": False,
                "body": "<!-- central-ai-generated-pr -->\nCloses #17",
                "user": {"login": "central-ai-publisher[bot]", "type": "Bot"},
                "base": {"ref": "main", "sha": "2" * 40},
                "head": {"ref": "ai/issue-17", "sha": "1" * 40,
                         "repo": {"full_name": "r0w4n/example"}},
            }
            handoff = {
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "issue_url": "https://api.github.com/repos/r0w4n/example/issues/42",
                "created_at": "2026-12-28T10:00:00Z",
                "updated_at": "2026-12-28T10:00:00Z",
                "body": ("<!-- central-ai-recovery-episode pr=42 key=" + "a" * 64 +
                         " class=revision outcome=dispatched policy=none head=" +
                         "1" * 40 + " base=" + "2" * 40 + " attempt=1 -->\n"
                         "### AI recovery episode: revision"),
            }
            issue = {
                "number": 17, "state": "open", "body": "Implement it.",
                "user": {"login": "r0w4n", "type": "User"},
                "status": {"category": "started"},
            }
            (root / "pr.json").write_text(json.dumps(pr_data))
            (root / "handoff.json").write_text(json.dumps(handoff))
            (root / "issue.json").write_text(json.dumps(issue))
            gh.write_text(
                "#!/bin/sh\ncase \"$2\" in\n"
                f"  repos/r0w4n/example/pulls/42) cat '{root}/pr.json' ;;\n"
                f"  repos/r0w4n/example/issues/comments/950) cat '{root}/handoff.json' ;;\n"
                f"  repos/r0w4n/example/issues/17) cat '{root}/issue.json' ;;\n"
                "  *) echo unexpected gh call >&2; exit 1 ;;\nesac\n")
            gh.chmod(0o755)
            env = {**os.environ,
                   "PATH": str(gh.parent) + os.pathsep + os.environ.get("PATH", ""),
                   "REPOSITORY": "r0w4n/example", "PR_NUMBER": "42",
                   "COMMENT_ID": "950", "CONTINUATION_HANDOFF_ID": "950",
                   "AUTO_REVIEW_ROUND": "0", "REQUIRED_AUTHOR": "r0w4n",
                   "EXPECTED_PR_AUTHOR": "central-ai-publisher[bot]",
                   "APPROVED_BASE_BRANCH": "main", "TRIGGER_ACTOR": "r0w4n"}
            proc = subprocess.run(
                ["bash", str(ROOT / "scripts/opencode-ai-task/revision-gate.sh")],
                env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("proceed=true", proc.stdout)


class CheckpointValidationTests(unittest.TestCase):
    def run_checkpoint(self, change, setup_base=None, setup_change=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name) / "repo"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
        subprocess.run(["git", "init", "-q", "-b", "ai/issue-7", str(repo)], check=True)
        (repo / "a.txt").write_text("one\n")
        if setup_base:
            setup_base(repo)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"],
                       check=True, env=env)
        base = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                       text=True).strip()
        (repo / change).parent.mkdir(parents=True, exist_ok=True)
        (repo / change).write_text("changed\n")
        if setup_change:
            setup_change(repo)
        summary = Path(tmp.name) / "summary.md"
        env.update({"BRANCH": "ai/issue-7", "BASE_SHA": base,
                    "PR_SUMMARY_FILE": str(summary), "RUNNER_TEMP": tmp.name})
        proc = subprocess.run(
            ["bash", str(ROOT / "scripts/opencode-ai-task/checkpoint-on-failure.sh")],
            cwd=repo, env=env, capture_output=True, text=True)
        return proc, summary.read_text() if summary.exists() else ""

    def test_valid_checkpoint_is_validated_and_marked_resumable(self):
        proc, summary = self.run_checkpoint("src/change.txt")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Checkpoint validation: passed", summary)

    def test_protected_path_checkpoint_is_rejected(self):
        proc, summary = self.run_checkpoint(".github/workflows/evil.yml")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Checkpoint validation: failed", summary)
        self.assertIn("protected paths", summary)
        self.assertNotIn("Checkpoint validation: passed", summary)

    def test_preexisting_symlink_in_base_does_not_reject_ordinary_change(self):
        proc, summary = self.run_checkpoint(
            "src/change.txt", setup_base=lambda repo: (repo / "link.txt").symlink_to("a.txt"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Checkpoint validation: passed", summary)

    def test_new_symlink_in_checkpoint_is_rejected(self):
        proc, summary = self.run_checkpoint(
            "src/change.txt",
            setup_change=lambda repo: (repo / "new-link.txt").symlink_to("a.txt"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Checkpoint validation: failed", summary)
        self.assertIn("new-link.txt", summary)
        self.assertNotIn("Checkpoint validation: passed", summary)


if __name__ == "__main__":
    unittest.main()
