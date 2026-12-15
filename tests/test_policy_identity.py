"""Review-policy identity: compatible revisions reuse evidence, others fail closed."""
import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/adversarial-review"))
import assessments
import reconcile
import recovery_policy as policy

HEAD, BASE, TREE = "a" * 40, "b" * 40, "d" * 40
CONTEXT = "e" * 64
OLD, NEW, UNRELATED = "1" * 40, "2" * 40, "3" * 40
IDENTITY = "4" * 64
OTHER_IDENTITY = "5" * 64
REPO = "r0w4n/example"
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
PR = {"number": 42, "state": "open", "draft": False, "merged": False,
      "user": {"login": "central-ai-publisher[bot]"},
      "body": "<!-- central-ai-generated-pr -->", "changed_files": 1,
      "head": {"ref": "ai/issue-3", "sha": HEAD, "repo": {"full_name": REPO}},
      "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}}}


def build_root(root):
    for directory in assessments.POLICY_DIRECTORIES:
        path = root / directory
        path.mkdir(parents=True)
        (path / "engine.txt").write_text("policy\n")
    for name in assessments.POLICY_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("policy\n")


def comment(body, id=5):
    stamp = NOW.isoformat()
    return {"id": id, "body": body,
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
            "created_at": stamp, "updated_at": stamp}


def legacy_reservation(work, attempt=2, id=10):
    return comment(f"<!-- central-ai-chain-recovery run=10 attempt={attempt} head={HEAD} base={BASE} "
                   f"signature={work['signature']} scope={work['scope']} -->", id=id)


class PolicyIdentity(unittest.TestCase):
    def test_complete_closure_is_stable_and_sensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_root(root)
            first = assessments.review_policy_identity(root)
            self.assertRegex(first, r"^[0-9a-f]{64}$")
            self.assertEqual(first, assessments.review_policy_identity(root))
            # Documentation and tests are not review policy.
            (root / "docs").mkdir()
            (root / "docs/notes.md").write_text("docs\n")
            (root / "tests").mkdir()
            (root / "tests/test_x.py").write_text("test\n")
            self.assertEqual(first, assessments.review_policy_identity(root))
            # Every policy input is covered, including a new engine module.
            engine = root / "scripts/adversarial-review"
            (engine / "new_module.py").write_text("new\n")
            second = assessments.review_policy_identity(root)
            self.assertNotEqual(first, second)
            (engine / "new_module.py").unlink()
            (root / "config/review-models.conf").write_text("changed\n")
            self.assertNotEqual(first, assessments.review_policy_identity(root))
            # An incomplete closure fails closed rather than hashing a subset.
            (root / ".github/actions/delivery-status/engine.txt").unlink()
            self.assertIsNone(assessments.review_policy_identity(root))

    def test_manifest_covers_review_workflow_references(self):
        workflows = (".github/workflows/adversarial-review.yml",
                     ".github/workflows/bounded-review.yml",
                     ".github/workflows/reconcile-review.yml")
        directories = tuple(ROOT / name for name in assessments.POLICY_DIRECTORIES)
        files = {ROOT / name for name in assessments.POLICY_FILES}
        for workflow in workflows:
            text = (ROOT / workflow).read_text()
            for referenced in re.findall(r"automation/([A-Za-z0-9_./-]+)", text):
                path = ROOT / referenced.rstrip("/")
                covered = (path in files or
                           any(path == directory or directory in path.parents
                               for directory in directories))
                self.assertTrue(covered, f"{workflow} references uncovered {referenced}")

    def test_engine_imports_are_inside_the_manifest(self):
        engine = ROOT / "scripts/adversarial-review"
        local = {path.stem for path in engine.glob("*.py")}
        manifest = local | {Path(name).stem for name in assessments.POLICY_FILES
                            if name.endswith(".py")}
        imported = set()
        for path in engine.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    imported |= {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
        unresolved = imported - manifest - sys.stdlib_module_names
        self.assertEqual(unresolved, set(),
                         "Classify new review-policy dependencies in POLICY_FILES")

    def test_passing_state_accepts_only_verified_identity(self):
        record = {"claim": "8", "head": HEAD, "base": BASE, "digest": CONTEXT}
        latest = {"policy": OLD, "claim": "8", "head": HEAD, "base": BASE,
                  "context": CONTEXT, "chain_ready": True, "verdict": "pass",
                  "telemetry": {"policy_identity": IDENTITY}}
        self.assertEqual(assessments.passing_state(latest, record, OLD), "current")
        self.assertEqual(assessments.passing_state(latest, record, NEW, IDENTITY), "current")
        self.assertEqual(assessments.passing_state(latest, record, NEW, OTHER_IDENTITY),
                         "stale-policy")
        self.assertEqual(assessments.passing_state(latest, record, NEW), "stale-policy")
        self.assertEqual(assessments.passing_state(
            {**latest, "telemetry": {}}, record, NEW, IDENTITY), "stale-policy")
        self.assertEqual(assessments.passing_state(
            {**latest, "verdict": "changes_required"}, record, OLD), "invalid")

    def test_reuse_and_progress_helpers_accept_compatible_policy(self):
        obj = {"requirements": [{"requirement": "Do it", "source": "issue #3",
                                 "status": "met", "evidence": "a.py does it",
                                 "correction": ""}],
               "findings": [], "verdict": "pass", "coverage": ["a.py"], "limitations": []}
        body = assessments.record(obj, "7", HEAD, BASE, CONTEXT, OLD, TREE,
                                  {"a.py": "f" * 40}, chain_ready=True,
                                  policy_identity=IDENTITY)
        parsed = assessments.parse(
            {"id": 8, "body": body, "user": {"login": "github-actions[bot]", "type": "Bot"},
             "issue_url": f"https://api.github.com/repos/{REPO}/issues/42",
             "created_at": "same", "updated_at": "same"},
            f"https://api.github.com/repos/{REPO}/issues/42")
        self.assertIsNotNone(parsed)
        self.assertEqual(assessments.stored_identity(parsed), IDENTITY)
        self.assertTrue(assessments.compatible(parsed, NEW, IDENTITY))
        self.assertFalse(assessments.compatible(parsed, NEW, OTHER_IDENTITY))
        self.assertEqual(assessments.impact(parsed, CONTEXT, NEW, {"a.py": "f" * 40},
                                            "9" * 40, IDENTITY), "incremental")
        self.assertEqual(assessments.impact(parsed, CONTEXT, NEW, {"a.py": "f" * 40},
                                            "9" * 40, OTHER_IDENTITY), "full")
        self.assertTrue(assessments.exact_tree_revalidation(
            parsed, CONTEXT, NEW, TREE, {"a.py": "f" * 40}, IDENTITY))
        self.assertFalse(assessments.exact_tree_revalidation(
            parsed, CONTEXT, NEW, TREE, {"a.py": "f" * 40}, OTHER_IDENTITY))
        self.assertTrue(assessments.base_only_revalidation(
            parsed, CONTEXT, NEW, {"a.py": "f" * 40}, ["docs/other.md"], IDENTITY))
        self.assertFalse(assessments.base_only_revalidation(
            parsed, CONTEXT, NEW, {"a.py": "f" * 40}, ["docs/other.md"], OTHER_IDENTITY))
        self.assertEqual(assessments.transition(parsed, obj, CONTEXT, NEW,
                                                policy_identity=IDENTITY)["retained"], 1)
        self.assertEqual(assessments.no_actionable_progress(
            parsed, obj, CONTEXT, NEW, IDENTITY), False)

    def test_legacy_sha_budget_is_preserved_after_identity_upgrade(self):
        upgraded = policy.work_identity(TREE, CONTEXT, NEW, legacy_policy=OLD)
        legacy = policy.work_identity(TREE, CONTEXT, OLD)
        self.assertEqual(upgraded["legacy_signature"], legacy["signature"])
        self.assertEqual(upgraded["legacy_scope"], legacy["scope"])
        rows = [legacy_reservation(legacy)]
        state = policy.budget(rows, PR, upgraded)
        self.assertEqual(state["used"], 2)
        # The legacy marker also keeps its visibility grace for the new scope.
        self.assertEqual(policy.decide(PR, rows, [], NOW, work=upgraded), ("grace", 0))

    def test_reconcile_attributes_pre_identity_markers_from_trusted_history(self):
        obj = {"requirements": [{"requirement": "Do it", "source": "issue #3",
                                 "status": "met", "evidence": "a.py does it",
                                 "correction": ""}],
               "findings": [], "verdict": "pass", "coverage": ["a.py"], "limitations": []}
        issue = {"title": "Issue", "body": "Body", "_claim_comments": []}
        endpoint = f"https://api.github.com/repos/{REPO}"
        context = reconcile.requirements_digest(issue, [], endpoint, PR, {})
        files = {"a.py": "f" * 40}
        tree = hashlib.sha256(json.dumps(sorted(files.items())).encode()).hexdigest()
        legacy = policy.work_identity(tree, context, OLD)
        assessment = comment(assessments.record(
            obj, "80", HEAD, BASE, context, OLD, "d" * 40, files, chain_ready=True), id=80)
        reservation = legacy_reservation(legacy, id=81)
        escalation = comment(
            "<!-- central-ai-chain-recovery-escalated "
            f"head={HEAD} base={BASE} signature={legacy['signature']} "
            f"scope={legacy['scope']} reason=scope -->", id=82)
        with patch.dict(os.environ, {"CENTRAL_SHA": NEW}), \
             patch.object(reconcile.review, "reviewed_file_fingerprints", return_value=files):
            work = reconcile.work_identity(
                issue, [assessment, reservation, escalation], endpoint, PR, HEAD, {}, IDENTITY)
            without = reconcile.work_identity(
                issue, [reservation, escalation], endpoint, PR, HEAD, {}, IDENTITY)
        self.assertEqual(work["signature"],
                         policy.work_identity(tree, context, IDENTITY)["signature"])
        self.assertIn((legacy["signature"], legacy["scope"]), policy.legacy_pairs(work))
        # Only the recorded assessment supplies the pre-identity policy.
        self.assertNotIn((legacy["signature"], legacy["scope"]), policy.legacy_pairs(without))
        self.assertEqual(policy.budget([reservation], PR, work)["used"], 2)
        self.assertEqual(policy.decide(PR, [escalation], [], NOW, work=work), ("escalated", 0))
        self.assertEqual(policy.decide(PR, [escalation], [], NOW, work=without), ("dispatch", 1))

    def test_unrelated_central_revision_does_not_repeat_accepted_review(self):
        obj = {"requirements": [{"requirement": "Do it", "source": "issue #3",
                                 "status": "met", "evidence": "a.py does it",
                                 "correction": ""}],
               "findings": [], "verdict": "pass", "coverage": ["a.py"], "limitations": []}
        request = comment(f"<!-- central-ai-chain-review run=11 attempt=1 round=1 "
                          f"head={HEAD} base={BASE} -->", id=60)
        claim = comment(f"<!-- central-ai-advisory-review comment=60 -->\n"
                        f"### Independent AI review: pass\n"
                        f"Reviewed commit: `{HEAD}` (base `{BASE}`).\n\n"
                        "```text\nCoverage: 1 file\n```\n"
                        f"<!-- central-ai-review-ready head={HEAD} base={BASE} round=1 "
                        f"digest={CONTEXT} merge=1 -->", id=70)
        record = comment(assessments.record(obj, "70", HEAD, BASE, CONTEXT, OLD, TREE,
                                            {"a.py": "f" * 40}, chain_ready=True,
                                            policy_identity=IDENTITY), id=80)
        rows = [request, claim, record]
        self.assertEqual(policy.terminal_evidence(rows, PR, NEW, IDENTITY), "verdict")
        self.assertEqual(policy.terminal_evidence(rows, PR, NEW, OTHER_IDENTITY), "")
        work = policy.work_identity(TREE, CONTEXT, IDENTITY)
        self.assertEqual(policy.decide(PR, rows, [], NOW, work=work,
                                       current_policy=NEW, current_identity=IDENTITY),
                         ("verdict", 0))
        self.assertEqual(policy.decide(PR, rows, [], NOW, work=work,
                                       current_policy=NEW, current_identity=OTHER_IDENTITY),
                         ("dispatch", 1))

    def test_scope_escalation_survives_unrelated_deployment(self):
        upgraded = policy.work_identity(TREE, CONTEXT, NEW, legacy_policy=OLD)
        legacy = policy.work_identity(TREE, CONTEXT, OLD)
        terminal = comment("<!-- central-ai-chain-recovery-escalated "
                           f"head={HEAD} base={BASE} signature={legacy['signature']} "
                           f"scope={legacy['scope']} reason=scope -->", id=90)
        self.assertEqual(policy.decide(PR, [terminal], [], NOW, work=upgraded),
                         ("escalated", 0))
        # A genuinely different review policy is not the same scope.
        changed = policy.work_identity(TREE, CONTEXT, UNRELATED)
        self.assertEqual(policy.decide(PR, [terminal], [], NOW, work=changed),
                         ("dispatch", 1))


if __name__ == "__main__":
    unittest.main()
