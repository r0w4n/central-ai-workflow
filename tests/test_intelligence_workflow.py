"""Static trust-boundary checks for the hosted project-intelligence wiring."""
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REUSABLE = ROOT / ".github/workflows/project-intelligence.yml"
EXAMPLE = ROOT / "examples/project-intelligence.yml"


def load(path):
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads the unquoted 'on' key as boolean True.
    document["on"] = document.get("on", document.get(True))
    return document


class HostedCallerContract(unittest.TestCase):
    def setUp(self):
        self.workflow = load(REUSABLE)
        self.caller = load(EXAMPLE)

    def test_reusable_workflow_is_call_only_with_no_opt_in_inputs(self):
        self.assertEqual(set(self.workflow["on"]), {"workflow_call"})
        call = self.workflow["on"]["workflow_call"] or {}
        self.assertFalse(call.get("inputs"))
        self.assertEqual(set(call.get("secrets") or {}),
                         {"OPENCODE_GO_API_KEY", "OPENROUTER_API_KEY"})

    def test_no_pull_request_target_or_manual_switches(self):
        for document in (self.workflow, self.caller):
            text = yaml.safe_dump(document)
            self.assertNotIn("pull_request_target", text)
        triggers = self.caller["on"]
        # A pull_request trigger runs the caller file from the PR ref while the
        # caller holds a model secret and an issue-write token.
        self.assertNotIn("pull_request", triggers)
        self.assertNotIn("workflow_dispatch", triggers)
        caller_text = EXAMPLE.read_text(encoding="utf-8")
        self.assertNotIn("vars.", caller_text)
        self.assertNotIn("inputs.", caller_text)

    def test_caller_is_thin_and_grants_only_what_the_reusable_workflow_narrows(self):
        job = self.caller["jobs"]["intelligence"]
        self.assertTrue(job["uses"].startswith(
            "r0w4n/central-ai-workflow/.github/workflows/project-intelligence.yml@"))
        self.assertEqual(job["secrets"],
                         {"OPENCODE_GO_API_KEY": "${{ secrets.OPENCODE_GO_API_KEY }}",
                          "OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}"})
        permissions = job["permissions"]
        self.assertEqual(permissions["contents"], "read")
        self.assertEqual(permissions["issues"], "write")
        self.assertNotIn("pull-requests", {k for k, v in permissions.items()
                                           if v == "write"})

    def test_analysis_job_has_no_github_write_credential(self):
        analyse = self.workflow["jobs"]["analyse"]
        self.assertEqual(analyse["permissions"], {"contents": "read"})
        text = yaml.safe_dump(analyse)
        self.assertNotIn("GH_TOKEN", text)
        self.assertNotIn("github.token", text)
        self.assertNotIn("issues", analyse["permissions"])

    def test_only_trusted_jobs_receive_issue_write_and_never_the_model_key(self):
        jobs = self.workflow["jobs"]
        for name in ("prepare", "publish"):
            self.assertEqual(jobs[name]["permissions"]["issues"], "write")
            self.assertNotIn("OPENCODE_GO_API_KEY",
                             yaml.safe_dump(jobs[name]))
        self.assertIn("OPENCODE_GO_API_KEY",
                      yaml.safe_dump(jobs["analyse"]))

    def test_publisher_validates_before_it_writes(self):
        steps = [step.get("name", "") for step in
                 self.workflow["jobs"]["publish"]["steps"]]
        publish = next(index for index, name in enumerate(steps)
                       if name == "Validate, deduplicate and publish")
        self.assertIn("Download structured assessments", steps[:publish])
        text = REUSABLE.read_text(encoding="utf-8")
        self.assertIn("intelligence_host.py publish", text)
        self.assertIn("--assessment-dir", text)

    def test_workflow_is_a_registered_trust_path(self):
        boundary = (ROOT / ".github/maintenance-trust-paths.txt").read_text(
            encoding="utf-8")
        owners = (ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8")
        self.assertIn(".github/workflows/project-intelligence.yml", boundary)
        self.assertIn("/.github/workflows/project-intelligence.yml @r0w4n",
                      owners)


if __name__ == "__main__":
    unittest.main()
