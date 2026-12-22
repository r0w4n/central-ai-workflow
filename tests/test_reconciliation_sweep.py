"""Static invariants for the consolidated reconciliation sweep (#420).

These are deterministic contract tests, not hosted evidence. They reject a
second scheduled loop, a sweep that lost an obligation owner, a handler that
regained more authority than it needs, and documentation that drifts from the
workflow.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
SWEEP = WORKFLOWS / "central-ai-reconciliation.yml"
SWEEP_NAME = "Central AI reconciliation sweep"
# The six callers #420 consolidated. Keeping one of them back would restore a
# second scheduled loop.
CONSOLIDATED = (
    "central-ai-scheduler.yml",
    "central-ai-branch-sync.yml",
    "central-ai-liveness.yml",
    "central-ai-liveness-observer.yml",
    "central-ai-liveness-recovery.yml",
)
# Every handler that owns an obligation type or duty in the sweep.
HANDLERS = ("scheduler", "synchronize", "reconcile", "obligations", "recover", "observe")


def read(path):
    return Path(path).read_text(encoding="utf-8")


def job_block(text, name):
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == f"  {name}:")
    end = next((j for j in range(start + 1, len(lines))
                if re.match(r"^  [A-Za-z0-9_-]+:$", lines[j])), len(lines))
    return "\n".join(lines[start:end])


class SingleScheduledLoop(unittest.TestCase):
    def test_only_the_sweep_declares_a_schedule(self):
        scheduled = sorted(path.name for path in WORKFLOWS.glob("*.yml")
                           if re.search(r"^  schedule:\s*$", read(path), re.M))
        self.assertEqual(scheduled, [SWEEP.name])

    def test_the_six_former_callers_are_gone(self):
        for name in CONSOLIDATED:
            with self.subTest(name=name):
                self.assertFalse((WORKFLOWS / name).exists(),
                                 f"{name} still exists as a second loop")

    def test_the_sweep_is_the_documented_display_name(self):
        self.assertTrue(read(SWEEP).startswith(f"name: {SWEEP_NAME}\n"))
        # Workflow-run triggers elsewhere must resolve to an existing name.
        for caller in ("central-ai-policy.yml", "central-ai-maintenance-discovery.yml"):
            self.assertIn(SWEEP_NAME, read(WORKFLOWS / caller), caller)
        scheduler = read(ROOT / "scripts/central-maintenance/scheduler.py")
        self.assertIn(f'LIVENESS_WORKFLOW = "{SWEEP_NAME}"', scheduler)


class TriggerSurface(unittest.TestCase):
    def setUp(self):
        self.text = read(SWEEP)

    def test_native_events_cover_the_normal_case(self):
        for trigger in ("schedule:", "workflow_run:", "push:", "issues:",
                        "workflow_dispatch:", "workflow_call:"):
            self.assertIn(f"\n  {trigger}", self.text, trigger)
        self.assertIn("types: [completed]", self.text)
        self.assertIn("branches: [main]", self.text)

    def test_workflow_run_triggers_exist_as_display_names(self):
        names = {m[1].strip() for path in WORKFLOWS.glob("*.yml")
                 for m in re.finditer(r"^name:\s*(.+)$", read(path), re.M)}
        block = self.text.split("workflow_run:", 1)[1].split("\n  push:", 1)[0]
        listed = re.search(r"workflows:\s*\[(.*?)\]", block, re.S)[1]
        listed = [name.strip() for name in listed.split(",") if name.strip()]
        self.assertTrue(listed)
        for name in listed:
            self.assertIn(name, names)

    def test_cron_is_missed_event_recovery_only(self):
        self.assertEqual(len(re.findall(r"^  schedule:", self.text, re.M)), 1)
        self.assertIn("- cron: '17 * * * *'", self.text)
        self.assertIn("Missed-event recovery", self.text)

    def test_review_and_task_completion_wake_the_one_sweep(self):
        # Bounded-review chain completion (including a round-exhaustion handoff)
        # and task-worker completion wake recovery through the existing
        # workflow_run route, so a missing sweep is a bounded wait rather than a
        # silent absorption. There is no second scheduled loop or fanout.
        block = self.text.split("workflow_run:", 1)[1].split("\n  push:", 1)[0]
        self.assertIn("types: [completed]", block)
        listed = re.search(r"workflows:\s*\[(.*?)\]", block, re.S)[1]
        for name in ("Central AI task", "Central AI review"):
            self.assertIn(name, listed)
        self.assertEqual(len(re.findall(r"^  schedule:", self.text, re.M)), 1)


class ObligationOwners(unittest.TestCase):
    def setUp(self):
        self.text = read(SWEEP)

    def test_every_handler_owns_one_job(self):
        for handler in HANDLERS:
            with self.subTest(handler=handler):
                self.assertIn(f"\n  {handler}:\n", self.text)

    def test_each_handler_keeps_its_reusable_implementation(self):
        expected = {
            "synchronize": "./.github/workflows/sync-ready-prs.yml",
            "reconcile": "./.github/workflows/reconcile-review.yml",
            "obligations": "./.github/workflows/delivery-watchdog.yml",
            "recover": "./.github/workflows/delivery-watchdog-recovery.yml",
            "observe": "./.github/workflows/delivery-watchdog-observer.yml",
        }
        for handler, target in expected.items():
            with self.subTest(handler=handler):
                self.assertIn(f"    uses: {target}\n", job_block(self.text, handler))

    def test_obligation_view_is_read_only(self):
        block = job_block(self.text, "obligations")
        self.assertNotIn(": write", block)
        for scope in ("issues: read", "pull-requests: read", "actions: read"):
            self.assertIn(scope, block)
        # Both heartbeat roles resolve to the one sweep after consolidation.
        self.assertEqual(block.count("workflow: central-ai-reconciliation.yml"), 2)

    def test_recovery_stays_bounded_and_dispatchable(self):
        block = job_block(self.text, "recover")
        self.assertIn("    needs: obligations\n", block)
        self.assertIn("max_writes: ${{ fromJSON(inputs.max_writes || '3') }}", block)
        self.assertIn("implement=central-ai-task.yml,reconcile=central-ai-review.yml", block)
        # It runs after the view even when the view failed: an unknown is not
        # health, and recovery revalidates live state itself.
        self.assertIn("always()", block)

    def test_scheduler_keeps_its_trust_conditions(self):
        block = job_block(self.text, "scheduler")
        # The scheduler is the sole Central issue admission owner. Installing
        # the sweep must not require a second enablement flag.
        self.assertNotIn("CENTRAL_MAINTENANCE_ENABLED", block)
        self.assertIn("github.event_name != 'workflow_call'", block)
        self.assertIn("github.event_name != 'workflow_run'", block)
        self.assertIn("github.ref == format('refs/heads/{0}', github.event.repository.default_branch)", block)
        self.assertIn("startsWith(github.ref, 'refs/tags/known-good/')", block)
        self.assertIn("PINNED_SHA: ${{ vars.CENTRAL_KNOWN_GOOD_SHA }}", block)
        self.assertIn('[ "${GITHUB_SHA}" = "${PINNED_SHA}" ]', block)
        self.assertIn("ref: ${{ github.ref_name }}", block)
        self.assertIn("CENTRAL_MAX_CONCURRENT_ADMISSIONS: ${{ vars.CENTRAL_MAX_CONCURRENT_ADMISSIONS }}",
                      block)
        # The only handler allowed to run from a known-good tag.
        for other in ("obligations", "reconcile", "recover", "observe"):
            with self.subTest(handler=other):
                self.assertIn("startsWith(github.ref, 'refs/tags/known-good/')",
                              job_block(self.text, other))
        self.assertNotIn("startsWith(github.ref, 'refs/tags/known-good/')",
                         job_block(self.text, "synchronize"))

    def test_workflow_level_token_is_empty(self):
        self.assertIn("\npermissions: {}\n", self.text)


class ExceptionRegister(unittest.TestCase):
    def test_register_and_rule_are_documented(self):
        sweep_doc = read(ROOT / "docs" / "reconciliation-sweep.md")
        self.assertIn("## Exception register", sweep_doc)
        self.assertIn("| Loop | Obligation | Why no event | Why not the sweep | Review/expiry | Status |",
                      sweep_doc)
        for instruction in ("AGENTS.md", "README.md"):
            with self.subTest(instruction=instruction):
                text = read(ROOT / instruction)
                self.assertIn("exception-register entry", text)
                self.assertIn("docs/reconciliation-sweep.md", text)

    def test_inventory_maps_every_obligation_kind(self):
        sweep_doc = read(ROOT / "docs" / "reconciliation-sweep.md")
        for kind in ("command", "pr", "ci", "issue", "implementation", "arm"):
            with self.subTest(kind=kind):
                self.assertIn(f"`{kind}`", sweep_doc)
        # Every former loop is in the inventory exactly once.
        for name in CONSOLIDATED:
            with self.subTest(name=name):
                self.assertEqual(sweep_doc.count(f"`{name}`"), 1)


class KnownGoodCompatibility(unittest.TestCase):
    def test_recovery_dispatches_whichever_entry_point_the_pin_has(self):
        text = read(WORKFLOWS / "central-ai-recovery.yml")
        self.assertIn("ENTRYPOINT=central-ai-reconciliation.yml", text)
        self.assertIn("central-ai-scheduler.yml?ref=${REF_SHA}", text)
        self.assertIn('gh workflow run "${ENTRYPOINT}"', text)
        self.assertIn("--workflow \"${ENTRYPOINT}\"", text)


if __name__ == "__main__":
    unittest.main()
