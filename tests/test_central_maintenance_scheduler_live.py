"""Live-state collection and bounded admission for Central maintenance (#237)."""
import importlib.util
import json
import re
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import watchdog  # noqa: E402
SPEC = importlib.util.spec_from_file_location(
    "scheduler", ROOT / "scripts/central-maintenance/scheduler.py")
scheduler = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scheduler)

REPO = "r0w4n/central-ai-workflow"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
RUN_URL = f"https://github.com/{REPO}/actions/runs/99"


def node(number, title=None, body="Details", labels=("ai-task",), blocked=(),
         assignees=(), author="r0w4n"):
    return {"number": number, "title": title or f"[P2] Issue {number}",
            "body": body, "state": "OPEN",
            "createdAt": "2026-12-01T00:00:00Z",
            "author": {"login": author},
            "labels": {"nodes": [{"name": name} for name in labels]},
            "assignees": {"nodes": [{"login": login} for login in assignees]},
            "blockedBy": {"nodes": [{"number": n, "state": s} for n, s in blocked]}}


EVIDENCE_RUNS = {
    111: {"name": "Central AI reconciliation sweep", "conclusion": "success",
          "head_branch": "main", "created_at": "2026-12-14T11:00:00Z",
          "updated_at": "2026-12-14T11:05:00Z"},
    222: {"name": "Central AI maintenance discovery", "conclusion": "success",
          "head_branch": "main", "created_at": "2026-12-14T11:25:00Z",
          "updated_at": "2026-12-14T11:35:00Z"},
}


def evidence_issue(created="2026-12-14T11:30:00Z"):
    return {"number": 9, "title": "[P1] delivery liveness: pr x", "state": "OPEN",
            "createdAt": created,
            "body": "\n".join([
                "<!-- central-ai-maintenance-evidence v=1 fingerprint=" + "a" * 64 +
                " source=delivery-watchdog -->",
                "- Evidence run: https://github.com/r0w4n/central-ai-workflow/actions/runs/111",
                "- Discovery run: https://github.com/r0w4n/central-ai-workflow/actions/runs/222",
                "- Obligation: `pr:r0w4n/central-ai-workflow:42` (pr)",
                ""]),
            "author": {"login": "github-actions[bot]"},
            "labels": {"nodes": []}, "assignees": {"nodes": []},
            "blockedBy": {"nodes": []}}


class FakeRunner:
    def __init__(self, issues, branches=(), prs=(), comments=None,
                 dispatch_error=False, always_more=False, runs=None,
                 pulls_state="open", task_runs=(), run_total=None,
                 linked_unreadable=(), issue_overrides=None, missing_issues=(),
                 head_runs=None, head_run_total=None, head_run_error=False):
        self.issues = issues
        self.runs = runs or {}
        self.task_runs = list(task_runs)
        self.run_total = len(self.task_runs) if run_total is None else run_total
        self.head_runs = dict(head_runs or {})
        self.head_run_total = (dict(head_run_total)
                               if head_run_total is not None else None)
        self.head_run_error = head_run_error
        self.linked_unreadable = set(linked_unreadable)
        self.issue_overrides = dict(issue_overrides or {})
        self.missing_issues = set(missing_issues)
        self.pulls_state = pulls_state
        self.pull_details = {}
        self.branches = list(branches)
        self.prs = list(prs)
        self.comments = comments or {}
        self.dispatch_error = dispatch_error
        self.always_more = always_more
        self.label_applied = False
        self.caller_content = "caller v1"
        self.central_workflows = {}
        self.consumer_workflows = {}
        self.content_unreadable = False
        self.content_reads = []
        self.comment_posts = []
        self.label_posts = []
        self.calls = []
        self.task_run_workflows = []

    def __call__(self, args, input_text=None):
        self.calls.append((list(args), input_text))
        if args[:2] == ["api", "graphql"]:
            return json.dumps({"data": {"repository": {"issues": {
                "pageInfo": {"hasNextPage": self.always_more, "endCursor": "next"},
                "nodes": self.issues}}}})
        if args[0] == "api" and "--paginate" in args:
            path = args[-1]
            if "/branches" in path:
                return json.dumps([self.branches])
            match = re.search(r"/issues/(\d+)/comments", path)
            assert match, path
            return json.dumps([self.comments.get(int(match[1]), [])])
        task_runs = (re.search(r"/actions/workflows/([^/]+)/runs\?", args[-1])
                     if args[0] == "api" else None)
        if task_runs:
            self.task_run_workflows.append(task_runs[1])
            return json.dumps({"workflow_runs": self.task_runs, "total_count": self.run_total})
        if args[0] == "api" and re.fullmatch(
                r"repos/[^/]+/[^/]+/actions/runs\?head_sha=[0-9a-f]{40}&per_page=100",
                args[1]):
            if self.head_run_error:
                raise RuntimeError("gh api failed: HTTP 500")
            head = args[1].split("head_sha=", 1)[1].split("&", 1)[0]
            rows = self.head_runs.get(head, [])
            total = (self.head_run_total.get(head, len(rows))
                     if self.head_run_total is not None else len(rows))
            return json.dumps({"workflow_runs": rows, "total_count": total})
        if args[:2] == ["pr", "list"]:
            fields = (args[args.index("--json") + 1].split(",")
                      if "--json" in args else [])
            return json.dumps([{key: entry[key] for key in fields if key in entry}
                               for entry in self.prs])
        if args[:2] == ["pr", "view"]:
            number = int(args[2])
            row = next((entry for entry in self.prs
                        if entry.get("number") == number), None)
            if row is None:
                raise RuntimeError("gh pr view failed: Not Found (HTTP 404)")
            view = {"state": "OPEN", **row,
                    **self.pull_details.get(number, {})}
            view["number"] = view.get("number", number)
            view["headRefOid"] = view.get("headRefOid") or row.get("headRefOid")
            view["createdAt"] = view.get("createdAt") or "2026-12-14T02:30:00Z"
            if "auto_merge" in view:
                view["autoMergeRequest"] = view.get("auto_merge")
            fields = (args[args.index("--json") + 1].split(",")
                      if "--json" in args else [])
            return json.dumps({key: view[key] for key in fields if key in view})
        if args[:3] == ["api", "--method", "POST"] and args[3].endswith("/labels"):
            self.label_posts.append(args[3])
            self.label_applied = True
            return "{}"
        if args[0] == "api" and "/contents/.github/workflows/" in args[1]:
            import base64
            if self.content_unreadable:
                raise RuntimeError(
                    "gh api failed after 4 attempts: HTTP 500: Server Error")
            content = self.caller_content
            name = args[1].split("/.github/workflows/", 1)[1].split("?", 1)[0]
            ref = (args[1].split("?ref=", 1)[1]
                   if "?ref=" in args[1] else "")
            if ("r0w4n/central-ai-workflow/contents/" in args[1]
                    and (name in ({"opencode-ai-task.yml"}
                                  | set(self.central_workflows)))):
                self.content_reads.append((name, ref))
                content = self.central_workflows.get(name)
                if content is None:
                    path = ROOT / ".github/workflows" / name
                    content = (path.read_text() if path.exists()
                               else self.caller_content)
            elif name in self.consumer_workflows:
                self.content_reads.append((name, ref))
                content = self.consumer_workflows[name]
            return json.dumps({"content": base64.b64encode(
                content.encode()).decode()})
        if args[:2] == ["variable", "get"]:
            raise RuntimeError("gh variable get failed: HTTP 404: Not Found")
        if args[:3] == ["api", "--method", "POST"]:
            if args[3].endswith("/comments"):
                self.comment_posts.append(json.loads(input_text or "{}").get("body", ""))
            return json.dumps({"id": 555})
        if args[0] == "workflow":
            if self.dispatch_error:
                raise RuntimeError("dispatch failed")
            return ""
        if args[:3] == ["api", "--method", "DELETE"]:
            return ""
        if args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/pulls/[0-9]+", args[1]):
            number = int(args[1].rsplit("/", 1)[1])
            return json.dumps({"state": self.pulls_state,
                               **self.pull_details.get(number, {})})
        if args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/[0-9]+", args[1]):
            number = int(args[1].rsplit("/", 1)[1])
            return json.dumps(self.runs.get(number, {}))
        if args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+", args[1]):
            number = int(args[1].rsplit("/", 1)[1])
            if number in self.linked_unreadable or number in self.missing_issues:
                raise RuntimeError(
                    f"gh api failed after 4 attempts: Not Found (HTTP 404)")
            override = self.issue_overrides.get(number, {})
            source = next((entry for entry in self.issues
                           if entry["number"] == number), {
                "number": number, "title": f"[P2] Issue {number}", "body": "",
                "labels": {"nodes": []}, "author": {"login": "r0w4n"}})
            names = [label["name"] for label in source["labels"]["nodes"]]
            if self.label_applied and "ai-task" not in names:
                names.append("ai-task")
            document = {"number": number, "title": source["title"],
                        "body": source["body"], "state": "open",
                        "labels": [{"name": name} for name in names],
                        "user": {"login": source["author"]["login"]}}
            document.update(override)
            return json.dumps(document)
        raise AssertionError(f"unexpected call {args}")


def claim_comment(issue, created=NOW - timedelta(hours=1), claim_id=None):
    issue = {**issue, "labels": [label["name"] for label in issue["labels"]["nodes"]]}
    payload = scheduler.admission.make_payload(issue, REPO, 42, RUN_URL, created)
    return {"id": claim_id or 900 + issue["number"],
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{issue['number']}",
            "created_at": "2026-12-14T11:00:00Z",
            "updated_at": "2026-12-14T11:00:00Z",
            "body": scheduler.admission.render(payload)}


def trusted_receipt(comment_id, body, issue=1, created="2026-12-14T12:00:00Z",
                    author=None, edited=False, issue_url=None):
    user = author or {"login": "github-actions[bot]", "type": "Bot"}
    return {"id": comment_id,
            "user": user,
            "issue_url": issue_url or f"https://api.github.com/repos/{REPO}/issues/{issue}",
            "created_at": created,
            "updated_at": ("2026-12-14T12:05:00Z" if edited else created),
            "body": body}


class FailFirstDispatchRunner(FakeRunner):
    """Fail the first workflow dispatch, then behave normally."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failed = False

    def __call__(self, args, input_text=None):
        if args[0] == "workflow" and not self.failed:
            self.failed = True
            self.calls.append((list(args), input_text))
            raise RuntimeError("HTTP 403: rate limit exceeded")
        return super().__call__(args, input_text)


class RejectDispatchRunner(FakeRunner):
    """Refuse the first N dispatches with a definitive HTTP 422."""

    def __init__(self, *args, rejections=1, **kwargs):
        super().__init__(*args, **kwargs)
        self.rejections = rejections

    def __call__(self, args, input_text=None):
        if args[0] == "workflow" and self.rejections > 0:
            self.rejections -= 1
            self.calls.append((list(args), input_text))
            raise subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 422: Validation Failed")
        return super().__call__(args, input_text)


class FreshIdRunner(RejectDispatchRunner):
    """Reject dispatches and mint distinct comment ids, like GitHub."""

    def __init__(self, *args, rejections=1, **kwargs):
        super().__init__(*args, rejections=rejections, **kwargs)
        self.next_id = 1000

    def __call__(self, args, input_text=None):
        if args[:3] == ["api", "--method", "POST"] and args[3].endswith("/comments"):
            self.next_id += 1
            self.comment_posts.append(json.loads(input_text or "{}").get("body", ""))
            return json.dumps({"id": self.next_id})
        return super().__call__(args, input_text)


class VariableRunner(FakeRunner):
    """Serve the configured repository variable through `gh variable get`."""

    def __init__(self, *args, variable=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.variable = variable

    def __call__(self, args, input_text=None):
        if args[:2] == ["variable", "get"]:
            self.calls.append((list(args), input_text))
            if self.variable is None:
                raise RuntimeError("gh variable get failed: HTTP 404: Not Found")
            return self.variable
        return super().__call__(args, input_text)


class ReopenedDependencyRunner(FakeRunner):
    """A dependency reads as completed during collection, then reopens."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dependency_reads = 0

    def __call__(self, args, input_text=None):
        if (args[0] == "api" and
                re.fullmatch(r"repos/[^/]+/[^/]+/issues/2", args[1])):
            self.dependency_reads += 1
            self.issue_overrides[2] = (
                {"state": "closed", "state_reason": "completed"}
                if self.dependency_reads == 1 else {"state": "open"})
        return super().__call__(args, input_text)


class Scheduler(unittest.TestCase):
    def test_collect_maps_branches_prs_claims_and_attempts(self):
        runner = FakeRunner([node(1), node(2)], branches=[{"name": "ai/issue-1"}],
                            prs=[{"headRefName": "ai/issue-1", "number": 9}],
                            comments={1: [claim_comment(node(1))], 2: []})
        backlog = scheduler.collect(REPO, NOW, runner)
        first, second = backlog["issues"]
        self.assertTrue(first["branch_exists"])
        self.assertEqual(first["open_pr"], 9)
        self.assertTrue(first["active_claim"])
        self.assertEqual(first["attempts"], 1)
        self.assertFalse(second["active_claim"])
        self.assertEqual(second["attempts"], 0)

    def test_run_selects_one_and_admits_it(self):
        runner = FakeRunner([node(1, "[P2] optional"), node(2, "[P1] defect")])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [2])
        posts = [args for args, _ in runner.calls if args[:3] == ["api", "--method", "POST"]]
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(dispatches), 1)
        self.assertIn("admission_comment_id=555", dispatches[0])

    def test_rejected_dispatch_is_recorded_and_identical_attempts_suppressed(self):
        # Faithful ids: the retry gets a NEW admission id, so only a record
        # keyed per issue (not per grant) can suppress the identical payload.
        runner = FreshIdRunner([node(1)])
        with self.assertRaisesRegex(ValueError, "HTTP 422"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        marker = runner.comment_posts[-1]
        self.assertIn("central-ai-dispatch-rejected", marker)
        # The grant is gone (expired/released) but the durable record remains.
        runner.comments[1] = [{"id": 2000, "user": {"login": "github-actions[bot]", "type": "Bot"},
                               "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
                               "created_at": "2026-12-14T11:00:00Z",
                               "updated_at": "2026-12-14T11:00:00Z",
                               "body": marker}]
        dispatches = len([args for args, _ in runner.calls if args[0] == "workflow"])
        with self.assertRaisesRegex(ValueError, "identical dispatch"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls if args[0] == "workflow"]),
                         dispatches)
        # A changed installed caller is verified correction: resume exactly once.
        runner.caller_content = "caller v2"
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls if args[0] == "workflow"]),
                         dispatches + 1)

    def test_rejected_dispatch_cap_stops_even_a_changed_caller(self):
        runner = FakeRunner([node(1)])
        digest = scheduler.payload_digest(scheduler.dispatch_fields(1))
        runner.comments[1] = [{"id": 2001, "user": {"login": "github-actions[bot]", "type": "Bot"},
                               "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
                               "created_at": "2026-12-14T11:00:00Z",
                               "updated_at": "2026-12-14T11:00:00Z",
                               "body": f"<!-- central-ai-dispatch-rejected issue=1 fields={digest} "
                                       f"caller=unknown attempts=3 -->"}]
        with self.assertRaisesRegex(ValueError, "identical dispatch"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual([args for args, _ in runner.calls if args[0] == "workflow"], [])

    def test_untrusted_marker_cannot_suppress_a_dispatch(self):
        runner = FakeRunner([node(1)])
        digest = scheduler.payload_digest(
            ["task_mode=implementation", "issue_number=1", "dry_run=false",
             "admission_comment_id=555"])
        runner.comments[1] = [{"id": 777, "user": {"login": "mallory", "type": "User"},
                               "body": f"<!-- central-ai-dispatch-rejected admission=555 "
                                       f"fields={digest} caller=unknown attempts=1 -->"}]
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls if args[0] == "workflow"]), 1)

    def test_owner_p0_is_selected_before_an_older_ai_task_p1_obligation(self):
        old = node(10, "[P1] old obligation")
        old["createdAt"] = "2026-11-01T00:00:00Z"
        runner = FakeRunner([old, node(11, "[P0] owner urgent", labels=())])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [11])

    def test_one_sweep_fills_all_free_slots_and_a_repeat_sweep_is_a_noop(self):
        issues = [node(1, "[P0] first", labels=()),
                  node(2, "[P0] second", labels=()),
                  node(3, "[P0] third", labels=())]
        runner = FakeRunner(issues)
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner, max_concurrent_admissions=2)
        self.assertEqual(decision["selected"], [1, 2])
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(sum(args[0] == "workflow" for args, _ in runner.calls), 2)

        admitted = [node(number, "[P0] admitted", labels=("ai-task",))
                    for number in (1, 2, 3)]
        claims = {number: [claim_comment(admitted[number - 1], claim_id=900 + number)]
                  for number in (1, 2)}
        claims[3] = []
        live = [{"id": 5000 + number,
                 "display_title": f"AI task issue #{number} claim {900 + number}",
                 "status": "in_progress", "created_at": "2026-12-14T11:01:00Z"}
                for number in (1, 2)]
        second = FakeRunner(admitted, comments=claims, task_runs=live)
        decision = scheduler.run(REPO, NOW, apply=True, run_id=100, run_url=RUN_URL,
                                 runner=second, max_concurrent_admissions=2)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["active_admissions"], 2)
        self.assertFalse(any(
            args[0] == "workflow" or args[:3] == ["api", "--method", "POST"]
            for args, _ in second.calls))

    def test_open_title_dependency_holds_and_backfills_the_next_slot(self):
        runner = FakeRunner([
            node(1, "[P0][#2] blocked head", labels=()),
            node(2, "[P2] dependency", labels=()),
            node(3, "[P1] next eligible", labels=())])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [3])
        entry = {item["number"]: item for item in decision["items"]}[1]
        self.assertEqual(entry["state"], "blocked")
        self.assertIn("#2 is open", entry["reason"])
        writes = [args for args, _ in runner.calls
                  if args[:3] == ["api", "--method", "POST"]]
        self.assertFalse(any("/issues/1/" in args[3] for args in writes))
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(dispatches), 1)
        self.assertIn("issue_number=3", dispatches[0])

    def test_completed_dependency_unblocks_on_the_next_sweep(self):
        dependent = node(1, "[P1][#2] dependent", labels=())
        held = FakeRunner([dependent], issue_overrides={
            2: {"state": "open", "state_reason": None}})
        decision = scheduler.run(REPO, NOW, apply=False, runner=held)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["items"][0]["state"], "blocked")

        completed = FakeRunner([dependent], issue_overrides={
            2: {"state": "closed", "state_reason": "completed"}})
        decision = scheduler.run(REPO, NOW, apply=False, runner=completed)
        self.assertEqual(decision["selected"], [1])

    def test_not_planned_or_duplicate_dependency_stays_held_visibly(self):
        dependent = node(1, "[P1][#2] dependent", labels=())
        for outcome in ("not_planned", "duplicate"):
            with self.subTest(outcome=outcome):
                runner = FakeRunner([dependent], issue_overrides={
                    2: {"state": "closed", "state_reason": outcome}})
                decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
                self.assertEqual(decision["selected"], [])
                entry = decision["items"][0]
                self.assertEqual(entry["state"], "blocked")
                self.assertIn(f"#2 closed as {outcome}", entry["reason"])

    def test_manual_ai_task_does_not_bypass_the_title_dependency(self):
        runner = FakeRunner(
            [node(1, "[P1][#2] manually labelled", labels=("ai-task",))],
            issue_overrides={2: {"state": "open"}})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertFalse(any(
            args[0] == "workflow" or args[:3] == ["api", "--method", "POST"]
            for args, _ in runner.calls))

    def test_public_authored_title_marker_has_no_effect(self):
        runner = FakeRunner([
            node(1, "[P0][#2] public marker", labels=("ai-task",),
                 author="stranger"),
            node(2, "[P2] dependency")])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [1])
        self.assertEqual(decision["items"][0]["priority"], "P2")

    def test_claim_boundary_revalidates_a_dependency_reopened_after_collection(self):
        runner = ReopenedDependencyRunner(
            [node(1, "[P1][#2] dependent", labels=())])
        with self.assertRaises(ValueError) as raised:
            scheduler.run(REPO, NOW, apply=True, run_id=99,
                          run_url=RUN_URL, runner=runner)
        self.assertIn("#2 is open", str(raised.exception))
        self.assertFalse(any(
            args[0] == "workflow" or args[:3] == ["api", "--method", "POST"]
            for args, _ in runner.calls))

    def test_missing_title_dependency_is_reported_not_admitted(self):
        runner = FakeRunner([node(1, "[P1][#999] missing", labels=())],
                            missing_issues=(999,))
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [])
        entry = decision["items"][0]
        self.assertEqual(entry["state"], "blocked")
        self.assertIn("#999", entry["reason"])
        self.assertIn("does not exist", entry["reason"])

    def test_invalid_marker_deeper_in_the_chain_is_reported(self):
        runner = FakeRunner([
            node(1, "[P1][#2] chain head", labels=()),
            node(2, "[P2][#abc] malformed dependency", labels=())])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [])
        entry = {item["number"]: item for item in decision["items"]}[1]
        self.assertEqual(entry["state"], "blocked")
        self.assertIn("#2: expected exactly [#<issue>]", entry["reason"])

    def test_two_issue_and_longer_dependency_cycles_admit_no_member(self):
        cases = {
            "two": [node(1, "[P1][#2] first", labels=()),
                    node(2, "[P1][#1] second", labels=())],
            "longer": [node(1, "[P1][#2] first", labels=()),
                       node(2, "[P1][#3] second", labels=()),
                       node(3, "[P1][#1] third", labels=())],
        }
        for name, issues in cases.items():
            with self.subTest(cycle=name):
                decision = scheduler.run(
                    REPO, NOW, apply=False, runner=FakeRunner(issues),
                    max_concurrent_admissions=len(issues))
                self.assertEqual(decision["selected"], [])
                for entry in decision["items"]:
                    self.assertEqual(entry["state"], "blocked")
                    self.assertIn("cycle", entry["reason"])

    def test_failed_admission_does_not_abandon_the_remaining_free_slots(self):
        urgent = node(7, "[P0] urgent")
        urgent["createdAt"] = "2026-11-01T00:00:00Z"
        later = node(3, "[P0] later")
        runner = FailFirstDispatchRunner([urgent, later])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner, max_concurrent_admissions=2)
        # Priority order, not issue-number order: #7 precedes #3.
        self.assertEqual(decision["selected"], [7, 3])
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(dispatches), 2)
        self.assertIn("issue_number=7", dispatches[0])
        self.assertIn("issue_number=3", dispatches[1])
        self.assertEqual([entry["number"] for entry in decision["admission_errors"]],
                         [7])
        states_by_number = {item["number"]: item["state"]
                            for item in decision["items"]}
        self.assertEqual(states_by_number[7], "admission-failed")
        self.assertEqual(states_by_number[3], "selected")

    def test_dead_dispatch_releases_its_slot_and_refills_it_in_the_same_sweep(self):
        dead = node(1, "[P1] dead obligation")
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "conclusion": "cancelled",
                "created_at": "2026-12-14T11:01:00Z",
                "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([dead, node(2, "[P0] first"), node(3, "[P0] second")],
                            comments={1: [claim_comment(dead)]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner, max_concurrent_admissions=2)
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(decision["selected"], [2, 3])
        self.assertEqual(sum(args[0] == "workflow" for args, _ in runner.calls), 2)

    def test_stale_branch_escalates_once_and_is_never_retried_silently(self):
        stale = node(1, "[P1] stale obligation")
        claim = claim_comment(stale)
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "conclusion": "failure",
                "created_at": "2026-12-14T11:01:00Z",
                "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([stale], branches=[{"name": "ai/issue-1"}],
                            comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["items"][0]["state"], "exhausted")
        receipt_body = [json.loads(body)["body"] for args, body in runner.calls
                        if args[:3] == ["api", "--method", "POST"]][0]
        self.assertIn("central-ai-admission-released claim=901", receipt_body)
        self.assertIn("preserved AI branch remains in place", receipt_body)
        self.assertIn("without an open pull", receipt_body)

        second = FakeRunner([stale], branches=[{"name": "ai/issue-1"}],
                            comments={1: [claim, {**claim, "id": 1111,
                                                  "body": receipt_body}]},
                            task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=100, run_url=RUN_URL,
                                 runner=second)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["items"][0]["state"], "exhausted")
        self.assertFalse(any(
            args[0] == "workflow" or args[:3] == ["api", "--method", "POST"]
            for args, _ in second.calls))

    def test_all_slot_selection_preserves_holds_dependencies_and_the_cap(self):
        runner = FakeRunner([
            node(1, "[P0] held", assignees=("r0w4n",)),
            node(2, "[P0] blocked", blocked=[(10, "OPEN")]),
            node(3, "[P0] eligible"),
            node(4, "[P0] second"),
            node(5, "[P0] beyond cap"),
        ])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner,
                                 max_concurrent_admissions=2)
        self.assertEqual(decision["selected"], [3, 4])
        states_by_number = {item["number"]: item["state"]
                            for item in decision["items"]}
        self.assertEqual(states_by_number[1], "assigned")
        self.assertEqual(states_by_number[2], "blocked")
        self.assertEqual(states_by_number[5], "wip")

    def test_recovery_dispatches_at_the_executed_known_good_ref(self):
        runner = FakeRunner([node(1)])
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner, delivery_ref="known-good/2026-12-14")
        dispatch = [args for args, _ in runner.calls if args[0] == "workflow"][0]
        self.assertEqual(dispatch[dispatch.index("--ref") + 1],
                         "known-good/2026-12-14")

    def test_in_progress_and_blocked_work_is_not_admitted(self):
        exhausted = node(3, "[P0] exhausted")
        runner = FakeRunner([
            node(1, "[P0] has branch"),
            node(2, "[P0] blocked", blocked=[(1, "OPEN")]),
            exhausted,
        ], branches=[{"name": "ai/issue-1"}],
            comments={3: [claim_comment(exhausted, NOW - timedelta(hours=4)),
                          claim_comment(exhausted, NOW - timedelta(hours=3)),
                          claim_comment(exhausted, NOW - timedelta(hours=2))]})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [])
        states = {item["number"]: item["state"] for item in decision["items"]}
        self.assertEqual(states, {1: "in-progress", 2: "blocked", 3: "exhausted"})

    def test_ambiguous_dispatch_failure_preserves_claim_and_attempt(self):
        runner = FakeRunner([node(1)], dispatch_error=True)
        with self.assertRaises(RuntimeError):
            scheduler.run(REPO, NOW, apply=True, run_id=99,
                          run_url=RUN_URL, runner=runner)
        deletes = [args for args, _ in runner.calls
                   if args[:3] == ["api", "--method", "DELETE"]]
        self.assertEqual(deletes, [])

    def test_completed_claim_releases_slot_even_with_stale_branch(self):
        claimed = node(1, "[P1] stale obligation")
        claim = claim_comment(claimed)
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "conclusion": "success",
                "created_at": "2026-12-14T11:01:00Z", "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([claimed, node(2, "[P0] urgent")],
                            branches=[{"name": "ai/issue-1"}],
                            comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(decision["active_admissions"], 0)
        post = [json.loads(body)["body"] for args, body in runner.calls
                if args[:3] == ["api", "--method", "POST"]]
        self.assertIn("central-ai-admission-released claim=901", post[0])
        self.assertIn("4321", post[0])
        self.assertIn("preserved AI branch remains in place", post[0])
        receipt = {**claim, "id": 1111, "body": post[0]}
        runner = FakeRunner([claimed],
                            branches=[{"name": "ai/issue-1"}],
                            comments={1: [claim, receipt]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["active_admissions"], 0)
        self.assertFalse(any(args[:3] == ["api", "--method", "POST"] for args, _ in runner.calls))

    def test_live_exact_claim_is_not_released_even_after_expiry(self):
        claim = claim_comment(node(1), NOW - timedelta(hours=3))
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "in_progress", "created_at": "2026-12-14T09:01:00Z"}
        runner = FakeRunner([node(1), node(2)], comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])

    def test_legacy_claim_released_only_when_window_is_quiescent(self):
        claim = claim_comment(node(1))
        task = {"id": 4321, "display_title": "Central AI task",
                "status": "completed", "created_at": "2026-12-14T11:01:00Z"}
        for status, total, released in (("completed", 1, True), ("queued", 1, False),
                                         ("completed", 101, False)):
            with self.subTest(status=status, total=total):
                runner = FakeRunner([node(1), node(2, "[P0] urgent")],
                                    comments={1: [claim]},
                                    task_runs=[{**task, "status": status}], run_total=total)
                decision = scheduler.run(REPO, NOW, runner=runner)
                self.assertEqual(decision["selected"], [2] if released else [])

    def test_dead_claim_retry_budget_is_snapshot_bound_and_exhausted(self):
        issue = node(1, "[P0] defect")
        comments = [claim_comment(issue, NOW - timedelta(minutes=50 - i * 10),
                                  claim_id=901+i) for i in range(3)]
        task_runs = [{"id": 4321+i, "display_title": f"AI task issue #1 claim {901+i}",
                      "status": "completed", "conclusion": "failure",
                      "created_at": f"2026-12-14T11:{11+i*10}:00Z",
                      "updated_at": f"2026-12-14T11:{12+i*10}:00Z"} for i in range(3)]
        runner = FakeRunner([issue, node(2)], comments={1: comments}, task_runs=task_runs)
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(decision["items"][0]["state"], "exhausted")
        body = [json.loads(body)["body"] for args, body in runner.calls
                if args[:3] == ["api", "--method", "POST"]]
        self.assertEqual(sum("budget is exhausted" in comment for comment in body), 1)
        self.assertIn("claim=903", body[2])

    def test_dead_claim_without_branch_retries_with_next_attempt(self):
        issue = node(1, "[P0] defect")
        claim = claim_comment(issue)
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "conclusion": "cancelled",
                "created_at": "2026-12-14T11:01:00Z", "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([issue], comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [1])
        bodies = [json.loads(body)["body"] for args, body in runner.calls
                  if args[:3] == ["api", "--method", "POST"]]
        self.assertIn("may retry", bodies[0])
        retry = {**claim, "id": 555, "body": bodies[1]}
        decoded = scheduler.admission.decode(retry, REPO, 1)
        self.assertEqual(decoded["attempt"], 2)

    def test_unrelated_finished_run_does_not_release_active_claim(self):
        claim = claim_comment(node(1))
        task = {"id": 4321, "display_title": "AI task issue #2 claim 902",
                "status": "completed", "created_at": "2026-12-14T11:01:00Z"}
        runner = FakeRunner([node(1), node(2)], comments={1: [claim]}, task_runs=[task])
        self.assertEqual(scheduler.run(REPO, NOW, runner=runner)["selected"], [])

    def test_incident_legacy_dead_claim_and_unlabelled_p0_same_sweep(self):
        # Model the 08:23 sweep: owner removed ai-task, stale branches
        # remain, legacy workers are terminal, and no open PR exists.
        old = [node(n, "[P1] old", labels=()) for n in (240, 371, 379)]
        urgent = node(504, "[P0] urgent", labels=())
        now = scheduler.admission.parse_time("2026-12-19T08:23:42Z")
        created = {240: "2026-12-19T01:19:05Z",
                   371: "2026-12-19T07:56:02Z",
                   379: "2026-12-18T22:53:56Z"}
        comments = {
            row["number"]: [claim_comment({**row, "labels": {"nodes": [{"name": "ai-task"}]}},
                                           scheduler.admission.parse_time(created[row["number"]]))]
            for row in old}
        runs = [
            {"id": run, "display_title": "Central AI task",
             "status": "completed", "conclusion": "failure",
             "created_at": started, "updated_at": ended}
            for run, started, ended in (
                (50424382384, "2026-12-19T01:19:07Z", "2026-12-19T01:19:23Z"),
                (50462386833, "2026-12-19T07:56:04Z", "2026-12-19T07:56:22Z"),
                (50405586814, "2026-12-18T22:53:58Z", "2026-12-18T22:54:38Z"))]
        branches = [{"name": f"ai/issue-{row['number']}"} for row in old]
        runner = FakeRunner(old + [urgent], branches=branches, comments=comments, task_runs=runs)
        decision = scheduler.run(REPO, now, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner, max_concurrent_admissions=2)
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(decision["selected"], [504])
        receipts = []
        for args, body in runner.calls:
            if args[:3] != ["api", "--method", "POST"] or not args[3].endswith("/comments"):
                continue
            number = int(args[3].split("/")[-2])
            result = json.loads(body)["body"]
            if number == 504:
                new_claim = {**claim_comment(node(504), now, claim_id=555), "body": result}
            else:
                self.assertIn("central-ai-admission-released claim=", result)
                receipts.append(number)
                comments[number].append({**comments[number][0], "id": 10000 + number,
                                         "body": result})
        self.assertEqual(set(receipts), {240, 371, 379})
        self.assertEqual(sum(args[0] == "workflow" for args, _ in runner.calls), 1)
        comments[504] = [new_claim]
        urgent["labels"] = {"nodes": [{"name": "ai-task"}]}
        second = FakeRunner(old + [urgent], branches=branches, comments=comments,
                            task_runs=runs + [{"id": 5555, "display_title": "AI task issue #504 claim 555",
                                               "status": "in_progress",
                                               "created_at": "2026-12-19T08:23:43Z"}])
        decision = scheduler.run(REPO, now + timedelta(minutes=1), apply=True, run_id=100,
                                 run_url=RUN_URL, runner=second, max_concurrent_admissions=2)
        self.assertEqual(decision["selected"], [])
        self.assertFalse(any(args[0] == "workflow" or args[:3] == ["api", "--method", "POST"]
                             for args, _ in second.calls))

    def test_terminal_run_with_open_pr_stays_in_progress(self):
        claim = claim_comment(node(1))
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "created_at": "2026-12-14T11:01:00Z",
                "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([node(1), node(2)], comments={1: [claim]}, task_runs=[task],
                            prs=[{"headRefName": "ai/issue-1", "number": 9}])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["active_admissions"], 1)
        self.assertFalse(any(args[:3] == ["api", "--method", "POST"] for args, _ in runner.calls))

    def test_apply_requires_run_identity(self):
        with self.assertRaisesRegex(ValueError, "run_id and run_url"):
            scheduler.run(REPO, NOW, apply=True, runner=FakeRunner([]))

    def test_collection_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "Backlog exceeds"):
            scheduler.collect(REPO, NOW, FakeRunner([], always_more=True))

    def test_default_wip_limit_is_one_and_can_be_raised(self):
        backlog = scheduler.collect(REPO, NOW, FakeRunner([node(1)]))
        self.assertEqual(backlog["limits"]["max_concurrent_admissions"], 1)
        self.assertEqual(backlog["limits"]["max_concurrent_source"], "default")
        backlog = scheduler.collect(REPO, NOW, FakeRunner([node(1)]),
                                    max_concurrent_admissions=3,
                                    max_concurrent_source="environment")
        self.assertEqual(backlog["limits"]["max_concurrent_admissions"], 3)
        self.assertEqual(backlog["limits"]["max_concurrent_source"], "environment")

    def test_wip_limit_resolution_reports_its_source(self):
        def variable(value):
            def runner(args, input_text=None):
                self.assertEqual(args[:2], ["variable", "get"])
                return value
            return runner

        self.assertEqual(
            scheduler.concurrent_limit(REPO, variable("3\n"), {}),
            (3, "repository-variable"))
        self.assertEqual(
            scheduler.concurrent_limit(
                REPO, variable("3"),
                {"CENTRAL_MAX_CONCURRENT_ADMISSIONS": "2"}),
            (2, "environment"))

        def unset(args, input_text=None):
            raise scheduler.subprocess.CalledProcessError(
                1, args, stderr="HTTP 404: Not Found")

        def forbidden(args, input_text=None):
            raise scheduler.subprocess.CalledProcessError(
                1, args, stderr="HTTP 403: Resource not accessible by integration")

        self.assertEqual(scheduler.concurrent_limit(REPO, unset, {}),
                         (1, "default"))
        self.assertEqual(scheduler.concurrent_limit("", unset, {}),
                         (1, "default"))
        # A permission or transport failure is not proof that the variable is
        # unset: apply the finite default but report the unreadable source, so
        # the cap is visible rather than silently assumed.
        self.assertEqual(scheduler.concurrent_limit(REPO, forbidden, {}),
                         (1, "repository-variable-unreadable"))
        with self.assertRaisesRegex(ValueError, "integer"):
            scheduler.concurrent_limit(REPO, variable("many"), {})
        with self.assertRaisesRegex(ValueError, "between 1 and"):
            scheduler.concurrent_limit(REPO, variable("6"), {})

    def test_wip_limit_holds_a_second_admission(self):
        runner = FakeRunner([node(1), node(2)], prs=[
            {"headRefName": "ai/issue-1", "number": 9, "isDraft": False,
             "labels": [], "updatedAt": "2026-12-14T11:00:00Z"}])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["max_concurrent_admissions"], 1)
        self.assertEqual(decision["max_concurrent_source"], "default")
        self.assertEqual(decision["selected"], [])
        states = {item["number"]: item["state"] for item in decision["items"]}
        self.assertEqual(states[2], "wip")

    def test_active_claim_occupies_a_wip_slot(self):
        runner = FakeRunner([node(1), node(2)], comments={
            1: [claim_comment(node(1))]})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])

    def test_parked_draft_does_not_deadlock_admission(self):
        runner = FakeRunner([node(1), node(2)], prs=[
            {"headRefName": "ai/issue-1", "number": 9, "isDraft": True,
             "labels": [], "updatedAt": "2026-12-14T11:59:00Z",
             "headRefOid": "a" * 40, "mergeStateStatus": "blocked",
             "commits": [{"committedDate": "2026-12-12T00:00:00Z"}],
             "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "failure",
                                    "completedAt": "2026-12-12T00:05:00Z"}]}])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(decision["selected"], [2])

    def test_active_review_draft_holds_the_slot(self):
        # Continuous branch synchronization skips drafts, so a recent pull
        # request update means the draft is still being reviewed or revised.
        runner = FakeRunner([node(1), node(2)], prs=[
            {"headRefName": "ai/issue-1", "number": 9, "isDraft": True,
             "labels": [], "updatedAt": "2026-12-14T11:59:00Z",
             "headRefOid": "a" * 40, "mergeStateStatus": "blocked",
             "commits": [{"committedDate": "2026-12-14T11:30:00Z"}],
             "statusCheckRollup": []}])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])

    def test_stale_admission_with_recent_commit_keeps_the_slot(self):
        # A fresh content commit or current review keeps the draft active after
        # the original admission claim has expired.
        runner = FakeRunner(
            [node(1), node(2)],
            prs=[{"headRefName": "ai/issue-1", "number": 9, "isDraft": True,
                  "labels": [], "updatedAt": "2026-12-14T11:59:00Z",
                  "headRefOid": "a" * 40, "mergeStateStatus": "blocked",
                  "commits": [{"committedDate": "2026-12-14T11:30:00Z"}],
                  "statusCheckRollup": []}],
            comments={1: [claim_comment(node(1), NOW - timedelta(hours=7))]})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])

    def test_held_draft_is_parked_and_does_not_block(self):
        runner = FakeRunner([node(1), node(2)], prs=[
            {"headRefName": "ai/issue-1", "number": 9, "isDraft": True,
             "labels": [{"name": "ai-no-merge"}],
             "headRefOid": "a" * 40,
             "updatedAt": "2026-12-14T11:00:00Z"}])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(decision["selected"], [2])


    def test_owner_prioritised_issue_is_admitted_without_a_label(self):
        runner = FakeRunner([node(1, "[P1] fix", labels=())])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [1])
        self.assertEqual(len(runner.label_posts), 1)
        dispatch = [args for args, _ in runner.calls if args[0] == "workflow"][0]
        self.assertIn("admission_comment_id=555", dispatch)

    def test_transient_api_reads_retry_with_backoff(self):
        from unittest.mock import patch
        import subprocess
        failed = subprocess.CompletedProcess(["gh"], 1, "",
                                             "HTTP 403: You have exceeded a secondary rate limit")
        ok = subprocess.CompletedProcess(["gh"], 0, "[]", "")
        with patch.object(scheduler.subprocess, "run", side_effect=[failed, ok]) as run, \
                patch.object(scheduler.time, "sleep"):
            self.assertEqual(scheduler.gh(["api", "repos/x"]), "[]")
            self.assertEqual(run.call_count, 2)
        with patch.object(scheduler.subprocess, "run", return_value=failed) as run, \
                patch.object(scheduler.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "failed after 4 attempts"):
                scheduler.gh(["api", "repos/x"])
            self.assertEqual(run.call_count, 4)
        # A permanent permission error is not retried.
        denied = subprocess.CompletedProcess(
            ["gh"], 1, "", "HTTP 403: Resource not accessible by integration")
        with patch.object(scheduler.subprocess, "run", return_value=denied) as run, \
                patch.object(scheduler.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "403"):
                scheduler.gh(["variable", "get", "X", "--repo", "r"])
            self.assertEqual(run.call_count, 1)

    def test_unreadable_wip_limit_reports_its_source(self):
        def runner(args, _):
            raise RuntimeError("gh variable get failed: HTTP 403: Resource not accessible")

        self.assertEqual(
            scheduler.concurrent_limit("r0w4n/central-ai-workflow",
                                       runner=runner, environ={}),
            (1, "repository-variable-unreadable"))

    def test_evidence_issue_is_admitted_from_verified_runs(self):
        runner = FakeRunner([evidence_issue()], runs=EVIDENCE_RUNS)
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [9])

    def test_evidence_issue_outside_the_run_window_or_untrusted_is_rejected(self):
        cases = (
            (evidence_issue(created="2026-12-14T12:30:00Z"), EVIDENCE_RUNS),
            (evidence_issue(), {**EVIDENCE_RUNS,
                                222: {**EVIDENCE_RUNS[222], "conclusion": "failure"}}),
            (evidence_issue(), {**EVIDENCE_RUNS,
                                111: {**EVIDENCE_RUNS[111], "name": "Other workflow"}}),
            ({**evidence_issue(), "title": "[P3] low"}, EVIDENCE_RUNS),
            ({**evidence_issue(), "title": "[P2] degraded observation"}, EVIDENCE_RUNS),
            ({**evidence_issue(), "author": {"login": "someone"}}, EVIDENCE_RUNS),
            (evidence_issue(), {**EVIDENCE_RUNS,
                                111: {**EVIDENCE_RUNS[111],
                                      "updated_at": "2026-12-10T11:05:00Z"}}),
        )
        for issue, runs in cases:
            with self.subTest(issue=issue["title"]):
                decision = scheduler.run(REPO, NOW, apply=False,
                                         runner=FakeRunner([issue], runs=runs))
                self.assertEqual(decision["selected"], [])
        closed = scheduler.run(REPO, NOW, apply=False, runner=FakeRunner(
            [evidence_issue()], runs=EVIDENCE_RUNS, pulls_state="closed"))
        self.assertEqual(closed["selected"], [])

    def test_unprioritised_or_foreign_issues_are_not_admitted(self):
        runner = FakeRunner([node(1, "plain", labels=()),
                             node(2, "[P1] bot", labels=(),
                                  author="github-actions[bot]")])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(runner.label_posts, [])


def owner_decision(comment_id, supersedes, replacement):
    return {"id": comment_id, "user": {"login": "r0w4n", "type": "User"},
            "created_at": "2026-12-14T10:00:00Z",
            "updated_at": "2026-12-14T10:00:00Z",
            "body": ("<!-- central-ai-owner-decision v=1 "
                     f"id=dec-{comment_id} supersedes={supersedes} outcome=replace -->\n"
                     f"Replacement: {replacement}\n"
                     "Rationale: earlier owner decision.")}


REQUIREMENT_BODY = "\n".join([
    "- [ ] Wire pull_request_target lifecycle publication",
    "- [ ] Preserve prompt loss-proof exact-head publication",
])


class RequirementAdmission(unittest.TestCase):
    def setUp(self):
        self.obsolete = scheduler.requirements.criteria(
            {"number": 1, "body": REQUIREMENT_BODY})[0]["id"]
        self.decision = owner_decision(
            501, f"criterion:{self.obsolete}",
            "Publish from trusted event-driven callers.")

    def posted_payload(self, runner):
        text = next(value for args, value in runner.calls
                    if args[:3] == ["api", "--method", "POST"]
                    and args[3].endswith("/comments"))
        comment = {"id": 555, "user": {"login": "github-actions[bot]", "type": "Bot"},
                   "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
                   "created_at": "2026-12-14T12:00:00Z",
                   "updated_at": "2026-12-14T12:00:00Z",
                   "body": json.loads(text)["body"]}
        return scheduler.admission.decode(comment, REPO, 1)

    def test_collected_decision_is_revalidated_and_bound_into_the_admission(self):
        runner = FakeRunner([node(1, "[P1] reconcile", body=REQUIREMENT_BODY)],
                            comments={1: [self.decision]})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [1])
        record = decision["items"][0]
        self.assertEqual(record["requirements_state"], "effective")
        payload = self.posted_payload(runner)
        self.assertEqual(payload["requirements_policy"], scheduler.POLICY_REVISION)
        self.assertEqual(payload["requirements_sha256"], record["requirements_digest"])

    def test_changed_decision_between_selection_and_admission_blocks_the_write(self):
        first = FakeRunner([node(1, "[P1] reconcile", body=REQUIREMENT_BODY)],
                           comments={1: [self.decision]})
        backlog = scheduler.collect(REPO, NOW, first)
        later = owner_decision(502, f"decision:dec-501", "Later owner text")
        second = FakeRunner([node(1, "[P1] reconcile", body=REQUIREMENT_BODY)],
                            comments={1: [self.decision, later]})
        with self.assertRaisesRegex(ValueError, "Requirements changed"):
            scheduler.admit(backlog["issues"][0], REPO, NOW, 99, RUN_URL, 120,
                            runner=second)
        self.assertFalse(any(args[:3] == ["api", "--method", "POST"]
                             for args, _ in second.calls))

    def test_blocked_decision_leaves_the_item_unclaimed(self):
        unknown = owner_decision(503, "criterion:" + "0" * 64, "Unknown target")
        runner = FakeRunner([node(1, "[P1] reconcile", body=REQUIREMENT_BODY)],
                            comments={1: [unknown]})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["items"][0]["state"], "blocked")
        self.assertIn("owner decision required", decision["items"][0]["reason"])
        self.assertFalse(any(args[0] == "workflow" for args, _ in runner.calls))

    def test_dangling_linked_reference_blocks_one_item_and_sweep_continues(self):
        runner = FakeRunner([
            node(1, "[P1] reconcile", body=REQUIREMENT_BODY + "\nSee #99"),
            node(2, "[P2] unrelated")], linked_unreadable={99})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [2])
        item = next(row for row in decision["items"] if row["number"] == 1)
        self.assertEqual(item["state"], "blocked")
        self.assertIn("unreadable-linked-evidence", item["reason"])
        self.assertIn("#99", item["reason"])

    def test_bot_reference_is_not_read_as_linked_evidence(self):
        bot = {"id": 504, "user": {"login": "github-actions[bot]", "type": "Bot"},
               "created_at": "2026-12-14T10:00:00Z",
               "updated_at": "2026-12-14T10:00:00Z",
               "body": "See #99 for the automation discussion."}
        runner = FakeRunner([node(1, "[P1] reconcile", body=REQUIREMENT_BODY)],
                            comments={1: [bot]})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [1])
        self.assertEqual(decision["items"][0]["requirements_state"], "effective")


class ConsumerBacklogAdmission(unittest.TestCase):
    """A consumer recovery sweep fills free slots from the same scheduler."""

    def test_the_installed_task_route_is_the_admission_target(self):
        self.assertEqual(
            watchdog.admission_task_workflow(
                "implement=opencode-ai-task.yml,reconcile=adversarial-review.yml", ""),
            "opencode-ai-task.yml")
        self.assertEqual(
            watchdog.admission_task_workflow(
                "", "remediate=opencode-ai-task.yml,revise=opencode-ai-task.yml"),
            "opencode-ai-task.yml")
        self.assertEqual(watchdog.admission_task_workflow("", ""), "")
        self.assertEqual(watchdog.admission_task_workflow("reconcile=review.yml", ""), "")

    def test_task_workflow_is_configurable_for_a_consumer(self):
        runner = FakeRunner([node(1, "[P0] owner work", labels=())])
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner, task_workflow="opencode-ai-task.yml")
        dispatch = [args for args, _ in runner.calls if args[0] == "workflow"][0]
        self.assertEqual(dispatch[2], "opencode-ai-task.yml")

    def test_consumer_run_index_reads_the_effective_task_workflow(self):
        # A still-running consumer dispatch must retain its expired admission
        # claim. The run index has to come from the caller the scheduler
        # actually dispatches, not from Central's own central-ai-task.yml.
        issue = node(1, "[P1] consumer work")
        claim = claim_comment(issue, created=NOW - timedelta(hours=3))
        task = {"id": 7001, "display_title": "AI task issue #1 claim 901",
                "status": "in_progress", "created_at": "2026-12-14T09:01:00Z",
                "updated_at": "2026-12-14T09:02:00Z"}
        runner = FakeRunner([issue], comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner,
                                 max_concurrent_admissions=2,
                                 task_workflow="opencode-ai-task.yml")
        self.assertEqual(runner.task_run_workflows, ["opencode-ai-task.yml"])
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        self.assertFalse(any(args[0] == "workflow" for args, _ in runner.calls))

    def test_a_freed_slot_is_backfilled_and_all_free_slots_fill_in_order(self):
        # Issue #1 already occupies one slot through its open pull request, so
        # a cap of three leaves two slots. Severity order picks P0 then P1,
        # not the oldest or the issue number order.
        runner = FakeRunner(
            [node(1, "[P2] active"), node(2, "[P1] next", labels=()),
             node(3, "[P0] urgent", labels=()),
             node(4, "[P0] blocked", labels=(), blocked=[(10, "OPEN")])],
            prs=[{"headRefName": "ai/issue-1", "number": 9, "isDraft": False,
                  "labels": [], "updatedAt": "2026-12-14T11:00:00Z"}])
        result = watchdog.backlog_admission(
            REPO, "opencode-ai-task.yml", now=NOW, max_concurrent=3,
            max_concurrent_source="repository-variable", run_id=99,
            run_url=RUN_URL, runner=runner)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["active_admissions"], 1)
        self.assertEqual(result["selected"], [3, 2])
        self.assertEqual(result["max_concurrent_admissions"], 3)
        self.assertEqual(result["max_concurrent_source"], "repository-variable")
        dispatched = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(
            [next(value for value in args if value.startswith("issue_number="))
             for args in dispatched],
            ["issue_number=3", "issue_number=2"])

    def test_write_budget_bounds_admission_and_reports_the_skipped_issue(self):
        # Each admission writes a claim comment and a dispatch, plus the marker
        # label when absent: three writes here. A budget of five admits one and
        # stops instead of overspending on the second.
        runner = FakeRunner([node(1, "[P0] first", labels=()),
                             node(2, "[P1] second", labels=())])
        result = watchdog.backlog_admission(
            REPO, "opencode-ai-task.yml", now=NOW, max_concurrent=5,
            max_concurrent_source="argument", run_id=99, run_url=RUN_URL,
            runner=runner, max_writes=5)
        self.assertTrue(result["ok"], result)
        dispatched = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(
            [next(value for value in args if value.startswith("issue_number="))
             for args in dispatched], ["issue_number=1"])
        self.assertEqual(result["budget_skipped"],
                         [{"number": 2, "reason": "write-budget-exhausted",
                           "writes_required": 3, "writes_remaining": 2}])

    def test_write_budget_admits_every_slot_it_can_afford(self):
        # An issue already carrying the marker costs two writes, so a budget of
        # four still fills both free slots.
        runner = FakeRunner([node(1, "[P0] first"), node(2, "[P1] second")])
        result = watchdog.backlog_admission(
            REPO, "opencode-ai-task.yml", now=NOW, max_concurrent=5,
            max_concurrent_source="argument", run_id=99, run_url=RUN_URL,
            runner=runner, max_writes=4)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["budget_skipped"], [])
        dispatched = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(dispatched), 2)

    def test_write_budget_also_bounds_claim_release_receipts(self):
        # A dead claim is reconciled during collection, before selection. Its
        # release receipt is a write, so it must come out of the same budget
        # instead of letting the pass exceed max_writes.
        claimed = node(1, "[P1] stale obligation")
        claim = claim_comment(claimed)
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "conclusion": "success",
                "created_at": "2026-12-14T11:01:00Z",
                "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([claimed, node(2, "[P0] urgent")],
                            branches=[{"name": "ai/issue-1"}],
                            comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner, max_writes=1)
        posts = [json.loads(body)["body"] for args, body in runner.calls
                 if args[:3] == ["api", "--method", "POST"]]
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(posts), 1)
        self.assertIn("central-ai-admission-released claim=901", posts[0])
        self.assertEqual(dispatches, [])
        self.assertEqual(decision["writes_used"], 1)
        self.assertEqual(decision["budget_skipped"],
                         [{"number": 2, "reason": "write-budget-exhausted",
                           "writes_required": 2, "writes_remaining": 0}])

    def test_write_budget_left_after_release_still_admits(self):
        claimed = node(1, "[P1] stale obligation")
        claim = claim_comment(claimed)
        task = {"id": 4321, "display_title": "AI task issue #1 claim 901",
                "status": "completed", "conclusion": "success",
                "created_at": "2026-12-14T11:01:00Z",
                "updated_at": "2026-12-14T11:02:00Z"}
        runner = FakeRunner([claimed, node(2, "[P0] urgent")],
                            branches=[{"name": "ai/issue-1"}],
                            comments={1: [claim]}, task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner, max_writes=3)
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(dispatches), 1)
        self.assertIn("issue_number=2", dispatches[0])
        self.assertEqual(decision["writes_used"], 1)
        self.assertEqual(decision.get("budget_skipped", []), [])

    def test_release_deferred_when_the_budget_is_already_spent(self):
        first, second = node(1, "[P1] first"), node(2, "[P1] second")
        claims = {1: [claim_comment(first)], 2: [claim_comment(second)]}
        task_runs = [{"id": 4321 + number,
                      "display_title": f"AI task issue #{number} claim {900 + number}",
                      "status": "completed", "conclusion": "success",
                      "created_at": f"2026-12-14T11:0{number}:00Z",
                      "updated_at": f"2026-12-14T11:1{number}:00Z"}
                     for number in (1, 2)]
        runner = FakeRunner([first, second], comments=claims,
                            task_runs=task_runs)
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner, max_writes=1)
        posts = [args for args, _ in runner.calls
                 if args[:3] == ["api", "--method", "POST"]]
        self.assertEqual(len(posts), 1)
        self.assertEqual(decision["release_deferred"],
                         [{"number": 2, "claim": 902,
                           "reason": "write-budget-exhausted"}])

    def test_unreadable_cap_reports_its_source_without_over_admitting(self):
        runner = FakeRunner([node(1, "[P0] owner", labels=())])

        def unreadable(args, input_text=None):
            if args[:2] == ["variable", "get"]:
                raise RuntimeError(
                    "gh variable get failed: HTTP 403: Resource not accessible")
            return runner(args, input_text)

        result = watchdog.backlog_admission(
            REPO, "opencode-ai-task.yml", now=NOW, run_id=99, run_url=RUN_URL,
            runner=unreadable)
        # The finite default applies, its source is visible, and the single
        # slot is never exceeded.
        self.assertTrue(result["ok"])
        self.assertEqual(result["max_concurrent_source"],
                         "repository-variable-unreadable")
        self.assertEqual(result["max_concurrent_admissions"], 1)
        self.assertEqual(
            len([args for args, _ in runner.calls if args[0] == "workflow"]), 1)


def owned_pr(number=9, draft=False, head="a" * 40, commits=(), checks=(),
             auto_merge=None, updated=None, reviews=(), merge_state="blocked",
             created=None):
    return {
        "headRefName": f"ai/issue-1", "number": number, "isDraft": draft,
        "headRefOid": head, "labels": [], "updatedAt": updated or "2026-12-14T11:59:00Z",
        "createdAt": created or "2026-12-14T02:30:00Z",
        "mergeStateStatus": merge_state, "autoMergeRequest": auto_merge,
        "statusCheckRollup": list(checks), "commits": list(commits),
        "reviews": list(reviews)}


class StalledSlotRelease(unittest.TestCase):
    def stale_pr(self, **change):
        row = owned_pr(commits=[{"committedDate": "2026-12-14T02:00:00Z"}],
                       checks=[{"status": "COMPLETED", "conclusion": "failure",
                                "completedAt": "2026-12-14T03:00:00Z"}])
        row.update(change)
        return row

    def test_non_progressing_ready_pr_releases_slot_and_records_one_disposition(self):
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(decision["selected"], [2])
        item = {row["number"]: row for row in decision["items"]}[1]
        self.assertEqual(item["slot_state"], "stalled")
        self.assertIn("non-progressing ready PR", item["slot_reason"])
        posts = [json.loads(body)["body"] for args, body in runner.calls
                 if args[:3] == ["api", "--method", "POST"]
                 and args[3].endswith("/comments")
                 and "central-ai-slot-disposition" in (body or "")]
        self.assertEqual(len(posts), 1)
        self.assertIn("central-ai-slot-disposition", posts[0])
        self.assertIn("Preserved head", posts[0])
        self.assertIn("/pull/9", posts[0])
        # Replaying the same snapshot is a no-op; a new head is fresh once.
        marker = posts[0]
        runner2 = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                             prs=[self.stale_pr()],
                             comments={1: [trusted_receipt(900, marker)]})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=100, run_url=RUN_URL,
                                 runner=runner2)
        self.assertEqual(decision["selected"], [2])
        self.assertEqual([args for args, body in runner2.calls
                          if args[:3] == ["api", "--method", "POST"]
                          and args[3].endswith("/comments")
                          and "central-ai-slot-disposition" in (body or "")], [])

    def test_updated_at_churn_does_not_extend_slot_lease(self):
        runner = FakeRunner([node(1, "[P1] churn"), node(2, "[P0] next")],
                            prs=[self.stale_pr(updated="2026-12-14T11:59:59Z")])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 0)
        self.assertEqual(decision["selected"], [2])

    def test_slow_live_worker_and_delayed_worker_hold_the_slot(self):
        claim = claim_comment(node(1, "[P1] stuck"), NOW - timedelta(hours=7))
        task = {"id": 4321, "display_title": f"AI task issue #1 claim {claim['id']}",
                "status": "in_progress", "created_at": "2026-12-14T05:00:00Z"}
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()], comments={1: [claim]},
                            task_runs=[task])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        item = {row["number"]: row for row in decision["items"]}[1]
        self.assertEqual(item["slot_state"], "active")

    def test_empty_draft_disarms_auto_merge_before_safe_disposition(self):
        pr = owned_pr(draft=True, commits=[],
                      checks=[{"status": "COMPLETED", "conclusion": "failure",
                               "completedAt": "2026-12-14T03:00:00Z"}],
                      auto_merge={"createdAt": "2026-12-14T02:30:00Z"})
        runner = FakeRunner([node(1, "[P1] empty"), node(2, "[P0] next")], prs=[pr])
        disarmed = []

        def disarm(repo, number, head):
            disarmed.append((repo, number, head))
            runner.pull_details.setdefault(9, {})["auto_merge"] = None
            return True

        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner, disarm=disarm)
        self.assertEqual(decision["selected"], [2])
        item = {row["number"]: row for row in decision["items"]}[1]
        self.assertIn("empty draft", item["slot_reason"])
        self.assertEqual(disarmed, [(REPO, 9, "a" * 40)])
        self.assertFalse(any(args[:3] == ["api", "--method", "DELETE"]
                             for args, _ in runner.calls))
        posts = [(args, body) for args, body in runner.calls
                 if args[:3] == ["api", "--method", "POST"]
                 and args[3].endswith("/issues/1/comments")]
        self.assertEqual(len(posts), 1)
        self.assertIn("auto-merge was disarmed", json.loads(posts[0][1])["body"])

    def test_trusted_armer_confirms_disarm_instead_of_delete(self):
        from unittest.mock import patch
        import auto_merge
        armed = {"id": "PR_kwDO", "headRefOid": "a" * 40,
                 "autoMergeRequest": {"enabledAt": "2026-12-14T02:30:00Z"}}
        disarmed = {"id": "PR_kwDO", "headRefOid": "a" * 40,
                    "autoMergeRequest": None}
        for confirm_armed, expected in ((False, "return"), (True, "raise")):
            state = {"armed": True, "queries": 0}
            def api(query, *args, state=state, confirm_armed=confirm_armed):
                joined = " ".join([str(query), *map(str, args)])
                if "disablePullRequestAutoMerge" in joined:
                    state["armed"] = False
                    return {"data": {"repository": {"pullRequest": armed}}}
                state["queries"] += 1
                if confirm_armed and state["queries"] >= 2:
                    state["armed"] = True
                return {"data": {"repository": {"pullRequest":
                        armed if state["armed"] else disarmed}}}
            with patch.dict("os.environ", {"GITHUB_REPOSITORY": REPO,
                                           "AUTO_MERGE_TOKEN": "app-token"}), \
                 patch.object(auto_merge, "app_api", side_effect=api) as mocked:
                if expected == "return":
                    self.assertTrue(scheduler.trusted_disarm(REPO, 9, "a" * 40, None))
                else:
                    with self.assertRaisesRegex(ValueError, "not confirmed"):
                        scheduler.trusted_disarm(REPO, 9, "a" * 40, None)
            if expected == "return":
                self.assertTrue(any("disablePullRequestAutoMerge" in str(call)
                                    for call in mocked.call_args_list))

    def test_live_hold_or_new_progress_before_write_keeps_the_slot(self):
        for change in ({"labels": [{"name": "ai-no-merge"}]},
                       {"commits": [{"committedDate": "2026-12-14T11:50:00Z"}]}):
            with self.subTest(change=change):
                runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                                    prs=[self.stale_pr()])
                runner.pull_details[9] = {"headRefOid": "a" * 40, **change}
                decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                         run_url=RUN_URL, runner=runner)
                self.assertEqual(decision["active_admissions"], 1)
                self.assertEqual(decision["selected"], [])
                self.assertFalse(any(
                    args[:3] == ["api", "--method", "POST"]
                    and args[3].endswith("/comments")
                    for args, _ in runner.calls))

    def test_hold_arriving_after_disarm_blocks_the_disposition_write(self):
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr(auto_merge={
                                "createdAt": "2026-12-14T02:30:00Z"})])
        runner.pull_details[9] = {"headRefOid": "a" * 40,
                                  "auto_merge": {"enabled_by": "armer"}}
        def disarm(repo, number, head):
            runner.pull_details[9]["auto_merge"] = None
            runner.pull_details[9]["labels"] = [{"name": "ai-no-merge"}]
            return True
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner, disarm=disarm)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(runner.comment_posts, [])

    def test_active_pr_worker_without_admission_claim_holds_the_slot(self):
        marker = {
            "id": 501, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/9",
            "created_at": "2026-12-14T11:00:00Z",
            "updated_at": "2026-12-14T11:00:00Z",
            "body": "<!-- central-ai-revision comment=7 status=accepted run=11 -->\nworking",
        }
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()], comments={9: [marker]})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        item = {row["number"]: row for row in decision["items"]}[1]
        self.assertEqual(item["slot_state"], "active")

    def test_incomplete_pr_worker_lookup_preserves_the_lease(self):
        class WorkerUnreadable(FakeRunner):
            def __call__(self, args, input_text=None):
                if args[0] == "api" and args[-1].endswith("/issues/9/comments?per_page=100"):
                    raise RuntimeError("gh api failed: HTTP 500")
                return super().__call__(args, input_text)
        runner = WorkerUnreadable([node(1, "[P1] stuck"), node(2, "[P0] next")],
                                  prs=[self.stale_pr()])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(runner.comment_posts, [])

    def test_live_pr_run_on_exact_head_holds_slot_before_status_comment(self):
        run = {"id": 7001, "status": "queued", "head_sha": "a" * 40,
               "pull_requests": []}
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()], comments={9: []},
                            head_runs={"a" * 40: [run]})
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        item = {row["number"]: row for row in decision["items"]}[1]
        self.assertEqual(item["slot_state"], "active")

    def test_bound_receiver_on_base_holds_slot_before_status_comment(self):
        base = "b" * 40
        head = "a" * 40
        body = (f"<!-- central-ai-recovery-episode pr=9 key={'a' * 64} "
                f"class=revision outcome=dispatched policy={'c' * 40} head={head} "
                f"base={base} blocker={'d' * 64} owner={'e' * 16} "
                f"clarification={'f' * 16} repo={REPO} attempt=1 "
                "workflow=opencode-ai-task.yml run=7001 -->")
        receipt = trusted_receipt(501, body, issue=9, created="2026-12-14T10:00:00Z")
        receiver = {"id": 7001, "status": "queued", "head_sha": base,
                    "event": "workflow_dispatch", "pull_requests": [],
                    "path": ".github/workflows/opencode-ai-task.yml"}
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()], comments={9: [receipt]},
                            runs={7001: receiver})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(runner.comment_posts, [])

    def test_unavailable_or_truncated_pr_run_index_preserves_lease(self):
        for kwargs in ({"head_run_error": True},
                       {"head_run_total": {"a" * 40: 2}}):
            with self.subTest(**kwargs):
                runner = FakeRunner(
                    [node(1, "[P1] stuck"), node(2, "[P0] next")],
                    prs=[self.stale_pr()], comments={9: []}, **kwargs)
                decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                         run_url=RUN_URL, runner=runner)
                self.assertEqual(decision["active_admissions"], 1)
                self.assertEqual(decision["selected"], [])
                self.assertEqual(runner.comment_posts, [])

    def test_unauthenticated_resume_receipts_do_not_make_work_dispatchable(self):
        stuck = node(1, "[P1] stuck", body="old contract")
        runner = FakeRunner([stuck, node(2, "[P0] next")],
                            prs=[self.stale_pr()])
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner)
        disposition = next(body for body in runner.comment_posts
                           if "central-ai-slot-disposition" in body)
        corrected = node(1, "[P1] stuck", body="corrected contract")
        variants = {
            "foreign": trusted_receipt(
                900, disposition, author={"login": "r0w4n", "type": "User"}),
            "edited": trusted_receipt(900, disposition, edited=True),
            "wrong-issue-url": trusted_receipt(
                900, disposition,
                issue_url=f"https://api.github.com/repos/{REPO}/issues/2"),
            "wrong-marker-issue": trusted_receipt(
                900, disposition.replace("issue=1 key=", "issue=2 key=")),
            "wrong-head": trusted_receipt(
                900, disposition.replace("head=" + "a" * 40, "head=" + "c" * 40)),
            "wrong-branch": trusted_receipt(
                900, disposition.replace("branch=ai/issue-1", "branch=ai/issue-2")),
        }
        for name, receipt in variants.items():
            with self.subTest(receipt=name):
                runner = FakeRunner([corrected], prs=[self.stale_pr()],
                                    comments={1: [receipt]})
                decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
                self.assertEqual(decision["selected"], [])
                self.assertEqual(decision["items"][0]["state"], "in-progress")
                self.assertFalse(any(args[0] == "workflow"
                                     for args, _ in runner.calls))

    def test_unauthenticated_branch_release_receipt_does_not_resume(self):
        stuck = node(1, "[P1] stuck", body="old contract")
        claim = claim_comment(stuck, NOW - timedelta(hours=3))
        branch = [{"name": "ai/issue-1", "commit": {"sha": "b" * 40}}]
        runner = FakeRunner([stuck], branches=branch, comments={1: [claim]})
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner)
        receipt = next(body for body in runner.comment_posts
                       if "central-ai-admission-released" in body)
        corrected = node(1, "[P1] stuck", body="corrected contract")
        variants = {
            "foreign": trusted_receipt(
                1111, receipt, author={"login": "r0w4n", "type": "User"}),
            "edited": trusted_receipt(1111, receipt, edited=True),
            "wrong-head": trusted_receipt(
                1111, receipt.replace("head=" + "b" * 40, "head=" + "c" * 40)),
            "wrong-issue": trusted_receipt(
                1111, receipt.replace("issue=1 ", "issue=2 ", 1)),
        }
        for name, comment in variants.items():
            with self.subTest(receipt=name):
                runner = FakeRunner([corrected], branches=branch,
                                    comments={1: [claim, comment]})
                decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
                self.assertEqual(decision["selected"], [])
                self.assertFalse(any(args[0] == "workflow"
                                     for args, _ in runner.calls))

    def test_terminal_empty_draft_without_events_releases_after_creation_age(self):
        pr = owned_pr(draft=True, commits=[], checks=[], reviews=(),
                      auto_merge=None, created="2026-12-14T02:00:00Z")
        runner = FakeRunner([node(1, "[P1] empty"), node(2, "[P0] next")], prs=[pr])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["selected"], [2])
        item = {row["number"]: row for row in decision["items"]}[1]
        self.assertIn("empty draft", item["slot_reason"])
        dispositions = [body for body in runner.comment_posts
                        if "central-ai-slot-disposition" in body]
        self.assertEqual(len(dispositions), 1)
        # A freshly created empty draft still owns its slot.
        fresh = owned_pr(draft=True, commits=[], checks=[], reviews=(),
                         auto_merge=None, created="2026-12-14T11:50:00Z")
        runner = FakeRunner([node(1, "[P1] empty"), node(2, "[P0] next")], prs=[fresh])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertEqual(decision["active_admissions"], 1)

    def test_corrected_contract_resumes_preserved_pr_under_fresh_admission(self):
        stuck = node(1, "[P1] stuck", body="old contract")
        runner = FakeRunner([stuck, node(2, "[P0] next")], prs=[self.stale_pr()])
        first = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                              runner=runner)
        self.assertEqual(first["selected"], [2])
        disposition = next(body for body in runner.comment_posts
                           if "central-ai-slot-disposition" in body)
        corrected = node(1, "[P1] stuck", body="corrected contract")
        comments = {1: [trusted_receipt(900, disposition)]}
        runner = FakeRunner([corrected], prs=[self.stale_pr()], comments=comments)
        decision = scheduler.run(REPO, NOW, apply=True, run_id=100, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["selected"], [1])
        item = decision["items"][0]
        self.assertEqual(item["state"], "selected")
        claim = next(body for body in runner.comment_posts
                     if "central-ai-admission" in body.splitlines()[0])
        self.assertIn("central-ai-admission v=1 issue=1", claim)
        self.assertEqual(len([body for body in runner.comment_posts
                              if "central-ai-slot-disposition" in body]), 0)
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(dispatches), 1)
        self.assertIn("issue_number=1", dispatches[0])
        # Replaying the corrected snapshot consumes the correction once.
        posted_claim = {
            "id": 901, "body": claim,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
            "created_at": "2026-12-14T12:00:01Z",
            "updated_at": "2026-12-14T12:00:01Z",
        }
        runner = FakeRunner([corrected], prs=[self.stale_pr()],
                            comments={1: [trusted_receipt(900, disposition),
                                          posted_claim]})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=101, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["selected"], [])
        self.assertFalse(any(args[0] == "workflow" for args, _ in runner.calls))

    def test_corrected_contract_resumes_preserved_branch_without_pr(self):
        stuck = node(1, "[P1] stuck", body="old contract")
        claim = claim_comment(stuck, NOW - timedelta(hours=3))
        branch = [{"name": "ai/issue-1", "commit": {"sha": "b" * 40}}]
        runner = FakeRunner([stuck], branches=branch,
                            comments={1: [claim]})
        first = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                              runner=runner)
        receipt = next(body for body in runner.comment_posts
                       if "central-ai-admission-released" in body)
        corrected = node(1, "[P1] stuck", body="corrected contract")
        runner = FakeRunner([corrected], branches=branch,
                            comments={1: [claim,
                                          trusted_receipt(1111, receipt)]})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=100, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["selected"], [1])
        dispatches = [args for args, _ in runner.calls if args[0] == "workflow"]
        self.assertEqual(len(dispatches), 1)

    def test_recovered_dependency_resumes_preserved_pr(self):
        blocked = node(1, "[P1] stuck", blocked=[(10, "OPEN")])
        runner = FakeRunner([blocked, node(2, "[P0] next")], prs=[self.stale_pr()])
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL, runner=runner)
        disposition = next(body for body in runner.comment_posts
                           if "central-ai-slot-disposition" in body)
        unblocked = node(1, "[P1] stuck", blocked=[(10, "CLOSED")])
        runner = FakeRunner([unblocked], prs=[self.stale_pr()],
                            comments={1: [trusted_receipt(900, disposition)]})
        decision = scheduler.run(REPO, NOW, apply=True, run_id=100, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["selected"], [1])

    def test_incomplete_evidence_or_changed_head_fails_closed(self):
        legacy = {"headRefName": "ai/issue-1", "number": 9, "isDraft": False,
                  "labels": [], "updatedAt": "2026-12-14T11:59:00Z"}
        runner = FakeRunner([node(1, "[P1] partial"), node(2, "[P0] next")],
                            prs=[legacy])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()])
        runner.pull_details[9] = {"headRefOid": "f" * 40}
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        self.assertEqual([args for args, body in runner.calls
                          if args[:3] == ["api", "--method", "POST"]], [])

    def test_status_context_and_review_are_trusted_progress(self):
        pr = owned_pr(reviews=[{"submittedAt": "2026-12-14T11:30:00Z"}])
        progress = scheduler.pr_progress(pr, [])
        self.assertEqual(progress["pr_progress_reason"], "current review")
        pr = owned_pr(checks=[{"context": "ci", "state": "SUCCESS",
                               "updatedAt": "2026-12-14T11:40:00Z"}])
        progress = scheduler.pr_progress(pr, [])
        self.assertEqual(progress["pr_progress_reason"], "required check succeeded")
        # An admission claim timestamp alone is not content progress.
        pr = owned_pr(commits=[{"committedDate": "2026-12-14T02:00:00Z"}])
        progress = scheduler.pr_progress(
            pr, [{"created_at": "2026-12-14T11:50:00Z"}])
        self.assertEqual(progress["pr_progress_at"], "2026-12-14T02:00:00Z")

    def test_live_armed_auto_merge_is_disarmed_after_recheck(self):
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()])
        runner.pull_details[9] = {"headRefOid": "a" * 40,
                                  "auto_merge": {"enabled_by": "armer"}}
        disarmed = []

        def disarm(repo, number, head):
            disarmed.append((repo, number, head))
            runner.pull_details[9]["auto_merge"] = None
            return True

        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner, disarm=disarm)
        self.assertEqual(decision["selected"], [2])
        self.assertEqual(disarmed, [(REPO, 9, "a" * 40)])
        self.assertFalse(any(args[:3] == ["api", "--method", "DELETE"]
                             for args, _ in runner.calls))

    def test_stalled_slot_fails_closed_without_write_budget(self):
        runner = FakeRunner([node(1, "[P1] stuck"), node(2, "[P0] next")],
                            prs=[self.stale_pr()])
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                                 runner=runner, max_writes=0)
        self.assertEqual(decision["active_admissions"], 1)
        self.assertEqual(decision["selected"], [])
        self.assertTrue(decision["release_deferred"])

    def test_scheduler_output_distinguishes_held_active_and_pending_retry(self):
        runner = FakeRunner([
            node(1, "[P0] held", assignees=("r0w4n",)),
            node(2, "[P0] active"),
            node(3, "[P0] retry"),
        ], prs=[owned_pr(number=2, draft=True,
                         commits=[{"committedDate": "2026-12-14T11:30:00Z"}])],
            comments={2: [claim_comment(node(2), NOW - timedelta(minutes=30))],
                      3: [claim_comment(node(3), NOW - timedelta(minutes=30))]},
            branches=[{"name": "ai/issue-3"}])
        decision = scheduler.run(REPO, NOW, apply=False, runner=runner,
                                 max_concurrent_admissions=3)
        items = {row["number"]: row for row in decision["items"]}
        self.assertEqual(items[1]["slot_state"], "held")
        self.assertEqual(items[2]["slot_state"], "active")
        self.assertEqual(items[3]["slot_state"], "pending-retry")


class DispatchContractPreflight(unittest.TestCase):
    def test_known_incompatible_installed_route_avoids_doomed_dispatch(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text() \
            if 'ROOT' in globals() else None
        if example is None:
            from pathlib import Path as _Path
            example = (_Path(__file__).resolve().parents[1]
                       / "examples/generic-opencode-ai-task.yml").read_text()
        incompatible = example.replace(
            "      admission_comment_id: {description: Trusted admission comment ID "
            "from Central's backlog scheduler, type: string}\n", "")
        runner = FakeRunner([node(1)], )
        runner.caller_content = incompatible
        with self.assertRaisesRegex(ValueError, "incompatible; dispatch avoided"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        self.assertEqual([args for args, _ in runner.calls if args[0] == "workflow"], [])
        self.assertEqual(runner.comment_posts, [])
        self.assertEqual(runner.label_posts, [])
        # Correcting the installed route makes the next sweep dispatch once.
        runner.caller_content = example
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls
                              if args[0] == "workflow"]), 1)

    def test_unexpected_preflight_failure_is_reported_not_swallowed(self):
        from types import SimpleNamespace
        script = ROOT / "scripts/check-caller-compatibility.py"
        key = str(script)
        previous = scheduler._COMPAT_CACHE.get(key)
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        runner = FakeRunner([node(1)])
        runner.caller_content = example

        def boom(*args, **kwargs):
            raise RuntimeError("checker bug")

        scheduler._COMPAT_CACHE[key] = SimpleNamespace(live_caller_problems=boom)
        try:
            with self.assertRaisesRegex(RuntimeError, "checker bug"):
                scheduler.caller_contract_problems(
                    REPO, "route.yml", "main", runner)
        finally:
            if previous is None:
                scheduler._COMPAT_CACHE.pop(key, None)
            else:
                scheduler._COMPAT_CACHE[key] = previous

    def test_unreadable_manifest_falls_through_to_422_rejection_record(self):
        runner = FreshIdRunner([node(1)], rejections=1)
        runner.caller_content = "not a workflow manifest"
        with self.assertRaisesRegex(ValueError, "HTTP 422"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        self.assertTrue(any("central-ai-dispatch-rejected" in body
                            for body in runner.comment_posts))

    def test_implementation_route_with_pr_number_is_dispatched(self):
        runner = FakeRunner([node(1)])
        runner.caller_content = """name: route
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      pr_number: {type: string}
      admission_comment_id: {type: string}
      dry_run: {type: boolean}
permissions: {}
jobs:
  task:
    permissions: {contents: write, issues: write, pull-requests: write, checks: read, actions: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with:
      task_mode: ${{ inputs.task_mode }}
      issue_number: ${{ inputs.issue_number }}
      admission_comment_id: ${{ inputs.admission_comment_id }}
      dry_run: ${{ inputs.dry_run }}
"""
        decision = scheduler.run(REPO, NOW, apply=True, run_id=99,
                                 run_url=RUN_URL, runner=runner)
        self.assertEqual(decision["selected"], [1])
        self.assertEqual(len([args for args, _ in runner.calls
                              if args[0] == "workflow"]), 1)

    def test_live_preflight_reads_reusable_at_installed_pin(self):
        pin = "a" * 40
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        runner = FakeRunner([node(1)])
        runner.caller_content = example.replace("@main", "@" + pin)
        runner.central_workflows["opencode-ai-task.yml"] = """on:
  workflow_call:
    inputs:
      task_mode:
        required: false
      issue_number:
        required: false
      dry_run:
        required: false
permissions:
  contents: write
  issues: write
  pull-requests: write
  checks: read
  actions: write
  statuses: write
jobs:
  work:
    runs-on: ubuntu-latest
    steps:
      - run: echo installed
"""
        problems = scheduler.caller_contract_problems(
            REPO, "route.yml", "main", runner)
        self.assertIn(("opencode-ai-task.yml", pin), runner.content_reads)
        self.assertTrue(any("input admission_comment_id is not declared" in problem
                            for problem in problems), problems)
        self.assertTrue(any("permission statuses: none < write" in problem
                            for problem in problems), problems)

    def test_live_preflight_reports_required_check_policy_drift(self):
        caller = """name: drift
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      admission_comment_id: {type: string}
      required_checks:
        type: string
        default: '["review-policy"]'
permissions: {}
jobs:
  task:
    runs-on: ubuntu-latest
    with:
      required_checks: '["review-policy"]'
    steps:
      - run: echo ok
"""
        runner = FakeRunner([node(1)])
        runner.caller_content = caller
        from unittest.mock import patch
        with patch.dict(scheduler.os.environ,
                        {"REQUIRED_CHECKS": '["review-policy", "security"]'}):
            problems = scheduler.caller_contract_problems(
                REPO, "route.yml", "main", runner)
        self.assertTrue(any("drift from configured policy" in problem
                            for problem in problems), problems)

    def test_repeated_unchanged_422_writes_no_new_grant_until_corrected(self):
        runner = FreshIdRunner([node(1)], rejections=1)
        runner.caller_content = "not a workflow manifest"
        with self.assertRaisesRegex(ValueError, "HTTP 422"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        marker = runner.comment_posts[-1]
        runner.comments[1] = [{
            "id": 2000, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
            "created_at": "2026-12-14T11:00:00Z",
            "updated_at": "2026-12-14T11:00:00Z", "body": marker}]
        posts = len(runner.comment_posts)
        writes_before = len(runner.calls)
        with self.assertRaisesRegex(ValueError, "identical dispatch"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        self.assertEqual(len(runner.comment_posts), posts)
        new_posts = [args for args, _ in runner.calls[writes_before:]
                     if args[:3] == ["api", "--method", "POST"]]
        self.assertEqual(new_posts, [])
        # A verified caller correction resumes with exactly one dispatch.
        dispatches = len([args for args, _ in runner.calls if args[0] == "workflow"])
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        runner.caller_content = example
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls
                              if args[0] == "workflow"]), dispatches + 1)

    def test_configured_required_checks_parses_variable_output_once(self):
        runner = VariableRunner([], variable='["consumer-ci"]')
        self.assertEqual(
            scheduler.configured_required_checks(REPO, runner),
            ["consumer-ci"])
        runner.variable = "consumer-ci"
        self.assertIsNone(scheduler.configured_required_checks(REPO, runner))

    def test_preflight_reports_configured_required_check_inventory_mismatch(self):
        caller = """name: drift
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      admission_comment_id: {type: string}
      dry_run: {type: boolean}
      required_checks:
        type: string
        default: '["review-policy"]'
permissions: {}
jobs:
  task:
    runs-on: ubuntu-latest
    with:
      required_checks: '["review-policy"]'
    steps:
      - run: echo ok
"""
        runner = VariableRunner([node(1)], variable='["consumer-ci"]')
        runner.caller_content = caller
        with self.assertRaisesRegex(ValueError, "incompatible; dispatch avoided"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        self.assertEqual(
            [args for args, _ in runner.calls if args[0] == "workflow"], [])
        problems = scheduler.caller_contract_problems(
            REPO, "route.yml", "main", runner)
        self.assertTrue(any("drift from configured policy ['consumer-ci']" in problem
                            for problem in problems), problems)
        matching = VariableRunner([node(1)], variable='["consumer-ci"]')
        matching.caller_content = caller.replace(
            "'[\"review-policy\"]'", "'[\"consumer-ci\"]'")
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=matching)
        self.assertEqual(len([args for args, _ in matching.calls
                              if args[0] == "workflow"]), 1)

    def test_unknown_rejection_resumes_after_readable_verified_correction(self):
        runner = FreshIdRunner([node(1)], rejections=1)
        runner.caller_content = "not a workflow manifest"
        runner.content_unreadable = True
        with self.assertRaisesRegex(ValueError, "HTTP 422"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        marker = runner.comment_posts[-1]
        self.assertIn("caller=unknown", marker)
        self.assertIn("revision=unknown", marker)
        runner.comments[1] = [{
            "id": 2000, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
            "created_at": "2026-12-14T11:00:00Z",
            "updated_at": "2026-12-14T11:00:00Z", "body": marker}]
        dispatches = len([args for args, _ in runner.calls if args[0] == "workflow"])
        # While the route is still unreadable the unknown request stays suppressed.
        with self.assertRaisesRegex(ValueError, "identical dispatch"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls
                              if args[0] == "workflow"]), dispatches)
        # A readable, fully verified clean route is a proven correction.
        runner.content_unreadable = False
        runner.caller_content = (
            ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls
                              if args[0] == "workflow"]), dispatches + 1)

    def test_reusable_revision_change_resumes_the_same_caller(self):
        caller = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        runner = FreshIdRunner([node(1)], rejections=1)
        runner.caller_content = caller
        with self.assertRaisesRegex(ValueError, "HTTP 422"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        marker = runner.comment_posts[-1]
        self.assertNotIn("revision=unknown", marker)
        runner.comments[1] = [{
            "id": 2000, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/1",
            "created_at": "2026-12-14T11:00:00Z",
            "updated_at": "2026-12-14T11:00:00Z", "body": marker}]
        dispatches = len([args for args, _ in runner.calls if args[0] == "workflow"])
        with self.assertRaisesRegex(ValueError, "identical dispatch"):
            scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                          runner=runner)
        # An unchanged outer caller digest and unchanged reusable revision stay
        # suppressed; a downstream fix behind @main changes the revision hash.
        runner.central_workflows["opencode-ai-task.yml"] = (
            (ROOT / ".github/workflows/opencode-ai-task.yml").read_text()
            + "\n# downstream fix behind @main\n")
        scheduler.run(REPO, NOW, apply=True, run_id=99, run_url=RUN_URL,
                      runner=runner)
        self.assertEqual(len([args for args, _ in runner.calls
                              if args[0] == "workflow"]), dispatches + 1)

    def test_live_preflight_resolves_consumer_local_router(self):
        caller = """name: route
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      admission_comment_id: {type: string}
      dry_run: {type: boolean}
permissions: {}
jobs:
  route:
    permissions: {contents: write, issues: write}
    uses: ./.github/workflows/router.yml
    with:
      task_mode: ${{ inputs.task_mode }}
      issue_number: ${{ inputs.issue_number }}
      admission_comment_id: ${{ inputs.admission_comment_id }}
      dry_run: ${{ inputs.dry_run }}
"""
        router = """name: router
on:
  workflow_call:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      admission_comment_id: {type: string}
      dry_run: {type: string}
permissions: {}
jobs:
  task:
    permissions: {contents: write, issues: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with:
      task_mode: ${{ inputs.task_mode }}
      issue_number: ${{ inputs.issue_number }}
      admission_comment_id: ${{ inputs.admission_comment_id }}
      dry_run: ${{ inputs.dry_run }}
"""
        runner = FakeRunner([node(1)])
        runner.caller_content = caller
        runner.consumer_workflows["router.yml"] = router
        problems = scheduler.caller_contract_problems(
            REPO, "route.yml", "main", runner)
        self.assertIn(("router.yml", "main"), runner.content_reads)
        self.assertTrue(any("permission pull-requests: none < write" in problem
                            for problem in problems), problems)


if __name__ == "__main__":
    unittest.main()
