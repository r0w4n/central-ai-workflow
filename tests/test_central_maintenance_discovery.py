"""Evidence-backed maintenance discovery from trusted watchdog reports (#237)."""
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "discover", ROOT / "scripts/central-maintenance/discover.py")
discover = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(discover)

REPO = "r0w4n/central-ai-workflow"
RUN_URL = f"https://github.com/{REPO}/actions/runs/1"


def report(obligations=(), unknowns=()):
    return {"schema": 1, "repository": REPO, "summary": {}, "obligations": list(obligations),
            "unknowns": list(unknowns)}


def obligation(identity="pr:r0w4n/central-ai-workflow:42", state="orphaned"):
    return {"id": identity, "kind": "pr", "state": state, "owner": "automation",
            "blocker": {"class": "stage", "detail": "review failed",
                        "evidence": ["https://github.com/r0w4n/central-ai-workflow/runs/1"]},
            "next_action": "inspect the run"}


class Discovery(unittest.TestCase):
    def test_only_actionable_obligations_become_findings(self):
        rows = discover.findings(report([
            obligation(state="orphaned"), obligation("pr:x:1", "completed"),
            obligation("pr:x:2", "waiting"), obligation("pr:x:3", "stalled")]))
        self.assertEqual([row["identity"] for row in rows],
                         ["pr:r0w4n/central-ai-workflow:42", "pr:x:3"])

    def test_fingerprint_is_stable_for_the_same_obligation(self):
        first = discover.findings(report([obligation()]))[0]["fingerprint"]
        second = discover.findings(report([obligation(state="escalated")]))[0]["fingerprint"]
        other = discover.findings(report([obligation("pr:x:9")]))[0]["fingerprint"]
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)

    def test_degraded_observation_is_one_finding(self):
        rows = discover.findings(report(unknowns=["watchdog heartbeat unavailable",
                                                  "run index truncated"]))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "degraded")
        self.assertIn("watchdog heartbeat unavailable", rows[0]["unknowns"])

    def test_invalid_report_fails_closed(self):
        for value in ({}, {"schema": 2}, {"schema": 1}):
            with self.assertRaises(ValueError):
                discover.findings(value)

    def test_body_carries_the_marker_and_bounded_evidence(self):
        row = discover.findings(report([obligation()]))[0]
        text = discover.body(row, RUN_URL, REPO)
        self.assertTrue(text.startswith("<!-- central-ai-maintenance-evidence v=1 fingerprint="))
        self.assertIn(RUN_URL, text)
        self.assertNotIn("ai-task: true", text)

    def test_plan_is_bounded_and_deduplicated(self):
        rows = discover.findings(report([obligation(f"pr:x:{n}") for n in range(5)]))
        known = {rows[0]["fingerprint"]: [7]}
        actions = discover.plan(rows, known)
        self.assertEqual([entry["action"] for entry in actions],
                         ["reuse", "create", "create", "create", "deferred"])
        self.assertEqual(actions[0]["issues"], [7])

    def test_existing_matches_only_trusted_markers(self):
        def runner(args):
            self.assertIn("search/issues", args[1])
            return json.dumps({"items": [
                {"number": 5, "body": "<!-- central-ai-maintenance-evidence v=1 "
                                      "fingerprint=" + "a" * 64 + " source=delivery-watchdog -->"},
                {"number": 6, "body": "unrelated"},
                {"number": 7, "pull_request": True,
                 "body": "<!-- central-ai-maintenance-evidence v=1 fingerprint=" + "a" * 64 +
                         " source=delivery-watchdog -->"},
            ]})
        self.assertEqual(discover.existing(REPO, runner), {"a" * 64: [5]})

    def test_apply_creates_only_planned_issues(self):
        rows = discover.findings(report([obligation("pr:x:1"), obligation("pr:x:2")]))
        known = {rows[0]["fingerprint"]: [3]}
        calls = []

        def runner(args, input_text=None):
            calls.append((args, input_text))
            return json.dumps({"number": 100 + len(calls)})

        created = discover.apply(discover.plan(rows, known), REPO, RUN_URL, runner)
        self.assertEqual(created, [101])
        self.assertEqual(len(calls), 1)
        args, payload = calls[0]
        self.assertEqual(args[:4], ["api", f"repos/{REPO}/issues", "-X", "POST"])
        self.assertIn("title", json.loads(payload))
        self.assertIn("body", json.loads(payload))


if __name__ == "__main__":
    unittest.main()
