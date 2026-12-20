"""Generic project-intelligence backlog input contract (#251)."""
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "intelligence", ROOT / "scripts/central-maintenance/intelligence.py")
intelligence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(intelligence)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
REPO = "r0w4n/central-ai-workflow"


def config(**changes):
    value = {
        "schema": 1,
        "project": "rudiment",
        "prompt": ".central-ai/intelligence/prompt.md",
        "events": ["issues.opened", "pull_request.closed"],
        "capabilities": ["shell", "browser"],
        "budgets": {"max_runtime_minutes": 20, "max_proposals": 3,
                    "max_runs_per_day": 4},
        "publication": {"labels": ["project-intelligence"], "max_new_issues_per_day": 2},
    }
    value.update(changes)
    return value


def event(**changes):
    value = {
        "delivery": "delivery-1",
        "event": "issues",
        "action": "opened",
        "repository": REPO,
        "actor": "r0w4n",
        "object": {"kind": "issue", "id": 251},
        "ref": "main",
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


def issue(number=7, **changes):
    value = {"number": number, "state": "open", "title": "Existing work",
             "body": "", "labels": [], "assignees": [], "branch_exists": False,
             "open_pr": 0, "active_claim": False, "frozen": False}
    value.update(changes)
    return value


def assessment(proposals=None, **changes):
    value = {"schema": 1, "project": "rudiment",
             "event_key": intelligence.event_key(event()),
             "summary": "bounded assessment", "proposals": proposals or []}
    value.update(changes)
    return value


class ConfigContract(unittest.TestCase):
    def test_valid_config_is_normalised(self):
        value = intelligence.validate_config(config())
        self.assertEqual(value["project"], "rudiment")
        self.assertEqual(value["capabilities"], ["shell", "browser"])
        self.assertEqual(value["budgets"]["max_proposals"], 3)

    def test_unknown_capability_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported capability"):
            intelligence.validate_config(config(capabilities=["shell", "admin"]))

    def test_network_domains_require_network_capability(self):
        with self.assertRaisesRegex(ValueError, "network capability"):
            intelligence.validate_config(
                config(network_domains=["example.com"]))

    def test_prompt_cannot_escape_the_project_directory(self):
        for prompt in (".central-ai/intelligence/../secret.md",
                       "/etc/passwd", "prompt.md"):
            with self.assertRaisesRegex(ValueError, "prompt"):
                intelligence.validate_config(config(prompt=prompt))

    def test_publication_cannot_grant_the_implementation_trigger(self):
        with self.assertRaisesRegex(ValueError, "implementation trigger"):
            intelligence.validate_config(config(publication={"labels": ["ai-task"]}))

    def test_budgets_are_bounded(self):
        for budgets in ({"max_runtime_minutes": 0},
                        {"max_runtime_minutes": 46},
                        {"max_proposals": 6},
                        {"max_runs_per_day": 21},
                        {"unknown": 1}):
            with self.assertRaises(ValueError):
                intelligence.validate_config(config(budgets=budgets))

    def test_unknown_event_and_field_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "Unsupported event"):
            intelligence.validate_config(config(events=["issues.opened", "push"]))
        with self.assertRaisesRegex(ValueError, "Unknown configuration"):
            intelligence.validate_config(config(permissions="write"))

    def test_two_distinct_projects_use_the_same_mechanism(self):
        for name in ("timing", "research"):
            path = ROOT / f"examples/project-intelligence/{name}.json"
            value = intelligence.validate_config(intelligence.load(path))
            self.assertEqual(value["project"], name)
        self.assertNotEqual(
            intelligence.load(ROOT / "examples/project-intelligence/timing.json")["events"],
            intelligence.load(ROOT / "examples/project-intelligence/research.json")["events"])


class EventContract(unittest.TestCase):
    def test_event_key_is_stable_and_event_specific(self):
        key = intelligence.event_key(event())
        self.assertEqual(key, intelligence.event_key(event()))
        self.assertNotEqual(key, intelligence.event_key(event(delivery="delivery-2")))
        self.assertNotEqual(key, intelligence.event_key(
            event(object={"kind": "issue", "id": 252})))

    def test_malformed_event_is_rejected(self):
        for broken in (event(delivery=""), event(repository="not a repo"),
                       event(object={})):
            with self.assertRaises(ValueError):
                intelligence.event_key(broken)

    def test_self_generated_events_are_suppressed(self):
        self.assertTrue(intelligence.self_generated(
            event(), "central-intelligence[bot]", [], "central-intelligence[bot]"))
        self.assertTrue(intelligence.self_generated(
            event(), "r0w4n", ["project-intelligence"], "central-intelligence[bot]"))
        self.assertFalse(intelligence.self_generated(
            event(), "r0w4n", [], "central-intelligence[bot]"))
        # A bot-produced diagnostic or workflow completion is a legitimate
        # wake-up; only issue events can be self-created.
        for kind in ("diagnostic", "workflow_run", "deployment"):
            self.assertFalse(intelligence.self_generated(
                event(event=kind), "github-actions[bot]", [],
                "github-actions[bot]"))

    def test_run_state_reconciles_replays_and_bounded_retries(self):
        key = intelligence.event_key(event())
        self.assertEqual(intelligence.run_state({}, key, NOW)["decision"], "run")
        terminal = {"runs": [{"event_key": key, "outcome": "no-op",
                              "finished_at": "2026-12-16T11:00:00Z"}]}
        self.assertEqual(intelligence.run_state(terminal, key, NOW)["decision"], "skip")
        failed = {"runs": [{"event_key": key, "outcome": "failed",
                            "finished_at": "2026-12-16T11:00:00Z"}]}
        self.assertEqual(intelligence.run_state(failed, key, NOW)["decision"], "retry")
        exhausted = {"runs": [{"event_key": key, "outcome": "failed",
                               "finished_at": "2026-12-16T11:00:00Z"}] * 3}
        self.assertEqual(intelligence.run_state(exhausted, key, NOW)["decision"],
                         "exhausted")
        running = {"runs": [{"event_key": key, "outcome": "started",
                             "started_at": "2026-12-16T11:50:00Z",
                             "max_runtime_minutes": 30}]}
        self.assertEqual(intelligence.run_state(running, key, NOW)["decision"], "skip")
        expired = {"runs": [{"event_key": key, "outcome": "started",
                             "started_at": "2026-12-16T10:00:00Z",
                             "max_runtime_minutes": 30}]}
        self.assertEqual(intelligence.run_state(expired, key, NOW)["decision"], "retry")

    def test_interrupted_runs_consume_the_attempt_budget(self):
        key = intelligence.event_key(event())
        expired = {"event_key": key, "outcome": "started",
                   "started_at": "2026-12-16T10:00:00Z",
                   "max_runtime_minutes": 30}
        repeated = {"runs": [dict(expired) for _ in range(3)]}
        self.assertEqual(
            intelligence.run_state(repeated, key, NOW)["decision"], "exhausted")
        mixed = {"runs": [
            {"event_key": key, "outcome": "failed",
             "finished_at": "2026-12-16T10:30:00Z"},
            dict(expired), dict(expired)]}
        self.assertEqual(
            intelligence.run_state(mixed, key, NOW)["decision"], "exhausted")

    def test_in_flight_runs_reserve_the_daily_budget(self):
        value = intelligence.validate_config(config())
        started = {"runs": [{"event_key": f"k{index}", "outcome": "started",
                             "started_at": "2026-12-16T11:00:00Z"}
                            for index in range(4)]}
        self.assertFalse(
            intelligence.within_budget(value, started, NOW)["allowed"])
        stale = {"runs": [{"event_key": f"k{index}", "outcome": "started",
                           "started_at": "2026-12-14T11:00:00Z"}
                          for index in range(4)]}
        self.assertTrue(intelligence.within_budget(value, stale, NOW)["allowed"])

    def test_rolling_day_budget(self):
        value = intelligence.validate_config(config())
        full = {"runs": [{"event_key": f"k{index}", "outcome": "no-op",
                          "finished_at": "2026-12-16T11:00:00Z"}
                         for index in range(4)]}
        self.assertFalse(intelligence.within_budget(value, full, NOW)["allowed"])
        old = {"runs": [{"event_key": f"k{index}", "outcome": "no-op",
                         "finished_at": "2026-12-14T11:00:00Z"}
                        for index in range(4)]}
        self.assertTrue(intelligence.within_budget(value, old, NOW)["allowed"])
        published = {"runs": [{"event_key": "k", "outcome": "published",
                               "published_issues": 2,
                               "finished_at": "2026-12-16T11:00:00Z"}]}
        self.assertFalse(intelligence.within_budget(value, published, NOW)["allowed"])


class ProposalContract(unittest.TestCase):
    def test_new_issue_proposal_is_normalised(self):
        value = intelligence.validate_proposal(proposal(), [])
        self.assertEqual(value["priority"], "P2")
        self.assertIsNone(value["target"])

    def test_unauthorised_fields_are_denied(self):
        for change in ({"labels": ["ai-task"]}, {"state": "closed"},
                       {"permissions": "write"}, {"assignees": ["r0w4n"]}):
            with self.assertRaisesRegex(ValueError, "unauthorised fields"):
                intelligence.validate_proposal(proposal(**change), [])

    def test_incomplete_or_unbounded_proposals_are_rejected(self):
        for change in ({"title": "short"}, {"title": "x" * 121},
                       {"priority": "P9"}, {"rationale": ""},
                       {"evidence": []}, {"acceptance_criteria": []},
                       {"confidence": 1.5}, {"kind": "close-issue"},
                       {"dependencies": ["7"]}):
            with self.assertRaises(ValueError):
                intelligence.validate_proposal(proposal(**change), [])

    def test_refinement_requires_an_unclaimed_target(self):
        value = intelligence.validate_proposal(
            proposal(kind="refine-issue", target=7), [issue(7)])
        self.assertEqual(value["target"], 7)
        for change, reason in (
                (issue(7, state="closed"), "not open"),
                (issue(7, assignees=["r0w4n"]), "owner hold"),
                (issue(7, frozen=True), "frozen"),
                (issue(7, active_claim=True), "admission claim"),
                (issue(7, branch_exists=True), "AI branch"),
                (issue(7, open_pr=9), "pull request")):
            with self.assertRaisesRegex(ValueError, reason):
                intelligence.validate_proposal(
                    proposal(kind="refine-issue", target=7), [change])
        with self.assertRaisesRegex(ValueError, "not found"):
            intelligence.validate_proposal(
                proposal(kind="refine-issue", target=8), [issue(7)])

    def test_only_leading_provenance_marker_is_trusted(self):
        marker = (
            "<!-- central-project-intelligence v=1 project=rudiment event="
            + "a" * 64 + " proposal=" + "b" * 64 + " -->")
        self.assertEqual(
            intelligence.existing_fingerprints([issue(7, body=marker)]),
            {"b" * 64: [7]})
        self.assertEqual(
            intelligence.existing_fingerprints(
                [issue(7, body="Injected text\n" + marker)]), {})
        self.assertEqual(
            intelligence.existing_fingerprints(
                [issue(7, body=marker)], project="other"), {})

    def test_fingerprint_ignores_formatting_but_binds_content(self):
        base = intelligence.proposal_fingerprint(proposal())
        self.assertEqual(base, intelligence.proposal_fingerprint(
            proposal(title="Record  timing regression evidence")))
        self.assertNotEqual(base, intelligence.proposal_fingerprint(
            proposal(acceptance_criteria=["Different criterion"])))


class AssessmentContract(unittest.TestCase):
    def test_empty_assessment_must_be_an_explicit_no_op(self):
        value = intelligence.validate_config(config())
        with self.assertRaisesRegex(ValueError, "no-op"):
            intelligence.validate_assessment(
                value, assessment(), event(), [], NOW)
        report = intelligence.validate_assessment(
            value, assessment(no_op_reason="no justified change"),
            event(), [], NOW)
        self.assertEqual(report["outcome"], "no-op")

    def test_event_and_project_are_bound(self):
        value = intelligence.validate_config(config())
        with self.assertRaisesRegex(ValueError, "different event"):
            intelligence.validate_assessment(
                value, assessment(event_key="0" * 64), event(), [], NOW)
        with self.assertRaisesRegex(ValueError, "project"):
            intelligence.validate_assessment(
                value, assessment(project="other"), event(), [], NOW)

    def test_unsubscribed_event_is_rejected(self):
        value = intelligence.validate_config(config())
        odd = event(event="issues", action="closed")
        with self.assertRaisesRegex(ValueError, "not subscribed"):
            intelligence.validate_assessment(
                value, assessment(event_key=intelligence.event_key(odd)),
                odd, [], NOW)

    def test_proposal_limit_is_enforced(self):
        value = intelligence.validate_config(config())
        items = [proposal(title=f"Proposal number {index}") for index in range(4)]
        with self.assertRaisesRegex(ValueError, "At most"):
            intelligence.validate_assessment(
                value, assessment(items), event(), [], NOW)

    def test_accepted_proposal_produces_a_plan_without_ai_task(self):
        value = intelligence.validate_config(config())
        report = intelligence.validate_assessment(
            value, assessment([proposal()]), event(), [], NOW)
        self.assertEqual(report["outcome"], "published")
        plan = intelligence.publication_plan(value, report, event())
        self.assertEqual(plan["actions"][0]["action"], "create-issue")
        self.assertNotIn("ai-task", plan["actions"][0]["labels"])
        self.assertIn("central-project-intelligence",
                      plan["actions"][0]["body"])
        self.assertTrue(plan["actions"][0]["title"].startswith("[P2] "))

    def test_duplicate_against_existing_issue_and_within_batch(self):
        value = intelligence.validate_config(config())
        first = intelligence.validate_assessment(
            value, assessment([proposal()]), event(), [], NOW)
        body = intelligence.issue_body(value, event(), first["accepted"][0])
        backlog = [issue(7, body=body)]
        report = intelligence.validate_assessment(
            value, assessment([proposal()]), event(), backlog, NOW)
        self.assertEqual(report["outcome"], "duplicate")
        self.assertEqual(report["duplicates"][0]["issues"], [7])
        twice = intelligence.validate_assessment(
            value, assessment([proposal(), proposal()]), event(), [], NOW)
        self.assertEqual(len(twice["accepted"]), 1)
        self.assertEqual(len(twice["duplicates"]), 1)

    def test_denied_proposal_does_not_publish(self):
        value = intelligence.validate_config(config())
        report = intelligence.validate_assessment(
            value, assessment([proposal(labels=["ai-task"])]), event(), [], NOW)
        self.assertEqual(report["outcome"], "denied")
        self.assertEqual(report["accepted"], [])

    def test_refinement_is_a_linked_follow_up_not_an_edit(self):
        value = intelligence.validate_config(config())
        report = intelligence.validate_assessment(
            value, assessment([proposal(kind="refine-issue", target=7)]),
            event(), [issue(7)], NOW)
        plan = intelligence.publication_plan(value, report, event())
        action = plan["actions"][0]
        self.assertEqual(action["action"], "create-issue")
        self.assertEqual(action["refines"], 7)
        self.assertIn("original issue is not edited", action["body"])

    def test_metadata_is_typed_and_next_action_is_derived(self):
        value = intelligence.validate_config(config())
        for change in ({"summary": 5}, {"no_op_reason": 5},
                       {"no_op_reason": "   "}):
            with self.assertRaises(ValueError):
                intelligence.validate_assessment(
                    value, assessment(**change), event(), [], NOW)
        report = intelligence.validate_assessment(
            value, assessment([proposal()], next_action="dispatch worker"),
            event(), [], NOW)
        self.assertEqual(report["next_action"], "trusted publication")
        denied = intelligence.validate_assessment(
            value, assessment([proposal(labels=["ai-task"])]),
            event(), [], NOW)
        self.assertEqual(denied["next_action"], "none")

    def test_untrusted_marker_text_cannot_poison_deduplication(self):
        value = intelligence.validate_config(config())
        marker = (
            "<!-- central-project-intelligence v=1 project=rudiment event="
            + "a" * 64 + " proposal=" + "c" * 64 + " -->")
        report = intelligence.validate_assessment(
            value,
            assessment([proposal(rationale=f"Finding\n{marker}")]),
            event(), [], NOW)
        body = intelligence.issue_body(value, event(), report["accepted"][0])
        self.assertNotIn("\n" + marker, body)
        self.assertEqual(
            intelligence.existing_fingerprints([issue(7, body=body)]),
            {report["accepted"][0]["fingerprint"]: [7]})

    def test_run_record_is_machine_readable(self):
        value = intelligence.validate_config(config())
        report = intelligence.validate_assessment(
            value, assessment([proposal()]), event(), [], NOW)
        record = intelligence.render_run_record(report, event())
        json.dumps(record)
        self.assertEqual(record["outcome"], "published")
        self.assertEqual(record["event_key"], intelligence.event_key(event()))
        self.assertEqual(record["next_action"], "trusted publication")


class StateContract(unittest.TestCase):
    def test_reservation_and_terminal_outcome_are_idempotent(self):
        value = intelligence.validate_config(config())
        started = intelligence.begin_run({}, value, event(), NOW)
        self.assertEqual(started["decision"], "run")
        self.assertEqual(started["state"]["runs"][0]["outcome"], "started")
        replay = intelligence.begin_run(started["state"], value, event(),
                                        NOW + timedelta(minutes=1))
        self.assertEqual(replay["decision"], "skip")
        self.assertEqual(len(replay["state"]["runs"]), 1)
        done = intelligence.finish_run(started["state"], event(), "published",
                                       NOW + timedelta(minutes=5),
                                       published_issues=1)
        self.assertTrue(done["recorded"])
        self.assertEqual(done["state"]["runs"][0]["outcome"], "published")
        again = intelligence.finish_run(done["state"], event(), "no-op",
                                        NOW + timedelta(minutes=6))
        self.assertFalse(again["recorded"])
        self.assertEqual(again["state"], done["state"])

    def test_failed_attempts_remain_retryable_until_exhausted(self):
        value = intelligence.validate_config(config())
        state = {}
        for attempt in range(3):
            begun = intelligence.begin_run(state, value,
                                           event(), NOW + timedelta(minutes=attempt))
            self.assertIn(begun["decision"], ("run", "retry"))
            state = intelligence.finish_run(
                begun["state"], event(), "failed",
                NOW + timedelta(minutes=attempt, seconds=30))["state"]
        final = intelligence.begin_run(state, value, event(),
                                       NOW + timedelta(minutes=10))
        self.assertEqual(final["decision"], "exhausted")
        self.assertEqual(len(final["state"]["runs"]), 3)

    def test_expired_reservation_is_recovered_as_a_bounded_retry(self):
        value = intelligence.validate_config(config())
        stale = {"runs": [{"event_key": intelligence.event_key(event()),
                           "outcome": "started",
                           "started_at": "2026-12-16T10:00:00Z",
                           "max_runtime_minutes": 30}]}
        recovered = intelligence.begin_run(stale, value, event(), NOW)
        self.assertEqual(recovered["decision"], "retry")
        self.assertEqual([run["outcome"] for run in recovered["state"]["runs"]],
                         ["started", "started"])

    def test_unsubscribed_event_does_not_reserve_a_run(self):
        value = intelligence.validate_config(config())
        started = intelligence.begin_run(
            {}, value, event(event="issues", action="closed"), NOW)
        self.assertEqual(started["decision"], "skip")
        self.assertEqual(started["state"]["runs"], [])

    def test_daily_budget_blocks_a_reservation(self):
        value = intelligence.validate_config(config())
        full = {"runs": [{"event_key": f"k{index}", "outcome": "no-op",
                          "finished_at": "2026-12-16T11:00:00Z"}
                         for index in range(4)]}
        blocked = intelligence.begin_run(full, value, event(), NOW)
        self.assertEqual(blocked["decision"], "budget")
        self.assertEqual(blocked["state"]["runs"], full["runs"])

    def test_malformed_state_fails_closed(self):
        for broken in ({"runs": "nope"},
                       {"unknown": 1},
                       {"runs": [{"event_key": "k", "outcome": "merged",
                                  "finished_at": "2026-12-16T11:00:00Z"}]},
                       {"runs": [{"event_key": "k", "outcome": "no-op"}]}):
            with self.assertRaises(ValueError):
                intelligence.validate_state(broken)

    def test_state_file_round_trips_across_invocations(self):
        value = intelligence.validate_config(config())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            first = intelligence.reserve_run(path, value, event(), NOW)
            self.assertEqual(first["decision"], "run")
            # A new invocation reads the persisted reservation, not memory.
            replay = intelligence.reserve_run(path, value, event(),
                                              NOW + timedelta(minutes=1))
            self.assertEqual(replay["decision"], "skip")
            self.assertEqual(len(replay["state"]["runs"]), 1)
            done = intelligence.complete_run(
                path, event(), "published", NOW + timedelta(minutes=5),
                published_issues=1)
            self.assertTrue(done["recorded"])
            self.assertEqual(
                intelligence.read_state(path)["runs"][0]["outcome"], "published")
            terminal = intelligence.reserve_run(path, value, event(),
                                                NOW + timedelta(minutes=6))
            self.assertEqual(terminal["decision"], "skip")

    def test_state_file_recovers_an_interrupted_reservation(self):
        value = intelligence.validate_config(config())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            intelligence.reserve_run(path, value, event(), NOW)
            # No finish: a later invocation sees the expired reservation and
            # retries inside the bounded attempt budget.
            recovered = intelligence.reserve_run(
                path, value, event(), NOW + timedelta(minutes=31))
            self.assertEqual(recovered["decision"], "retry")
            self.assertEqual([run["outcome"] for run in recovered["state"]["runs"]],
                             ["started", "started"])

    def test_state_file_rejects_corruption_and_keeps_last_good_document(self):
        value = intelligence.validate_config(config())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            intelligence.reserve_run(path, value, event(), NOW)
            good = path.read_text(encoding="utf-8")
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                intelligence.reserve_run(path, value, event(), NOW)
            path.write_text(good, encoding="utf-8")
            with self.assertRaises(ValueError):
                intelligence.write_state(
                    path, {"runs": [{"event_key": "k", "outcome": "merged"}]})
            self.assertEqual(path.read_text(encoding="utf-8"), good)



class PromptAndPlanContract(unittest.TestCase):
    def test_prompt_is_bound_to_the_pinned_revision(self):
        with tempfile.TemporaryDirectory() as root:
            prompt = Path(root) / ".central-ai/intelligence/prompt.md"
            prompt.parent.mkdir(parents=True)
            prompt.write_text("first", encoding="utf-8")
            value = intelligence.validate_config(config())
            first = intelligence.load_prompt(root, value)
            prompt.write_text("second", encoding="utf-8")
            second = intelligence.load_prompt(root, value)
            self.assertNotEqual(first["sha256"], second["sha256"])
            self.assertEqual(len(first["sha256"]), 64)

    def test_prompt_symlink_cannot_escape_the_project_directory(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / ".central-ai/intelligence"
            directory.mkdir(parents=True)
            secret = Path(root) / "secret.md"
            secret.write_text("secret", encoding="utf-8")
            (directory / "escape.md").symlink_to(secret)
            value = intelligence.validate_config(
                config(prompt=".central-ai/intelligence/escape.md"))
            with self.assertRaisesRegex(ValueError, "inside"):
                intelligence.load_prompt(root, value)

    def test_execution_plan_is_read_only_and_credential_free(self):
        value = intelligence.validate_config(
            config(capabilities=["shell", "browser"], network_domains=[]))
        plan = intelligence.execution_plan(
            value, event(), {}, NOW, "a" * 40, "b" * 64)
        self.assertTrue(plan["allowed"])
        self.assertEqual(plan["revision"], "a" * 40)
        self.assertEqual(plan["prompt_digest"], "b" * 64)
        self.assertEqual(plan["workspace"], "ephemeral")
        self.assertEqual(plan["repository_access"], "read-only")
        self.assertEqual(plan["publication_credentials"], [])
        self.assertEqual(plan["capabilities"], ["shell", "browser"])
        for denied in ("push-source", "create-pull-request", "apply-ai-task",
                       "dispatch-worker", "edit-claimed-issue", "merge"):
            self.assertIn(denied, plan["denied_operations"])
        self.assertNotIn("ai-task", plan["capabilities"])
        self.assertNotIn("labels", plan)

    def test_execution_plan_skips_an_unsubscribed_event(self):
        value = intelligence.validate_config(config())
        plan = intelligence.execution_plan(
            value, event(event="issues", action="closed"), {}, NOW,
            "a" * 40, "b" * 64)
        self.assertFalse(plan["allowed"])
        self.assertEqual(plan["decision"], "skip")
        self.assertEqual(plan["reason"], "event is not subscribed")

    def test_execution_plan_requires_a_pinned_revision_and_digest(self):
        value = intelligence.validate_config(config())
        for revision, digest in (("main", "b" * 64), ("A" * 40, "b" * 64),
                                 ("a" * 40, "short")):
            with self.assertRaises(ValueError):
                intelligence.execution_plan(value, event(), {}, NOW,
                                            revision, digest)

    def test_execution_plan_respects_run_state_and_budget(self):
        value = intelligence.validate_config(config())
        running = {"runs": [{"event_key": intelligence.event_key(event()),
                             "outcome": "started",
                             "started_at": "2026-12-16T11:50:00Z",
                             "max_runtime_minutes": 30}]}
        self.assertFalse(intelligence.execution_plan(
            value, event(), running, NOW, "a" * 40, "b" * 64)["allowed"])
        full = {"runs": [{"event_key": f"k{index}", "outcome": "no-op",
                          "finished_at": "2026-12-16T11:00:00Z"}
                         for index in range(4)]}
        plan = intelligence.execution_plan(
            value, event(), full, NOW, "a" * 40, "b" * 64)
        self.assertFalse(plan["allowed"])
        self.assertEqual(plan["decision"], "budget")

    def test_prompt_protection_accepts_directory_prefix_and_exact_patterns(self):
        value = intelligence.validate_config(config())
        for pattern in (".central-ai/intelligence/",
                        ".central-ai/intelligence/**",
                        ".central-ai/intelligence/prompt.md",
                        "/.central-ai/intelligence/ @owner"):
            evidence = intelligence.verify_prompt_protection(
                value, [pattern.split(" @")[0]])
            self.assertTrue(evidence["verified"])
            self.assertEqual(evidence["prompt"], value["prompt"])
            self.assertEqual(evidence["owner_approval"], "required")

    def test_prompt_protection_rejects_unrelated_or_empty_patterns(self):
        value = intelligence.validate_config(config())
        for patterns in ([".github/**"], ["docs/"], [".central-ai/other/"],
                         ["scripts/**"], []):
            with self.assertRaisesRegex(ValueError, "protection"):
                intelligence.verify_prompt_protection(value, patterns)

    def test_prompt_protection_declares_the_required_contract(self):
        value = intelligence.validate_config(config())
        contract = intelligence.prompt_protection(value)
        self.assertEqual(contract["directory"], ".central-ai/intelligence/")
        self.assertEqual(contract["required_patterns"],
                         [".central-ai/intelligence/**"])
        self.assertEqual(contract["revision"], "pinned approved revision only")

    def test_codeowners_patterns_come_from_the_pinned_revision(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / ".github/CODEOWNERS"
            path.parent.mkdir(parents=True)
            path.write_text(
                "# trust boundary\n"
                ".central-ai/intelligence/ @owner\n"
                "scripts/** @owner\n",
                encoding="utf-8")
            patterns = intelligence.codeowners_patterns(root)
            self.assertEqual(patterns,
                             [".central-ai/intelligence/", "scripts/**"])
            evidence = intelligence.verify_prompt_protection(
                intelligence.validate_config(config()), patterns)
            self.assertTrue(evidence["verified"])
            self.assertEqual(evidence["matched_patterns"],
                             [".central-ai/intelligence/"])

    def test_codeowners_patterns_fail_closed(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError, "CODEOWNERS"):
                intelligence.codeowners_patterns(root)
            path = Path(root) / "CODEOWNERS"
            path.write_text("# only a comment\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "CODEOWNERS"):
                intelligence.codeowners_patterns(root)



class HostedContractExtensions(unittest.TestCase):
    def test_discovery_validates_every_declaration_and_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / ".central-ai/intelligence"
            directory.mkdir(parents=True)
            (directory / "one.json").write_text(json.dumps(config()), encoding="utf-8")
            entries = intelligence.discover_configs(root)
            self.assertEqual([entry["project"] for entry in entries], ["rudiment"])
            self.assertEqual(entries[0]["path"], ".central-ai/intelligence/one.json")
            (directory / "two.json").write_text(json.dumps(config()), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                intelligence.discover_configs(root)

    def test_discovery_is_empty_without_a_declaration(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(intelligence.discover_configs(root), [])

    def test_state_issue_round_trips_and_fails_closed(self):
        state = {"schema": 1, "runs": [
            {"event_key": "k", "outcome": "no-op",
             "finished_at": "2026-12-16T11:00:00Z"}]}
        body = intelligence.render_state_issue("rudiment", state)
        self.assertEqual(intelligence.parse_state_issue(body, "rudiment"), state)
        for broken in ("", "no marker", body.splitlines()[0],
                       body.replace("rudiment", "other"),
                       body.rsplit("}", 1)[0] + "]"):
            with self.assertRaises(ValueError):
                intelligence.parse_state_issue(broken, "rudiment")

    def test_state_pruning_is_bounded(self):
        runs = [{"event_key": f"old{index}", "outcome": "no-op",
                 "finished_at": "2026-01-01T00:00:00Z"} for index in range(5)]
        runs += [{"event_key": f"new{index}", "outcome": "no-op",
                  "finished_at": "2026-12-16T11:00:00Z"} for index in range(5)]
        pruned = intelligence.prune_state({"schema": 1, "runs": runs}, NOW,
                                          retention_days=30, max_runs=3)
        self.assertLessEqual(len(pruned["runs"]), 3)
        self.assertNotIn("old0",
                         [run["event_key"] for run in pruned["runs"]])

    def test_state_pruning_keeps_live_and_converts_expired_reservations(self):
        runs = [
            {"event_key": "live", "outcome": "started",
             "started_at": "2026-12-16T11:50:00Z", "max_runtime_minutes": 30},
            {"event_key": "expired", "outcome": "started",
             "started_at": "2026-12-14T00:00:00Z", "max_runtime_minutes": 30},
        ]
        pruned = intelligence.prune_state({"schema": 1, "runs": runs}, NOW,
                                          retention_days=30, max_runs=10)
        by_key = {run["event_key"]: run for run in pruned["runs"]}
        self.assertEqual(by_key["live"]["outcome"], "started")
        self.assertEqual(by_key["expired"]["outcome"], "failed")
        self.assertEqual(by_key["expired"]["finished_at"],
                         "2026-12-14T00:30:00Z")

    def test_terminal_outcome_distinguishes_replay_from_in_flight(self):
        key = intelligence.event_key(event())
        self.assertIsNone(intelligence.terminal_outcome({}, key))
        running = {"runs": [{"event_key": key, "outcome": "started",
                             "started_at": "2026-12-16T11:50:00Z"}]}
        self.assertIsNone(intelligence.terminal_outcome(running, key))
        done = {"runs": [{"event_key": key, "outcome": "published",
                          "finished_at": "2026-12-16T11:55:00Z"}]}
        self.assertEqual(intelligence.terminal_outcome(done, key), "published")
        failed = {"runs": [{"event_key": key, "outcome": "failed",
                            "finished_at": "2026-12-16T11:55:00Z"}]}
        self.assertIsNone(intelligence.terminal_outcome(failed, key))

    def test_remaining_issue_budget_and_publication_bound(self):
        value = intelligence.validate_config(config())
        state = {"runs": [{"event_key": "k", "outcome": "published",
                           "published_issues": 1,
                           "finished_at": "2026-12-16T11:00:00Z"}]}
        self.assertEqual(
            intelligence.remaining_issue_budget(value, state, NOW), 1)
        report = intelligence.validate_assessment(
            value, assessment([proposal(), proposal(title="Second distinct proposal")]),
            event(), [], NOW)
        bounded = intelligence.bound_publication(report, 1)
        self.assertEqual(len(bounded["accepted"]), 1)
        self.assertEqual(len(bounded["denied"]), 1)
        self.assertEqual(bounded["outcome"], "published")
        exhausted = intelligence.bound_publication(report, 0)
        self.assertEqual(exhausted["accepted"], [])
        self.assertEqual(exhausted["outcome"], "budget")
        self.assertEqual(exhausted["next_action"], "none")


if __name__ == "__main__":
    unittest.main()
