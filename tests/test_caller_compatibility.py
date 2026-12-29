"""Static caller/interface compatibility for Central reusable workflows."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "caller_compatibility", ROOT / "scripts/check-caller-compatibility.py")
compat = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compat)


class CallerCompatibility(unittest.TestCase):
    def test_cli_returns_nonzero_on_an_incompatible_caller(self):
        """A checkout failure must be a process failure, not just a message."""
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text("""name: fixture
on: workflow_dispatch
permissions: {}
jobs:
  call:
    uses: r0w4n/central-ai-workflow/.github/workflows/bounded-review.yml@main
""")
            script = ROOT / "scripts/check-caller-compatibility.py"
            failed = subprocess.run([sys.executable, str(script), str(path)],
                                    capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("missing required input approved_base", failed.stderr)
            self.assertNotIn("Caller compatibility OK", failed.stdout)
            passing = Path(tmp) / "passing.yml"
            passing.write_text("""name: ok
on: workflow_dispatch
permissions: {}
jobs:
  ci:
    runs-on: ubuntu-latest
    steps:
      - run: echo consumer-owned
""")
            result = subprocess.run([sys.executable, str(script), str(passing)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_examples_match_reusable_interfaces(self):
        callers = sorted((ROOT / "examples").glob("*.yml"))
        self.assertTrue(callers)
        problems = [problem for caller in callers
                    for problem in compat.check(ROOT, caller)]
        self.assertEqual(problems, [])

    def test_missing_permission_input_and_secret_are_detected(self):
        caller = """name: fixture
on: workflow_dispatch
permissions: {}
jobs:
  call:
    uses: r0w4n/central-ai-workflow/.github/workflows/bounded-review.yml@main
    with:
      pr_number: '1'
    secrets:
      OPENCODE_GO_API_KEY: token
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(caller)
            text = "\n".join(compat.check(ROOT, path))
        for expected in ("missing required input automation_pr_author",
                         "missing required input approved_base",
                         "missing required input required_checks",
                         "missing required secret APP_ID",
                         "missing required secret APP_PRIVATE_KEY",
                         "permission contents: none < write",
                         "permission statuses: none < write"):
            self.assertIn(expected, text)

    def test_inline_and_wildcard_permissions(self):
        self.assertEqual(compat.permissions(["permissions: {}"], 0, 0), {})
        self.assertEqual(compat.permissions(["permissions: read-all"], 0, 0), {"*": "read"})
        self.assertEqual(compat.permissions(["permissions: {contents: read, issues: write}"], 0, 0),
                         {"contents": "read", "issues": "write"})
        self.assertEqual(compat.satisfied({"*": "write"}, {"contents": "read"}), [])
        self.assertEqual(compat.satisfied({"*": "read"}, {"contents": "write"}),
                         ["contents: read < write"])

    def test_output_references_and_central_refs(self):
        caller = """name: fixture
on: workflow_dispatch
permissions: {}
jobs:
  eligibility:
    permissions:
      contents: read
      checks: read
      actions: read
    uses: r0w4n/central-ai-workflow/.github/workflows/validation-eligibility.yml@main
    with:
      automation_pr_author: central-ai-publisher[bot]
  consume:
    needs: eligibility
    runs-on: ubuntu-latest
    steps:
      - run: echo ${{ needs.eligibility.outputs.run_validation }} ${{ needs.eligibility.outputs.reason }}
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(caller)
            self.assertEqual(compat.check(ROOT, path), [])
            path.write_text(caller.replace("outputs.run_validation", "outputs.run_validaton"))
            self.assertIn("undeclared central output run_validaton",
                          "\n".join(compat.check(ROOT, path)))
            path.write_text(caller.replace("@main", "@feature/stack"))
            self.assertIn("central ref must be protected main or a full commit SHA",
                          "\n".join(compat.check(ROOT, path)))
            path.write_text(caller.replace("      contents: read", "      contents: admin"))
            self.assertIn("permission contents: admin < read",
                          "\n".join(compat.check(ROOT, path)))


    def test_central_callers_match_local_interfaces(self):
        callers = sorted((ROOT / ".github/workflows").glob("*.yml"))
        self.assertTrue(callers)
        problems = [problem for caller in callers
                    for problem in compat.check(ROOT, caller)]
        self.assertEqual(problems, [])

    def test_local_reference_outside_central_workflows_is_ignored(self):
        caller = """name: fixture
on: workflow_dispatch
permissions: {}
jobs:
  call:
    uses: ./.github/workflows/bounded-review.yml
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".github/workflows/caller.yml"
            path.parent.mkdir(parents=True)
            path.write_text(caller)
            self.assertEqual(compat.check(ROOT, path), [])

    def test_nested_consumer_router_permission_gap_is_detected(self):
        # The Rudiment #492 shape: the consumer caller grants what the router
        # declares, but the router itself under-grants the workflow it calls.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "central"
            central = root / ".github/workflows"
            central.mkdir(parents=True)
            (central / "inner.yml").write_text("""on:
  workflow_call:
permissions: {}
jobs:
  work:
    permissions:
      issues: write
    runs-on: ubuntu-latest
    steps:
      - run: echo inner
""")
            consumer = Path(tmp) / "consumer/.github/workflows"
            consumer.mkdir(parents=True)
            router = consumer / "router.yml"
            router.write_text("""on:
  workflow_call:
permissions: {}
jobs:
  delegate:
    permissions:
      issues: read
    uses: r0w4n/central-ai-workflow/.github/workflows/inner.yml@main
""")
            caller = consumer / "caller.yml"
            caller.write_text("""name: caller
on: workflow_dispatch
permissions: {}
jobs:
  route:
    permissions:
      issues: write
    uses: ./.github/workflows/router.yml
""")
            problems = compat.check(root, caller)
            self.assertTrue(any("permission issues: read < write" in problem
                                for problem in problems), problems)
            router.write_text(router.read_text().replace("issues: read", "issues: write"))
            self.assertEqual(compat.check(root, caller), [])

    def test_local_reference_resolves_against_central_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github/workflows"
            workflows.mkdir(parents=True)
            target = workflows / "target.yml"
            target.write_text("""on:
  workflow_call:
    inputs:
      x:
        required: true
""")
            caller = workflows / "caller.yml"
            caller.write_text("""name: fixture
on: workflow_dispatch
permissions: {}
jobs:
  call:
    uses: ./.github/workflows/target.yml
    with:
      x: value
""")
            self.assertEqual(compat.check(root, caller), [])
            target.unlink()
            self.assertIn("unknown reusable workflow target.yml",
                          "\n".join(compat.check(root, caller)))

    def test_dispatch_payload_matches_the_scheduler_request(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(example)
            self.assertEqual(compat.check_dispatch(ROOT, path), [])
            # The drum-converter 422 shape: a sent field is not declared.
            path.write_text(example.replace(
                "      admission_comment_id: {description: Trusted admission comment ID "
                "from Central's backlog scheduler, type: string}\n", ""))
            problems = compat.check_dispatch(ROOT, path)
            self.assertTrue(any("admission_comment_id is not declared" in problem
                                for problem in problems), problems)
            # A declared field that the job does not forward is dropped input.
            path.write_text(example.replace(
                "      admission_comment_id: ${{ inputs.admission_comment_id || '' }}\n", ""))
            problems = compat.check_dispatch(ROOT, path)
            self.assertTrue(any("not forwarded" in problem for problem in problems), problems)
            # A required caller input the scheduler never sends would 422 too.
            path.write_text(example.replace(
                "      issue_number:\n", "      owner_only_field:\n"
                "        required: true\n        type: string\n      issue_number:\n", 1))
            problems = compat.check_dispatch(ROOT, path)
            self.assertTrue(any("required input owner_only_field" in problem
                                for problem in problems), problems)

    def test_dispatch_type_and_choice_values_are_validated(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            # A choice that does not include the sent literal is a real 422.
            path.write_text(example.replace(
                "        options: [implementation, revision, remediation]\n",
                "        options: [revision]\n", 1))
            problems = compat.check_dispatch(ROOT, path)
            self.assertTrue(any("not one of" in problem for problem in problems), problems)

    def test_required_input_with_a_default_is_not_rejected(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(example.replace(
                "      issue_number:\n",
                "      owner_field:\n        required: true\n        default: x\n"
                "        type: string\n      issue_number:\n", 1))
            self.assertEqual(compat.check_dispatch(ROOT, path), [])

    def test_quoted_options_are_compared_unquoted(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(example.replace(
                "        options: [implementation, revision, remediation]\n",
                "        options: ['implementation', 'revision', 'remediation']\n", 1))
            self.assertEqual(compat.check_dispatch(ROOT, path), [])

    def test_inline_declared_options_are_validated(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(example.replace(
                "      task_mode:\n        description: Implementation, PR revision, or CI-failure remediation\n",
                "      task_mode: {required: true, type: choice, options: [revision]}\n"
                "      removed_mode:\n        description: x\n", 1))
            problems = compat.check_dispatch(ROOT, path)
            self.assertTrue(any("not one of" in problem for problem in problems), problems)

    def test_inline_option_list_with_several_values(self):
        caller = """name: task
on:
  workflow_dispatch:
    inputs:
      task_mode: {required: true, type: choice, options: [revision, implementation]}
      issue_number: {type: string}
      dry_run: {type: string}
      admission_comment_id: {type: string}
permissions: {}
jobs:
  ai-task:
    permissions: {contents: write, issues: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with: {task_mode: a, issue_number: b, dry_run: c, admission_comment_id: d}
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(caller)
            # The valid sent value must not be rejected because only the first
            # option was parsed.
            self.assertEqual(compat.check_dispatch(ROOT, path), [])

    def test_number_type_is_validated(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(example.replace(
                "      dry_run:\n", "      dry_run: {type: number}\n      removed_dry:\n", 1))
            problems = compat.check_dispatch(ROOT, path)
            self.assertTrue(any("number input dry_run" in problem for problem in problems), problems)

    def test_inline_with_mapping_forwards_fields(self):
        caller = """name: task
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      dry_run: {type: string}
      admission_comment_id: {type: string}
permissions: {}
jobs:
  ai-task:
    permissions: {contents: write, issues: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with: {task_mode: a, issue_number: b, dry_run: c, admission_comment_id: d}
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "caller.yml"
            path.write_text(caller)
            self.assertEqual(compat.check_dispatch(ROOT, path), [])

    def test_driver_dispatch_payload_is_included(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts/central-maintenance").mkdir(parents=True)
            (root / "scripts/adversarial-review").mkdir(parents=True)
            (root / "scripts/central-maintenance/scheduler.py").write_text(
                'runner(["workflow", "run", task_workflow, "-f", "task_mode=x"], None)\n')
            (root / "scripts/adversarial-review/watchdog.py").write_text(
                'args = ["-X", "POST", "-f", "ref=main"]\n'
                'args += ["-f", f"inputs[admission_comment_id]={claim}"]\n'
                '# Record intent\n')
            fields = compat.scheduler_dispatch_fields(root)
            self.assertEqual([name for name, _ in fields],
                             ["task_mode", "admission_comment_id"])

    def test_unreadable_dispatch_source_is_loud_not_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts/central-maintenance").mkdir(parents=True)
            (root / "scripts/central-maintenance/scheduler.py").write_text(
                "# the dispatch call was refactored away\n")
            with self.assertRaisesRegex(ValueError, "dispatch call not found"):
                compat.scheduler_dispatch_fields(root)

    def test_multi_target_router_declaring_task_fields_is_validated(self):
        # Route filenames are consumer-specific: a caller that accepts the
        # scheduler fields is a dispatch target even if it reaches other
        # Central workflows too.
        caller = """name: router
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
permissions: {}
jobs:
  task:
    permissions: {contents: write, issues: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
  sync:
    permissions: {contents: read, pull-requests: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/sync-ready-prs.yml@main
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "router.yml"
            path.write_text(caller)
            problems = compat.check_dispatch(ROOT, path)
        self.assertTrue(any("admission_comment_id is not declared" in problem
                            for problem in problems), problems)

    def test_router_with_several_targets_is_not_dispatch_validated(self):
        # A remediation router also calls the task workflow, but it is not the
        # scheduler's dispatch target, so its own input contract is unrelated.
        self.assertEqual(compat.check_dispatch(ROOT, ROOT / "examples/ci-remediation.yml"), [])

    def test_recorded_consumer_snapshot_gaps_are_detected(self):
        """Sanitised real caller shapes, not synthetic permission fixtures."""
        snapshot = ROOT / "tests/fixtures/consumer-snapshot"
        observer = snapshot / "drum-converter/delivery-watchdog-observer.yml"
        problems = "\n".join(compat.check(ROOT, observer))
        self.assertIn("observe: permission pull-requests: none < read", problems)
        self.assertIn("observe: permission statuses: none < read", problems)
        for path in (snapshot / "drum-converter/delivery-watchdog-recovery.yml",
                     snapshot / "Rudiment/delivery-watchdog-recovery.yml"):
            with self.subTest(path=path.name, repo=path.parent.name):
                self.assertIn("recover: permission pull-requests: read < write",
                              "\n".join(compat.check(ROOT, path)))


class DispatchPayloadValidation(unittest.TestCase):
    """#623: validate scheduler/driver payloads against the installed caller."""

    def test_consumer_specific_route_filename_and_thin_caller(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        self.assertEqual(
            compat.check_dispatch_text(
                ROOT, example, "drum-converter/.github/workflows/custom-task.yml",
                task_workflow="custom-task.yml"), [])
        thin = """name: thin
on:
  workflow_dispatch:
    inputs:
      task_mode: {type: string}
      issue_number: {type: string}
      dry_run: {type: string}
      admission_comment_id: {type: string}
permissions: {}
jobs:
  task:
    permissions: {contents: write, issues: write}
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with: {task_mode: a, issue_number: b, dry_run: c, admission_comment_id: d}
"""
        self.assertEqual(compat.check_dispatch_text(
            ROOT, thin, "thin.yml", task_workflow="thin.yml"), [])

    def test_missing_claim_and_dropped_field_include_precise_delta(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        missing = example.replace(
            "      admission_comment_id: {description: Trusted admission comment ID "
            "from Central's backlog scheduler, type: string}\n", "")
        problems = compat.check_dispatch_text(ROOT, missing, "route.yml")
        text = "\n".join(problems)
        self.assertIn("admission_comment_id is not declared", text)
        self.assertIn("proposed caller delta: declare workflow_dispatch input "
                      "admission_comment_id", text)
        dropped = example.replace(
            "      admission_comment_id: ${{ inputs.admission_comment_id || '' }}\n", "")
        problems = compat.check_dispatch_text(ROOT, dropped, "route.yml")
        text = "\n".join(problems)
        self.assertIn("admission_comment_id is declared but not forwarded", text)
        self.assertIn("proposed caller delta: add admission_comment_id:", text)

    def test_revision_missing_trusted_handoff_is_flagged(self):
        example = (ROOT / "examples/generic-opencode-ai-task.yml").read_text()
        without = example.replace(
            "      continuation_handoff_id:\n"
            "        description: Trusted recovery episode comment ID authorising a continuation revision\n"
            "        required: false\n"
            "        default: ''\n"
            "        type: string\n", "").replace(
            "      continuation_handoff_id: ${{ inputs.continuation_handoff_id || '' }}\n", "")
        problems = compat.check_dispatch_text(ROOT, without, "revision-route.yml")
        self.assertTrue(any("continuation_handoff_id is not declared" in problem
                            for problem in problems), problems)

    def test_required_check_inventory_drift_is_reported(self):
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
      required_checks: '["review-policy", "extra-check"]'
    steps:
      - run: echo ok
"""
        problems = compat.check_dispatch_text(ROOT, caller, "drift.yml")
        self.assertTrue(any("required check inventory drift" in problem
                            for problem in problems), problems)
        malformed = caller.replace("'[\"review-policy\"]'",
                                   "'[\"review-policy\", \"\"]'")
        problems = compat.check_dispatch_text(ROOT, malformed, "drift.yml")
        self.assertTrue(any("required check inventory drift" in problem
                            for problem in problems), problems)

    def test_observer_permission_gap_and_nested_ceiling_stay_detected(self):
        snapshot = ROOT / "tests/fixtures/consumer-snapshot"
        observer = compat.check(
            ROOT, snapshot / "drum-converter/delivery-watchdog-observer.yml")
        self.assertTrue(any("pull-requests: none < read" in problem
                            for problem in observer), observer)
        self.assertTrue(any("statuses: none < read" in problem
                            for problem in observer), observer)


if __name__ == "__main__":
    unittest.main()
