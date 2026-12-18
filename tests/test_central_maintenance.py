"""Static invariants for Central's self-hosted maintenance callers (#237).

These are deterministic policy tests. They do not prove a hosted lifecycle;
they reject configurations that would let candidate code become the trusted
orchestration revision, enable unattended merge before validation, or drift
from the repository's required check names.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
CALLERS = sorted(WORKFLOWS.glob("central-ai-*.yml"))
AUTOMATION_AUTHOR = "central-ai-publisher[bot]"
# Must equal the ruleset's required check contexts on main.
REQUIRED_CHECKS = ["review-policy", "OpenCode AI task security regression tests"]
EXPECTED_CALLERS = {
    "central-ai-task.yml",
    "central-ai-review.yml",
    "central-ai-reconciliation.yml",
    "central-ai-ci-remediation.yml",
}
# Callers that delegate to a Central reusable workflow. The consolidated sweep
# also runs Central's own selection and admission scripts inline.
REUSABLE_CALLERS = EXPECTED_CALLERS


def read(path):
    return Path(path).read_text()


def workflow_name(text):
    match = re.search(r"^name:\s*(.+)$", text, re.M)
    return match[1].strip() if match else None


def declared(text, key):
    values = re.findall(rf"^\s+{re.escape(key)}:\s*(.+)$", text, re.M)
    return [value.strip().strip("'\"") for value in values]


def triggers(text):
    names = set()
    inside = False
    for line in text.splitlines():
        if re.match(r"^on:\s*$", line):
            inside = True
            continue
        if inside and line and not line.startswith(" "):
            break
        if inside:
            match = re.match(r"^  ([a-z_]+):", line)
            if match:
                names.add(match[1])
    return names


def workflow_run_names(text):
    names = []
    for value in declared(text, "workflows"):
        if value.startswith("[") and value.endswith("]"):
            names.extend(item.strip().strip("'\"")
                         for item in value[1:-1].split(",") if item.strip())
    return names


def required_checks(text):
    for value in re.findall(r"^\s+required_checks:\s*'(.*)'\s*$", text, re.M):
        return json.loads(value)
    return None


class CentralSelfMaintenanceCallers(unittest.TestCase):
    def test_the_expected_caller_set_exists(self):
        self.assertTrue(EXPECTED_CALLERS <= {path.name for path in CALLERS})

    def test_callers_never_trigger_on_candidate_pull_request_events(self):
        # A pull_request trigger resolves the reusable workflow and its code
        # from the candidate ref instead of trusted main.
        for caller in CALLERS:
            with self.subTest(caller=caller.name):
                text = read(caller)
                found = triggers(text)
                self.assertTrue(found)
                self.assertNotIn("pull_request", found)
                if caller.name == "central-ai-policy.yml":
                    # Owner decision in #471: the policy publisher wakes on
                    # pull_request_target. That event runs the default branch's
                    # workflow file with a write token, and this caller has no
                    # step, no checkout and no contents write, so it can never
                    # execute or inspect candidate content.
                    self.assertIn("pull_request_target", found)
                    self.assertNotIn("actions/checkout", text)
                    self.assertNotIn("contents: write", text)
                    self.assertNotIn("\n    steps:", text)
                else:
                    self.assertNotIn("pull_request_target", found)

    def test_reusable_workflows_are_local_and_exist(self):
        for name in sorted(REUSABLE_CALLERS):
            caller = WORKFLOWS / name
            with self.subTest(caller=caller.name):
                uses = re.findall(r"^    uses:\s*(\S+)$", read(caller), re.M)
                self.assertTrue(uses)
                for reference in uses:
                    match = re.fullmatch(
                        r"\./\.github/workflows/([A-Za-z0-9_.-]+\.yml)", reference)
                    self.assertIsNotNone(
                        match, f"unexpected reusable workflow reference {reference}")
                    self.assertTrue((WORKFLOWS / match[1]).exists(), match[1])

    def test_auto_merge_is_enabled_only_in_the_trusted_review_caller(self):
        enabled = {caller.name for caller in CALLERS
                   if "true" in declared(read(caller), "auto_merge")}
        self.assertEqual(enabled, {"central-ai-review.yml"})
        # The gate must enforce the trust boundary at both revalidation points.
        merge = read(ROOT / "scripts/adversarial-review/merge.py")
        self.assertEqual(merge.count("    assert_trust_boundary(p, sha)"), 2)

    def test_required_checks_agree_and_are_produced_centrally(self):
        declared_sets = {}
        for caller in CALLERS:
            checks = required_checks(read(caller))
            if checks is not None:
                declared_sets[caller.name] = checks
        self.assertTrue({"central-ai-review.yml", "central-ai-reconciliation.yml",
                         "central-ai-ci-remediation.yml"} <= set(declared_sets))
        for name, checks in declared_sets.items():
            with self.subTest(caller=name):
                self.assertEqual(checks, REQUIRED_CHECKS)
        corpus = "\n".join(read(path) for path in WORKFLOWS.glob("*.yml"))
        for check in REQUIRED_CHECKS:
            self.assertIn(check, corpus)

    def test_automation_author_is_consistent(self):
        authors = {value for caller in CALLERS
                   for value in declared(read(caller), "automation_pr_author")}
        self.assertEqual(authors, {AUTOMATION_AUTHOR})

    def test_referenced_workflow_names_exist(self):
        display_names = {workflow_name(read(path)) for path in WORKFLOWS.glob("*.yml")}
        file_names = {path.name for path in WORKFLOWS.glob("*.yml")}
        self.assertIsNotNone(display_names - {None})
        for caller in CALLERS:
            text = read(caller)
            with self.subTest(caller=caller.name):
                for name in workflow_run_names(text):
                    self.assertIn(name, display_names, name)
                for name in declared(text, "caller_workflow") + declared(text, "review_router"):
                    self.assertIn(name, file_names, name)

    def test_callers_do_not_inherit_secrets(self):
        for caller in CALLERS:
            with self.subTest(caller=caller.name):
                self.assertNotIn("secrets: inherit", read(caller))

    def test_scheduler_dispatch_inputs_are_declared_and_forwarded(self):
        # A dispatch with an undeclared -f input fails with HTTP 422 before the
        # trusted gate can run (observed hosted on 2026-12-14).
        scheduler = read(ROOT / "scripts/central-maintenance/scheduler.py")
        dispatch = re.search(r'runner\(\["workflow", "run".*?\], None\)', scheduler, re.S)
        self.assertIsNotNone(dispatch)
        sent = set(re.findall(r'"-f", f?"([A-Za-z0-9_]+)=', dispatch[0]))
        self.assertIn("admission_comment_id", sent)
        task = read(WORKFLOWS / "central-ai-task.yml")
        declared, inside = set(), False
        for line in task.splitlines():
            if re.match(r"^    inputs:\s*$", line):
                inside = True
                continue
            if inside:
                if re.match(r"^    [a-z]", line):
                    break
                match = re.match(r"^      ([A-Za-z0-9_]+):\s*$", line)
                if match:
                    declared.add(match[1])
        self.assertEqual(sent - declared, set())
        for name in sent:
            self.assertIn(f"inputs.{name}", task)


    def test_known_good_execution_is_pin_verified(self):
        scheduler = read(WORKFLOWS / "central-ai-reconciliation.yml")
        self.assertIn("startsWith(github.ref, 'refs/tags/known-good/')", scheduler)
        self.assertIn("PINNED_SHA: ${{ vars.CENTRAL_KNOWN_GOOD_SHA }}", scheduler)
        self.assertIn('[ "${GITHUB_SHA}" = "${PINNED_SHA}" ]', scheduler)

    def test_scheduler_reads_the_wip_limit_from_the_vars_context(self):
        # The REST variable endpoint returns 403 for the workflow token, so the
        # limit must arrive through the vars context to be effective.
        scheduler = read(WORKFLOWS / "central-ai-reconciliation.yml")
        self.assertIn("CENTRAL_MAX_CONCURRENT_ADMISSIONS: ${{ vars.CENTRAL_MAX_CONCURRENT_ADMISSIONS }}",
                      scheduler)

    def test_scheduler_executes_the_revision_it_runs_at(self):
        # A known-good recovery run must execute the pinned tag's scheduler
        # scripts, never the default branch it is recovering from.
        scheduler = read(WORKFLOWS / "central-ai-reconciliation.yml")
        self.assertIn("ref: ${{ github.ref_name }}", scheduler)
        self.assertNotIn("ref: ${{ github.event.repository.default_branch }}", scheduler)

    def test_known_good_ref_is_propagated_to_successors(self):
        reusable = read(WORKFLOWS / "opencode-ai-task.yml")
        self.assertIn("EXECUTION_REF:", reusable)
        self.assertEqual(reusable.count('--arg ref "${EXECUTION_REF}"'), 3)
        checkout = read(ROOT / "scripts/opencode-ai-task/verify-trusted-checkout.sh")
        self.assertIn("@refs/tags/known-good/*", checkout)
        review = read(WORKFLOWS / "central-ai-review.yml")
        self.assertIn("startsWith(github.ref, 'refs/tags/known-good/')", review)


if __name__ == "__main__":
    unittest.main()
