import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "eligibility", ROOT / "scripts/validation-eligibility/decide.py")
eligibility = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eligibility)
# Unit tests must never sleep; only the two wait tests enable a positive bound.
eligibility.PRIMARY_WAIT_SECONDS = 0

MARKER = "<!-- central-ai-implementation-pending -->"
HEAD = "a" * 40
BASE = "b" * 40
NAMES = ["Code quality", "Browser QA", "fast"]
REQUIRED = json.dumps(NAMES)


def base(**overrides):
    env = {
        "EVENT_NAME": "pull_request",
        "EVENT_ACTION": "opened",
        "PR_STATE": "open",
        "PR_DRAFT": "true",
        "PR_AUTHOR": "central-ai-publisher[bot]",
        "PR_HEAD_REPOSITORY": "r0w4n/example",
        "PR_HEAD_REF": "ai/issue-42",
        "PR_HEAD_SHA": HEAD,
        "PR_BASE_SHA": BASE,
        "PR_BASE_REF": "main",
        "PR_NUMBER": "42",
        "EVENT_SENDER": "central-ai-publisher[bot]",
        "PR_CHANGED_FILES": "0",
        "PR_BODY": f"<!-- central-ai-generated-pr -->\n{MARKER}\n",
        "REPOSITORY": "r0w4n/example",
        "RUN_ID": "99",
        "AUTOMATION_PR_AUTHOR": "central-ai-publisher[bot]",
        "REQUIRED_CHECKS": "",
    }
    env.update(overrides)
    return env


def row(name, conclusion="success", status="completed", run="1", head=HEAD, id=None, job="1"):
    entry = {"name": name, "status": status, "conclusion": conclusion,
             "head_sha": head, "app": {"slug": "github-actions"},
             "check_suite": {"id": int(run)},
             "details_url": f"https://github.com/r0w4n/example/actions/runs/{run}/job/{job}"}
    if id is not None:
        entry["id"] = id
    return entry


def marker(run="1", event="synchronize", base_sha=BASE, pr="42", **kwargs):
    return row(f"validation-eligibility / eligibility evidence v1 pr={pr} "
               f"base={base_sha} event={event}", run=run, **kwargs)


def valid_rows():
    return [marker()] + [row(n) for n in NAMES]


def pending_rows():
    return [marker()] + [row(n, status="in_progress", conclusion=None) for n in NAMES]


def promotion(**overrides):
    env = base(EVENT_ACTION="ready_for_review", PR_DRAFT="false",
               PR_CHANGED_FILES="4", REQUIRED_CHECKS=REQUIRED)
    env.update(overrides)
    return env


def decide_promotion(env, rows, fetch_base=lambda env: BASE):
    return eligibility.decide(env, fetch=lambda sha: rows, fetch_base=fetch_base)


class EligibilityDecisionTests(unittest.TestCase):
    def run_validation(self, **overrides):
        run, _ = eligibility.decide(base(**overrides), fetch=lambda sha: [])
        return run

    def test_verified_empty_early_draft_is_deferred(self):
        for action in ("opened", "reopened"):
            self.assertFalse(self.run_validation(EVENT_ACTION=action), action)

    def test_completed_push_is_never_deferred(self):
        # Central pushes completed work before clearing the pending marker.
        self.assertTrue(self.run_validation(EVENT_ACTION="synchronize"))
        self.assertTrue(self.run_validation(EVENT_ACTION="synchronize", PR_CHANGED_FILES="3"))

    def test_non_empty_or_missing_metadata_runs_validation(self):
        for overrides in (
                {"PR_CHANGED_FILES": "1"},
                {"PR_CHANGED_FILES": "00"},
                {"PR_CHANGED_FILES": ""},
                {"PR_CHANGED_FILES": "unknown"},
                {"PR_DRAFT": "false"},
                {"PR_DRAFT": ""},
                {"PR_STATE": "closed"},
                {"PR_AUTHOR": "r0w4n"},
                {"PR_AUTHOR": ""},
                {"AUTOMATION_PR_AUTHOR": ""},
                {"PR_HEAD_REPOSITORY": "someone/fork"},
                {"PR_HEAD_REF": "feature/plain"},
                {"PR_HEAD_REF": "ai/checkpoint/issue-42"},
                {"PR_BODY": "<!-- central-ai-generated-pr -->\n"},
                {"PR_BODY": ""},
                {"PR_HEAD_REF": ""},
                {"PR_HEAD_REPOSITORY": ""}):
            self.assertTrue(self.run_validation(**overrides), overrides)

    def test_other_events_and_actions_run_validation(self):
        for overrides in (
                {"EVENT_NAME": "workflow_dispatch", "EVENT_ACTION": ""},
                {"EVENT_NAME": "schedule", "EVENT_ACTION": ""},
                {"EVENT_NAME": "push", "EVENT_ACTION": ""},
                {"EVENT_NAME": "workflow_run", "EVENT_ACTION": "completed"},
                {"EVENT_ACTION": "closed"},
                {"EVENT_ACTION": "edited"},
                {"EVENT_ACTION": ""}):
            self.assertTrue(self.run_validation(**overrides), overrides)

    def test_promotion_of_an_empty_head_is_blocked(self):
        for changed in ("0",):
            run, reason = eligibility.decide(
                base(EVENT_ACTION="ready_for_review", PR_DRAFT="false",
                     PR_CHANGED_FILES=changed, REQUIRED_CHECKS=REQUIRED), fetch=lambda sha: [])
            self.assertEqual(run, "blocked")
            self.assertIn("empty implementation", reason)

    def test_promotion_reuses_only_proven_exact_head_base_evidence(self):
        env = promotion()
        run, reason = decide_promotion(env, valid_rows())
        self.assertFalse(run)
        self.assertIn("already validated", reason)
        for rows in (
                [marker()] + [row(n) for n in NAMES[:2]],
                valid_rows() + [row("fast", "skipped")],
                valid_rows() + [row("Browser QA", "failure")],
                valid_rows() + [row("fast", status="in_progress", conclusion=None)],
                [row(n) for n in NAMES],
                [marker(base_sha="c"*40)] + [row(n) for n in NAMES],
                [marker(pr="43")] + [row(n) for n in NAMES],
                [marker(event="opened")] + [row(n) for n in NAMES],
                [marker(event="ready_for_review")] + [row(n) for n in NAMES],
                [marker()] + [row(n, head="c"*40) for n in NAMES],
                [marker()] + [{**row(n), "app": {"slug": "other"}} for n in NAMES],
                [marker()] + [{**row(n), "check_suite": {"id": 2}} for n in NAMES]):
            self.assertIs(decide_promotion(env, rows)[0], True, rows)

    def test_primary_marker_must_itself_be_successful(self):
        for conclusion in ("failure", "cancelled", "skipped", "neutral"):
            rows = [marker(conclusion=conclusion)] + [row(n) for n in NAMES]
            self.assertIs(decide_promotion(promotion(), rows)[0], True, rows)
        rows = [marker(status="in_progress", conclusion=None)] + [row(n) for n in NAMES]
        self.assertIs(decide_promotion(promotion(), rows)[0], True)

    def test_cross_workflow_topology_and_conservative_global_policy(self):
        # Each workflow has its own native suite and eligibility marker.
        rows = [marker(run=str(i)) for i in range(1, 4)]
        rows += [row(name, run=str(i)) for i, name in enumerate(NAMES, 1)]
        self.assertFalse(decide_promotion(promotion(), rows)[0])
        # Even a green unmarked duplicate prevents reuse of the snapshot.
        for extra in (row("fast", run="8"), row("fast", run="8", conclusion="failure")):
            self.assertIs(decide_promotion(promotion(), rows + [extra])[0], True)
        # A missing or failed sibling's check causes all callers to run.
        self.assertIs(decide_promotion(promotion(), rows[:-1])[0], True)
        self.assertIs(decide_promotion(promotion(), rows[:-1] +
                                       [row("fast", run="3", conclusion="failure")])[0], True)

    def test_parallel_promotion_reuses_only_primary_evidence(self):
        env = promotion(RUN_ID="777")
        siblings = [
            marker(run="778", event="ready_for_review",
                   status="in_progress", conclusion=None),
            row("fast", run="778", status="queued", conclusion=None),
            marker(run="779", event="ready_for_review"),
            row("Browser QA", run="779"),
            row("Code quality", run="777", status="in_progress", conclusion=None),
        ]
        self.assertFalse(decide_promotion(env, valid_rows() + siblings)[0])
        self.assertIs(decide_promotion(env, siblings)[0], True)
        for bad in (
                row("fast", run="778", conclusion="failure"),
                row("fast", run="778", conclusion="cancelled"),
                row("fast", run="778", conclusion="skipped"),
                row("fast", run="780", status="in_progress", conclusion=None),
                marker(run="778", event="ready_for_review", base_sha="c"*40),
                marker(run="778", event="synchronize")):
            self.assertIs(decide_promotion(env, valid_rows() + siblings + [bad])[0],
                          True, bad)

    def test_rerun_attempts_resolve_to_the_authoritative_terminal_attempt(self):
        env = promotion()
        base = [marker()] + [row(n) for n in NAMES if n != "Browser QA"]
        attempts = {"21": 1, "22": 2, "23": 3, "24": 4}
        # Two and three attempts of one job, then a green retry, in arbitrary
        # API order. Only the terminal attempt is authoritative.
        rows = [dict(row("Browser QA", "failure", job="21"), id=21),
                dict(row("Browser QA", "failure", job="22"), id=22),
                dict(row("Browser QA", "failure", job="23"), id=23),
                dict(row("Browser QA", job="24"), id=24)]
        with patch.object(eligibility, "job_attempt",
                          side_effect=lambda job: attempts.get(str(job), 0)):
            for order in (rows, list(reversed(rows))):
                self.assertIs(decide_promotion(env, base + order)[0], False, order)
            # A distinct unresolved failure in another primary run still blocks.
            distinct = dict(row("fast", "failure", run="9"), id=1)
            self.assertIs(decide_promotion(env, base + rows + [distinct])[0], True)
            # A newer failure after a success also blocks.
            newer = dict(row("Browser QA", "failure", job="25"), id=99)
            attempts["25"] = 4
            self.assertIs(decide_promotion(env, base + rows + [newer])[0], True)

    def test_same_named_distinct_jobs_are_not_collapsed_as_attempts(self):
        env = promotion()
        attempts = {"10": 1, "11": 1}
        rows = ([marker()] + [row(n) for n in NAMES if n != "fast"]
                + [dict(row("fast", "failure", job="10"), id=10),
                   dict(row("fast", job="11"), id=11)])
        with patch.object(eligibility, "job_attempt",
                          side_effect=lambda job: attempts.get(str(job), 0)):
            # Two distinct jobs in the same attempt: the red one still blocks.
            self.assertIs(decide_promotion(env, rows)[0], True)
            # A genuine retry in a later attempt supersedes the earlier failure.
            attempts["11"] = 2
            self.assertIs(decide_promotion(env, rows)[0], False)

    def test_unprovable_attempt_lineage_never_picks_a_row(self):
        env = promotion()
        rows = valid_rows() + [row("fast", "failure"), row("fast", id=4)]
        with patch.object(eligibility, "job_attempt", return_value=0):
            self.assertIs(decide_promotion(env, rows)[0], True)

    def test_job_attempt_is_read_once_and_fails_closed(self):
        eligibility._JOB_ATTEMPTS.clear()
        self.addCleanup(eligibility._JOB_ATTEMPTS.clear)
        with patch.dict(os.environ, {"REPOSITORY": "r0w4n/example"}), \
                patch.object(eligibility.subprocess, "check_output",
                             return_value='{"run_attempt": 2}') as call:
            self.assertEqual(eligibility.job_attempt(55), 2)
            self.assertEqual(eligibility.job_attempt(55), 2)
        # Cached: one subprocess for the same job.
        self.assertEqual(call.call_count, 1)
        self.assertIn("actions/jobs/55", call.call_args.args[0][2])
        eligibility._JOB_ATTEMPTS.clear()
        with patch.dict(os.environ, {"REPOSITORY": "r0w4n/example"}), \
                patch.object(eligibility.subprocess, "check_output",
                             side_effect=eligibility.subprocess.CalledProcessError(1, ["gh"])):
            # An unreadable attempt is unknown lineage, never an optimistic value.
            self.assertEqual(eligibility.job_attempt(56), 0)

    def test_a_later_attempt_cannot_conceal_a_distinct_unresolved_job(self):
        env = promotion()
        base = [marker()] + [row(n) for n in NAMES if n != "fast"]
        attempts = {"10": 1, "11": 1, "12": 2}

        def run(rows):
            with patch.object(eligibility, "job_attempt",
                              side_effect=lambda job: attempts.get(str(job), 0)):
                return decide_promotion(env, rows)[0]

        # Two distinct same-named jobs fail in attempt 1; only one succeeds in
        # attempt 2. The other is still unresolved, so validation is retained.
        rows = base + [dict(row("fast", "failure", job="10"), id=10),
                       dict(row("fast", "failure", job="11"), id=11),
                       dict(row("fast", job="12"), id=12)]
        self.assertIs(run(rows), True)
        # One remains pending while another gets a successful later attempt.
        rows = base + [dict(row("fast", status="in_progress", conclusion=None, job="10"), id=10),
                       dict(row("fast", "failure", job="11"), id=11),
                       dict(row("fast", job="12"), id=12)]
        self.assertIs(run(rows), True)

    def test_unknown_attempt_lineage_is_ineligible_for_reuse(self):
        env = promotion()
        base = [marker()] + [row(n) for n in NAMES if n != "fast"]
        rows = base + [dict(row("fast", job="10"), id=10),
                       dict(row("fast", job="11"), id=11)]
        with patch.object(eligibility, "job_attempt", return_value=0):
            self.assertIs(decide_promotion(env, rows)[0], True)
        # A single attempt needs no lineage and stays reusable.
        with patch.object(eligibility, "job_attempt", return_value=0):
            self.assertIs(decide_promotion(env, valid_rows())[0], False)

    def test_promotion_revalidates_the_base_during_the_evidence_read(self):
        calls = iter([BASE, "c" * 40])
        run, reason = decide_promotion(promotion(), valid_rows(),
                                       fetch_base=lambda env: next(calls))
        self.assertIs(run, True)
        self.assertIn("base changed", reason)

    def test_promotion_reuse_is_author_agnostic(self):
        # Issue #217: any PR author may reuse proven exact-head/base primary
        # validation; the empty-draft deferral remains automation-only.
        for author in ("r0w4n", "central-ai-publisher[bot]"):
            run, reason = decide_promotion(
                promotion(PR_AUTHOR=author, EVENT_SENDER=author), valid_rows())
            self.assertIs(run, False, (author, reason))
        self.assertIn("exact head and base already validated", reason)

    def test_promotion_waits_for_inflight_primary_validation_then_reuses(self):
        responses = iter([pending_rows(), valid_rows()])
        with patch.object(eligibility, "PRIMARY_WAIT_SECONDS", 120), \
                patch.object(eligibility.time, "sleep") as sleep, \
                patch.object(eligibility.time, "monotonic", side_effect=[0, 1]):
            run, reason = eligibility.decide(
                promotion(), fetch=lambda sha: next(responses),
                fetch_base=lambda env: BASE)
        self.assertIs(run, False, reason)
        sleep.assert_called_once_with(eligibility.PRIMARY_POLL_SECONDS)

    def test_promotion_does_not_wait_forever_for_primary_validation(self):
        with patch.object(eligibility, "PRIMARY_WAIT_SECONDS", 120), \
                patch.object(eligibility.time, "sleep") as sleep, \
                patch.object(eligibility.time, "monotonic", side_effect=[0, 1000]):
            run, reason = eligibility.decide(
                promotion(), fetch=lambda sha: pending_rows(),
                fetch_base=lambda env: BASE)
        self.assertIs(run, True, reason)
        sleep.assert_not_called()

    def test_promotion_defaults_to_running_when_evidence_is_unavailable(self):
        for overrides in (
                {"REQUIRED_CHECKS": ""}, {"REQUIRED_CHECKS": "not-json"},
                {"REQUIRED_CHECKS": '["a", "a"]'}, {"PR_HEAD_SHA": ""},
                {"PR_BASE_SHA": ""}, {"PR_BASE_REF": ""}, {"PR_NUMBER": ""},
                {"PR_HEAD_REPOSITORY": "someone/fork"}, {"PR_DRAFT": "true"},
                {"PR_STATE": "closed"}, {"PR_STATE": ""},
                {"PR_HEAD_REF": "feature/plain"}, {"PR_HEAD_REF": "ai/issue-x"},
                {"PR_HEAD_REF": "ai/checkpoint/issue-42"}, {"PR_HEAD_REF": ""},
                {"PR_CHANGED_FILES": ""}):
            self.assertIs(decide_promotion(promotion(**overrides), valid_rows())[0],
                          True, overrides)
        self.assertIs(decide_promotion(promotion(), valid_rows(),
                                      fetch_base=lambda env: "c"*40)[0], True)
        bases = iter([BASE, "c"*40])
        self.assertIs(decide_promotion(promotion(), valid_rows(),
                                      fetch_base=lambda env: next(bases))[0], True)

        def broken(sha):
            raise OSError("HTTP 403")

        run, reason = eligibility.decide(promotion(), fetch=broken,
                                         fetch_base=lambda env: BASE)
        self.assertTrue(run)
        self.assertIn("could not be read", reason)
        self.assertTrue(decide_promotion(promotion(), valid_rows(), fetch_base=broken)[0])

    def test_reason_is_specific_and_never_empty(self):
        cases = (
            (base(), "verified empty early implementation draft"),
            (base(EVENT_ACTION="synchronize"), "synchronize events are always validated"),
            (base(PR_CHANGED_FILES="2"), "changed-file count is missing, unknown, or non-zero"),
            (base(PR_AUTHOR="r0w4n"), "pull request is not authored by the automation identity"),
            (base(PR_DRAFT="false"), "pull request is not a draft"),
            (base(EVENT_NAME="schedule", EVENT_ACTION=""), "not a pull request event"),
        )
        for env, expected in cases:
            run, reason = eligibility.decide(env, fetch=lambda sha: [])
            self.assertTrue(reason)
            self.assertEqual(reason, expected, env)
            self.assertIn(run, (True, False, "blocked"))

    def test_main_writes_outputs_and_survives_missing_output_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            output.touch()
            with patch.dict(os.environ, base(), clear=True), \
                    patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(eligibility.main(), 0)
            self.assertEqual(output.read_text().splitlines(),
                             ["run_validation=false",
                              "reason=verified empty early implementation draft"])
        buffer = io.StringIO()
        with patch.dict(os.environ, base(PR_CHANGED_FILES="4"), clear=True), \
                patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), redirect_stdout(buffer):
            self.assertEqual(eligibility.main(), 0)
        self.assertIn("run_validation=true", buffer.getvalue())
        self.assertIn("Running validation", buffer.getvalue())

    def test_workflow_is_wiring_only_and_cannot_suppress_on_api_failure(self):
        text = (ROOT / ".github/workflows/validation-eligibility.yml").read_text()
        # Policy lives in the tested script, not in an inline expression.
        self.assertIn("scripts/validation-eligibility/decide.py", text)
        self.assertNotIn("DEFER", text)
        self.assertNotIn("run_validation=false' >>", text)
        # The gate is metadata-only plus the exact-head check-run read.
        self.assertIn("permissions: {}\njobs:", text)
        self.assertIn("      contents: read\n      # Reading the exact-head check runs proves promotion evidence.\n      checks: read\n", text)
        for forbidden in ("actions: write", "pull-requests: write", "issues: write",
                          "workflow_dispatch"):
            self.assertNotIn(forbidden, text)
        # Every metadata value the policy reads is passed from the event.
        for name in ("EVENT_NAME", "EVENT_ACTION", "PR_STATE", "PR_DRAFT", "PR_AUTHOR",
                     "PR_HEAD_REPOSITORY", "PR_HEAD_REF", "PR_HEAD_SHA", "PR_CHANGED_FILES",
                     "PR_BODY", "REPOSITORY", "RUN_ID", "AUTOMATION_PR_AUTHOR", "REQUIRED_CHECKS",
                     "PR_BASE_SHA", "PR_BASE_REF", "PR_NUMBER", "EVENT_SENDER"):
            self.assertIn(f"          {name}:", text, name)
        # The checked-out policy must match the immutable workflow revision.
        self.assertIn('test "$(git -C automation rev-parse HEAD)" = "${{ job.workflow_sha }}"', text)

    def test_workflow_marker_name_is_parsed_by_the_policy(self):
        # The workflow renders the marker; the policy parses it. Keep the two in
        # contract so a template edit cannot silently disable every reuse.
        text = (ROOT / ".github/workflows/validation-eligibility.yml").read_text()
        template = next(line.strip() for line in text.splitlines()
                        if line.strip().startswith("name: eligibility evidence v1"))
        rendered = (template.removeprefix("name: ")
                    .replace("${{ github.event.pull_request.number }}", "42")
                    .replace("${{ github.event.pull_request.base.sha }}", BASE)
                    .replace("${{ github.event.action }}", "synchronize"))
        match = eligibility.MARKER.search("Consumer validation eligibility / " + rendered)
        self.assertIsNotNone(match, rendered)
        self.assertEqual(match.groups(), ("42", BASE, "synchronize"))

    def test_integration_consumer_wiring_exercises_the_documented_contract(self):
        fixture = (ROOT / "examples/integration-consumer/.github/workflows/quality.yml").read_text()
        self.assertIn("types: [opened, synchronize, reopened, ready_for_review]", fixture)
        self.assertIn("      contents: read\n      checks: read\n", fixture)
        self.assertIn("required_checks: '", fixture)
        self.assertIn("if: always()", fixture)
        self.assertIn("needs.validation-eligibility.result != 'success'", fixture)
        self.assertIn("needs.validation-eligibility.outputs.run_validation == 'blocked'", fixture)
        self.assertIn("needs.validation-eligibility.outputs.run_validation == 'true'", fixture)
        # The required job must not be gated by a bare job-level condition that
        # would silently skip it.
        self.assertNotIn("    if: needs.validation-eligibility.outputs.run_validation == 'true'\n    runs-on", fixture)


if __name__ == "__main__":
    unittest.main()
