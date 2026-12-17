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
LEGACY_MARKER = ("<!-- central-ai-maintenance-evidence v=1 fingerprint="
                + "a" * 64 + " source=delivery-watchdog -->")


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

    def test_alert_body_carries_marker_and_bounded_evidence(self):
        rows = discover.findings(report([obligation()]))
        text = discover.alert_body(rows, RUN_URL, REPO)
        self.assertTrue(text.startswith(discover.ALERT_MARKER))
        self.assertIn(RUN_URL, text)
        self.assertIn("pr:r0w4n/central-ai-workflow:42", text)
        self.assertNotIn("ai-task: true", text)

    def test_alert_body_is_bounded_for_a_large_stall_backlog(self):
        rows = discover.findings(report([
            obligation(f"pr:x:{index}", "stalled") for index in range(400)]))
        text = discover.alert_body(rows, RUN_URL, REPO)
        self.assertLessEqual(len(text.encode()), discover.MAX_BODY_BYTES)
        self.assertTrue(text.startswith(discover.ALERT_MARKER))
        self.assertIn("more finding(s) omitted", text)

    def test_alert_body_truncates_a_single_huge_field(self):
        row = obligation()
        row["blocker"]["detail"] = "x" * 10_000
        rows = discover.findings(report([row]))
        text = discover.alert_body(rows, RUN_URL, REPO)
        self.assertLessEqual(len(text.encode()), discover.MAX_BODY_BYTES)
        self.assertNotIn("x" * (discover.MAX_FIELD + 1), text)

    def test_apply_creates_the_alert_for_an_oversized_report(self):
        rows = discover.findings(report([
            obligation(f"pr:x:{index}", "stalled") for index in range(400)]))
        calls = []

        def runner(args, input_text=None):
            calls.append((args, input_text))
            return json.dumps({"number": 100})

        result = discover.apply(report(), rows, [], None, REPO, RUN_URL, runner)
        self.assertEqual(result["created"], [100])
        body = json.loads(calls[0][1])["body"]
        self.assertLessEqual(len(body.encode()), discover.MAX_BODY_BYTES)

    def test_alert_plan_opens_updates_and_closes_one_issue(self):
        rows = discover.findings(report([obligation()]))
        self.assertEqual(discover.alert_plan(rows, None)["action"], "create")
        self.assertEqual(discover.alert_plan(rows, 5)["action"], "update")
        self.assertEqual(discover.alert_plan([], 5)["action"], "close")
        self.assertEqual(discover.alert_plan([], None)["action"], "none")

    def test_unknown_obligation_is_surfaced_and_keeps_the_alert_open(self):
        # The watchdog can emit an unknown obligation with an empty unknowns
        # list; unknown is not health, so the alert must not close.
        rows = discover.findings(report([obligation("pr:x:1", "unknown")]))
        self.assertEqual([row["identity"] for row in rows], ["pr:x:1"])
        self.assertEqual(rows[0]["state"], "unknown")
        self.assertNotEqual(discover.alert_plan(rows, 5)["action"], "close")

    def test_unknown_obligation_prevents_retiring_legacy_reports(self):
        records = [{"number": 3, "identity": "pr:x:1"},
                   {"number": 4, "identity": "pr:x:2"},
                   {"number": 5, "identity": "watchdog-observation"}]
        report_with_unknown = report([obligation("pr:x:1", "unknown")])
        self.assertTrue(discover.report_is_degraded(report_with_unknown))
        self.assertEqual(discover.resolutions(report_with_unknown, records), [])
        # The watchdog's own summary is authoritative when present.
        summarised = {**report(), "summary": {"degraded": True}}
        self.assertTrue(discover.report_is_degraded(summarised))
        self.assertEqual(discover.resolutions(summarised, records), [])

    def test_resolutions_require_verified_resolution(self):
        records = [{"number": 3, "identity": "pr:x:1"},
                   {"number": 4, "identity": "pr:x:2"},
                   {"number": 5, "identity": "pr:x:3"},
                   {"number": 6, "identity": "watchdog-observation"}]
        rows = discover.resolutions(
            report([obligation("pr:x:1", "completed"),
                    obligation("pr:x:2", "stalled"),
                    obligation("pr:x:3", "unknown")]), records)
        # pr:x:3 is unknown, so the report is degraded: only the verified
        # resolution is retired, and the observation report stays open too.
        self.assertEqual([row["number"] for row in rows], [3])
        # A degraded report cannot prove that an absent obligation is resolved.
        rows = discover.resolutions(
            report(unknowns=["run index truncated"]), records)
        self.assertEqual(rows, [])

    def test_existing_matches_only_trusted_markers(self):
        def runner(args):
            self.assertIn("search/issues", args[1])
            return json.dumps({"items": [
                {"number": 5, "user": {"login": discover.TRUSTED_AUTHOR},
                 "body": LEGACY_MARKER},
                {"number": 6, "body": "unrelated"},
                {"number": 7, "pull_request": True, "user": {"login": discover.TRUSTED_AUTHOR},
                 "body": LEGACY_MARKER},
                {"number": 8, "user": {"login": "someone"},
                 "body": LEGACY_MARKER + "\n\n- Obligation: `pr:x:1` (pr)"},
            ]})
        self.assertEqual(discover.existing(REPO, runner), {"a" * 64: [5]})

    def test_alert_issue_ignores_a_foreign_issue_with_the_marker(self):
        def runner(args):
            self.assertIn("search/issues", args[1])
            return json.dumps({"items": [
                {"number": 9, "title": discover.ALERT_TITLE,
                 "user": {"login": "someone"}, "body": discover.ALERT_MARKER}]})
        self.assertIsNone(discover.alert_issue(REPO, runner))

    def test_alert_issue_adopts_only_the_trusted_alert(self):
        def runner(args):
            self.assertIn("search/issues", args[1])
            return json.dumps({"items": [
                {"number": 9, "title": discover.ALERT_TITLE,
                 "user": {"login": "someone"}, "body": discover.ALERT_MARKER},
                {"number": 10, "title": "unrelated",
                 "user": {"login": discover.TRUSTED_AUTHOR}, "body": discover.ALERT_MARKER},
                {"number": 11, "title": discover.ALERT_TITLE,
                 "user": {"login": discover.TRUSTED_AUTHOR},
                 "body": "quoted:\n" + discover.ALERT_MARKER},
                {"number": 12, "pull_request": True, "title": discover.ALERT_TITLE,
                 "user": {"login": discover.TRUSTED_AUTHOR}, "body": discover.ALERT_MARKER},
                {"number": 13, "title": discover.ALERT_TITLE,
                 "user": {"login": discover.TRUSTED_AUTHOR},
                 "body": discover.ALERT_MARKER + "\n\n## Delivery liveness alert"},
            ]})
        self.assertEqual(discover.alert_issue(REPO, runner), 13)

    def test_open_reports_reads_the_obligation_identity(self):
        def runner(args):
            return json.dumps({"items": [
                {"number": 5, "user": {"login": discover.TRUSTED_AUTHOR},
                 "body": LEGACY_MARKER + "\n\n- Obligation: `pr:x:1` (pr)"}]})
        self.assertEqual(discover.open_reports(REPO, runner),
                         [{"number": 5, "fingerprint": "a" * 64, "identity": "pr:x:1"}])

    def test_open_reports_ignores_a_foreign_issue_with_the_marker(self):
        def runner(args):
            return json.dumps({"items": [
                {"number": 8, "user": {"login": "someone"},
                 "body": LEGACY_MARKER + "\n\n- Obligation: `pr:x:1` (pr)"}]})
        self.assertEqual(discover.open_reports(REPO, runner), [])
        self.assertEqual(discover.existing(REPO, runner), {})

    def test_apply_creates_one_rolling_alert_for_many_stalls(self):
        rows = discover.findings(report([obligation("pr:x:1"), obligation("pr:x:2")]))
        calls = []

        def runner(args, input_text=None):
            calls.append((args, input_text))
            return json.dumps({"number": 100})

        result = discover.apply(report(), rows, [], None, REPO, RUN_URL, runner)
        self.assertEqual(result["created"], [100])
        self.assertEqual(len(calls), 1)
        args, payload = calls[0]
        self.assertEqual(args[:4], ["api", f"repos/{REPO}/issues", "-X", "POST"])
        self.assertEqual(json.loads(payload)["title"], discover.ALERT_TITLE)
        self.assertIn("pr:x:2", json.loads(payload)["body"])

    def test_apply_updates_the_existing_alert(self):
        rows = discover.findings(report([obligation("pr:x:1")]))
        calls = []

        def runner(args, input_text=None):
            calls.append((args, input_text))
            return "{}"

        result = discover.apply(report(), rows, [], 12, REPO, RUN_URL, runner)
        self.assertEqual(result["alert"], {"action": "update", "issue": 12})
        self.assertEqual(calls[0][0][1], f"repos/{REPO}/issues/12")
        self.assertIn("PATCH", calls[0][0])

    def test_apply_closes_the_alert_when_clear(self):
        calls = []

        def runner(args, input_text=None):
            calls.append((args, input_text))
            return "{}"

        result = discover.apply(report(), [], [], 12, REPO, RUN_URL, runner)
        self.assertEqual(result["alert"], {"action": "close", "issue": 12})
        self.assertEqual(len(calls), 2)
        self.assertIn("comments", calls[0][0][1])
        self.assertIn(RUN_URL, json.loads(calls[0][1])["body"])
        self.assertEqual(json.loads(calls[1][1])["state"], "closed")

    def test_apply_closes_a_stale_report_with_resolving_evidence(self):
        records = [{"number": 8, "identity": "pr:x:1"}]
        calls = []

        def runner(args, input_text=None):
            calls.append((args, input_text))
            return "{}"

        result = discover.apply(report([obligation("pr:x:1", "completed")]),
                                [], records, None, REPO, RUN_URL, runner)
        self.assertEqual(result["closed"], [8])
        self.assertIn("pr:x:1", json.loads(calls[0][1])["body"])
        self.assertIn(RUN_URL, json.loads(calls[0][1])["body"])
        self.assertEqual(json.loads(calls[1][1])["state"], "closed")


if __name__ == "__main__":
    unittest.main()
