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
    """Trusted production entry points, excluding test harnesses."""
    for path in sorted(SCRIPTS.rglob("*")):
        if path.suffix not in (".py", ".sh") or "__pycache__" in path.parts:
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

    def test_native_merge_has_exactly_one_writer(self):
        # The pull-request merge endpoint, not a status or issue-closing write.
        self.assertEqual(self.owners(r'/merge"'),
                         {"scripts/adversarial-review/merge.py"})

    def test_forward_ready_transition_has_exactly_one_owner(self):
        owners = set()
        for name, text in self.sources.items():
            for line in text.splitlines():
                if '"pr", "ready"' in line and "--undo" not in line:
                    owners.add(name)
        self.assertEqual(owners, {"scripts/adversarial-review/handover.py"})

    def test_native_branch_update_has_exactly_one_writer(self):
        self.assertEqual(self.owners(r"update-branch"),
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
        for forbidden in ('/merge"', '"pr", "ready"', '"update-branch"', "/dispatches"):
            self.assertNotIn(forbidden, status)
        self.assertIn("/statuses/", status)

    def test_watchdog_audit_is_read_only(self):
        audit = (WORKFLOWS / "delivery-watchdog.yml").read_text(encoding="utf-8")
        self.assertNotIn(": write", audit)
        recovery = (WORKFLOWS / "central-ai-liveness-recovery.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", recovery)
        self.assertNotIn("schedule:", recovery)
        watchdog = self.sources["scripts/adversarial-review/watchdog.py"]
        self.assertIn('args.mode == "recover" and args.confirm', watchdog)

    def test_release_authority_is_separate_from_delivery_merge(self):
        merge = self.sources["scripts/adversarial-review/merge.py"]
        release = self.sources["scripts/central-maintenance/release.py"]
        self.assertNotIn("known-good", merge)
        self.assertNotIn('/merge"', release)
        self.assertIn("scripts/central-maintenance/release.py",
                      (WORKFLOWS / "central-ai-recovery.yml").read_text(encoding="utf-8"))

    def test_issue_closure_has_exactly_one_writer(self):
        self.assertEqual(self.owners(r"state=closed"),
                         {"scripts/adversarial-review/merge.py"})


if __name__ == "__main__":
    unittest.main()
