"""Trusted protected-proposal scope for Central maintenance (#319)."""
import hashlib
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "proposal", ROOT / "scripts/central-maintenance/proposal.py")
proposal = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proposal)

REPO = "r0w4n/central-ai-workflow"
OTHER_REPO = "r0w4n/central-integration"
OWNER = "r0w4n"
ISSUE = {"number": 319, "title": "Bootstrap blocker",
         "body": "Separate proposal from release authority",
         "labels": ["enhancement", "ai-task"]}
BASE = "a" * 40
HEAD = "b" * 40
REVISED = "c" * 40
PATH = ".github/workflows/central-ai-recovery.yml"
SECOND = ".github/workflows/central-ai-task.yml"


def patch_for(*paths):
    return b"".join(
        (f"diff --git a/{path} b/{path}\n"
         "index 1111111..2222222 100644\n"
         f"--- a/{path}\n"
         f"+++ b/{path}\n"
         "@@ -1 +1 @@\n"
         "-old\n"
         "+new\n").encode()
        for path in paths)


PATCH = patch_for(PATH)
CONTRACT = proposal.issue_contract_sha256(REPO, ISSUE)


def scope(**changes):
    values = dict(repo=REPO, issue=ISSUE["number"], contract_sha256=CONTRACT,
                  base_sha=BASE, head_sha=HEAD, owner=OWNER,
                  approval_head_sha=HEAD, approval_id=501,
                  paths=[PATH])
    values.update(changes)
    return proposal.trusted_scope(**values)


def change(**changes):
    values = dict(path=PATH, status="M", old_mode="100644", new_mode="100644",
                  old_blob="1" * 40, new_blob="2" * 40)
    values.update(changes)
    return values


def candidate(**changes):
    values = dict(base_sha=BASE, head_sha=HEAD, tree_sha="3" * 40,
                  patch_sha256=hashlib.sha256(PATCH).hexdigest(),
                  changes=[change()])
    values.update(changes)
    return values


def verify(document=None, patch=PATCH, ancestry_ok=True, trusted=None):
    return proposal.verify_candidate(
        trusted or scope(), proposal.parse_candidate(document or candidate()),
        patch, ancestry_ok)


class ScopeAuthority(unittest.TestCase):
    def test_issue_contract_is_repository_and_content_bound(self):
        base = proposal.issue_contract_sha256(REPO, ISSUE)
        self.assertEqual(base, proposal.issue_contract_sha256(
            REPO, dict(ISSUE, labels=["ai-task", "enhancement"])))
        self.assertNotEqual(base, proposal.issue_contract_sha256(
            OTHER_REPO, ISSUE))
        for changed in (dict(ISSUE, title="Other"), dict(ISSUE, body=""),
                        dict(ISSUE, labels=["ai-task"])):
            self.assertNotEqual(base, proposal.issue_contract_sha256(REPO, changed))

    def test_scope_requires_exact_head_owner_approval(self):
        with self.assertRaisesRegex(ValueError, "exact candidate head"):
            scope(approval_head_sha=BASE)

    def test_unauthorised_scope_is_rejected_field_by_field(self):
        trusted = scope()
        for presented, message in (
                (scope(repo=OTHER_REPO), "trusted repository"),
                (scope(issue=320), "trusted issue contract"),
                (scope(contract_sha256="f" * 64), "contract changed"),
                (scope(base_sha="d" * 40), "trusted base"),
                (scope(head_sha="d" * 40, approval_head_sha="d" * 40),
                 "exact reviewed head"),
                (scope(owner="someone"), "trusted owner")):
            with self.assertRaisesRegex(ValueError, message):
                proposal.authorise(presented, trusted)

    def test_authorise_returns_trusted_not_presented_scope(self):
        presented = scope()
        accepted = proposal.authorise(presented, scope())
        self.assertEqual(accepted.document(), scope().document())

    def test_forged_approval_cannot_replace_the_trusted_approval(self):
        trusted = scope()
        forged = scope(approval_id=999)
        with self.assertRaisesRegex(ValueError, "stale or not the trusted approval"):
            proposal.authorise(forged, trusted)

    def test_allowlist_cannot_be_widened(self):
        trusted = scope()
        widened = scope(paths=[PATH, ".github/workflows/central-ai-task.yml"])
        with self.assertRaisesRegex(ValueError, "widened or changed"):
            proposal.authorise(widened, trusted)

    def test_allowlist_is_exact_workflow_filenames(self):
        for paths in ([], [".github/workflows/*.yml"],
                      [".github/workflows/../workflows/x.yml"],
                      ["scripts/opencode-ai-task/validate-changes.sh"],
                      [PATH, PATH]):
            with self.assertRaises(ValueError):
                scope(paths=paths)

    def test_ordinary_consumer_repository_cannot_reuse_central_scope(self):
        consumer = scope(repo=OTHER_REPO)
        with self.assertRaisesRegex(ValueError, "trusted repository"):
            proposal.authorise(consumer, scope())

    def test_presented_scope_ignores_authority_looking_metadata(self):
        document = scope().document()
        document.update({"authorised": True, "release": True,
                         "validated": True, "executable": True})
        presented = proposal.parse_scope(document)
        self.assertEqual(proposal.authorise(presented, scope()).document(),
                         scope().document())


class CandidateVerification(unittest.TestCase):
    def test_authorised_inert_proposal_is_accepted(self):
        result = verify()
        record = proposal.assert_inert(result.inert_record())
        self.assertEqual(record["head_sha"], HEAD)
        self.assertEqual(record["paths"], [PATH])
        self.assertFalse(record["executable"])
        self.assertFalse(record["publishable"])
        self.assertFalse(record["validated"])
        self.assertFalse(record["releasable"])

    def test_candidate_cannot_execute_or_release_itself(self):
        document = candidate()
        document.update({"execute": True, "release": True, "merge": True,
                         "authorised": True, "validated": True})
        record = verify(document).inert_record()
        for field in ("executable", "publishable", "validated", "releasable"):
            self.assertFalse(record[field])
        tampered = dict(record, executable=True)
        with self.assertRaisesRegex(ValueError, "cannot be executable"):
            proposal.assert_inert(tampered)

    def test_protected_path_escape_is_rejected(self):
        for changed in (change(path=".github/workflows/other.yml"),
                        change(path="scripts/opencode-ai-task/publish-pr.sh"),
                        change(path=".github/workflows/../workflows/x.yml")):
            with self.assertRaisesRegex(ValueError, "outside the authorised allowlist"):
                verify(candidate(changes=[changed]))

    def test_incomplete_or_extra_diff_is_rejected(self):
        trusted = scope(paths=[PATH, SECOND])
        with self.assertRaisesRegex(ValueError, "not the complete"):
            verify(candidate(patch_sha256=hashlib.sha256(
                patch_for(PATH, SECOND)).hexdigest()),
                patch=patch_for(PATH, SECOND), trusted=trusted)
        with self.assertRaisesRegex(ValueError, "outside the authorised allowlist"):
            verify(candidate(changes=[change(), change(path=SECOND)]))

    def test_rename_delete_executable_and_symlink_are_rejected(self):
        for changed, message in (
                (change(status="R100"), "only modify"),
                (change(status="D"), "only modify"),
                (change(new_mode="100755"), "non-executable"),
                (change(new_mode="120000"), "non-executable"),
                (change(old_mode="160000"), "non-executable")):
            with self.assertRaisesRegex(ValueError, message):
                verify(candidate(changes=[changed]))

    def test_duplicate_and_unchanged_entries_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "more than once"):
            verify(candidate(changes=[change(), change()]))
        with self.assertRaisesRegex(ValueError, "does not change"):
            verify(candidate(changes=[change(new_blob="1" * 40)]))

    def test_base_head_ancestry_and_patch_are_bound(self):
        for document, message in (
                (candidate(base_sha="d" * 40), "authorised base"),
                (candidate(head_sha="d" * 40), "exact approved head"),
                (candidate(patch_sha256="f" * 64), "manifest digest")):
            with self.assertRaisesRegex(ValueError, message):
                verify(document)
        with self.assertRaisesRegex(ValueError, "not an ancestor"):
            verify(ancestry_ok=False)
        with self.assertRaisesRegex(ValueError, "patch is missing"):
            verify(patch=b"")

    def test_patch_content_cannot_escape_the_manifest(self):
        escaped = PATCH.replace(PATH.encode(), b".github/workflows/other.yml")
        with self.assertRaisesRegex(ValueError, "authorised path set"):
            verify(patch=escaped)
        with self.assertRaisesRegex(ValueError, "conflict markers"):
            verify(patch=PATCH + b"<<<<<<< HEAD\n")
        with self.assertRaisesRegex(ValueError, "changes modes"):
            verify(patch=PATCH + b"new mode 100755\n")
        renamed = PATCH.replace(
            f"diff --git a/{PATH} b/{PATH}".encode(),
            f"diff --git a/{PATH} b/.github/workflows/other.yml".encode())
        with self.assertRaisesRegex(ValueError, "renames a file"):
            verify(patch=renamed)

    def test_checkpoint_without_changes_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "explicit changes"):
            verify(candidate(changes=[]))

    def test_revision_needs_a_new_exact_head_approval(self):
        revised = proposal.revise(scope(), REVISED, REVISED, 502)
        with self.assertRaisesRegex(ValueError, "exact approved head"):
            verify(trusted=revised)
        with self.assertRaisesRegex(ValueError, "exact head"):
            proposal.revise(scope(), REVISED, HEAD, 502)
        with self.assertRaisesRegex(ValueError, "must change the head"):
            proposal.revise(scope(), HEAD, HEAD, 502)
        accepted = verify(candidate(head_sha=REVISED), trusted=revised)
        self.assertEqual(accepted.inert_record()["approval_id"], 502)

    def test_presented_scope_cannot_substitute_for_trusted_revision(self):
        stale = scope()
        revised = proposal.revise(scope(), REVISED, REVISED, 502)
        with self.assertRaisesRegex(ValueError, "exact reviewed head"):
            proposal.authorise(stale, revised)

    def test_inert_record_is_not_a_publication_artifact(self):
        record = verify().inert_record()
        self.assertEqual(record["kind"], "protected-workflow-proposal")
        self.assertNotIn("validated_out", record)
        self.assertNotIn("meta", record)
        self.assertEqual(record["release_authority"],
                         "existing-trusted-merge-gate")


if __name__ == "__main__":
    unittest.main()
