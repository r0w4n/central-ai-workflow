"""The drill recipe library stays a procedure library, not a proof register."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECIPES = ROOT / "docs/integration-drill-recipes.md"
RUNBOOK = ROOT / "docs/integration-testing.md"
SPEC = importlib.util.spec_from_file_location(
    "integration_drills", ROOT / "scripts/integration-drills/drills.py")
drills = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(drills)

# Owner requirements that must remain reachable from a recipe. The value names
# the recipe that owns the requirement so a dropped row fails loudly.
REQUIRED_SOURCES = {
    460: "R1", 476: "R1", 514: "R1",
    482: "R2", 466: "R2", 497: "R2", 504: "R2",
    424: "R3",
    371: "R4", 243: "R4", 325: "R4", 517: "R4", 557: "R4", 559: "R4",
    558: "R4", 541: "R4",
    379: "R5", 251: "R5", 339: "R5",
    152: "R6",
    471: "R7",
    505: "R8",
    507: "R9",
    419: "R10", 319: "R10", 237: "R10",
    240: "R11",
    246: "R12",
    418: "R13",
}

RECIPE_HEADING = re.compile(r"^## (R[0-9]+) (.+)$", re.MULTILINE)
FIELD = re.compile(r"^- ([A-Z][^:\n]*):[ \t]*(.*(?:[ \t]*\n[ \t]+.*)*)",
                   re.MULTILINE)
REQUIRED_FIELDS = (
    "Sources",
    "Question",
    "Setup",
    "Expected transitions",
    "Pass",
    "Fail",
    "Skip or blocked",
    "Record",
    "Cleanup",
    "Deterministic coverage",
    "Safety and negative checks",
)
TEST_PATH = re.compile(r"`((?:tests|scripts)/[^`]+\.(?:py|sh))`")
CLAIMED_RESULT = re.compile(
    r"^\s*(?:Result|Disposition|Outcome)\s*:\s*(?:passed|failed|partial|blocked)\b",
    re.IGNORECASE | re.MULTILINE,
)


def text():
    return RECIPES.read_text(encoding="utf-8")


def recipes():
    """Return [(id, title, block)] split on the recipe headings."""
    matches = list(RECIPE_HEADING.finditer(text()))
    out = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text())
        out.append((match.group(1), match.group(2).strip(), text()[match.end():end]))
    return out


def fields(block):
    return {key.strip(): value.strip() for key, value in FIELD.findall(block)}


class DrillRecipes(unittest.TestCase):
    def test_recipes_are_registered_and_unique(self):
        rows = recipes()
        self.assertGreaterEqual(len(rows), 8)
        ids = [row[0] for row in rows]
        titles = [row[1] for row in rows]
        self.assertEqual(len(ids), len(set(ids)), ids)
        self.assertEqual(len(titles), len(set(titles)), titles)

    def test_every_recipe_has_the_required_fields(self):
        for recipe_id, _, block in recipes():
            parsed = fields(block)
            for field in REQUIRED_FIELDS:
                with self.subTest(recipe=recipe_id, field=field):
                    self.assertIn(field, parsed)
                    self.assertTrue(parsed[field], f"{recipe_id} has an empty {field}")

    def test_every_recipe_is_traceable_and_records_evidence(self):
        for recipe_id, _, block in recipes():
            parsed = fields(block)
            with self.subTest(recipe=recipe_id):
                self.assertRegex(parsed["Sources"], r"#[0-9]+")
                record = parsed["Record"].lower()
                for required in ("candidate sha", "head/base", "run", "disposition",
                                 "cleanup"):
                    self.assertIn(required, record)
                self.assertTrue(parsed["Safety and negative checks"])

    def source_issues(self, block):
        return {int(number) for number in
                re.findall(r"#([0-9]+)", fields(block)["Sources"])}

    def test_every_required_source_issue_maps_to_a_recipe(self):
        by_id = {recipe_id: block for recipe_id, _, block in recipes()}
        for issue, recipe_id in REQUIRED_SOURCES.items():
            with self.subTest(issue=issue, recipe=recipe_id):
                self.assertIn(recipe_id, by_id)
                self.assertIn(issue, self.source_issues(by_id[recipe_id]))

    def test_document_and_executable_registry_agree(self):
        documented = {recipe_id: (title, self.source_issues(block))
                      for recipe_id, title, block in recipes()}
        executable = {row.id: (row.title, set(row.sources))
                      for row in drills.SCENARIOS}
        self.assertEqual(set(documented), set(executable))
        for recipe_id, (title, sources) in executable.items():
            with self.subTest(recipe=recipe_id):
                self.assertEqual(documented[recipe_id][1], sources)
                self.assertEqual(documented[recipe_id][0].lower(), title.lower())

    def test_deterministic_coverage_paths_exist(self):
        for recipe_id, _, block in recipes():
            paths = TEST_PATH.findall(fields(block)["Deterministic coverage"])
            with self.subTest(recipe=recipe_id):
                self.assertTrue(paths, "no deterministic test path")
                for path in paths:
                    self.assertTrue((ROOT / path).is_file(), path)

    def test_recipes_do_not_claim_a_result(self):
        for recipe_id, _, block in recipes():
            with self.subTest(recipe=recipe_id):
                self.assertNotRegex(block, CLAIMED_RESULT)
                # A recipe cannot carry hosted evidence; that lives on the drill.
                self.assertNotIn("actions/runs", block)
                self.assertNotIn("github.com", block)

    def test_document_is_not_a_status_register(self):
        body = text()
        self.assertIn("not a coverage record", body)
        self.assertIn("no status column", body)
        self.assertNotIn('"status"', body)
        self.assertNotIn('"scenarios"', body)
        self.assertNotIn('"candidate"', body)
        self.assertNotIn("| Status", body)
        for line in body.splitlines():
            self.assertFalse(line.strip().startswith("| Status"),
                             f"status table reintroduced: {line}")

    def test_reconciliation_does_not_claim_results(self):
        body = text()
        self.assertIn("#561", body)
        self.assertIn("unverified, not passed", body)
        self.assertIn("No hosted result is claimed here", body)

    def test_runbook_links_the_recipes(self):
        self.assertIn("integration-drill-recipes.md",
                      RUNBOOK.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
