#!/usr/bin/env python3
"""Trusted scope for protected Central workflow proposals (#319).

This module separates permission to *produce and present* a candidate patch
from permission to publish, execute, approve, promote or merge it. It is pure
policy: a trusted caller supplies the owner authorisation and the candidate
manifest; this module never runs a candidate workflow, never holds a
credential and never grants release authority.

Two documents are deliberately separate:

* The **trusted scope** is derived by the caller from protected state:
  repository, frozen issue contract digest, exact base/head, owner login,
  exact-head owner approval and an explicit workflow path allowlist. It is
  never read from candidate text.
* The **candidate manifest** is untrusted artifact data. It can describe the
  proposed tree and diff, but authority-looking fields are ignored: parsing
  keeps only the known structural keys, and every decision is re-derived from
  the trusted scope.

``authorise`` returns the trusted scope, never the presented one. A stale,
forged or widened proposal therefore fails closed or is discarded rather than
becoming authority. The existing trusted validation, merge gate and native
protection remain the only release path.
"""
import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, replace

SCHEMA = 1
MAX_PATHS = 20
REGULAR_FILE = "100644"
MODIFIED = "M"

REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
WORKFLOW = re.compile(r"^\.github/workflows/[A-Za-z0-9_-]+\.ya?ml$")
OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")
OBJECT_ID = re.compile(r"^[0-9a-f]{40,64}$")
DIFF_HEADER = re.compile(rb"^diff --git a/(\S+) b/(\S+)$", re.M)
UNSAFE_PATCH = re.compile(
    rb"^(?:new file mode|deleted file mode|old mode|new mode|"
    rb"rename from|rename to|similarity index|dissimilarity index) ",
    re.M)
CONFLICT_MARKER = re.compile(rb"^(?:<{7}|={7}|>{7})(?: |$)", re.M)


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def sha(value, name):
    require(isinstance(value, str) and FULL_SHA.fullmatch(value),
            f"{name} must be a full lowercase 40-character commit SHA")
    return value


def object_id(value, name):
    require(isinstance(value, str) and OBJECT_ID.fullmatch(value),
            f"{name} must be a full lowercase Git object id")
    return value


def repository(value):
    require(isinstance(value, str) and REPOSITORY.fullmatch(value),
            "Invalid repository")
    return value


def login(value):
    require(isinstance(value, str) and OWNER.fullmatch(value),
            "Invalid GitHub login")
    return value


def workflow_paths(values):
    require(isinstance(values, (list, tuple)) and values,
            "At least one proposal path is required")
    require(len(values) <= MAX_PATHS, "Too many proposal paths")
    result = []
    for value in values:
        require(isinstance(value, str) and WORKFLOW.fullmatch(value),
                f"Proposal path '{value}' is not an exact workflow filename")
        result.append(value)
    require(len(set(result)) == len(result), "Duplicate proposal path")
    return tuple(sorted(result))


def patch_paths(patch):
    """Extract the exact file set from an untrusted unified diff."""
    require(isinstance(patch, (bytes, bytearray)) and patch,
            "Candidate patch is missing")
    raw = bytes(patch)
    require(not UNSAFE_PATCH.search(raw),
            "Candidate patch creates, deletes, renames or changes modes")
    require(not CONFLICT_MARKER.search(raw),
            "Candidate patch contains conflict markers")
    headers = DIFF_HEADER.findall(raw)
    require(headers, "Candidate patch has no file diff")
    paths = []
    for old, new in headers:
        require(old == new, "Candidate patch renames a file")
        try:
            paths.append(new.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError("Candidate patch path is not UTF-8") from exc
    require(len(set(paths)) == len(paths),
            "Candidate patch repeats a path")
    return set(paths)


def issue_contract_sha256(repo, issue):
    """Digest the frozen issue contract, bound to its repository."""
    repository(repo)
    require(isinstance(issue, dict), "Invalid issue")
    number = issue.get("number")
    require(type(number) is int and number > 0, "Invalid issue number")
    labels = sorted(label if isinstance(label, str) else (label.get("name") or "")
                    for label in issue.get("labels") or [])
    return digest({
        "repository": repo,
        "number": number,
        "title": issue.get("title") or "",
        "body": issue.get("body") or "",
        "labels": labels,
    })


@dataclass(frozen=True)
class Scope:
    """Owner-authorised presentation scope for one protected proposal."""

    repository: str
    issue: int
    contract_sha256: str
    base_sha: str
    head_sha: str
    owner: str
    approval_head_sha: str
    approval_id: int
    paths: tuple

    def __post_init__(self):
        repository(self.repository)
        require(type(self.issue) is int and self.issue > 0, "Invalid issue number")
        require(isinstance(self.contract_sha256, str)
                and DIGEST.fullmatch(self.contract_sha256),
                "Invalid issue contract digest")
        sha(self.base_sha, "base")
        sha(self.head_sha, "head")
        login(self.owner)
        sha(self.approval_head_sha, "approved head")
        require(type(self.approval_id) is int and self.approval_id > 0,
                "Invalid owner approval id")
        require(self.base_sha != self.head_sha,
                "A proposal must change the head")
        require(self.approval_head_sha == self.head_sha,
                "Owner approval is not for the exact candidate head")
        require(tuple(self.paths) == workflow_paths(list(self.paths)),
                "Proposal paths are not normalised")

    def document(self):
        return {
            "schema": SCHEMA,
            "repository": self.repository,
            "issue": self.issue,
            "contract_sha256": self.contract_sha256,
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "owner": self.owner,
            "approval_head_sha": self.approval_head_sha,
            "approval_id": self.approval_id,
            "paths": list(self.paths),
        }


def trusted_scope(repo, issue, contract_sha256, base_sha, head_sha, owner,
                  approval_head_sha, approval_id, paths):
    """Build a scope from identities the caller re-derived from protected state."""
    return Scope(repo, issue, contract_sha256, base_sha, head_sha, owner,
                 approval_head_sha, approval_id, workflow_paths(paths))


def parse_scope(document):
    """Parse an untrusted presented scope; unknown keys are discarded."""
    require(isinstance(document, dict), "Invalid scope document")
    return Scope(
        document.get("repository"),
        document.get("issue"),
        document.get("contract_sha256"),
        document.get("base_sha"),
        document.get("head_sha"),
        document.get("owner"),
        document.get("approval_head_sha"),
        document.get("approval_id"),
        tuple(document.get("paths") or ()),
    )


def authorise(presented, trusted):
    """Accept a presented scope only if it equals the trusted scope.

    Returns ``trusted``: candidate-provided metadata is never the authority,
    even when it happens to match.
    """
    require(isinstance(presented, Scope) and isinstance(trusted, Scope),
            "Invalid scope")
    require(presented.repository == trusted.repository,
            "Proposal repository does not match the trusted repository")
    require(presented.issue == trusted.issue,
            "Proposal issue does not match the trusted issue contract")
    require(presented.contract_sha256 == trusted.contract_sha256,
            "Proposal issue contract changed")
    require(presented.base_sha == trusted.base_sha,
            "Proposal base does not match the trusted base")
    require(presented.head_sha == trusted.head_sha,
            "Proposal head does not match the exact reviewed head")
    require(presented.approval_head_sha == trusted.approval_head_sha
            and presented.approval_id == trusted.approval_id,
            "Owner approval is stale or not the trusted approval")
    require(presented.owner == trusted.owner,
            "Proposal owner does not match the trusted owner")
    require(tuple(presented.paths) == tuple(trusted.paths),
            "Proposal path allowlist was widened or changed")
    return trusted


def revise(trusted, head_sha, approval_head_sha, approval_id):
    """Create a revision scope; it must carry a fresh exact-head approval."""
    require(isinstance(trusted, Scope), "Invalid scope")
    require(sha(head_sha, "head") != trusted.head_sha,
            "A revision must change the head")
    require(approval_head_sha == head_sha,
            "A revision requires owner approval of its exact head")
    return replace(trusted, head_sha=head_sha,
                   approval_head_sha=approval_head_sha,
                   approval_id=approval_id)


@dataclass(frozen=True)
class Change:
    path: str
    status: str
    old_mode: str
    new_mode: str
    old_blob: str
    new_blob: str


@dataclass(frozen=True)
class Candidate:
    base_sha: str
    head_sha: str
    tree_sha: str
    patch_sha256: str
    changes: tuple


def parse_candidate(document):
    """Parse untrusted candidate metadata, keeping only structural fields."""
    require(isinstance(document, dict), "Invalid candidate manifest")
    changes = []
    for row in document.get("changes") or ():
        require(isinstance(row, dict), "Invalid candidate change")
        changes.append(Change(
            row.get("path"), row.get("status"), row.get("old_mode"),
            row.get("new_mode"), row.get("old_blob"), row.get("new_blob")))
    return Candidate(document.get("base_sha"), document.get("head_sha"),
                     document.get("tree_sha"), document.get("patch_sha256"),
                     tuple(changes))


@dataclass(frozen=True)
class Proposal:
    scope: Scope
    tree_sha: str
    patch_sha256: str

    def inert_record(self):
        """The only record this module can present: never a release artifact."""
        return {
            "schema": SCHEMA,
            "kind": "protected-workflow-proposal",
            "repository": self.scope.repository,
            "issue": self.scope.issue,
            "contract_sha256": self.scope.contract_sha256,
            "base_sha": self.scope.base_sha,
            "head_sha": self.scope.head_sha,
            "tree_sha": self.tree_sha,
            "patch_sha256": self.patch_sha256,
            "paths": list(self.scope.paths),
            "approval_id": self.scope.approval_id,
            "executable": False,
            "publishable": False,
            "validated": False,
            "releasable": False,
            "release_authority": "existing-trusted-merge-gate",
        }


def verify_candidate(scope, candidate, patch, ancestry_ok):
    """Check one inert candidate against an authorised scope.

    ``ancestry_ok`` is a decision the caller makes with Git after resolving the
    real commits; it is not read from the artifact. The returned proposal can
    only be presented and inspected. Running, publishing or merging it needs
    the separate trusted release path.
    """
    require(isinstance(scope, Scope), "Invalid scope")
    require(isinstance(candidate, Candidate), "Invalid candidate manifest")
    require(ancestry_ok is True,
            "Base commit is not an ancestor of the candidate head")
    require(candidate.base_sha == scope.base_sha,
            "Candidate base does not match the authorised base")
    sha(candidate.head_sha, "candidate head")
    require(candidate.head_sha == scope.head_sha,
            "Candidate head does not match the exact approved head")
    object_id(candidate.tree_sha, "candidate tree")
    require(isinstance(patch, (bytes, bytearray)) and patch,
            "Candidate patch is missing")
    require(patch_paths(patch) == set(scope.paths),
            "Candidate patch does not match the authorised path set")
    require(isinstance(candidate.patch_sha256, str)
            and DIGEST.fullmatch(candidate.patch_sha256),
            "Invalid candidate patch digest")
    require(hashlib.sha256(patch).hexdigest() == candidate.patch_sha256,
            "Candidate patch does not match its manifest digest")
    require(candidate.changes, "A proposal must contain explicit changes")

    seen = set()
    for change in candidate.changes:
        require(change.path in scope.paths,
                f"Candidate changes a path outside the authorised allowlist: {change.path}")
        require(change.path not in seen,
                f"Candidate changes {change.path} more than once")
        seen.add(change.path)
        require(change.status == MODIFIED,
                "A proposal may only modify existing workflow files")
        require(change.old_mode == REGULAR_FILE and change.new_mode == REGULAR_FILE,
                "A proposal workflow must remain a regular non-executable file")
        object_id(change.old_blob, "old blob")
        object_id(change.new_blob, "new blob")
        require(change.old_blob != change.new_blob,
                f"Candidate does not change {change.path}")
    require(seen == set(scope.paths),
            "Candidate diff is not the complete authorised change set")
    return Proposal(scope, candidate.tree_sha, candidate.patch_sha256)


def assert_inert(record):
    """Fail closed if a presented record ever claims release authority."""
    require(isinstance(record, dict), "Invalid proposal record")
    require(record.get("kind") == "protected-workflow-proposal",
            "Record is not a protected proposal")
    for field in ("executable", "publishable", "validated", "releasable"):
        require(record.get(field) is False,
                f"Protected proposal cannot be {field}")
    require(record.get("release_authority") == "existing-trusted-merge-gate",
            "Protected proposal cannot own release authority")
    return record


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)

    contract = commands.add_parser("contract")
    contract.add_argument("--repository", required=True)
    contract.add_argument("--issue", required=True)

    verify = commands.add_parser("verify")
    verify.add_argument("--scope", required=True,
                        help="presented scope to check")
    verify.add_argument("--trusted-scope", required=True,
                        help="scope re-derived from protected state")
    verify.add_argument("--candidate", required=True)
    verify.add_argument("--patch", required=True)
    verify.add_argument("--ancestry-ok", required=True,
                        choices=("true", "false"))

    args = parser.parse_args(argv)
    try:
        if args.command == "contract":
            print(issue_contract_sha256(args.repository, load(args.issue)))
            return 0
        scope = authorise(parse_scope(load(args.scope)),
                          parse_scope(load(args.trusted_scope)))
        with open(args.patch, "rb") as handle:
            patch = handle.read()
        proposal = verify_candidate(
            scope, parse_candidate(load(args.candidate)), patch,
            args.ancestry_ok == "true")
        record = assert_inert(proposal.inert_record())
        print(json.dumps(record, sort_keys=True))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
