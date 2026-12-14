"""The router may only dispatch inputs that the consumer task caller declares."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def router_inputs():
    text = (ROOT / "scripts/ci-remediation/router.sh").read_text(encoding="utf-8")
    match = re.search(r"inputs: \{([^}]*)\}", text)
    assert match, "router dispatch payload not found"
    return {row.split(":", 1)[0].strip() for row in match[1].split(",") if ":" in row}


def declared_inputs(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "workflow_dispatch:")
    inputs = next(i for i in range(start, len(lines)) if lines[i].strip() == "inputs:")
    keys = set()
    for line in lines[inputs + 1:]:
        if re.match(r"^\S", line):
            break
        match = re.match(r"^      ([A-Za-z0-9_-]+):", line)
        if match:
            keys.add(match[1])
    return keys


class DispatchContract(unittest.TestCase):
    def test_examples_declare_every_router_dispatch_input(self):
        sent = router_inputs()
        # The regression that motivated this contract.
        self.assertIn("remediation_run_id", sent)
        for path in sorted((ROOT / "examples").glob("*opencode-ai-task.yml")):
            with self.subTest(example=path.name):
                self.assertEqual(sent - declared_inputs(path), set())

    def test_dispatch_contract_is_documented(self):
        guide = (ROOT / "docs/onboarding.md").read_text(encoding="utf-8")
        self.assertIn("remediation_run_id", guide)


if __name__ == "__main__":
    unittest.main()
