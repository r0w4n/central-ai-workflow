"""Executable lifecycle invariants for the #221 obligation model (#243).

This is a deterministic model harness, not a second-stage engine: it drives the
real production projection (:func:`liveness.audit`) and the real bounded
recovery (:func:`watchdog.recovery_plan` / :func:`watchdog.execute_recovery`)
against a fake GitHub boundary. Agent runs are evidence records, virtual time is
caller supplied, and faults (lost, duplicate and out-of-order delivery,
uncertain writes) are replayable from a fixed event set.

The invariants this file checks are mapped to production functions and hosted
scenario IDs in ``docs/lifecycle-invariants.md``. Hosted evidence is not
reproduced here; these tests make no claim about live GitHub event delivery.
"""
import itertools
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import liveness  # noqa: E402
import watchdog  # noqa: E402

T0 = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
REPO = "r0w4n/Rudiment"
OWNER = "r0w4n"
AUTOMATION = "central-ai-publisher[bot]"
HEAD, BASE = "1" * 40, "2" * 40
NUMBER = 260
COMMAND_ID = 7700094596
COMMAND_OBLIGATION = f"command:{REPO}:{NUMBER}:{COMMAND_ID}"


def stamp(minutes):
    return (T0 + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def comment(cid, body, minutes, login, user_type, number=NUMBER):
    return {"id": cid, "user": {"login": login, "type": user_type},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
            "body": body, "created_at": stamp(minutes), "updated_at": stamp(minutes),
            "html_url": f"https://github.com/{REPO}/pull/{number}#issuecomment-{cid}"}


class World:
    """Authoritative GitHub state reduced by logical time, not delivery order.

    Delivering an event twice is a no-op and delivering a late event cannot
    overwrite a newer authoritative record, which is exactly the boundary the
    production projection assumes.
    """

    def __init__(self, pr_login=AUTOMATION, head_ref="ai/issue-362"):
        self.comments = {}
        self.runs = {}
        self.checks = {}
        self.labels = set()
        self.issues = []
        self.state, self.merged, self.draft = "open", False, False
        self.behind_base, self.conflict = False, False
        self.pr_login, self.head_ref = pr_login, head_ref
        self.delivered = set()

    def apply(self, event):
        self.delivered.add(event.name)
        event.apply(self)

    # ---- event constructors -------------------------------------------------
    def command(self, minutes=0, cid=COMMAND_ID, body="/ai review"):
        def apply(world):
            world.comments.setdefault(cid, comment(
                cid, body, minutes, OWNER, "User"))
        return Event(f"command:{cid}", minutes, apply)

    def run(self, minutes, conclusion="failure", status="completed", rid=1000,
            failure_class="unknown", jobs=(), head_sha=HEAD):
        def apply(world):
            record = {"id": rid, "name": f"AI review PR #{NUMBER}", "head_sha": head_sha,
                      "status": status, "conclusion": conclusion,
                      "created_at": stamp(minutes), "updated_at": stamp(minutes),
                      "html_url": f"https://github.com/{REPO}/actions/runs/{rid}",
                      "failure_class": failure_class,
                      "jobs": [{"name": name, "conclusion": result}
                               for name, result in jobs]}
            current = world.runs.get(rid)
            if current is None or minutes >= current[0]:
                world.runs[rid] = (minutes, record)
        return Event(f"run:{rid}:{minutes}:{conclusion or status}", minutes, apply)

    def check(self, minutes, conclusion="failure", name="browser", status="completed"):
        def apply(world):
            record = {"name": name, "head_sha": HEAD, "status": status,
                      "conclusion": conclusion, "started_at": stamp(minutes),
                      "updated_at": stamp(minutes),
                      "html_url": f"https://github.com/{REPO}/actions/runs/9/job/1"}
            current = world.checks.get(name)
            if current is None or minutes >= current[0]:
                world.checks[name] = (minutes, record)
        return Event(f"check:{name}:{minutes}:{conclusion}", minutes, apply)

    def bot_comment(self, name, body, minutes, cid):
        def apply(world):
            world.comments.setdefault(cid, comment(
                cid, body, minutes, "github-actions[bot]", "Bot"))
        return Event(name, minutes, apply)

    def label(self, name="ai-no-merge", minutes=4):
        def apply(world):
            world.labels.add(name)
        return Event(f"label:{name}", minutes, apply)

    def base_advanced(self, minutes=3):
        def apply(world):
            world.behind_base = True
        return Event("base-advanced", minutes, apply)

    def merge(self, minutes=10):
        def apply(world):
            world.state, world.merged = "closed", True
        return Event("merged", minutes, apply)

    def close(self, minutes=10):
        def apply(world):
            world.state, world.merged = "closed", False
        return Event("closed-without-merge", minutes, apply)

    def issue(self, number, minutes=0, labels=("ai-task",), assignees=()):
        def apply(world):
            world.issues.append({
                "number": number, "title": f"Work {number}", "state": "open",
                "labels": [{"name": name} for name in labels],
                "assignees": [{"login": login, "type": "User"} for login in assignees],
                "created_at": stamp(minutes), "updated_at": stamp(minutes),
                "html_url": f"https://github.com/{REPO}/issues/{number}"})
        return Event(f"issue:{number}", minutes, apply)

    # ---- observation --------------------------------------------------------
    def observation(self, now_minutes):
        comments = [dict(row) for _, row in sorted(self.comments.items())]
        runs = [row for _, row in sorted(self.runs.values(), key=lambda item: item[1]["id"])]
        checks = [row for _, row in sorted(self.checks.values(), key=lambda item: item[1]["name"])]
        pr = {"number": NUMBER, "state": self.state, "merged": self.merged,
              "draft": self.draft, "user": {"login": self.pr_login, "type": "Bot"},
              "head": {"ref": self.head_ref, "sha": HEAD,
                       "repo": {"full_name": REPO}},
              "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
              "labels": [{"name": name} for name in sorted(self.labels)],
              "comments": comments, "runs": runs, "checks": checks,
              "behind_base": self.behind_base, "conflict": self.conflict,
              "created_at": stamp(-10), "updated_at": stamp(0),
              "html_url": f"https://github.com/{REPO}/pull/{NUMBER}"}
        return {"repository": REPO, "owner": OWNER, "automation_author": AUTOMATION,
                "approved_base": "main", "base_tip": BASE,
                "required_checks": ["browser"], "now": stamp(now_minutes),
                "pull_requests": [pr], "issues": [dict(issue) for issue in self.issues],
                "heartbeat": {"watchdog_last_success": stamp(now_minutes - 1),
                              "reconciler_last_success": stamp(now_minutes - 1)},
                "unknowns": []}


class Event:
    def __init__(self, name, minutes, apply):
        self.name, self.minutes, self.apply = name, minutes, apply

    def __repr__(self):
        return f"Event({self.name})"


def replay(events):
    """Yield (delivered events, audit report) after every prefix."""
    world = World()
    for event in events:
        world.apply(event)
        now = max(e.minutes for e in events if e.name in world.delivered)
        yield list(world.delivered), liveness.audit(world.observation(now))


def rows(report):
    return {row["id"]: row for row in report["obligations"]}


def assert_safety(case, report, previous_actionable, merged):
    """Safety invariants that must hold at every partial observation."""
    found = rows(report)
    ids = [row["id"] for row in report["obligations"]]
    case.assertEqual(len(ids), len(set(ids)), "obligation identities must be unique")
    for row in report["obligations"]:
        if row["state"] == "completed":
            case.assertTrue(row["terminal"],
                            f"{row['id']} completed without terminal evidence")
        if row["state"] == "held":
            case.assertNotIn(row["state"], liveness.ACTIONABLE)
        if row["state"] in liveness.ACTIONABLE:
            case.assertTrue(row["next_action"],
                            f"actionable {row['id']} has no next action")
    summary = report["summary"]
    actionable = [row for row in report["obligations"]
                  if row["state"] in liveness.ACTIONABLE]
    case.assertEqual(summary["actionable"], len(actionable))
    if summary["degraded"] or any(row["state"] == "unknown" for row in report["obligations"]):
        case.assertFalse(summary["healthy"], "degraded observation reported as healthy")
    if merged:
        case.assertEqual(actionable, [], "merged work still has actionable obligations")
    vanished = previous_actionable - set(found)
    case.assertFalse(vanished and not merged,
                     f"actionable obligations vanished without a terminal event: {vanished}")
    return previous_actionable | {row["id"] for row in actionable}


class GeneratedInterleavings(unittest.TestCase):
    """Safety at every prefix and liveness at the converged observation."""

    def events(self, **world):
        w = World(**world)
        return [w.command(), w.run(1, conclusion=None, status="in_progress"),
                w.run(5, failure_class="policy", jobs=(("Final report", "failure"),)),
                w.check(6), w.merge(10)]

    def test_safety_holds_for_every_delivery_order(self):
        events = self.events()
        permutations = list(itertools.permutations(events))
        self.assertEqual(len(permutations), 120)
        for order in permutations:
            with self.subTest(order=[event.name for event in order]):
                actionable, merged = set(), False
                for delivered, report in replay(order):
                    merged = "merged" in delivered
                    actionable = assert_safety(self, report, actionable, merged)

    def test_converged_projection_is_order_independent(self):
        events = self.events()
        finals = []
        for order in itertools.permutations(events):
            reports = list(replay(order))
            # Every permutation delivers the same set of events, so keying by
            # that set would collapse all 120 results into one. Keep one entry
            # per delivery order instead.
            finals.append((tuple(event.name for event in order),
                           json.dumps(reports[-1][1], sort_keys=True)))
        self.assertEqual(len(finals), 120)
        self.assertEqual(len({report for _, report in finals}), 1,
                         "the converged projection depends on delivery order")

    def test_duplicate_delivery_changes_nothing(self):
        events = self.events()
        for order in list(itertools.permutations(events))[:5]:
            single = list(replay(order))
            doubled = list(replay([e for e in order for _ in range(2)]))
            # Compare each authoritative prefix, not the doubled step count.
            single_by_set = {tuple(sorted(d)): json.dumps(r, sort_keys=True)
                             for d, r in single}
            for delivered, report in doubled:
                key = tuple(sorted(set(delivered)))
                if key in single_by_set:
                    self.assertEqual(single_by_set[key],
                                     json.dumps(report, sort_keys=True))

    def test_lost_events_converge_under_eventual_redelivery(self):
        events = self.events()
        order = list(itertools.permutations(events))[7]
        lost = {events[1].name, events[3].name}
        delivered = [event for event in order if event.name not in lost]
        for _, report in replay(delivered):
            assert_safety(self, report, set(), False)
        # Fairness assumption: the transport eventually redelivers each lost event.
        retried = delivered + [event for event in order if event.name in lost]
        final_report = list(replay(retried))[-1][1]
        full_report = list(replay(order))[-1][1]
        self.assertEqual(json.dumps(final_report, sort_keys=True),
                         json.dumps(full_report, sort_keys=True))


class BoundedRecovery(unittest.TestCase):
    """Recovery is bounded, idempotent and makes actionable work explicit."""

    def report(self):
        world = World(pr_login="dependabot[bot]", head_ref="dependabot/npm/x")
        for event in (world.command(), world.run(5, failure_class="policy",
                                                 jobs=(("Final report", "failure"),)),
                      world.check(6), world.base_advanced(3)):
            world.apply(event)
        return liveness.audit(world.observation(60))

    def test_recovery_is_bounded_idempotent_and_explicit(self):
        report = self.report()
        plan = watchdog.recovery_plan(report)
        self.assertTrue(plan)
        store, writes, dispatched = [], [], []

        def read(row):
            return [c for c in store if c["issue_url"].endswith(f"/issues/{row['number']}")]

        def write(row, body):
            writes.append(row["obligation"])
            store.append(comment(9000 + len(store), body, 61, "github-actions[bot]", "Bot"))

        def dispatch(row):
            # The dispatch boundary owns dispatch idempotency (see
            # ``recover_live``): a durable request already exists, so a repeat
            # scan asks again but creates no second worker.
            if row["obligation"] in dispatched:
                return "deduplicated-durable"
            dispatched.append(row["obligation"])
            return "dispatched"

        done = watchdog.execute_recovery(plan, read, write, dispatch, max_actions=10)
        self.assertLessEqual(len(done), 10)
        self.assertLessEqual(len(writes), 10)
        # Re-project the same world with the durable outcomes now recorded.
        world = World(pr_login="dependabot[bot]", head_ref="dependabot/npm/x")
        for event in (world.command(), world.run(5, failure_class="policy",
                                                 jobs=(("Final report", "failure"),)),
                      world.check(6), world.base_advanced(3)):
            world.apply(event)
        for row in store:
            world.comments[row["id"]] = row
        revalidated = rows(liveness.audit(world.observation(60)))
        for row in plan:
            state = revalidated[row["obligation"]]["state"]
            durable = watchdog.existing_outcome(read(row), row["obligation"])
            self.assertTrue(durable or row["obligation"] in dispatched
                            or state not in liveness.ACTIONABLE,
                            f"{row['obligation']} stayed silently actionable as {state}")
        # A duplicate scan creates no new side effect: written outcomes are
        # durable, and the dispatch boundary deduplicates an existing request.
        writes_before, dispatched_before = len(writes), list(dispatched)
        duplicate = watchdog.execute_recovery(
            plan, read, write, dispatch, max_actions=10)
        self.assertEqual(len(writes), writes_before)
        self.assertEqual(dispatched, dispatched_before)
        self.assertTrue(all(row["result"] == "deduplicated-durable"
                            for row in duplicate))
        self.assertEqual(len(writes), len(set(writes)))

    def test_uncertain_write_is_retried_without_duplication(self):
        report = self.report()
        plan = watchdog.recovery_plan(report)
        store, attempts = [], []

        def read(row):
            return [c for c in store if c["issue_url"].endswith(f"/issues/{row['number']}")]

        def write(row, body):
            attempts.append(row["obligation"])
            store.append(comment(9000 + len(store), body, 61,
                                 "github-actions[bot]", "Bot"))
            if len(attempts) == 1:
                raise OSError("response lost after the comment landed")

        first = watchdog.execute_recovery(plan, read, write, max_actions=10)
        self.assertTrue(any(str(row["result"]).startswith("failed:")
                            for row in first))
        second = watchdog.execute_recovery(plan, read, write, max_actions=10)
        self.assertEqual(second, [])
        markers = [c["body"].split("\n", 1)[0] for c in store]
        self.assertEqual(len(markers), len(set(markers)),
                         "an uncertain write was duplicated on retry")


class BoundedLiveness(unittest.TestCase):
    """Progress is bounded; a repeating identical failure does not reset it."""

    def test_reconstructed_228_livelock_escalates(self):
        world = World()
        world.apply(world.command())
        for minute in (5, 20, 35, 50):
            world.apply(world.run(minute, rid=1000 + minute, failure_class="unknown",
                                  jobs=(("Round 1 - independent review", "failure"),)))
        early = rows(liveness.audit(world.observation(50)))[COMMAND_OBLIGATION]
        self.assertEqual(early["state"], "orphaned")
        # The progress clock is the first run of the trailing identical streak.
        self.assertEqual(early["progress_at"], stamp(5))
        late = rows(liveness.audit(world.observation(70)))[COMMAND_OBLIGATION]
        self.assertEqual(late["state"], "escalated")
        self.assertEqual(late["owner"], "owner")
        self.assertTrue(late["blocker"]["detail"])

    def test_hold_is_never_actionable(self):
        world = World()
        world.apply(world.command())
        world.apply(world.run(5))
        world.apply(world.label("ai-no-merge", 6))
        report = liveness.audit(world.observation(30))
        command = rows(report)[COMMAND_OBLIGATION]
        self.assertEqual(command["state"], "held")
        self.assertEqual(command["owner"], "owner")
        self.assertNotIn(command["state"], liveness.ACTIONABLE)


def now_stamp():
    return liveness.iso(datetime.now(timezone.utc))


def durable_comment(cid, body, number=NUMBER):
    """A trusted bot comment stamped at real time, for recovery-boundary tests."""
    moment = now_stamp()
    return {"id": cid, "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
            "body": body, "created_at": moment, "updated_at": moment,
            "html_url": f"https://github.com/{REPO}/pull/{number}#issuecomment-{cid}"}


def dispatch_marker(obligation, attempt, workflow="reconcile-review.yml"):
    return (f"<!-- central-ai-obligation-dispatch obligation={obligation} "
            f"workflow={workflow} state=orphaned detected={now_stamp()} "
            f"attempt={attempt} -->")


def dispatchable_report():
    """Real projection output reduced to one dispatchable CI obligation."""
    world = World()
    world.apply(world.check(6))
    report = liveness.audit(world.observation(60))
    row = next(row for row in report["obligations"] if row["kind"] == "ci")
    return {"obligations": [row]}


def fake_github(store, dispatch_posts, visible_runs=()):
    """The GitHub boundary only: comment reads/writes and workflow dispatch."""
    def pages(endpoint):
        if "/comments" in endpoint:
            return [list(store)]
        if "/runs" in endpoint:
            return [list(visible_runs)]
        raise AssertionError(f"unexpected read: {endpoint}")

    def gh(endpoint, *args):
        if endpoint.endswith("/comments"):
            body = next(str(arg)[len("body="):] for arg in args
                        if str(arg).startswith("body="))
            store.append(durable_comment(9000 + len(store), body))
        elif endpoint.endswith("/dispatches"):
            dispatch_posts.append(endpoint)
        else:
            raise AssertionError(f"unexpected write: {endpoint}")

    return pages, gh


class StaleIdentities(unittest.TestCase):
    """An old head cannot be mistaken for progress on the current snapshot."""

    def test_stale_run_identity_cannot_reset_progress(self):
        world = World()
        world.apply(world.command(minutes=0))
        world.apply(world.run(5, rid=1001, head_sha="3" * 40))
        command = rows(liveness.audit(world.observation(30)))[COMMAND_OBLIGATION]
        self.assertEqual(command["progress_at"], stamp(0))
        self.assertEqual(command["state"], "unacknowledged")
        self.assertNotEqual(command["state"], "in_flight")


class RecoveryRestart(unittest.TestCase):
    """The durable dispatch/outcome boundary survives restart and exhaustion."""

    def recover(self, report, store, posts, runs=()):
        pages, gh = fake_github(store, posts, runs)
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": REPO}), \
                mock.patch.object(watchdog.review, "pages", pages), \
                mock.patch.object(watchdog.review, "gh", gh), \
                mock.patch.object(watchdog, "DISPATCH_VERIFY_DELAY_SECONDS", 0):
            return watchdog.recover_live(report, "remediate=reconcile-review.yml",
                                         max_actions=10)

    def test_restart_after_uncertain_dispatch_does_not_repost(self):
        report = dispatchable_report()
        store, posts = [], []
        first = self.recover(report, store, posts)
        self.assertEqual([row["result"] for row in first], ["dispatched-unverified"])
        self.assertEqual(len(posts), 1)
        # A fresh process (new closure and cache) reads the durable intent.
        second = self.recover(report, store, posts)
        self.assertEqual([row["result"] for row in second], ["deduplicated-durable"])
        self.assertEqual(len(posts), 1, "a restart created a second dispatch")

    def test_retry_exhaustion_escalates_visibly_instead_of_retrying(self):
        report = dispatchable_report()
        obligation = report["obligations"][0]["id"]
        store = [durable_comment(
            9000, dispatch_marker(obligation, watchdog.DISPATCH_MAX_ATTEMPTS))]
        posts = []
        result = self.recover(report, store, posts)
        self.assertEqual([row["result"] for row in result],
                         ["escalated-no-admission"])
        self.assertEqual(posts, [])
        escalations = [comment for comment in store
                       if "central-ai-obligation-dispatch" in comment["body"]
                       and "state=escalated" in comment["body"]]
        self.assertEqual(len(escalations), 1)
        self.assertIn("no admission claim", escalations[0]["body"])
        self.assertIn("attempt=3", escalations[0]["body"])

    def test_repeated_exhaustion_does_not_duplicate_the_escalation(self):
        report = dispatchable_report()
        obligation = report["obligations"][0]["id"]
        store = [durable_comment(
            9000, dispatch_marker(obligation, watchdog.DISPATCH_MAX_ATTEMPTS))]
        posts = []
        self.recover(report, store, posts)
        written = len(store)
        second = self.recover(report, store, posts)
        self.assertEqual([row["result"] for row in second],
                         ["deduplicated-escalated"])
        self.assertEqual(len(store), written, "the escalation was duplicated")
        self.assertEqual(posts, [])


class Dependencies(unittest.TestCase):
    """An ai-task issue depends on its linked implementation PR."""

    def test_linked_pr_keeps_issue_in_flight_and_lost_dependency_is_visible(self):
        world = World(head_ref="ai/issue-362")
        world.apply(world.issue(362, minutes=-10))
        world.apply(world.command(minutes=0))
        issue_id = f"issue:{REPO}:362"
        linked = rows(liveness.audit(world.observation(60)))[issue_id]
        self.assertEqual(linked["state"], "in_flight")
        world.apply(world.close(minutes=10))
        unlinked = rows(liveness.audit(world.observation(60)))[issue_id]
        self.assertEqual(unlinked["state"], "stalled")
        self.assertTrue(unlinked["next_action"])


class DefectiveCentralCandidate(unittest.TestCase):
    """A Central candidate that cannot start is surfaced, never healthy."""

    def test_defective_candidate_run_escalates_instead_of_staying_in_flight(self):
        world = World()
        world.apply(world.command())
        world.apply(world.run(5, conclusion="startup_failure",
                              failure_class="deterministic"))
        early = rows(liveness.audit(world.observation(30)))[COMMAND_OBLIGATION]
        self.assertEqual(early["state"], "orphaned")
        self.assertEqual(early["owner"], "automation")
        late_report = liveness.audit(world.observation(70))
        late = rows(late_report)[COMMAND_OBLIGATION]
        self.assertEqual(late["state"], "escalated")
        self.assertEqual(late["owner"], "owner")
        self.assertFalse(late_report["summary"]["healthy"])


# Invariant -> (hosted scenario IDs, deterministic regression method).
# The catalogue IDs are reconciled in docs/lifecycle-invariants.md; a missing
# scenario or a renamed test fails this contract instead of drifting silently.
INVARIANTS = {
    "admission-and-identity": (["INT-TASK-001", "INT-TASK-003"],
                               "GeneratedInterleavings.test_safety_holds_for_every_delivery_order"),
    "safety-terminal-evidence": (["INT-TASK-001", "INT-REV-011"],
                                 "GeneratedInterleavings.test_safety_holds_for_every_delivery_order"),
    "safety-no-silent-abandonment": (["INT-RES-010", "INT-RES-011"],
                                    "BoundedRecovery.test_recovery_is_bounded_idempotent_and_explicit"),
    "recovery-idempotence": (["INT-RES-011", "INT-REP-004"],
                             "BoundedRecovery.test_uncertain_write_is_retried_without_duplication"),
    "conditional-liveness": (["INT-RES-001", "INT-RES-010"],
                             "BoundedLiveness.test_reconstructed_228_livelock_escalates"),
    "intentional-hold": (["INT-TASK-003", "INT-BR-008"],
                         "BoundedLiveness.test_hold_is_never_actionable"),
    "lost-event-recovery": (["INT-RES-001", "INT-RES-002"],
                            "GeneratedInterleavings.test_lost_events_converge_under_eventual_redelivery"),
    "stale-identity": (["INT-TASK-003"],
                       "StaleIdentities.test_stale_run_identity_cannot_reset_progress"),
    "recovery-restart": (["INT-RES-011"],
                         "RecoveryRestart.test_restart_after_uncertain_dispatch_does_not_repost"),
    "retry-exhaustion": (["INT-RES-011"],
                         "RecoveryRestart.test_retry_exhaustion_escalates_visibly_instead_of_retrying"),
    "dependency": (["INT-TASK-001"],
                   "Dependencies.test_linked_pr_keeps_issue_in_flight_and_lost_dependency_is_visible"),
    "defective-candidate": (["INT-REV-011"],
                            "DefectiveCentralCandidate.test_defective_candidate_run_escalates_instead_of_staying_in_flight"),
}


class InvariantMapping(unittest.TestCase):
    def test_every_mapped_scenario_exists(self):
        catalogue = json.loads((ROOT / "integration/scenarios.json").read_text())
        known = {scenario["id"] for scenario in catalogue["scenarios"]}
        for invariant, (scenarios, _) in INVARIANTS.items():
            with self.subTest(invariant=invariant):
                self.assertTrue(set(scenarios) <= known,
                                f"{invariant} references an unknown scenario")

    def test_every_mapped_regression_exists(self):
        for invariant, (_, path) in INVARIANTS.items():
            with self.subTest(invariant=invariant):
                cls, method = path.split(".")
                self.assertTrue(hasattr(globals()[cls], method),
                                f"{invariant} maps to a missing regression")


if __name__ == "__main__":
    unittest.main()
