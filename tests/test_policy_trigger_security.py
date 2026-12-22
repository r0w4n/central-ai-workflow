"""Public event policy and privileged publisher trust-boundary regressions."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
EXAMPLES = ROOT / "examples"


def trigger_text(source):
    # Recognise block, flow and scalar on declarations (including quoted key).
    lines = source.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^(?:on|'on'|\"on\")\s*:", line):
            result = [line.split(":", 1)[1].split("#", 1)[0]]
            for following in lines[i + 1:]:
                if following.strip() and not following.startswith((" ", "#", "\t")):
                    break
                result.append(following.split("#", 1)[0])
            return "\n".join(result)
    return ""


class PolicyTriggerSecurity(unittest.TestCase):
    def test_no_blocked_public_event_anywhere(self):
        for directory in (WORKFLOWS, EXAMPLES, ROOT / "integration"):
            for path in directory.rglob("*"):
                if path.suffix not in (".yml", ".yaml"):
                    continue
                with self.subTest(path=path):
                    self.assertNotRegex(trigger_text(path.read_text()), r"\bpull_request_target\b")

    def test_rejects_block_flow_and_scalar_trigger_spellings(self):
        for source in ("on:\n  pull_request_target:\n", "'on': [push, pull_request_target]",
                       '"on": pull_request_target'):
            self.assertRegex(trigger_text(source), r"\bpull_request_target\b")

    def test_publishers_remain_thin_and_keep_all_supported_wakeups(self):
        for path in (WORKFLOWS / "central-ai-policy.yml", EXAMPLES / "ai-policy.yml"):
            text = path.read_text()
            triggers = trigger_text(text)
            self.assertEqual(set(re.findall(r"^  ([a-z_]+):", triggers, re.M)),
                             {"workflow_run", "issue_comment",
                              "issues", "push", "workflow_dispatch"})
            self.assertNotIn("steps:", text)
            self.assertNotIn("secrets:", text)
            self.assertNotIn("contents: write", text)
            self.assertIn("statuses: write", text)
            self.assertIn("/ai-policy.yml", text)

    def test_privileged_publishers_never_run_on_candidate_controlled_events(self):
        # A pull_request* event executes the pull request revision, so the
        # candidate would control this privileged workflow and its reusable.
        candidate_events = {"pull_request", "pull_request_review",
                            "pull_request_review_comment", "pull_request_target"}
        for path in (WORKFLOWS / "central-ai-policy.yml", EXAMPLES / "ai-policy.yml"):
            with self.subTest(path=path):
                triggers = set(re.findall(r"^  ([a-z_]+):", trigger_text(path.read_text()), re.M))
                self.assertFalse(triggers & candidate_events,
                                 "privileged policy caller runs on " + str(triggers & candidate_events))

    def test_manual_policy_dispatch_is_bound_to_the_default_branch(self):
        central = (WORKFLOWS / "central-ai-policy.yml").read_text()
        self.assertIn("github.event_name != 'workflow_dispatch' ||", central)
        self.assertIn("github.ref == 'refs/heads/main'", central)
        example = (EXAMPLES / "ai-policy.yml").read_text()
        self.assertIn("github.event_name != 'workflow_dispatch' ||", example)
        self.assertIn(
            "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)",
            example)

    def test_privileged_policy_and_reconcile_never_checkout_pr_code(self):
        for path in (WORKFLOWS / "ai-policy.yml", WORKFLOWS / "reconcile-review.yml"):
            text = path.read_text()
            # No untrusted artifact download, unsafe checkout or mutable cache
            # in either issue_comment/workflow_run-capable privileged path.
            for pattern in (r"allow-unsafe-pr-checkout", r"cache-mode:", r"actions/cache",
                            r"download-artifact", r"\bgit\s+fetch\b", r"\bgh\s+pr\s+checkout\b"):
                self.assertNotRegex(text, pattern, path.name)
            checkouts = re.findall(r"(?m)^      - uses: actions/checkout[^\n]*\n((?:        .*\n)+)", text)
            self.assertTrue(checkouts)
            for checkout in checkouts:
                self.assertIn("repository: ${{ job.workflow_repository }}", checkout)
                self.assertIn("ref: ${{ job.workflow_sha }}", checkout)
                self.assertIn("persist-credentials: false", checkout)
                self.assertEqual(len(re.findall(r"\bref:", checkout)), 1)
                self.assertEqual(len(re.findall(r"\brepository:", checkout)), 1)
            self.assertEqual(text.count("uses: actions/checkout"), len(checkouts))

    def test_policy_publication_and_arming_are_owner_protected(self):
        # The privileged publisher and the native arming/completion authority
        # must stay inside the trust boundary in both enforcement layers.
        boundary = (ROOT / ".github/maintenance-trust-paths.txt").read_text()
        owners = (ROOT / ".github/CODEOWNERS").read_text()
        for path in (".github/workflows/ai-policy.yml",
                     "scripts/adversarial-review/policy_status.py",
                     "scripts/adversarial-review/auto_merge.py"):
            with self.subTest(path=path):
                self.assertIn(path, boundary)
                self.assertIn("/" + path + " @r0w4n", owners)

    def test_reservation_is_per_pr_and_publication_has_its_own_lock(self):
        # #611 removed the repository-wide reservation writer: the short
        # reservation critical section is keyed by the live PR, discovery is
        # read-only, and no watch or polling may run under the lock.
        source = (WORKFLOWS / "reconcile-review.yml").read_text()
        self.assertIn(
            "group: central-ai-review-reservation-${{ github.repository }}-${{ matrix.pr }}",
            source)
        self.assertNotIn(
            "group: central-ai-review-reservation-${{ github.repository }}\n", source)
        reservation = re.split(r"\n  [a-zA-Z0-9_-]+:",
                                source.split("\n  reserve_review:\n", 1)[1])[0]
        self.assertIn("cancel-in-progress: false", reservation)
        self.assertIn("queue: max", reservation)
        self.assertIn("timeout-minutes: 5", reservation)
        self.assertIn("reconcile.py reserve", reservation)
        discovery = re.split(r"\n  [a-zA-Z0-9_-]+:",
                             source.split("\n  discover_reviews:\n", 1)[1])[0]
        for key in ("pull-requests", "issues", "actions", "checks", "statuses",
                    "contents", "deployments", "discussions", "pages"):
            self.assertNotIn(f"      {key}: write", discovery, key)
        pub = (WORKFLOWS / "adversarial-review.yml").read_text()
        block = re.split(r"\n  [a-zA-Z0-9_-]+:", pub.split("\n  publish:\n", 1)[1])[0]
        self.assertIn("group: central-ai-review-publication-${{ github.repository }}", block)
        self.assertIn("cancel-in-progress: false", block)
