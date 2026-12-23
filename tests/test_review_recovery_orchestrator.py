"""Review reconciliation + bounded recovery orchestration (#522 slice 2).

The combined reusable replaces two installed consumer jobs (reconcile then
recover) with one call. These tests pin interface equivalence, the permission
ceiling/least-privilege split, input forwarding and both consumer migration
shapes without touching any live consumer repository.
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
SPEC = importlib.util.spec_from_file_location(
    "caller_compatibility", ROOT / "scripts/check-caller-compatibility.py")
compat = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compat)

ORCHESTRATOR = WORKFLOWS / "reconcile-and-recover.yml"
RECONCILE = WORKFLOWS / "reconcile-review.yml"
RECOVERY = WORKFLOWS / "delivery-watchdog-recovery.yml"
EXAMPLE = ROOT / "examples/reconcile-and-recover.yml"


def input_defaults(path):
    """Read workflow_call input defaults with the checker's indentation parser."""
    defaults = {}
    lines = path.read_text().splitlines()
    section, name = None, None
    for line in lines:
        if line.lstrip().startswith("#"):
            continue
        if compat.indent(line) == 2 and compat.content(line) == "workflow_call:":
            section = "call"
            continue
        if section is None:
            continue
        if compat.indent(line) == 0 and compat.content(line):
            break
        if compat.indent(line) == 4 and compat.content(line) in ("inputs:", "secrets:", "outputs:"):
            section = compat.content(line)[:-1]
            name = None
            continue
        if compat.indent(line) == 6 and section == "inputs" and compat.content(line).endswith(":"):
            name = compat.content(line)[:-1]
        elif (compat.indent(line) >= 8 and section == "inputs" and name
              and compat.content(line).startswith("default:")):
            defaults[name] = compat.scalar(
                compat.content(line).partition(":")[2].strip())
    return defaults


def jobs_by_name(path):
    lines = path.read_text().splitlines()
    jobs_index = next(i for i, line in enumerate(lines)
                      if compat.indent(line) == 0 and compat.content(line) == "jobs:")
    return {job["name"]: job for job in compat.job_blocks(lines, jobs_index)}


class ReconcileAndRecoverOrchestrator(unittest.TestCase):
    def test_effective_permissions_are_the_exact_union_of_the_two_nested_workflows(self):
        reconcile = compat.call_interface(RECONCILE)["permissions"]
        recovery = compat.call_interface(RECOVERY)["permissions"]
        expected = compat.merge(reconcile, recovery)
        self.assertEqual(
            expected,
            {
                "contents": "read",
                "pull-requests": "write",
                "issues": "write",
                "checks": "read",
                "statuses": "write",
                "actions": "write",
            },
        )
        actual = compat.call_interface(ORCHESTRATOR)["permissions"]
        self.assertEqual(actual, expected)

    def test_nested_jobs_keep_their_narrow_permissions(self):
        jobs = jobs_by_name(ORCHESTRATOR)
        self.assertEqual(
            compat.satisfied(jobs["reconcile"]["permissions"],
                             compat.call_interface(RECONCILE)["permissions"]),
            [],
        )
        self.assertEqual(
            compat.satisfied(jobs["recover"]["permissions"],
                             compat.call_interface(RECOVERY)["permissions"]),
            [],
        )
        # Reconcilers do not gain issue writes and recovery does not gain
        # status writes just because one outer caller job grants both.
        self.assertEqual(jobs["reconcile"]["permissions"].get("issues"), "read")
        self.assertNotIn("statuses", jobs["recover"]["permissions"])

    def test_all_nested_inputs_are_exposed_with_the_same_defaults(self):
        outer = compat.call_interface(ORCHESTRATOR)
        nested = {
            "reconcile": compat.call_interface(RECONCILE),
            "recover": compat.call_interface(RECOVERY),
        }
        expected_names = (set(nested["reconcile"]["inputs"])
                          | set(nested["recover"]["inputs"]))
        self.assertEqual(set(outer["inputs"]), expected_names)
        outer_defaults = input_defaults(ORCHESTRATOR)
        nested_defaults = {**input_defaults(RECONCILE), **input_defaults(RECOVERY)}
        for name in expected_names:
            if name in nested_defaults:
                self.assertEqual(outer_defaults.get(name), nested_defaults[name], name)
        for name, required in outer["inputs"].items():
            self.assertEqual(
                required,
                nested["reconcile"]["inputs"].get(name, False)
                or nested["recover"]["inputs"].get(name, False),
                name,
            )

    def test_each_nested_call_forwards_every_input(self):
        text = ORCHESTRATOR.read_text()
        for target in ("reconcile-review.yml", "delivery-watchdog-recovery.yml"):
            interface = compat.call_interface(WORKFLOWS / target)
            for name in interface["inputs"]:
                self.assertIn(f"      {name}: ${{{{ inputs.{name} }}}}", text, name)

    def test_recovery_still_runs_after_reconciliation_even_on_failure(self):
        lines = ORCHESTRATOR.read_text().splitlines()
        jobs_index = next(i for i, line in enumerate(lines)
                          if compat.indent(line) == 0 and compat.content(line) == "jobs:")
        jobs = {job["name"]: job for job in compat.job_blocks(lines, jobs_index)}
        self.assertEqual(jobs["reconcile"]["uses"], "./.github/workflows/reconcile-review.yml")
        self.assertEqual(jobs["recover"]["uses"],
                         "./.github/workflows/delivery-watchdog-recovery.yml")
        recover = ORCHESTRATOR.read_text().split("  recover:", 1)[1]
        self.assertIn("needs: reconcile", recover)
        self.assertIn("if: always()", recover)
        # Local calls run from the exact same commit as the pinned caller; a
        # consumer pin can never pair one nested workflow's old revision with
        # the other's new one.
        self.assertNotIn("r0w4n/central-ai-workflow/.github/workflows/",
                         ORCHESTRATOR.read_text())

    def test_app_secrets_forward_only_to_the_nested_reconcile_call(self):
        lines = ORCHESTRATOR.read_text().splitlines()
        jobs_index = next(i for i, line in enumerate(lines)
                          if compat.indent(line) == 0 and compat.content(line) == "jobs:")
        jobs = {job["name"]: job for job in compat.job_blocks(lines, jobs_index)}
        self.assertEqual(jobs["reconcile"]["secrets"], {"APP_ID", "APP_PRIVATE_KEY"})
        self.assertEqual(jobs["recover"]["secrets"], set())

    def test_example_retains_every_consumer_wakeup_and_narrowing_guard(self):
        text = EXAMPLE.read_text()
        for trigger in ("workflow_run:", "push:", "schedule:",
                        "workflow_dispatch:", "workflow_call:"):
            self.assertIn(trigger, text)
        self.assertIn("Close AI CI remediation for PR #", text)
        self.assertIn("uses: r0w4n/central-ai-workflow/.github/workflows/"
                      "reconcile-and-recover.yml@main", text)
        self.assertEqual(compat.check(ROOT, EXAMPLE), [])

    def test_both_consumer_migration_shapes_validate(self):
        rudiment = """name: Reconcile missing AI reviews
on:
  workflow_run:
    workflows: [Quality assurance, Performance regression checks, CodeQL static security analysis]
    types: [completed]
  push:
    branches: [main]
  schedule:
    - cron: '7 * * * *'
  workflow_dispatch:
  workflow_call:
    secrets:
      APP_ID:
        required: true
      APP_PRIVATE_KEY:
        required: true
permissions: {}
jobs:
  reconcile_and_recover:
    permissions:
      contents: read
      pull-requests: write
      issues: write
      actions: write
      checks: read
      statuses: write
    uses: r0w4n/central-ai-workflow/.github/workflows/reconcile-and-recover.yml@main
    with:
      automation_pr_author: central-ai-publisher[bot]
      approved_base: ${{ github.event.repository.default_branch }}
      required_checks: ${{ vars.AI_REQUIRED_CHECKS || '["quality"]' }}
      owner: r0w4n
      review_router: adversarial-review.yml
      sync_before_review: true
      handover_recovery: true
      publish_native_statuses: true
      publish_ai_policy_shadow: true
      watchdog_workflow: delivery-watchdog.yml
      reconciler_workflow: ai-review-reconciliation.yml
      max_writes: 3
      dispatch_workflow: 'implement=opencode-ai-task.yml,reconcile=adversarial-review.yml'
      driver_routes: 'remediate=opencode-ai-task.yml,revise=opencode-ai-task.yml'
    secrets:
      APP_ID: ${{ secrets.APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.APP_PRIVATE_KEY }}
"""
        drum_converter = """name: Reconcile missing AI reviews
on:
  workflow_run:
    workflows: [CI, OpenCode AI task]
    types: [completed]
  push:
    branches: [main]
  schedule:
    - cron: '7 * * * *'
  workflow_dispatch:
permissions: {}
jobs:
  reconcile_and_recover:
    if: >-
      github.event_name != 'workflow_run' ||
      github.event.workflow_run.name != 'OpenCode AI task' ||
      (github.event.workflow_run.event == 'workflow_dispatch' &&
       startsWith(github.event.workflow_run.display_title, 'Close AI CI remediation for PR #'))
    permissions:
      contents: read
      pull-requests: write
      issues: write
      actions: write
      checks: read
      statuses: write
    uses: r0w4n/central-ai-workflow/.github/workflows/reconcile-and-recover.yml@main
    with:
      automation_pr_author: central-ai-publisher[bot]
      approved_base: ${{ github.event.repository.default_branch }}
      required_checks: '["CI"]'
      owner: r0w4n
      review_router: adversarial-review.yml
      handover_recovery: true
      publish_native_statuses: true
      publish_ai_policy_shadow: true
      watchdog_workflow: delivery-watchdog.yml
      reconciler_workflow: reconcile-review.yml
      max_writes: 3
      dispatch_workflow: 'implement=opencode-ai-task.yml,reconcile=adversarial-review.yml'
      driver_routes: 'remediate=opencode-ai-task.yml,revise=opencode-ai-task.yml'
    secrets:
      APP_ID: ${{ secrets.APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.APP_PRIVATE_KEY }}
"""
        with tempfile.TemporaryDirectory() as tmp:
            for name, caller in (("rudiment.yml", rudiment),
                                 ("drum-converter.yml", drum_converter)):
                path = Path(tmp) / name
                path.write_text(caller)
                self.assertEqual(compat.check(ROOT, path), [], name)
            under_granted = Path(tmp) / "conservative-old-grants.yml"
            under_granted.write_text(drum_converter.replace("issues: write", "issues: read"))
            problems = "\n".join(compat.check(ROOT, under_granted))
            self.assertIn("permission issues: read < write", problems)


if __name__ == "__main__":
    unittest.main()
