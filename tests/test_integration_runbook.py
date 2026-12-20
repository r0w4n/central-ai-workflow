"""The hosted drill runbook replaces the retired scenario catalogue."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "docs/integration-testing.md"
RETIRED_CATALOGUE = ROOT / "integration/scenarios.json"
RETIRED_VALIDATOR = ROOT / "scripts/check-integration-catalogue.py"
STALE_REFERENCE = re.compile(r"integration/scenarios\.json|INT-[A-Z]+-[0-9]{3}")


def central_docs():
    return sorted((ROOT / "docs").glob("*.md")) + [ROOT / "README.md", ROOT / "TESTING.md"]


class IntegrationRunbook(unittest.TestCase):
    def test_standing_catalogue_is_retired(self):
        self.assertFalse(RETIRED_CATALOGUE.exists())
        self.assertFalse(RETIRED_VALIDATOR.exists())

    def test_runbook_documents_the_on_demand_drill(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        for heading in ("## Re-pin to current Central main", "## Run a drill",
                        "## Raise findings as Central issues"):
            self.assertIn(heading, text)
        self.assertIn("on-demand canary", text)
        self.assertIn("r0w4n/central-integration", text)
        self.assertIn("gh api repos/r0w4n/central-ai-workflow/commits/main", text)

    def test_runbook_does_not_present_coverage(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("There is no standing scenario catalogue", text)
        self.assertIn("not a coverage record", text)
        # A status table or machine-readable catalogue would recreate the ritual.
        self.assertNotIn('"status"', text)
        self.assertNotIn("| passed |", text)

    def test_central_docs_do_not_cite_the_retired_catalogue(self):
        stale = []
        for path in central_docs():
            match = STALE_REFERENCE.search(path.read_text(encoding="utf-8"))
            if match:
                stale.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
        self.assertEqual(stale, [])


if __name__ == "__main__":
    unittest.main()
