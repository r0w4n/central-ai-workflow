"""Offline recovery state and trust boundary regressions."""
import sys
import unittest
import copy
from datetime import datetime, timezone, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import recovery_policy as policy

HEAD, BASE = "a"*40, "b"*40
REPO = "r0w4n/example"
PR = {"number": 42, "state": "open", "draft": False, "merged": False,
      "user": {"login": "central-ai-publisher[bot]"},
      "body": "<!-- central-ai-generated-pr -->",
      "head": {"ref": "ai/issue-3", "sha": HEAD, "repo": {"full_name": REPO}},
      "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}}}
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
def comment(body, id=5, age=1000):
    stamp = (NOW - timedelta(seconds=age)).isoformat()
    return {"id": id, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/42", "created_at": stamp, "updated_at": stamp}
def reservation(n, age=1000):
    return comment(f"<!-- central-ai-chain-recovery run=10 attempt={n} head={HEAD} base={BASE} -->", age=age)
def request():
    return comment(f"<!-- central-ai-chain-review run=11 attempt=1 round=1 head={HEAD} base={BASE} -->")
def decide(comments=(), runs=()):
    return policy.decide(PR, comments, runs, NOW)

class Recovery(unittest.TestCase):
    def test_missing_startup_failure_and_abandoned_review(self):
        self.assertEqual(decide(), ("dispatch", 1))
        self.assertEqual(decide(runs=[{"status":"completed","conclusion":"startup_failure"}]), ("dispatch",1))
        self.assertEqual(decide([request()]), ("dispatch", 1))
        self.assertEqual(decide([reservation(1), request()]), ("dispatch", 2))
    def test_active_and_duplicate_dispatch(self):
        for run in ({"status":"queued","event":"workflow_dispatch","display_title":"AI review PR #42 recovery"},
                    {"status":"in_progress","event":"pull_request_target","head_branch":"ai/issue-3"},
                    {"status":"in_progress","event":"issue_comment","display_title":"legacy title"}):
            self.assertEqual(decide(runs=[run]), ("active", 0))
        self.assertEqual(decide([reservation(1, age=30)]), ("grace", 0))
        self.assertEqual(decide([reservation(3)]), ("exhausted", 3))
    def test_terminal_outcomes_and_untrusted_markers(self):
        verdict = comment("<!-- central-ai-advisory-review comment=5 -->\n### Independent AI review: pass\nReviewed commit\n\n```text\nCoverage: 1 file", 6)
        self.assertEqual(decide([request(), verdict]), ("verdict", 0))
        self.assertEqual(decide([request(), {**verdict, "body": verdict["body"].replace(": pass", ": incomplete")}]), ("dispatch", 1))
        handoff = comment(f"<!-- central-ai-chain-handoff run=11 attempt=1 round=1 head={HEAD} base={BASE} -->")
        self.assertEqual(decide([handoff]), ("grace", 0))
        self.assertEqual(policy.decide(PR, [handoff], [], NOW, {"11": {"status": "in_progress"}}), ("active", 0))
        self.assertEqual(policy.decide(PR, [handoff], [], NOW, {"11": {"status": "completed"}}), ("abandoned-handoff", 0))
        self.assertEqual(decide([handoff, comment("<!-- central-ai-chain-status run=11 -->")]), ("revision-handoff",0))
        spoof = {**reservation(3), "user": {"login":"untrusted","type":"User"}}
        self.assertEqual(decide([spoof]), ("dispatch",1))
    def test_manual_acceptance_stops_reconciliation_on_same_snapshot(self):
        claim = comment(f"<!-- central-ai-advisory-review comment=5 -->\n"
                        f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                        f"```text\nCoverage: 1 file\nMANUAL_REQUIRED: audition\n```\n"
                        f"<!-- central-ai-human-acceptance-required -->\n"
                        f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={'d'*64} merge=0 -->", id=8)
        for _ in range(3):
            self.assertEqual(decide([request(), claim]), ("awaiting-human-acceptance", 0))
        self.assertEqual(policy.pending_handover(PR, [claim])["merge"], "0")
        newer = copy.deepcopy(PR)
        newer["head"]["sha"] = "c" * 40
        self.assertEqual(policy.decide(newer, [request(), claim], [], NOW), ("dispatch", 1))
        self.assertEqual(decide([request(), {**claim, "user": {"login": "other", "type": "User"}}]), ("dispatch", 1))

    def test_replayed_reservation(self):
        start = comment("<!-- central-ai-chain-recovery-start reservation=5 run=11 -->")
        self.assertTrue(policy.reservation_consumed([start], PR, "5"))
        self.assertFalse(policy.reservation_consumed([start], PR, "6"))
        self.assertFalse(policy.reservation_consumed([{**start, "user": {"login": "other", "type": "User"}}], PR, "5"))

    def test_completed_handoff_does_not_suppress_new_snapshot(self):
        handoff = comment(f"<!-- central-ai-chain-handoff run=11 attempt=1 round=1 head={HEAD} base={BASE} -->")
        completed = comment("<!-- central-ai-chain-status run=11 -->")
        newer = copy.deepcopy(PR)
        newer["head"]["sha"] = "c" * 40
        self.assertEqual(policy.decide(newer, [handoff, completed], [], NOW), ("dispatch", 1))
        self.assertEqual(policy.decide(newer, [handoff], [], NOW), ("grace", 0))
        self.assertEqual(policy.decide(newer, [handoff], [], NOW, {"11": {"status": "completed"}}), ("dispatch", 1))
        newer = copy.deepcopy(PR)
        newer["base"]["sha"] = "d" * 40
        self.assertEqual(policy.decide(newer, [handoff, completed], [], NOW), ("dispatch", 1))

    def test_isolated_runtime_has_policy_module(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn("{parse_events,review,recovery_policy,assessments}.py", (root / ".github/workflows/adversarial-review.yml").read_text())
        self.assertIn('cp automation/scripts/adversarial-review/recovery_policy.py', (root / ".github/workflows/opencode-ai-task.yml").read_text())

    def test_eligibility_and_dispatch_origin(self):
        env = {"GITHUB_REPOSITORY": REPO, "APPROVED_BASE":"main", "AUTOMATION_PR_AUTHOR":PR["user"]["login"],
               "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_REF":"refs/heads/main","GITHUB_RUN_ATTEMPT":"1"}
        event = {"sender":{"login":"github-actions[bot]","type":"Bot"},
                 "inputs":{"pr_number":"42","expected_head":HEAD,"expected_base":BASE,"reservation_id":"5"}}
        policy.verify_origin(PR,event,env,reservation(1))
        # A later round may legitimately have a new head; origin still binds to the original reservation.
        policy.verify_origin({**PR, "head": {**PR["head"], "sha": "c"*40}}, event, env, reservation(1))
        for change in ({"GITHUB_REF":"refs/heads/other"},{"GITHUB_RUN_ATTEMPT":"2"}):
            with self.assertRaises(ValueError):
                policy.verify_origin(PR,event,{**env,**change},reservation(1))
        for bad in ({**event,"sender":{"login":"someone","type":"User"}},
                    {**event,"inputs":{**event["inputs"],"expected_head":BASE}}):
            with self.assertRaises(ValueError):
                policy.verify_origin(PR,bad,env,reservation(1))
        with self.assertRaises(ValueError):
            policy.verify_origin(PR,event,env,{**reservation(1),"updated_at":"edited"})
        self.assertTrue(policy.eligible({**PR,"draft":True},REPO,"main",PR["user"]["login"]))
        checkpoint = {**PR,"draft":True,"body":PR["body"]+"\n<!-- central-ai-checkpoint-pending -->"}
        self.assertTrue(policy.eligible(checkpoint,REPO,"main",PR["user"]["login"]))
        self.assertFalse(policy.checkpoint_recovered(checkpoint, []))
        ready = comment(f"<!-- central-ai-remediation pr=42 episode={HEAD} attempt=1 max=3 status=ready-for-review run=10 head={HEAD} -->")
        self.assertTrue(policy.checkpoint_recovered(checkpoint, [ready]))
        failed = {**ready, "id": ready["id"] + 1,
                  "body": ready["body"].replace("status=ready-for-review", "status=in_progress")}
        self.assertFalse(policy.checkpoint_recovered(checkpoint, [ready, failed]))
        passing = comment(f"<!-- central-ai-advisory-review comment=7 -->\n"
                          f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                          f"```text\nCoverage: 1 file\n```\n"
                          f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 digest={'d'*64} merge=0 -->", id=12)
        self.assertTrue(policy.checkpoint_recovered(checkpoint, [ready, failed, passing]))
        self.assertFalse(policy.checkpoint_recovered(checkpoint, [{**ready, "user": {"login": "other", "type": "User"}}]))
        self.assertTrue(policy.checkpoint_recovered({**checkpoint, "head": {**checkpoint["head"], "sha": "c"*40}}, [ready]))

    def test_passing_claim_recovers_cancellation_before_final_status(self):
        claim = comment(f"<!-- central-ai-advisory-review comment=7 -->\n"
                        f"### Independent AI review: pass\nReviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                        f"```text\nCoverage: 1 file\n```\n"
                        f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=2 digest={'d'*64} merge=1 -->", id=8)
        record = policy.pending_handover(PR, [claim])
        self.assertEqual(record, {"head": HEAD, "base": BASE, "request": "7", "claim": "8",
                                  "round": "2", "digest": "d"*64, "merge": "1"})
        self.assertIsNone(policy.pending_handover(PR, [{**claim, "user": {"login": "other", "type": "User"}}]))
        self.assertIsNone(policy.pending_handover({**PR, "head": {**PR["head"], "sha": "c"*40}}, [claim]))
        old = comment(f"<!-- central-ai-chain-status run=11 -->\n"
                      f"<!-- central-ai-handover-pending head={HEAD} base={BASE} request=7 claim=8 round=1 digest={'d'*64} -->", id=9)
        self.assertEqual(policy.pending_handover(PR, [old])["merge"], "0")
        newer = {**claim, "id": 10, "body": claim["body"].replace("comment=7", "comment=9")}
        self.assertEqual(policy.pending_handover(PR, [old, newer])["claim"], "10")

if __name__ == "__main__":
    unittest.main()
