"""Review reconciliation + bounded recovery orchestration (#522 slice 2).

The combined reusable replaces two installed consumer jobs (reconcile then
recover) with one call. These tests pin interface equivalence, the permission
ceiling/least-privilege split, per-job input forwarding, the Central-owned
close-run guard and both consumer migration shapes without touching any live
consumer repository.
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
EXPECTED_UNION = {
    "contents": "read",
    "pull-requests": "write",
    "issues": "write",
    "checks": "read",
    "statuses": "write",
    "actions": "write",
}


def input_specs(path):
    """Parse workflow_call input names, types, required flags and defaults."""
    specs = {}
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
        if compat.indent(line) == 4 and compat.content(line) in (
                "inputs:", "secrets:", "outputs:"):
            section = compat.content(line)[:-1]
            name = None
            continue
        if compat.indent(line) == 6 and section == "inputs" and compat.content(line).endswith(":"):
            name = compat.content(line)[:-1]
            specs[name] = {"type": None, "required": False, "default": None}
        elif compat.indent(line) >= 8 and section == "inputs" and name:
            key, _, value = compat.content(line).partition(":")
            key = key.strip()
            if key == "type":
                specs[name]["type"] = compat.scalar(value.split("#", 1)[0])
            elif key == "required":
                specs[name]["required"] = compat.scalar(value) == "true"
            elif key == "default":
                specs[name]["default"] = compat.scalar(value.split(" #", 1)[0])
    return specs


def job_text(path, target):
    """Return the raw block for one job, preserving multi-line if/with blocks."""
    lines = path.read_text().splitlines()
    start = None
    for i, line in enumerate(lines):
        if (compat.indent(line) == 2 and compat.content(line) == target + ":"
                and not line.lstrip().startswith("#")):
            start = i
            break
    if start is None:
        raise AssertionError(f"job {target} not found in {path}")
    block = []
    for line in lines[start + 1:]:
        if compat.indent(line) == 2 and compat.content(line) and not line.lstrip().startswith("#"):
            break
        block.append(line)
    return "\n".join(block)


def mapping_after(block, key):
    """Parse an indentation mapping below a job-level key (for `with:`)."""
    lines = block.splitlines()
    result = {}
    for i, line in enumerate(lines):
        if compat.indent(line) == 4 and compat.content(line) == key + ":":
            for child in lines[i + 1:]:
                if not child.strip() or child.lstrip().startswith("#"):
                    continue
                if compat.indent(child) <= 4:
                    break
                name, _, value = compat.content(child).partition(":")
                result[name.strip()] = compat.scalar(value)
            return result
    return None


def if_expression(block):
    """Return the job-level if expression, joining a YAML folded block."""
    lines = block.splitlines()
    for i, line in enumerate(lines):
        if compat.indent(line) == 4 and compat.content(line).startswith("if:"):
            value = compat.content(line).partition(":")[2].strip()
            if value in (">-", ">-", ">", "|", "|-"):
                parts = []
                for child in lines[i + 1:]:
                    if not child.strip():
                        continue
                    if compat.indent(child) <= 4:
                        break
                    if not child.lstrip().startswith("#"):
                        parts.append(compat.content(child))
                return " ".join(parts)
            return value
    return None


def job_permissions(block):
    lines = block.splitlines()
    for i, line in enumerate(lines):
        if compat.indent(line) == 4 and compat.content(line) == "permissions:":
            return compat.permissions(lines, i, 4)
    return None


class ReconcileAndRecoverOrchestrator(unittest.TestCase):
    def test_effective_permissions_are_the_exact_union_of_the_two_nested_workflows(self):
        reconcile = compat.call_interface(RECONCILE)["permissions"]
        recovery = compat.call_interface(RECOVERY)["permissions"]
        self.assertEqual(compat.merge(reconcile, recovery), EXPECTED_UNION)
        self.assertEqual(compat.call_interface(ORCHESTRATOR)["permissions"], EXPECTED_UNION)

    def test_nested_jobs_keep_their_narrow_permissions(self):
        jobs = {job["name"]: job for job in compat.job_blocks(
            ORCHESTRATOR.read_text().splitlines(),
            next(i for i, line in enumerate(ORCHESTRATOR.read_text().splitlines())
                 if compat.indent(line) == 0 and compat.content(line) == "jobs:"))}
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

    def test_input_interface_matches_both_nested_workflows(self):
        outer = input_specs(ORCHESTRATOR)
        reconcile = input_specs(RECONCILE)
        recovery = input_specs(RECOVERY)
        expected = {**reconcile, **recovery}
        self.assertEqual(set(outer), set(expected))
        for name, spec in expected.items():
            for field in ("type", "required", "default"):
                self.assertEqual(outer[name][field], spec[field], f"{name}:{field}")

    def test_each_nested_call_forwards_exactly_its_interface(self):
        for job, target in (("reconcile", RECONCILE), ("recover", RECOVERY)):
            forwarded = mapping_after(job_text(ORCHESTRATOR, job), "with")
            self.assertIsNotNone(forwarded, job)
            expected = compat.call_interface(target)["inputs"]
            self.assertEqual(set(forwarded), set(expected), job)
            for name in expected:
                self.assertEqual(forwarded[name], "${{ inputs.%s }}" % name, f"{job}:{name}")

    def test_app_secrets_forward_only_to_the_nested_reconcile_call(self):
        reconcile_secrets = mapping_after(job_text(ORCHESTRATOR, "reconcile"), "secrets")
        recover_secrets = mapping_after(job_text(ORCHESTRATOR, "recover"), "secrets")
        self.assertEqual(reconcile_secrets, {
            "APP_ID": "${{ secrets.APP_ID }}",
            "APP_PRIVATE_KEY": "${{ secrets.APP_PRIVATE_KEY }}",
        })
        self.assertIsNone(recover_secrets)

    def test_reconcile_guard_is_central_and_recovery_always_runs(self):
        guard = if_expression(job_text(ORCHESTRATOR, "reconcile"))
        self.assertIn("github.event_name != 'workflow_run'", guard)
        self.assertIn("github.event.workflow_run.name != 'OpenCode AI task'", guard)
        self.assertIn("github.event.workflow_run.event == 'workflow_dispatch'", guard)
        self.assertIn(
            "startsWith(github.event.workflow_run.display_title, "
            "'Close AI CI remediation for PR #')", guard)
        # The guard is false for an ordinary OpenCode AI task completion, so the
        # reconcile job is skipped. Recovery has no guard and keeps GitHub's
        # always() dependency semantics, so it still runs for those wakeups.
        recover = job_text(ORCHESTRATOR, "recover")
        self.assertIn("needs: reconcile", recover)
        self.assertEqual(if_expression(recover), "always()")
        self.assertNotIn("workflow_run", recover)
        self.assertNotIn("OpenCode AI task", recover)
        # The outer caller must keep this job unconditional so the Central
        # guard skips only reconciliation, never the recovery wakeup.
        self.assertIsNone(if_expression(job_text(EXAMPLE, "reconcile_and_recover")))

    def test_nested_calls_are_local_same_commit_references(self):
        reconcile = job_text(ORCHESTRATOR, "reconcile")
        recover = job_text(ORCHESTRATOR, "recover")
        self.assertIn("uses: ./.github/workflows/reconcile-review.yml", reconcile)
        self.assertIn("uses: ./.github/workflows/delivery-watchdog-recovery.yml", recover)
        # Local calls run from the exact same commit as the pinned caller; a
        # consumer pin can never pair one nested workflow's old revision with
        # the other's new one.
        self.assertNotIn("r0w4n/central-ai-workflow/.github/workflows/",
                         ORCHESTRATOR.read_text())

    def test_example_retains_every_consumer_wakeup_and_exact_union(self):
        text = EXAMPLE.read_text()
        for trigger in ("workflow_run:", "push:", "schedule:",
                        "workflow_dispatch:", "workflow_call:"):
            self.assertIn(trigger, text)
        self.assertIn("workflows: [CI, OpenCode AI task]", text)
        self.assertEqual(
            job_permissions(job_text(EXAMPLE, "reconcile_and_recover")),
            EXPECTED_UNION,
        )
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
                self.assertEqual(
                    job_permissions(job_text(path, "reconcile_and_recover")),
                    EXPECTED_UNION,
                    name,
                )
                self.assertIsNone(if_expression(job_text(path, "reconcile_and_recover")), name)
            under_granted = Path(tmp) / "conservative-old-grants.yml"
            under_granted.write_text(drum_converter.replace("issues: write", "issues: read"))
            problems = "\n".join(compat.check(ROOT, under_granted))
            self.assertIn("permission issues: read < write", problems)


if __name__ == "__main__":
    unittest.main()
