import importlib.util
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


observe = load("observe_events", "scripts/opencode-ai-task/observe-events.py")
compare = load("compare_delivery", "scripts/compare-ai-delivery.py")


def event(kind, part):
    return json.dumps({"type": kind, "sessionID": "session", "part": part})


class ObserverTests(unittest.TestCase):
    def test_complete_events_deduplicate_and_keep_buckets_separate(self):
        o = observe.Observer("implementation", 1, "openai/example#high")
        o.accept(event("step_start", {"id": "s"}))
        t = event("tool_use", {"id": "t", "tool": "bash", "state": {
            "status": "completed", "input": {"command": "rg secret-query file"},
            "output": "private-output", "metadata": {"exit": 2}}})
        o.accept(t)
        o.accept(t)
        finish = event("step_finish", {"id": "f", "reason": "stop", "cost": 0.01,
            "tokens": {"input": 100, "output": 20, "reasoning": 5,
                       "cache": {"read": 80, "write": 0}, "total": 120}})
        o.accept(finish)
        o.accept(finish)
        r = o.result()
        self.assertTrue(r["stream_complete"])
        self.assertEqual(r["observed_tokens"]["input"], 100)
        self.assertEqual(r["observed_tokens"]["cache_read"], 80)
        self.assertEqual(r["observed_tokens"]["total"], 120)
        self.assertEqual(r["reported_cost_usd"], 0.01)
        self.assertEqual(r["model_invocations"], 1)
        self.assertEqual(r["tool_calls"], {"bash": 1})
        self.assertEqual(r["shell_heuristics"]["search_like"], 1)
        self.assertEqual(r["shell_heuristics"]["nonzero"], 1)
        self.assertNotIn("secret-query", json.dumps(r))
        self.assertNotIn("private-output", json.dumps(r))

    def test_missing_is_not_zero_and_partial_stays_partial(self):
        o = observe.Observer("review", 2)
        o.accept(event("step_start", {"id": "s1"}))
        o.accept(event("step_finish", {"id": "f1", "reason": "tool-calls",
            "tokens": {"input": 0, "output": 4, "cache": {"read": -1}}}))
        o.accept(event("step_start", {"id": "s2"}))
        o.accept("partial invalid")
        r = o.result()
        self.assertFalse(r["stream_complete"])
        self.assertEqual(r["invalid_events"], 1)
        self.assertEqual(r["observed_tokens"]["input"], 0)
        self.assertIsNone(r["observed_tokens"]["cache_read"])
        self.assertIsNone(r["reported_cost_usd"])
        self.assertEqual(r["model_invocations"], 2)
        summary = compare.aggregate([r], [])
        self.assertFalse(summary["all"]["observed_tokens"]["input"]["complete"])
        self.assertEqual(summary["all"]["observed_tokens"]["input"]["observed_sum"], 0)
        self.assertIsNone(summary["all"]["observed_tokens"]["cache_read"]["observed_sum"])

    def test_wrong_types_unknown_events_and_untrusted_tool_names(self):
        o = observe.Observer("revision", 1, "not a model")
        o.accept(event("tool_use", {"id": "a", "tool": "unknown secret",
            "state": {"status": "error"}}))
        o.accept(event("step_finish", {"id": "b", "reason": "stop",
            "cost": True, "tokens": {"input": True, "output": 1.5}}))
        r = o.result()
        self.assertEqual(r["tool_errors"], {"other": 1})
        self.assertIsNone(r["model"])
        self.assertIsNone(r["observed_tokens"]["input"])
        self.assertIsNone(r["reported_cost_usd"])


class ReportTests(unittest.TestCase):
    def test_validation_budget_and_lifecycle_metrics(self):
        budget = 'CENTRAL_VALIDATION_BUDGET {"schema":1,"mode":"revision","reserve_seconds":600,"focused_command_seconds":73,"attempt_elapsed_seconds":1450}'
        self.assertEqual(compare.parse_budgets(budget)[0]["focused_command_seconds"], 73)
        self.assertEqual(compare.parse_budgets('agent: ' + budget), [])
        bot = {"login": "github-actions[bot]", "type": "Bot"}
        comments = [{"user": bot, "body": "<!-- central-ai-merge-deferred head=" + "a" * 40 +
                     " base=" + "b" * 40 + " reason=checks -->\nDeferred"},
                    {"user": bot, "body": "<!-- central-ai-revision comment=8 status=completed run=12 -->"}]
        events = compare.delivery_events(comments)
        self.assertEqual(events["merge_deferral_reasons"], ["checks"])
        self.assertEqual(events["revision_attempts"], 1)

    def test_parse_only_exact_numeric_markers(self):
        log = "\n".join([
            '2026-01-01T00:00:00Z CENTRAL_AGENT_METRICS {"schema":1,"mode":"review"}',
            'agent: CENTRAL_AGENT_METRICS {"schema":1,"mode":"fake"}',
            'CENTRAL_AGENT_METRICS malformed',
            'CENTRAL_GRAPHIFY_METRICS {"schema":1,"enabled":true,"started":2}',
            'CENTRAL_GRAPHIFY_PROMPT available=false',
        ])
        a, g, p = compare.parse_metrics(log)
        self.assertEqual(len(a), 1)
        self.assertEqual(g[0]["started"], 2)
        self.assertEqual(p, [False])

    def test_review_verdict_belongs_to_exact_head(self):
        head = "a" * 40
        bot = {"login": "github-actions[bot]", "type": "Bot"}
        comments = [
            {"user": bot, "created_at": "2026-01-01T00:00:00Z",
             "body": "<!-- central-ai-review run=123 -->\n### Independent AI review: passed\n"
                     "Reviewed commit: " + head + "\nP2 example\nMET: requirement"},
            {"user": bot, "created_at": "2026-01-02T00:00:00Z",
             "body": "<!-- central-ai-review run=124 -->\n### Independent AI review: incomplete\n"
                     "Reviewed commit: " + "b" * 40},
            {"user": {"login": "human", "type": "User"},
             "body": "<!-- central-ai-review run=999 -->\n### Independent AI review: passed"},
        ]
        r = compare.review_history(comments, head)
        self.assertEqual(r["latest_exact_head"]["verdict"], "passed")
        self.assertEqual(r["latest_exact_head"]["findings"]["P2"], 1)
        self.assertEqual(compare.linked_runs("example/repo", comments), {123, 124})
        self.assertEqual(len(r["reviews"]), 2)

    def test_review_attempt_validity_by_model(self):
        log = "\n".join([
            "2026-01-01T00:00:00Z CENTRAL_REVIEW_ATTEMPT schema=1 attempt=1 "
            "model=opencode-go/subq-savant-1.4-free repair=false outcome=invalid",
            "CENTRAL_REVIEW_ATTEMPT schema=1 attempt=2 "
            "model=opencode-go/subq-savant-1.4-free repair=true outcome=valid",
            "agent: CENTRAL_REVIEW_ATTEMPT schema=1 attempt=1 model=bad model repair=false outcome=valid",
            "CENTRAL_REVIEW_ATTEMPT schema=1 attempt=3 model=x repair=true outcome=valid",
        ])
        rows = compare.parse_review_attempts(log)
        self.assertEqual(len(rows), 3)
        summary = compare.review_validity(rows, [
            {"mode": "review", "attempt": 1, "model": "opencode-go/subq-savant-1.4-free",
             "stream_seconds": 10.0},
            {"mode": "review", "attempt": 2, "model": "opencode-go/subq-savant-1.4-free",
             "stream_seconds": 20.0},
            {"mode": "implementation", "attempt": 1, "model": "opencode-go/subq-savant-1.4-free",
             "stream_seconds": 99.0}])
        row = summary["opencode-go/subq-savant-1.4-free"]
        self.assertEqual((row["attempts"], row["valid"], row["repair_attempts"], row["repair_valid"]),
                         (2, 1, 1, 1))
        self.assertEqual(row["calls_per_valid_result"], 2.0)
        self.assertEqual(row["observed_seconds"], 30.0)
        self.assertEqual(row["denominator"], 2)
        self.assertTrue(row["small_sample"])
        self.assertIsNotNone(row["confidence_95"])
        self.assertEqual(row["undated_attempts"], 1)
        self.assertEqual(len(row["trend"]), 1)

    def test_wilson_interval_is_bounded(self):
        self.assertIsNone(compare.wilson(0, 0))
        self.assertEqual(compare.wilson(0, 10)[0], 0.0)
        self.assertEqual(compare.wilson(10, 10)[1], 1.0)
        low, high = compare.wilson(5, 10)
        self.assertLessEqual(low, high)
        self.assertTrue(0 <= low <= 1 and 0 <= high <= 1)

    def test_review_attempt_trend_is_chronological_when_dated(self):
        log = "\n".join([
            "2026-01-01T00:00:02Z CENTRAL_REVIEW_ATTEMPT schema=1 attempt=1 "
            "model=m repair=false outcome=invalid",
            "2026-01-01T00:00:01Z CENTRAL_REVIEW_ATTEMPT schema=1 attempt=2 "
            "model=m repair=true outcome=valid",
            "CENTRAL_REVIEW_ATTEMPT schema=1 attempt=3 model=m repair=true outcome=valid",
        ])
        rows = compare.parse_review_attempts(log)
        group = compare.review_validity(rows, [])["m"]
        self.assertEqual([row["attempt"] for row in group["trend"]], [2, 1])
        self.assertEqual(group["undated_attempts"], 1)

    def test_missing_jobs_prevent_claiming_complete_totals(self):
        o = observe.Observer("implementation", 1)
        o.accept(event("step_start", {"id": "a"}))
        o.accept(event("step_finish", {"id": "b", "reason": "stop", "cost": 0,
            "tokens": {"input": 5}}))
        r = compare.aggregate([o.result()], [{"job": 2}])["all"]
        self.assertEqual(r["observed_tokens"]["input"]["observed_sum"], 5)
        self.assertFalse(r["observed_tokens"]["input"]["complete"])
        self.assertFalse(r["reported_cost_complete"])


if __name__ == "__main__":
    unittest.main()
