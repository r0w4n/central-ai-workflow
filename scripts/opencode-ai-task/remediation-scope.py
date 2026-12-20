#!/usr/bin/env python3
"""Fail-closed scope check for automatic CI remediation on a reconstructed tree.

Scope is the first completed implementation's changed paths, optionally
extended by an explicit frozen owner contract field. This is a path boundary,
not proof of semantic relevance.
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
    r"(?im)^[ \t]*(?:[-*][ \t]+|\d+\.[ \t]+)?(?:\*\*)?"
    r"(?:(?:change|modify|edit|update)[ \t]+(?:the[ \t]+)?documentation[ \t]+only\b"
    r"|only[ \t]+(?:change|modify|edit|update)[ \t]+(?:the[ \t]+)?documentation\b"
    r"|(?:change|modify|edit|update)[ \t]+only[ \t]+(?:the[ \t]+)?documentation\b"
    r"|(?:only[ \t]+documentation|documentation[- ]only)\b)"
)
SCOPE_PREFIX = re.compile(r"(?i)^[ \t]*(?:[-*][ \t]+)?Remediation allowed paths[ \t]*:")
SCOPE_LINE = re.compile(r"(?i)^[ \t]*(?:[-*][ \t]+)?Remediation allowed paths:[ \t]*(\[[^\r\n]*\])[ \t]*$")
MAX_QA_PATHS = 10
MAX_MANIFEST_BYTES = 1_000_000
MAX_REGISTERED_TESTS = 5000
COMPLETED = re.compile(
    r"<!-- central-ai-implementation issue=([1-9][0-9]*) phase=completed "
    r"attempt=[1-9][0-9]* max=[1-9][0-9]* head=([0-9a-f]{40}) checkpoint=none run=[1-9][0-9]* -->"
)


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
    declarations = [line for line in body.splitlines() if SCOPE_PREFIX.match(line)]
    if len(declarations) > 1:
        raise ScopeViolation("Multiple remediation path declarations")
    extra = set()
    if declarations:
        match = SCOPE_LINE.fullmatch(declarations[0])
        if not match:
            raise ScopeViolation("Malformed remediation path declaration")
        try:
            values = json.loads(match[1])
        except ValueError as exc:
            raise ScopeViolation("Invalid remediation path JSON") from exc
        if not isinstance(values, list) or not all(safe_path(p) for p in values):
            raise ScopeViolation("Remediation paths must be exact repository-relative paths")
        extra = set(values)
    return bool(DOC_ONLY.search(owner_text)), extra


def enforce_scope(contract, original_paths, candidate_paths, qa=None):
    docs_only, extra = declared_scope(contract)
    allowed = set(original_paths) | extra
    outside = set(candidate_paths) - allowed
    if qa:
        # Validate every changed declared manifest, including one that is
        # already inside the original path scope: path membership alone must
        # never permit weakening registered QA coverage. Compare with the
        # registration base as well, because a remediation can revert the
        # original change and make the cumulative diff look unchanged.
        registrations = (set(candidate_paths)
                         | changed(qa["root"], qa["registration_base"],
                                   qa["candidate"])) & qa["paths"]
        if registrations:
            enforce_registrations(qa["root"], registrations, qa["candidate"],
                                  qa["registration_base"], qa["associated"])
            outside -= registrations
        # A conflict reconstruction is based on the target, not the pull
        # request head, so the correction check alone cannot see a reverted
        # registration. Keep the pull-request snapshot as an additional floor.
        preserved = qa.get("preserved_base") or qa["registration_base"]
        # Both the target and the pull-request snapshot can own runnable
        # registrations; a conflict candidate must not leave either stale.
        for snapshot in sorted({qa["registration_base"], preserved}):
            require_runnable_registrations(qa["root"], qa["paths"],
                                           qa["candidate"], snapshot)
        if preserved != qa["registration_base"]:
            preserve_registrations(qa["root"], qa["paths"], qa["candidate"], preserved,
                                   qa["registration_base"], qa["introduced_base"])
    if docs_only:
        outside |= {p for p in candidate_paths if not documentation_path(p)}
    if outside:
        # Paths are untrusted; JSON escapes control characters for safe logs.
        raise ScopeViolation("Remediation would exceed issue/PR path scope: "
                             + json.dumps(sorted(outside), ensure_ascii=True))


def qa_paths(value):
    """Parse the consumer-declared exact QA registration manifest paths."""
    if value is None or value == "":
        return set()
    try:
        rows = json.loads(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise ScopeViolation("Invalid QA registration path configuration") from exc
    if (not isinstance(rows, list) or len(rows) > MAX_QA_PATHS
            or not all(safe_path(path) for path in rows)):
        raise ScopeViolation("QA registration paths must be exact repository-relative paths")
    if len(set(rows)) != len(rows):
        raise ScopeViolation("Duplicate QA registration path")
    return set(rows)


def object_bytes(root, sha, path):
    """Read one exact Git object, never the working tree, with a size bound."""
    try:
        size = int(git(root, "cat-file", "-s", f"{sha}:{path}").decode().strip())
    except (subprocess.CalledProcessError, ValueError) as exc:
        raise ScopeViolation(f"QA registration {path} is missing from {sha[:12]}") from exc
    if size > MAX_MANIFEST_BYTES:
        raise ScopeViolation(f"QA registration {path} exceeds the trusted size bound")
    return git(root, "show", f"{sha}:{path}")


def registration(root, sha, path):
    """The ordered test list of a declarative v1 QA manifest."""
    raw = object_bytes(root, sha, path)
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ScopeViolation(f"QA registration {path} is not valid JSON") from exc
    if (not isinstance(value, dict) or set(value) != {"version", "tests"}
            or value.get("version") != 1 or not isinstance(value.get("tests"), list)
            or len(value["tests"]) > MAX_REGISTERED_TESTS
            or not all(safe_path(test) for test in value["tests"])
            or len(set(value["tests"])) != len(value["tests"])):
        raise ScopeViolation(f"QA registration {path} does not match the declarative v1 contract")
    return value["tests"]


def tracked_file(root, sha, path):
    """Whether path is a regular file blob in the exact tree at sha.

    Symlinks and submodules are blobs/commits in Git too, so the mode is
    checked rather than only the object type.
    """
    try:
        entry = git(root, "ls-tree", "-z", sha, "--", path)
    except subprocess.CalledProcessError:
        return False
    record = entry.split(b"\0", 1)[0]
    if not record:
        return False
    fields = record.split(b"\t", 1)[0].split(b" ")
    return (len(fields) == 3 and fields[0] in (b"100644", b"100755")
            and fields[1] == b"blob")


def enforce_registrations(root, paths, candidate, registration_base, associated):
    """Permit coverage-preserving corrections and task-associated additions.

    Both manifests are read from exact Git objects, never the working tree. An
    existing entry that is still a regular file in the candidate is runnable
    coverage: it may not be removed, and retained entries may not be
    reordered. A stale entry (no longer a file in the candidate) may be
    corrected, but the registration count may not decrease, so it must be
    replaced rather than merely dropped. Every added entry must be a path the
    task already touched or was authorised to touch and a regular file in the
    exact candidate tree.
    """
    for path in sorted(paths):
        before = registration(root, registration_base, path)
        after = registration(root, candidate, path)
        # A manifest already changed by the original implementation (or an
        # earlier checkpoint) need not change again during remediation.
        if before == after:
            continue
        before_set, after_set = set(before), set(after)
        retained_before = [test for test in before if test in after_set]
        retained_after = [test for test in after if test in before_set]
        if retained_after != retained_before:
            raise ScopeViolation(f"QA registration {path} reorders retained tests")
        removed = [test for test in before if test not in after_set]
        for test in removed:
            if tracked_file(root, candidate, test):
                raise ScopeViolation(
                    f"QA registration {path} removes a test that still exists in the candidate")
        added = [test for test in after if test not in before_set]
        if len(added) < len(removed):
            raise ScopeViolation(
                f"QA registration {path} removes more registrations than it adds")
        for test in added:
            if test not in associated:
                raise ScopeViolation(f"QA registration {path} adds an unassociated test")
            if not tracked_file(root, candidate, test):
                raise ScopeViolation(
                    f"QA registration {path} adds a path that is not a file in the candidate")


def require_runnable_registrations(root, paths, candidate, snapshot):
    """A runnable registration may not silently become a stale entry.

    Deleting a registered test file without correcting its manifest leaves a
    registration that no longer runs. The manifest path need not change for
    this check, so it is evaluated for every declared manifest.
    """
    for path in sorted(paths):
        if not tracked_file(root, snapshot, path):
            continue
        before = registration(root, snapshot, path)
        after = set(registration(root, candidate, path))
        for test in before:
            if (test in after and tracked_file(root, snapshot, test)
                    and not tracked_file(root, candidate, test)):
                raise ScopeViolation(
                    f"QA registration {path} keeps a test that is no longer "
                    "a file in the candidate")


def preserve_registrations(root, paths, candidate, preserved_base,
                           registration_base, introduced_base):
    """A conflict reconstruction may not silently drop PR-introduced coverage.

    The correction check compares the candidate with the target branch it was
    reconstructed on. Entries that already existed at the pull request's branch
    point are target-owned: the target may legitimately remove them. Entries the
    pull request introduced must either survive, or a still-runnable one must
    stay registered, or the registration must be replaced by an added entry
    (validated by the correction check).
    """
    for path in sorted(paths):
        if not tracked_file(root, preserved_base, path):
            continue
        before = registration(root, preserved_base, path)
        start = (registration(root, introduced_base, path)
                 if tracked_file(root, introduced_base, path) else [])
        after = registration(root, candidate, path)
        after_set = set(after)
        introduced = [test for test in before if test not in set(start)]
        missing = [test for test in introduced if test not in after_set]
        for test in missing:
            if tracked_file(root, candidate, test):
                raise ScopeViolation(
                    f"QA registration {path} drops a still-runnable test "
                    "from the pull-request snapshot")
        if not missing:
            continue
        base = (registration(root, registration_base, path)
                if tracked_file(root, registration_base, path) else [])
        # A surviving PR registration is not a replacement for another one.
        # Only entries new relative to both snapshots can replace a missing
        # registration; the correction check validates their association and
        # file existence.
        before_set, base_set = set(before), set(base)
        replacements = [test for test in after
                        if test not in before_set and test not in base_set]
        if len(replacements) < len(missing):
            raise ScopeViolation(
                f"QA registration {path} drops {len(missing)} pull-request "
                "registration(s) without replacement")


def git(root, *args):
    # Manifest entries are untrusted path strings. Never let Git interpret
    # them as pathspec magic such as ":(top)" or ":(exclude)".
    return subprocess.check_output(
        ["git", "--literal-pathspecs", "-C", root, *args], timeout=40)


def merge_base(root, left, right):
    return git(root, "merge-base", left, right).decode().strip()


def changed(root, base, head):
    return {os.fsdecode(p) for p in git(root, "diff", "--no-renames", "--name-only",
                                        "-z", base, head).split(b"\0") if p}


def comments(repo, number):
    return [c for page in issue_contract.pages(
        f"repos/{repo}/issues/{number}/comments?per_page=100") for c in page]


def bot_comment(c, repo, number):
    user = c.get("user") or {}
    return (user.get("login") == "github-actions[bot]" and user.get("type") == "Bot"
            and c.get("issue_url") == f"https://api.github.com/repos/{repo}/issues/{number}"
            and type(c.get("id")) is int and c["id"] > 0)


def first_line(c):
    return (c.get("body") or "").split("\n", 1)[0]


def load_contract(repo, issue, pr):
    try:
        marker = issue_contract.marker_from_pr(pr.get("body"))
    except ValueError as exc:
        raise ScopeViolation("Malformed or ambiguous PR claim marker") from exc
    claims = [c for c in comments(repo, issue) if bot_comment(c, repo, issue)
              and first_line(c).startswith("<!-- central-ai-issue-claim")]
    matching = [c for c in claims if marker is not None and c["id"] == marker[0]]
    if marker is None or len(matching) != 1:
        # No mutable fallback. A missing marker must not revive live issue
        # text; genuinely pre-claim PRs need owner follow-up as well.
        raise ScopeViolation("A unique frozen issue claim and matching PR marker are required")
    try:
        contract, _ = issue_contract.decode(matching[0], repo, issue, marker[1])
    except ValueError as exc:
        raise ScopeViolation("Frozen issue claim could not be verified") from exc
    return contract


def original_paths(root, repo, pr_number, issue, original, base, contract):
    # The trusted implementation lifecycle's completed sticky comment keeps
    # the original published head. It is intentionally edited by the workflow
    # during initial implementation, so created_at == updated_at is not a
    # valid requirement for this particular record.
    rows = [first_line(c) for c in comments(repo, pr_number)
            if bot_comment(c, repo, pr_number)
            and first_line(c).startswith("<!-- central-ai-implementation ")]
    if len(rows) > 1:
        raise ScopeViolation("Ambiguous original implementation lifecycle")
    completed = COMPLETED.fullmatch(rows[0]) if rows else None
    if rows and (not completed or int(completed[1]) != issue):
        raise ScopeViolation("Original implementation is not verifiably complete")
    if completed:
        head = completed[2]
        if merge_base(root, head, original) != head:
            raise ScopeViolation("Original implementation is not in the current PR history")
        # The early draft is created with a deliberately empty marker commit.
        # Identify it in the original completed head's first-parent history,
        # not in the later remediation head and not by a moving base diff.
        message = f"chore: start AI implementation for issue #{issue}"
        markers = git(root, "log", "--first-parent", "--format=%H",
                      "--fixed-strings", "--grep=" + message, head).decode().splitlines()
        markers = [sha for sha in markers
                   if git(root, "show", "-s", "--format=%B", sha).decode().strip() == message]
        if len(markers) > 1:
            raise ScopeViolation("Ambiguous early implementation base")
        if markers:
            early = markers[0]
            parents = git(root, "show", "-s", "--format=%P", early).decode().split()
            if (len(parents) != 1 or changed(root, parents[0], early)
                    or merge_base(root, parents[0], base) != parents[0]):
                raise ScopeViolation("Early implementation base is not a verified empty draft")
            return changed(root, early, head)
    # Legacy claimed PRs may lack the early lifecycle. Explicit immutable
    # paths can still define their complete allowed set, but never infer an
    # original scope from the current (possibly polluted) PR diff.
    _, extra = declared_scope(contract)
    if extra:
        return set()
    raise ScopeViolation("No verified original implementation baseline; owner follow-up required")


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
    allowed = original_paths(root, repo, pr_number, issue, original, base, contract)
    # In normal remediation the candidate descends from the original head.
    # A conflict repair may instead reconstruct the tree on the pinned target.
    candidate = git(root, "rev-parse", "HEAD").decode().strip()
    if merge_base(root, original, candidate) == original:
        candidate_base = original_base
        registration_base = original
    else:
        issue_contract.require(bool(SHA.fullmatch(target)) and
                               merge_base(root, target, candidate) == target,
                               "Remediation candidate ancestry could not be verified")
        candidate_base = target
        registration_base = target
    qa = None
    configured = qa_paths(os.environ.get("QA_REGISTRATION_PATHS"))
    if configured:
        qa = {"paths": configured, "root": root, "candidate": candidate,
              "registration_base": registration_base,
              "preserved_base": original,
              "introduced_base": original_base,
              "associated": set(allowed) | changed(root, registration_base, candidate)}
    enforce_scope(contract, allowed, changed(root, candidate_base, candidate), qa)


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
