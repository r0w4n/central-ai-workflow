"""#564: a policy binding is material, not just a moved Central SHA.

Only file-system and pure-policy inputs are used here. The production callers
that cross the GitHub boundary are covered by the existing reconciliation and
policy suites.
"""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/adversarial-review"))
import assessments
import recovery_policy as policy

HEAD, BASE = "a" * 40, "b" * 40
POLICY, OTHER_POLICY = "c" * 40, "d" * 40
CONTEXT = "e" * 64
IDENTITY, OTHER_IDENTITY = "1" * 64, "2" * 64
REPO = "example/repo"
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
# Every input that can change how a review is judged or whether its evidence is
# current. This is deliberately explicit: adding a review input without
# extending POLICY_CLOSURE fails the test below, so an omitted known input can
# never silently keep an old identity.
KNOWN_REVIEW_INPUTS = (
    "scripts/adversarial-review",
    "scripts/opencode-ai-task/select-review-model.sh",
    ".github/actions/delivery-status",
    ".github/workflows/central-ai-review.yml",
    ".github/workflows/bounded-review.yml",
    ".github/workflows/adversarial-review.yml",
    ".github/workflows/reconcile-review.yml",
    ".github/workflows/central-ai-policy.yml",
    ".github/workflows/ai-policy.yml",
    "config/release-policy.conf",
    "config/review-models.conf",
)


def comment(body, identifier=10):
    return {"id": identifier, "body": body,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
            "created_at": "2026-12-20T00:00:00Z",
            "updated_at": "2026-12-20T00:00:00Z"}


def pull():
    return {"number": 42, "state": "open", "merged": False,
            "head": {"sha": HEAD, "ref": "ai/issue-3", "repo": {"full_name": REPO}},
            "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}}


class PolicyIdentity(unittest.TestCase):
    def test_closure_enumerates_every_known_review_input(self):
        # Omission fails closed: a known input missing from the closure would
        # keep the identity equal after a material review-policy change.
        self.assertLessEqual(set(KNOWN_REVIEW_INPUTS), set(assessments.POLICY_CLOSURE))
        root = Path(__file__).resolve().parents[1]
        for entry in assessments.POLICY_CLOSURE:
            with self.subTest(entry=entry):
                self.assertTrue((root / entry).exists(),
                                f"policy closure input does not exist: {entry}")
        # A missing or unreadable input is unprovable, never a partial identity.
        self.assertRegex(assessments.review_policy_identity(root), r"[0-9a-f]{64}")

    def test_identity_is_stable_and_sensitive_to_the_policy_closure(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            for entry in assessments.POLICY_CLOSURE:
                path = root / entry
                if path.suffix:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("policy\n")
                else:
                    path.mkdir(parents=True, exist_ok=True)
                    (path / "module.py").write_text("VALUE = 1\n")
            first = assessments.review_policy_identity(root)
            self.assertRegex(first, r"[0-9a-f]{64}")
            self.assertEqual(first, assessments.review_policy_identity(root))
            (root / "scripts/adversarial-review/module.py").write_text("VALUE = 2\n")
            changed = assessments.review_policy_identity(root)
            self.assertNotEqual(first, changed)
            # Documentation and tests are outside the closure: they cannot
            # change how a review is judged.
            (root / "README.md").write_text("unrelated deployment\n")
            self.assertEqual(changed, assessments.review_policy_identity(root))
            (root / "config/review-models.conf").unlink()
            self.assertIsNone(assessments.review_policy_identity(root))

    def test_passing_state_rebinds_a_non_material_revision_only(self):
        latest = {"claim": "7", "head": HEAD, "base": BASE, "context": CONTEXT,
                  "policy": POLICY, "chain_ready": True, "verdict": "pass",
                  "findings": [], "telemetry": {"review_policy_identity": IDENTITY}}
        record = {"claim": "7", "head": HEAD, "base": BASE, "digest": CONTEXT}
        self.assertEqual(assessments.passing_state(
            latest, record, OTHER_POLICY, current_identity=IDENTITY), "current")
        self.assertEqual(assessments.passing_state(
            latest, record, OTHER_POLICY, current_identity=OTHER_IDENTITY), "stale-policy")
        # Without a verified identity the exact provenance SHA is authoritative.
        self.assertEqual(assessments.passing_state(
            latest, record, OTHER_POLICY), "stale-policy")
        self.assertEqual(assessments.passing_state(
            latest, record, POLICY), "current")


class RecoveryScope(unittest.TestCase):
    def test_unrelated_deployment_keeps_the_key_and_a_policy_change_reopens_it(self):
        old = policy.work_identity("d" * 40, CONTEXT, POLICY, IDENTITY)
        unrelated = policy.work_identity("d" * 40, CONTEXT, OTHER_POLICY, IDENTITY)
        material = policy.work_identity("d" * 40, CONTEXT, OTHER_POLICY, OTHER_IDENTITY)
        self.assertEqual(old, unrelated)
        self.assertNotEqual(old["scope"], material["scope"])
        self.assertNotEqual(old["signature"], material["signature"])
        # Without a verified identity the moved SHA is the conservative key.
        self.assertNotEqual(policy.work_identity("d" * 40, CONTEXT, POLICY)["scope"],
                            policy.work_identity("d" * 40, CONTEXT, OTHER_POLICY)["scope"])

    def test_scope_stop_is_revalidated_by_the_policy_identity(self):
        work = policy.work_identity("d" * 40, CONTEXT, POLICY, IDENTITY)
        terminal = comment(policy.escalation(
            HEAD, BASE, work, {"total": 6, "used": 0, "limit": 2, "failure": None},
            "scope").split("\n", 1)[0])
        self.assertEqual(policy.decide(pull(), [terminal], [], NOW, work=work),
                         ("escalated", 0))
        # A real policy change is a fresh bounded episode...
        material = policy.work_identity("d" * 40, CONTEXT, OTHER_POLICY, OTHER_IDENTITY)
        self.assertEqual(policy.decide(pull(), [terminal], [], NOW, work=material),
                         ("dispatch", 1))
        # ...while an unrelated deployment is not.
        unrelated = policy.work_identity("d" * 40, CONTEXT, OTHER_POLICY, IDENTITY)
        self.assertEqual(policy.decide(pull(), [terminal], [], NOW, work=unrelated),
                         ("escalated", 0))


if __name__ == "__main__":
    unittest.main()
