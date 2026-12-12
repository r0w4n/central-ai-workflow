#!/usr/bin/env python3
"""Fail-closed scope check for automatic CI remediation on a reconstructed tree.

Scope is the original PR's changed paths, optionally extended by an explicit
owner contract field. This is a path boundary, not proof of semantic relevance.
"""
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adversarial-review"))
import issue_contract

SHA = re.compile(r"[0-9a-f]{40}")
DOC_ONLY = re.compile(
    r"(?im)^\s*(?:[-*]\s+)?(?:(?:change|modify|edit|update)\s+documentation\s+only\b|documentation[- ]only\b)"
)
SCOPE_LINE = re.compile(r"(?im)^\s*(?:[-*]\s+)?Remediation allowed paths:\s*(\[[^\r\n]*\])\s*$")


class ScopeViolation(ValueError):
    pass


def safe_path(path):
    return (isinstance(path, str) and bool(path) and "\\" not in path
            and not any(ord(ch) < 32 for ch in path)
            and not path.startswith("/") and
            all(part not in ("", ".", "..") for part in path.split("/"))
            and not any(ch in path for ch in "*?[]"))


def documentation_path(path):
    return safe_path(path) and (
        (path.startswith("docs/") and PurePosixPath(path).suffix.lower() == ".md")
        or path in {"README.md", "CHANGELOG.md", "CONTRIBUTING.md"}
    )


def declared_scope(contract):
    # Only the verified issue body supplies a machine-readable extension.
    # Owner comments can restrict the scope but cannot silently extend it.
    body = contract["body"]
    comments = contract.get("comments", [])
    owner_text = "\n".join([body, *(c["body"] for c in comments if isinstance(c, dict))])
    lines = SCOPE_LINE.findall(body)
    if len(lines) > 1:
        raise ScopeViolation("Multiple remediation path declarations")
    if re.search(r"(?im)^\s*(?:[-*]\s+)?Remediation allowed paths:", body) and not lines:
        raise ScopeViolation("Malformed remediation path declaration")
    extra = set()
    if lines:
        try:
            values = json.loads(lines[0])
        except ValueError as exc:
            raise ScopeViolation("Invalid remediation path JSON") from exc
        if not isinstance(values, list) or not all(safe_path(p) for p in values):
            raise ScopeViolation("Remediation paths must be exact repository-relative paths")
        extra = set(values)
    return bool(DOC_ONLY.search(owner_text)), extra


def enforce_scope(contract, original_paths, candidate_paths):
    docs_only, extra = declared_scope(contract)
    allowed = set(original_paths) | extra
    outside = set(candidate_paths) - allowed
    if docs_only:
        outside |= {p for p in candidate_paths if not documentation_path(p)}
    if outside:
        # Paths are untrusted; JSON escapes control characters for safe logs.
        raise ScopeViolation("Remediation would exceed issue/PR path scope: "
                             + json.dumps(sorted(outside), ensure_ascii=True))


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], timeout=40)


def merge_base(root, left, right):
    return git(root, "merge-base", left, right).decode().strip()


def changed(root, base, head):
    return {os.fsdecode(p) for p in git(root, "diff", "--no-renames", "--name-only",
                                        "-z", base, head).split(b"\0") if p}


def load_contract(repo, issue, pr):
    marker = issue_contract.marker_from_pr(pr.get("body"))
    if marker:
        contract, _ = issue_contract.load(repo, issue, *marker)
        return contract
    # Compatibility for pre-claim PRs. No agent artifact or PR prose is an
    # authority for expanding the scope. Legacy issues lack a frozen snapshot.
    live = issue_contract.api(f"repos/{repo}/issues/{issue}")
    issue_contract.require(live.get("state") == "open" and not live.get("pull_request"),
                           "Legacy linked issue is not open")
    return {"body": live["body"], "comments": []}


def check(root, repo, pr_number, issue, original, target):
    issue_contract.require(bool(SHA.fullmatch(original)), "Invalid original head")
    pr = issue_contract.api(f"repos/{repo}/pulls/{pr_number}")
    issue_contract.require(
        pr.get("state") == "open" and not pr.get("merged")
        and pr["head"]["sha"] == original
        and pr["head"]["ref"] == f"ai/issue-{issue}"
        and pr["head"]["repo"]["full_name"] == repo
        and pr["base"]["repo"]["full_name"] == repo,
        "Remediation PR snapshot changed")
    base = pr["base"]["sha"]
    issue_contract.require(bool(SHA.fullmatch(base)), "Invalid PR base")
    contract = load_contract(repo, issue, pr)
    original_base = merge_base(root, base, original)
    original_paths = changed(root, original_base, original)
    # In normal remediation the candidate descends from the original head.
    # A conflict repair may instead reconstruct the tree on the pinned target.
    candidate = git(root, "rev-parse", "HEAD").decode().strip()
    if merge_base(root, original, candidate) == original:
        candidate_base = original_base
    else:
        issue_contract.require(bool(SHA.fullmatch(target)) and
                               merge_base(root, target, candidate) == target,
                               "Remediation candidate ancestry could not be verified")
        candidate_base = target
    enforce_scope(contract, original_paths, changed(root, candidate_base, candidate))


def main():
    try:
        check(sys.argv[1], os.environ["GITHUB_REPOSITORY"], int(os.environ["PR_NUMBER"]),
              int(os.environ["ISSUE_NUMBER"]), os.environ["BASE_SHA"], os.environ.get("TARGET_SHA", ""))
    except ScopeViolation as exc:
        print(f"Scope blocked: {exc}", file=sys.stderr)
        return 3
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(f"Could not verify remediation scope ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("Remediation path scope verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
