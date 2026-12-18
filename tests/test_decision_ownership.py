"""Executable delivery decision-ownership contract.

Companion to ``docs/delivery-decision-ownership.md``. These are architecture
assertions: they fail when a second writer acquires an authority that delivery
keeps single-owner, or when an observational path acquires merge, handover,
dispatch or branch-write capability.

A deliberate consolidation must update this contract and its evidence together
rather than silently adding a second authority.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
WORKFLOWS = ROOT / ".github/workflows"


def production_sources():
    """Trusted production entry points, excluding test harnesses.

    Workflow YAML is part of the production surface: a shell step in a workflow
    exercises the same authority as a Python entry point, so a write command
    hidden there must be visible to the contract.
    """
    paths = [p for p in sorted(SCRIPTS.rglob("*"))
             if p.suffix in (".py", ".sh", ".js")]
    paths += [p for p in sorted(WORKFLOWS.rglob("*"))
              if p.suffix in (".yml", ".yaml")]
    for path in paths:
        if "__pycache__" in path.parts:
            continue
        if path.name.startswith("test-") or path.name.startswith("test_"):
            continue
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


class DecisionOwnership(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = dict(production_sources())

    def owners(self, pattern):
        rx = re.compile(pattern)
        return {name for name, text in self.sources.items() if rx.search(text)}

    def line_owners(self, pattern, exclude=None):
        """Files with a line matching ``pattern``, ignoring ``exclude`` lines.

        Line scoping lets a reverse transition (``--undo``) sit next to the
        forward one without being mistaken for a second forward writer.
        """
        rx = re.compile(pattern)
        skip = re.compile(exclude) if exclude else None
        owners = set()
        for name, text in self.sources.items():
            for line in text.splitlines():
                if rx.search(line) and not (skip and skip.search(line)):
                    owners.add(name)
        return owners

    # Write forms: the REST endpoint used by the script, the gh CLI command a
    # shell or workflow step would use, and the GraphQL mutation name.
    MERGE_WRITES = r'/merge"|\bgh pr merge\b|\bmergePullRequest\b'
    READY_WRITES = r'"pr", "ready"|\bgh pr ready\b|\bmarkPullRequestReadyForReview\b'
    BRANCH_WRITES = r"update-branch|\bupdatePullRequestBranch\b"

    def test_bounded_merge_writer_has_exactly_one_owner(self):
        # #365 retired the direct executor and #477 added one bounded
        # completion after arming was refused for an already-clean PR. That is
        # the only source allowed to write a pull-request merge; native
        # auto-merge is GitHub-owned and writes none from here.
        self.assertEqual(self.line_owners(self.MERGE_WRITES),
                         {"scripts/adversarial-review/auto_merge.py"})

    def test_forward_ready_transition_has_exactly_one_owner(self):
        # ``--undo`` is the reverse transition owned by review/return-to-draft.
        self.assertEqual(self.line_owners(self.READY_WRITES, exclude=r"--undo"),
                         {"scripts/adversarial-review/handover.py"})

    def test_native_branch_update_has_exactly_one_writer(self):
        self.assertEqual(self.line_owners(self.BRANCH_WRITES),
                         {"scripts/branch-sync/sync.py"})

    def test_review_chain_recovery_is_reservation_bound(self):
        # Only recovery may dispatch the review router, and it passes the
        # reservation it recorded before the dispatch.
        self.assertEqual(self.owners(r"\{router\}/dispatches"),
                         {"scripts/adversarial-review/reconcile.py"})
        self.assertEqual(self.owners(r"inputs\[reservation_id\]"),
                         {"scripts/adversarial-review/reconcile.py"})

    def test_status_publication_is_observational(self):
        status = self.sources["scripts/adversarial-review/status.py"]
        forbidden = [self.MERGE_WRITES, self.READY_WRITES, self.BRANCH_WRITES,
                     r"/dispatches", r"state=closed", r"\bgh issue close\b"]
        for pattern in forbidden:
            self.assertIsNone(re.search(pattern, status), pattern)
        self.assertIn("/statuses/", status)

    def test_watchdog_audit_is_read_only(self):
        audit = (WORKFLOWS / "delivery-watchdog.yml").read_text(encoding="utf-8")
        self.assertNotIn(": write", audit)
        recovery = (WORKFLOWS / "central-ai-liveness-recovery.yml").read_text(encoding="utf-8")
        # Owner policy: recovery may be invoked automatically, but the audit
        # stays read-only and the write pass remains bounded and dispatchable.
        self.assertIn("workflow_dispatch:", recovery)
        self.assertIn("max_writes", recovery)
        self.assertIn("dispatch_workflow", recovery)
        self.assertIn("implement=central-ai-task.yml,reconcile=central-ai-review.yml", recovery)
        watchdog = self.sources["scripts/adversarial-review/watchdog.py"]
        self.assertIn('args.mode == "recover" and args.confirm', watchdog)

    def test_release_authority_is_separate_from_delivery_merge(self):
        merge = self.sources["scripts/adversarial-review/merge.py"]
        release = self.sources["scripts/central-maintenance/release.py"]
        self.assertNotIn("known-good", merge)
        self.assertIsNone(re.search(self.MERGE_WRITES, release))
        self.assertIn("scripts/central-maintenance/release.py",
                      (WORKFLOWS / "central-ai-recovery.yml").read_text(encoding="utf-8"))

    def test_delivery_issue_closure_has_exactly_one_writer(self):
        # Delivery issues are closed only by the verified merge/closure path.
        # Match the API field argument (a write), not a ?state=closed read filter.
        self.assertEqual(self.owners(r'"-f", "state=closed"'),
                         {"scripts/adversarial-review/merge.py"})

    def test_watchdog_alert_closure_is_separate_from_delivery(self):
        # The observer closes only its own heartbeat alert issue, never a
        # delivery issue. Pin that so moving the capability into a delivery
        # path (or a workflow shell step) fails the contract.
        self.assertEqual(
            self.line_owners(r"\bgh issue close\b|\bcloseIssue\b"),
            {".github/workflows/delivery-watchdog-observer.yml"})
        observer = self.sources[".github/workflows/delivery-watchdog-observer.yml"]
        self.assertIn("Delivery watchdog heartbeat", observer)


if __name__ == "__main__":
    unittest.main()
