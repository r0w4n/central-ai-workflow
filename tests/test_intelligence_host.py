"""Hosted project-intelligence orchestration with a mocked GitHub boundary."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/central-maintenance"))
import intelligence as contract  # noqa: E402
import intelligence_host as host  # noqa: E402

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
REPO = "r0w4n/Rudiment"
REVISION = "a" * 40


def config(**changes):
    value = {
        "schema": 1,
        "project": "rudiment",
        "prompt": ".central-ai/intelligence/rudiment.md",
        "events": ["issues.opened", "pull_request.closed", "schedule.reconcile"],
        "capabilities": ["shell"],
        "budgets": {"max_runtime_minutes": 20, "max_proposals": 2,
                    "max_runs_per_day": 4},
        "publication": {"labels": ["project-intelligence"],
                        "max_new_issues_per_day": 2},
    }
    value.update(changes)
    return value


def event(delivery="delivery-1", **changes):
    value = {
        "delivery": delivery,
        "event": "issues",
        "action": "opened",
        "repository": REPO,
        "actor": "r0w4n",
        "object": {"kind": "issue", "id": 562},
        "ref": "main",
        "labels": [],
    }
    value.update(changes)
    return value


def proposal(**changes):
    value = {
        "kind": "new-issue",
        "target": None,
        "title": "Record timing regression evidence",
        "priority": "P2",
        "rationale": "Timing diagnostics show a regression after the merge.",
        "evidence": ["run 123: p95 rose from 400ms to 900ms"],
        "acceptance_criteria": ["A focused timing test covers the regression"],
        "dependencies": [],
        "confidence": 0.8,
    }
    value.update(changes)
    return value


def assessment(item, proposals=None, **changes):
    value = {"schema": 1, "project": item["project"],
             "event_key": item["event_key"],
             "summary": "bounded assessment",
             "proposals": proposals or []}
    value.update(changes)
    return value


class FakeGitHub:
    """The GitHub/API boundary: no network, no gh, no credentials."""

    def __init__(self, issues=None, pulls=None, branches=None):
        self.issue_store = list(issues or [])
        self.pulls = list(pulls or [])
        self.branch_list = list(branches or [])
        self.created = []
        self.next_number = 100

    def issues(self, state="open"):
        if state == "open":
            return [issue for issue in self.issue_store
                    if (issue.get("state") or "open").lower() == "open"]
        return self.issue_store

    def open_issues(self):
        return self.issues("open")

    def open_pulls(self):
        return self.pulls

    def branches(self):
        return self.branch_list

    def invalidate_issues(self):
        pass

    def create_issue(self, title, body, labels):
        number = self.next_number
        self.next_number += 1
        issue = {"number": number, "state": "open", "title": title,
                 "body": body,
                 "labels": [{"name": label} for label in labels],
                 "assignees": [], "user": {"login": host.AUTOMATION_ACTOR}}
        self.issue_store.append(issue)
        self.created.append(issue)
        return issue

    def update_issue(self, number, body):
        for issue in self.issue_store:
            if issue["number"] == number:
                issue["body"] = body
                return issue
        raise AssertionError(f"issue {number} not found")


def state_issue(state, number=1, author=None, issue_state="open"):
    return {"number": number, "state": issue_state,
            "title": contract.state_issue_title("rudiment"),
            "body": contract.render_state_issue("rudiment", state),
            "labels": [], "assignees": [],
            "user": {"login": author or host.AUTOMATION_ACTOR}}


class Fixture:
    def __init__(self, root, client=None):
        self.root = Path(root)
        directory = self.root / ".central-ai/intelligence"
        directory.mkdir(parents=True)
        (directory / "rudiment.json").write_text(
            json.dumps(config()), encoding="utf-8")
        (directory / "rudiment.md").write_text(
            "# Rudiment intelligence\nInspect the application read-only.",
            encoding="utf-8")
        (self.root / ".github").mkdir()
        (self.root / ".github/CODEOWNERS").write_text(
            ".central-ai/intelligence/ @r0w4n\n", encoding="utf-8")
        self.input = self.root / "input"
        self.matrix = self.root / "matrix.json"
        self.client = client or FakeGitHub()

    def prepare(self, event_value=None, now=NOW):
        return host.prepare(self.root, self.client, event_value or event(), now,
                            REVISION, self.input, self.matrix)

    def items(self):
        return json.loads((self.input / "items.json").read_text(encoding="utf-8"))

    def assess(self, item, value):
        directory = (self.root / "assessments" /
                     f"intelligence-assessment-{item['project']}-{item['event_key']}" /
                     f"{item['project']}-{item['event_key']}")
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "assessment.json").write_text(
            json.dumps(value), encoding="utf-8")

    def publish(self, now=NOW + timedelta(minutes=5)):
        return host.publish(self.client, self.input,
                            self.root / "assessments", now)


class PrepareContract(unittest.TestCase):
    def test_reserves_once_and_a_replay_is_a_noop(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            result = fixture.prepare()
            self.assertEqual(len(result["items"]), 1)
            self.assertEqual(len(fixture.client.created), 1)  # state issue
            # The workflow writes this value into GITHUB_OUTPUT, which requires
            # one line; a pretty-printed matrix would fail the job.
            self.assertEqual(len(fixture.matrix.read_text().strip().splitlines()), 1)
            replay = fixture.prepare(now=NOW + timedelta(minutes=1))
            self.assertEqual(replay["items"], [])
            self.assertEqual(json.loads(fixture.matrix.read_text()), [])
            self.assertEqual(len(fixture.client.created), 1)

    def test_self_generated_events_never_reserve_or_create_state(self):
        for value in (event(actor="github-actions[bot]"),
                      event(labels=["project-intelligence"])):
            with tempfile.TemporaryDirectory() as root:
                fixture = Fixture(root)
                result = fixture.prepare(value)
                self.assertEqual(result["items"], [])
                self.assertEqual(fixture.client.created, [])

    def test_unsubscribed_event_does_not_reserve(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            result = fixture.prepare(event(event="issues", action="labeled"))
            self.assertEqual(result["items"], [])
            self.assertIn("not subscribed",
                          result["skipped"][0]["reason"])
            self.assertEqual(fixture.client.created, [])

    def test_daily_run_budget_blocks_a_reservation(self):
        full = {"schema": 1, "runs": [
            {"event_key": f"k{index}", "outcome": "no-op",
             "finished_at": "2026-12-16T11:00:00Z"} for index in range(4)]}
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root, FakeGitHub(issues=[state_issue(full)]))
            result = fixture.prepare()
            self.assertEqual(result["items"], [])
            self.assertIn("budget", result["skipped"][0]["decision"])

    def test_unsupported_capability_is_skipped_not_silently_downgraded(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            path = fixture.root / ".central-ai/intelligence/rudiment.json"
            path.write_text(json.dumps(config(capabilities=["shell", "browser"])),
                            encoding="utf-8")
            result = fixture.prepare()
            self.assertEqual(result["items"], [])
            self.assertIn("unsupported hosted capabilities",
                          result["skipped"][0]["reason"])

    def test_prompt_must_be_protected_in_the_pinned_revision(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            (fixture.root / ".github/CODEOWNERS").write_text(
                ".github/** @r0w4n\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "protection"):
                fixture.prepare()

    def test_corrupt_state_issue_fails_closed_without_overwriting(self):
        broken = state_issue({"schema": 1, "runs": []})
        broken["body"] = "not a state document"
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root, FakeGitHub(issues=[broken]))
            with self.assertRaisesRegex(ValueError, "marker"):
                fixture.prepare()
            self.assertEqual(fixture.client.issue_store[0]["body"],
                             "not a state document")

    def test_two_projects_share_one_event_without_colliding(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            directory = root / ".central-ai/intelligence"
            directory.mkdir(parents=True)
            for name in ("alpha", "beta"):
                (directory / f"{name}.json").write_text(json.dumps(config(
                    project=name,
                    prompt=f".central-ai/intelligence/{name}.md")),
                    encoding="utf-8")
                (directory / f"{name}.md").write_text(
                    f"# {name} objectives", encoding="utf-8")
            (root / ".github").mkdir()
            (root / ".github/CODEOWNERS").write_text(
                ".central-ai/intelligence/ @r0w4n\n", encoding="utf-8")
            client = FakeGitHub()
            input_dir = root / "input"
            matrix = root / "matrix.json"
            result = host.prepare(root, client, event(), NOW, REVISION,
                                  input_dir, matrix)
            self.assertEqual({item["project"] for item in result["items"]},
                             {"alpha", "beta"})
            self.assertEqual(len({item["prompt_file"]
                                  for item in result["items"]}), 2)
            for item in result["items"]:
                prompt = (input_dir / item["prompt_file"]).read_text()
                self.assertIn(f"`{item['project']}`", prompt)
                self.assertIn(f"# {item['project']} objectives", prompt)
            matrix_value = json.loads(matrix.read_text())
            self.assertEqual({entry["project"] for entry in matrix_value},
                             {"alpha", "beta"})
            for item in result["items"]:
                directory = (root / "assessments" /
                             f"intelligence-assessment-{item['project']}-{item['event_key']}" /
                             f"{item['project']}-{item['event_key']}")
                directory.mkdir(parents=True)
                (directory / "assessment.json").write_text(json.dumps({
                    "schema": 1, "project": item["project"],
                    "event_key": item["event_key"],
                    "summary": "bounded", "proposals": [proposal()],
                }), encoding="utf-8")
            summary = host.publish(client, input_dir, root / "assessments",
                                   NOW + timedelta(minutes=5))
            self.assertEqual(len(summary["published"]), 2)

    def test_state_issue_requires_the_automation_author(self):
        with tempfile.TemporaryDirectory() as root:
            foreign = state_issue({"schema": 1, "runs": []}, number=9,
                                  author="someone-else")
            fixture = Fixture(root, FakeGitHub(issues=[foreign]))
            self.assertEqual(len(fixture.prepare()["items"]), 1)
            owned = [issue for issue in fixture.client.created
                     if issue["title"] ==
                     contract.state_issue_title("rudiment")]
            self.assertEqual(len(owned), 1)
            self.assertEqual(owned[0]["user"]["login"],
                             host.AUTOMATION_ACTOR)

    def test_closed_state_issue_fails_closed_instead_of_resetting(self):
        with tempfile.TemporaryDirectory() as root:
            closed = state_issue({"schema": 1, "runs": []},
                                 issue_state="closed")
            fixture = Fixture(root, FakeGitHub(issues=[closed]))
            with self.assertRaisesRegex(ValueError, "closed"):
                fixture.prepare()
            self.assertEqual(fixture.client.created, [])

    def test_staged_prompt_binds_event_revision_and_denials(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            item = fixture.prepare()["items"][0]
            prompt = (fixture.input / item["prompt_file"]).read_text()
            self.assertIn(item["event_key"], prompt)
            self.assertIn(REVISION, prompt)
            self.assertIn("dispatch-worker", prompt)
            self.assertIn("ai-task", prompt)
            self.assertIn("Rudiment intelligence", prompt)
            self.assertEqual(item["allowed_tools"],
                             ["bash", "glob", "grep", "list", "read"])


class PublishContract(unittest.TestCase):
    def test_assessment_path_accepts_both_download_layouts(self):
        key = "a" * 64
        for relative in (f"intelligence-assessment-alpha-{key}/alpha-{key}",
                         f"alpha-{key}"):
            with tempfile.TemporaryDirectory() as root:
                directory = Path(root) / relative
                directory.mkdir(parents=True)
                path = directory / "assessment.json"
                path.write_text("{}", encoding="utf-8")
                self.assertEqual(
                    host.assessment_path(root, "alpha", key), path)
        with tempfile.TemporaryDirectory() as root:
            for index in (1, 2):
                directory = Path(root) / str(index) / f"alpha-{key}"
                directory.mkdir(parents=True)
                (directory / "assessment.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exactly once"):
                host.assessment_path(root, "alpha", key)

    def test_accepted_proposal_creates_one_backlog_issue_without_ai_task(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            item = fixture.prepare()["items"][0]
            fixture.assess(item, assessment(item, [proposal()]))
            summary = fixture.publish()
            self.assertEqual(len(fixture.client.created), 2)  # state + proposal
            issue = fixture.client.created[-1]
            self.assertTrue(issue["title"].startswith("[P2] "))
            self.assertNotIn("ai-task", [label["name"] for label in issue["labels"]])
            self.assertIn("central-project-intelligence", issue["body"])
            self.assertEqual(len(summary["published"]), 1)

    def test_publish_replay_is_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            item = fixture.prepare()["items"][0]
            fixture.assess(item, assessment(item, [proposal()]))
            fixture.publish()
            count = len(fixture.client.created)
            replay = fixture.publish(now=NOW + timedelta(minutes=10))
            self.assertEqual(len(fixture.client.created), count)
            self.assertEqual(len(replay["skipped"]), 1)

    def test_duplicate_against_open_backlog_is_not_published(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            first = fixture.prepare()["items"][0]
            fixture.assess(first, assessment(first, [proposal()]))
            fixture.publish()
            existing = fixture.client.created[-1]
            second = fixture.prepare(event(delivery="delivery-2"),
                                     now=NOW + timedelta(minutes=6))["items"][0]
            fixture.assess(second, assessment(second, [proposal()]))
            count = len(fixture.client.created)
            summary = fixture.publish(now=NOW + timedelta(minutes=11))
            self.assertEqual(len(fixture.client.created), count)
            self.assertEqual(summary["skipped"][-1]["event_key"],
                             second["event_key"])
            self.assertIn("central-project-intelligence", existing["body"])

    def test_malformed_proposal_is_rejected_without_publication(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            item = fixture.prepare()["items"][0]
            fixture.assess(item, assessment(item, [proposal(labels=["ai-task"])]))
            summary = fixture.publish()
            self.assertEqual(len(fixture.client.created), 1)  # state only
            self.assertEqual(len(summary["denied"]), 1)
            self.assertEqual(summary["denied"][0]["outcome"], "denied")

    def test_missing_assessment_records_a_bounded_failure(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            fixture.prepare()
            summary = fixture.publish()
            self.assertEqual(len(summary["failed"]), 1)
            self.assertEqual(len(fixture.client.created), 1)  # state only
            # A later retry is still possible inside the attempt budget.
            result = fixture.prepare(now=NOW + timedelta(minutes=30))
            self.assertEqual(len(result["items"]), 1)

    def test_no_op_assessment_records_no_op(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            item = fixture.prepare()["items"][0]
            fixture.assess(item, assessment(
                item, no_op_reason="no justified change"))
            summary = fixture.publish()
            self.assertEqual(summary["skipped"][0]["event_key"],
                             item["event_key"])
            self.assertEqual(len(fixture.client.created), 1)  # state only


class EventMapping(unittest.TestCase):
    def test_issue_event_binds_repository_object_and_ref(self):
        payload = {"action": "opened", "repository": {"default_branch": "main"},
                   "issue": {"number": 562, "updated_at": "2026-12-16T12:00:00Z",
                             "labels": [{"name": "bug"}]}}
        value = host.event_from_payload("issues", payload, REPO, "r0w4n", "1")
        self.assertEqual(value["event"], "issues")
        self.assertEqual(value["action"], "opened")
        self.assertEqual(value["object"], {"kind": "issue", "id": 562})
        self.assertEqual(value["labels"], ["bug"])

    def test_workflow_run_of_the_caller_is_suppressed(self):
        payload = {"action": "completed",
                   "workflow_run": {"id": 9, "name": "Project intelligence",
                                    "head_branch": "main"}}
        self.assertIsNone(host.event_from_payload(
            "workflow_run", payload, REPO, "github-actions[bot]", "1",
            "Project intelligence"))
        self.assertIsNotNone(host.event_from_payload(
            "workflow_run", payload, REPO, "r0w4n", "1", "Another workflow"))

    def test_diagnostic_dispatch_maps_to_the_generic_event(self):
        payload = {"action": "diagnostic.completed",
                   "repository": {"default_branch": "main"},
                   "client_payload": {"diagnostic_id": "d-1"}}
        value = host.event_from_payload(
            "repository_dispatch", payload, REPO, "r0w4n", "1")
        self.assertEqual(value["event"], "diagnostic")
        self.assertEqual(value["action"], "completed")
        self.assertEqual(value["object"], {"kind": "diagnostic", "id": "d-1"})

    def test_schedule_is_a_bounded_reconcile_event(self):
        value = host.event_from_payload(
            "schedule", {"repository": {"default_branch": "main"}},
            REPO, "r0w4n", "run-1")
        self.assertEqual((value["event"], value["action"]),
                         ("schedule", "reconcile"))


if __name__ == "__main__":
    unittest.main()
