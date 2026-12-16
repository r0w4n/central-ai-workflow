"""The single-source consumer bootstrap stays idempotent and credential-free."""
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import watchdog  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bootstrap = load("consumer_bootstrap", ROOT / "scripts/consumer-config/bootstrap.py")
consumer_config = load("consumer_config", ROOT / "scripts/consumer-config/check.py")
compatibility = load("caller_compatibility", ROOT / "scripts/check-caller-compatibility.py")

BASE = "${{ github.event.repository.default_branch }}"
CHECKS = ["Integration tests", "Secondary integration tests"]


def yaml_value(text):
    """Parse the simple YAML scalars the rendered callers use, without PyYAML."""
    text = text.strip()
    if text.startswith("'") and text.endswith("'"):
        # YAML single-quoted style doubles an embedded apostrophe.
        return text[1:-1].replace("''", "'")
    if text.startswith('"') and text.endswith('"'):
        return json.loads(text)
    return text


def yaml_sequence(text):
    """Parse a YAML flow sequence of plain or quoted scalars, without PyYAML."""
    text = text.strip()
    if not (text.startswith("[") and text.endswith("]")):
        raise ValueError(f"not a YAML flow sequence: {text}")
    body, index, items = text[1:-1], 0, []
    while index < len(body):
        while index < len(body) and body[index] in " \t,":
            index += 1
        if index >= len(body):
            break
        start = index
        if body[index] in "'\"":
            quote = body[index]
            index += 1
            while index < len(body):
                if quote == '"' and body[index] == "\\":
                    index += 2
                elif body[index] == quote:
                    if quote == "'" and body[index + 1:index + 2] == "'":
                        index += 2
                    else:
                        index += 1
                        break
                else:
                    index += 1
        else:
            while index < len(body) and body[index] != ",":
                index += 1
        items.append(yaml_value(body[start:index]))
    return items


def config(**overrides):
    value = {
        "schema": 1,
        "repository": "r0w4n/central-integration",
        "automation_pr_author": "central-ai-publisher[bot]",
        "approved_base": BASE,
        "required_checks": list(CHECKS),
        "ci_workflow_names": ["Quality assurance", "Secondary quality assurance"],
        "central_revision": "main",
        "watchdog_report": "reports/central-integration.json",
    }
    value.update(overrides)
    return value


class ConsumerBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.target = self.dir / "consumer"
        self.registry = self.dir / "registry.json"

    def write_config(self, value=None):
        path = self.dir / "consumer.json"
        path.write_text(json.dumps(value or config()), encoding="utf-8")
        return path

    def run_main(self, *extra):
        with redirect_stdout(io.StringIO()):
            return bootstrap.main([
                "--config", str(self.write_config()), "--target", str(self.target),
                "--registry", str(self.registry), *extra])

    def render(self, value=None):
        path = self.write_config(value)
        loaded = bootstrap.load_config(path)
        with redirect_stdout(io.StringIO()):
            bootstrap.write(*bootstrap.plan(loaded, self.target, registry=self.registry))
        return loaded

    def workflow(self, name):
        return (self.target / ".github/workflows" / name).read_text(encoding="utf-8")

    def test_renders_every_caller_and_a_second_run_is_a_no_op(self):
        self.assertEqual(self.run_main("--write"), 0)
        names = sorted(path.name for path in (self.target / ".github/workflows").iterdir())
        self.assertEqual(names, ["adversarial-review.yml", "ai-branch-sync.yml",
                                 "ai-ci-remediation.yml", "ai-review-reconciliation.yml",
                                 "delivery-watchdog-observer.yml", "delivery-watchdog-recovery.yml",
                                 "delivery-watchdog.yml", "opencode-ai-task.yml"])
        self.assertTrue(self.registry.exists())
        first = {path: (self.target / path).read_bytes()
                 for path in (self.target / ".github/workflows").iterdir()}
        self.assertEqual(self.run_main("--check"), 0)
        self.assertEqual(self.run_main("--write"), 0)
        second = {path: (self.target / path).read_bytes()
                  for path in (self.target / ".github/workflows").iterdir()}
        self.assertEqual(first, second)

    def test_shared_values_are_rendered_from_one_source(self):
        revision = "a" * 40
        self.render(config(central_revision=revision))
        for name in ("opencode-ai-task.yml", "adversarial-review.yml",
                     "ai-review-reconciliation.yml", "ai-branch-sync.yml",
                     "ai-ci-remediation.yml", "delivery-watchdog.yml",
                     "delivery-watchdog-observer.yml", "delivery-watchdog-recovery.yml"):
            text = self.workflow(name)
            self.assertIn(f"@{revision}", text)
            self.assertNotIn("@main", text)
        for name in ("opencode-ai-task.yml", "adversarial-review.yml",
                     "ai-review-reconciliation.yml", "ai-branch-sync.yml",
                     "ai-ci-remediation.yml", "delivery-watchdog.yml",
                     "delivery-watchdog-recovery.yml"):
            self.assertIn("automation_pr_author: central-ai-publisher[bot]",
                          self.workflow(name))
        self.assertIn("required_checks: '[\"Integration tests\", \"Secondary integration tests\"]'",
                      self.workflow("adversarial-review.yml"))
        self.assertEqual(self.workflow_run_names("ai-ci-remediation.yml"),
                         ["Quality assurance", "Secondary quality assurance"])
        self.assertIn("caller_workflow: opencode-ai-task.yml",
                      self.workflow("ai-branch-sync.yml"))

    def workflow_run_names(self, name):
        line = next(row for row in self.workflow(name).splitlines()
                    if row.strip().startswith("workflows:"))
        return yaml_sequence(line.strip().split(":", 1)[1])

    def caller_field(self, name, key):
        line = next(row for row in self.workflow(name).splitlines()
                    if row.strip().startswith(key + ":"))
        return yaml_value(line.strip().split(":", 1)[1])

    def test_required_checks_with_an_apostrophe_stay_valid_yaml(self):
        self.render(config(required_checks=["O'Brien integration tests"]))
        value = self.caller_field("adversarial-review.yml", "required_checks")
        self.assertEqual(json.loads(value), ["O'Brien integration tests"])

    def test_declared_required_checks_that_cannot_render_fails(self):
        loaded = bootstrap.load_config(self.write_config())
        source = ("uses: r0w4n/central-ai-workflow/.github/workflows/task.yml@main\n"
                  "automation_pr_author: bot\n"
                  "required_checks : '[\"CI\"]'\n")
        with self.assertRaises(ValueError):
            bootstrap.render(source, loaded, "example.yml")

    def test_workflow_names_are_rendered_as_literal_yaml_items(self):
        names = ["Build, test", r"Back\slash"]
        self.render(config(ci_workflow_names=names))
        self.assertEqual(self.workflow_run_names("ai-ci-remediation.yml"), names)
        self.assertEqual(self.workflow_run_names("ai-review-reconciliation.yml"),
                         names + ["OpenCode AI task"])

    def test_changed_configuration_updates_the_same_files(self):
        self.render()
        before = set((self.target / ".github/workflows").iterdir())
        self.render(config(automation_pr_author="other-publisher[bot]",
                           required_checks=["CI"]))
        self.assertEqual(before, set((self.target / ".github/workflows").iterdir()))
        self.assertIn("automation_pr_author: other-publisher[bot]",
                      self.workflow("opencode-ai-task.yml"))
        self.assertIn("required_checks: '[\"CI\"]'", self.workflow("ai-review-reconciliation.yml"))

    def test_check_reports_drift(self):
        self.render()
        path = self.target / ".github/workflows/opencode-ai-task.yml"
        path.write_text(path.read_text(encoding="utf-8") + "# local drift\n", encoding="utf-8")
        self.assertEqual(self.run_main("--check"), 1)
        self.assertEqual(self.run_main("--write"), 0)
        self.assertEqual(self.run_main("--check"), 0)

    def test_legacy_caller_names_are_reported_and_removed(self):
        workflows = self.target / ".github/workflows"
        workflows.mkdir(parents=True)
        legacy = {
            "reconcile-review.yml": "ai-review-reconciliation.yml",
            "sync-ready-prs.yml": "ai-branch-sync.yml",
            "ci-remediation.yml": "ai-ci-remediation.yml",
        }
        for name in legacy:
            (workflows / name).write_text("name: legacy\n", encoding="utf-8")
        (workflows / "quality.yml").write_text("name: quality\n", encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            code = bootstrap.main([
                "--config", str(self.write_config()), "--target", str(self.target),
                "--registry", str(self.registry), "--check"])
        self.assertEqual(code, 1)
        for name in legacy:
            self.assertIn(f"delete: {workflows / name}", output.getvalue())
        self.assertEqual(self.run_main("--write"), 0)
        for name, replacement in legacy.items():
            self.assertFalse((workflows / name).exists())
            self.assertTrue((workflows / replacement).exists())
        self.assertTrue((workflows / "quality.yml").exists())
        self.assertEqual(self.run_main("--check"), 0)

    def test_prune_registry_leaves_legacy_callers_alone(self):
        self.render()
        workflows = self.target / ".github/workflows"
        (workflows / "sync-ready-prs.yml").write_text("name: legacy\n", encoding="utf-8")
        self.assertEqual(self.run_main("--prune-registry", "--write"), 0)
        self.assertTrue((workflows / "sync-ready-prs.yml").exists())

    def test_credentials_are_refused(self):
        for bad in (config(APP_PRIVATE_KEY="value"),
                    config(token="value"),
                    config(approved_base="${{ secrets.APPROVED_BASE }}"),
                    config(extra={"nested": {"api_key": "value"}})):
            path = self.write_config(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bootstrap.load_config(path)

    def test_registry_registration_merges_and_stays_idempotent(self):
        self.registry.write_text(json.dumps({"schema": 1, "consumers": [
            {"repository": "r0w4n/other", "report": "reports/other.json"}]}),
            encoding="utf-8")
        self.render()
        document = json.loads(self.registry.read_text(encoding="utf-8"))
        self.assertEqual([row["repository"] for row in document["consumers"]],
                         ["r0w4n/central-integration", "r0w4n/other"])
        before = self.registry.read_bytes()
        self.render()
        self.assertEqual(before, self.registry.read_bytes())

    def test_invalid_registry_is_rejected(self):
        for consumers in ([{"repository": "r0w4n/a"}, {"repository": "r0w4n/a"}],
                          [{"repository": "r0w4n/a"}, "not-an-object"],
                          [{"repository": ""}]):
            self.registry.write_text(json.dumps({"schema": 1, "consumers": consumers}),
                                     encoding="utf-8")
            path = self.write_config()
            with self.subTest(consumers=consumers), self.assertRaises(ValueError):
                bootstrap.plan(bootstrap.load_config(path), self.target, registry=self.registry)

    def test_registry_entry_can_be_pruned_separately_from_the_callers(self):
        self.registry.write_text(json.dumps({"schema": 1, "consumers": [
            {"repository": "r0w4n/other", "report": "reports/other.json"}]}),
            encoding="utf-8")
        self.render()
        callers = {path: path.read_bytes()
                   for path in (self.target / ".github/workflows").iterdir()}
        self.assertEqual(self.run_main("--prune-registry", "--check"), 1)
        self.assertEqual(self.run_main("--prune-registry", "--write"), 0)
        document = json.loads(self.registry.read_text(encoding="utf-8"))
        self.assertEqual(document["consumers"],
                         [{"repository": "r0w4n/other", "report": "reports/other.json"}])
        self.assertEqual(callers, {path: path.read_bytes()
                                   for path in (self.target / ".github/workflows").iterdir()})
        before = self.registry.read_bytes()
        self.assertEqual(self.run_main("--prune-registry", "--write"), 0)
        self.assertEqual(before, self.registry.read_bytes())

    def test_prune_registry_requires_a_registry(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bootstrap.main(["--config", str(self.write_config()),
                            "--target", str(self.target), "--prune-registry"])

    def test_rendered_callers_pass_the_existing_contract_checks(self):
        loaded = self.render()
        callers = sorted(str(path) for path in (self.target / ".github/workflows").iterdir())
        ruleset = {"rules": [{"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": name} for name in loaded["required_checks"]]}}]}
        _, problems = consumer_config.check(callers, "main", ruleset)
        self.assertEqual(problems, [])
        for caller in callers:
            with self.subTest(caller=caller):
                self.assertEqual(compatibility.check(ROOT, caller), [])

    def test_watchdog_callers_are_installed_with_the_registry_entry(self):
        self.render(config(watchdog_report=None))
        names = {path.name for path in (self.target / ".github/workflows").iterdir()}
        self.assertNotIn("delivery-watchdog.yml", names)
        self.render()
        for name in ("delivery-watchdog.yml", "delivery-watchdog-observer.yml",
                     "delivery-watchdog-recovery.yml"):
            self.assertIn(name, {path.name
                                 for path in (self.target / ".github/workflows").iterdir()})
        self.assertEqual(self.caller_field("delivery-watchdog.yml", "watchdog_workflow"),
                         "delivery-watchdog.yml")
        self.assertEqual(self.caller_field("delivery-watchdog.yml", "reconciler_workflow"),
                         "ai-review-reconciliation.yml")
        self.assertEqual(self.caller_field("delivery-watchdog-observer.yml",
                                           "reconciler_workflow"),
                         "ai-review-reconciliation.yml")

    def test_published_report_makes_the_registry_entry_healthy(self):
        self.render()
        report = {
            "schema": 1, "repository": "r0w4n/central-integration",
            "generated_at": "2026-12-16T00:00:00Z",
            "summary": {"healthy": True, "degraded": False,
                        "actionable": 0, "obligations": 0},
            "heartbeat": {}, "obligations": [], "unknowns": [],
        }
        source = self.dir / "report.json"
        source.write_text(json.dumps(report), encoding="utf-8")
        self.assertEqual(self.run_main("--publish-report", str(source), "--check"), 1)
        self.assertEqual(self.run_main("--publish-report", str(source), "--write"), 0)
        self.assertEqual(self.run_main("--publish-report", str(source), "--check"), 0)
        published = self.registry.parent / "reports/central-integration.json"
        self.assertEqual(json.loads(published.read_text(encoding="utf-8")), report)
        registry = json.loads(self.registry.read_text(encoding="utf-8"))
        aggregate = watchdog.aggregate_reports(
            watchdog.load_registry(registry, root=self.registry.parent))
        self.assertEqual(aggregate["summary"]["healthy"], 1)
        self.assertEqual(aggregate["summary"]["degraded"], [])

    def test_report_for_another_repository_is_refused(self):
        self.render()
        source = self.dir / "report.json"
        source.write_text(json.dumps({"repository": "r0w4n/other"}), encoding="utf-8")
        with self.assertRaises(ValueError):
            bootstrap.report_publication(
                bootstrap.load_config(self.write_config()), source, self.registry)

    def test_advisory_review_mode_uses_the_advisory_example(self):
        self.render(config(review_mode="advisory"))
        text = self.workflow("adversarial-review.yml")
        self.assertIn("adversarial-review.yml@main", text)
        self.assertNotIn(
            "uses: r0w4n/central-ai-workflow/.github/workflows/bounded-review.yml", text)

    def test_invalid_configuration_is_rejected(self):
        cases = (
            {key: value for key, value in config().items() if key != "repository"},
            config(repository="not-a-repository"),
            config(central_revision="a-branch"),
            config(required_checks=[]),
            config(required_checks=["a", "a"]),
            config(ci_workflow_names=[""]),
            config(review_mode="unknown"),
            config(watchdog_report="../outside.json"),
            config(unknown_field=True),
        )
        for value in cases:
            path = self.write_config(value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                bootstrap.load_config(path)

    def test_owner_actions_name_secrets_without_values(self):
        lines = "\n".join(bootstrap.owner_actions(bootstrap.load_config(self.write_config())))
        for name in ("APP_ID", "APP_PRIVATE_KEY", "OPENCODE_GO_API_KEY"):
            self.assertIn(name, lines)
        self.assertNotIn("-----BEGIN", lines)

    def test_documented_bootstrap_example_is_valid(self):
        loaded = bootstrap.load_config(ROOT / "examples/consumer-bootstrap.json")
        self.assertEqual(loaded["schema"], 1)
        self.assertEqual(loaded["review_mode"], "bounded")

    def test_cli_failure_is_a_clean_diagnostic(self):
        path = self.dir / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/consumer-config/bootstrap.py"),
             "--config", str(path), "--target", str(self.target)],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("consumer-bootstrap:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
