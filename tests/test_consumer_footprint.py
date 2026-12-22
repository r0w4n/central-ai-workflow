"""Consumer-footprint inventory: thin callers versus resident routing."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "consumer_footprint", ROOT / "scripts/consumer-config/footprint.py")
footprint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(footprint)

THIN = """name: AI task
on:
  issues:
    types: [labeled]
permissions: {}
jobs:
  ai-task:
    permissions:
      contents: write
      issues: write
    uses: r0w4n/central-ai-workflow/.github/workflows/opencode-ai-task.yml@main
    with:
      issue_number: '1'
"""

ROUTER = """name: local router
on:
  workflow_call:
permissions: {}
jobs:
  delegate:
    permissions:
      issues: read
    uses: ./.github/workflows/central-caller.yml
"""

CI = """name: CI
on:
  pull_request:
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: echo test
"""

PINNED = THIN.replace("@main", "@" + "a" * 40)


class ConsumerFootprint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return path

    def test_thin_caller_inventory(self):
        row = footprint.inventory(self.write("task.yml", THIN))
        self.assertEqual(row["classification"], "thin caller")
        self.assertEqual(row["events"], ["issues"])
        self.assertEqual(row["central_calls"],
                         [{"job": "ai-task", "workflow": "opencode-ai-task.yml", "ref": "main"}])
        self.assertEqual(row["permissions"], {"contents": "write", "issues": "write"})
        self.assertEqual(row["findings"], [])

    def test_local_router_is_movable_and_consumer_ci_is_unavoidable(self):
        # The local target is what decides movability: a router that itself
        # delegates to Central can move; a consumer application workflow cannot.
        self.write("central-caller.yml", THIN)
        router = footprint.inventory(self.write("router.yml", ROUTER))
        self.assertEqual(router["classification"], "local router")
        self.assertTrue(any(finding.startswith("movable:") for finding in router["findings"]))
        ci = footprint.inventory(self.write("ci.yml", CI))
        self.assertEqual(ci["classification"], "consumer-owned CI")
        self.assertEqual(ci["central_calls"], [])
        self.assertEqual(ci["permissions"], {"contents": "read"})

    def test_mixed_caller_reports_consumer_ci(self):
        mixed = THIN.replace("jobs:\n", "jobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo build\n")
        row = footprint.inventory(self.write("mixed.yml", mixed))
        self.assertEqual(row["classification"], "mixed: caller plus consumer CI")
        self.assertTrue(any(finding.startswith("unavoidable:") for finding in row["findings"]))

    def test_version_drift_and_invalid_reference_are_reported(self):
        first = self.write("a.yml", THIN)
        second = self.write("b.yml", PINNED)
        rows = [footprint.inventory(first), footprint.inventory(second)]
        self.assertTrue(any("version drift" in finding
                            for finding in footprint.cross_findings(rows)))
        bad = footprint.inventory(self.write("c.yml", THIN.replace("@main", "@feature")))
        self.assertTrue(any("invalid Central reference" in finding
                            for finding in bad["findings"]))

    def test_cli_json_central_only_and_movable_failure(self):
        self.write("task.yml", THIN)
        self.write("ci.yml", CI)
        self.write("central-caller.yml", THIN)
        self.write("router.yml", ROUTER)
        command = [sys.executable, str(ROOT / "scripts/consumer-config/footprint.py"),
                   "--json", "--central-only", str(self.dir)]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual({Path(row["path"]).name for row in rows}, {"task.yml", "central-caller.yml"})
        self.assertTrue(all(row["central_calls"] for row in rows))
        command.append("--fail-on-movable")
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        command.remove("--central-only")
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
