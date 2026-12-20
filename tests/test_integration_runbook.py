"""The hosted drill runbook replaces the retired scenario catalogue."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "docs/integration-testing.md"
RETIRED_CATALOGUE = ROOT / "integration/scenarios.json"
RETIRED_VALIDATOR = ROOT / "scripts/check-integration-catalogue.py"
STALE_REFERENCE = re.compile(
    r"integration/scenarios|check-integration-catalogue|INT-[A-Z]+-[0-9]{3}|"
    r"hosted scenario IDs")


def scanned_sources():
    """Every text source where the retired catalogue could be reintroduced."""
    paths = list((ROOT / "docs").glob("*.md"))
    paths += list(ROOT.glob("*.md"))
    paths += list((ROOT / "scripts").rglob("*.py"))
    paths += list((ROOT / "scripts").rglob("*.sh"))
    paths += list((ROOT / ".github/workflows").glob("*.yml"))
    return sorted(set(paths))


class IntegrationRunbook(unittest.TestCase):
    def test_standing_catalogue_is_retired(self):
        self.assertFalse(RETIRED_CATALOGUE.exists())
        self.assertFalse(RETIRED_VALIDATOR.exists())

    def test_runbook_documents_the_on_demand_drill(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        for heading in ("## Before a drill", "## Re-pin to current Central main",
                        "## Run a drill", "## Clean up", "## Recording a drill",
                        "## Raise findings as Central issues"):
            self.assertIn(heading, text)
        self.assertIn("on-demand canary", text)
        self.assertIn("r0w4n/central-integration", text)
        self.assertIn("gh api repos/r0w4n/central-ai-workflow/commits/main", text)
        self.assertIn("job.workflow_sha", text)

    def test_runbook_does_not_present_coverage(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("There is no standing scenario catalogue", text)
        self.assertIn("not a coverage record", text)
        # A status table or machine-readable catalogue would recreate the ritual.
        self.assertNotIn('"status"', text)
        self.assertNotIn('"candidate"', text)
        self.assertNotIn('"scenarios"', text)
        self.assertNotIn("| passed |", text)
        for line in text.splitlines():
            self.assertFalse(line.strip().startswith("| Status"),
                             f"status table reintroduced: {line}")

    def test_no_source_cites_the_retired_catalogue(self):
        stale = []
        for path in scanned_sources():
            match = STALE_REFERENCE.search(path.read_text(encoding="utf-8"))
            if match:
                stale.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
        self.assertEqual(stale, [])


if __name__ == "__main__":
    unittest.main()
