#!/usr/bin/env python3
"""Trusted, text-only adversarial review orchestration. Never execute PR code."""
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

CONTEXT = "Adversarial AI review"
OWNER = "r0w4n"
SHA = re.compile(r"[0-9a-f]{40}")
MAX_EVIDENCE = 180_000
MAX_RESULT = 24_000
ROOT = Path(__file__).resolve().parents[2]

def require(condition, message):
    if not condition:
        raise ValueError(message)

def gh(endpoint, *args):
    return subprocess.check_output(["gh", "api", endpoint, *args], timeout=60)

def api(endpoint):
    return json.loads(gh(endpoint))

def pages(endpoint):
    return json.loads(gh(endpoint, "--paginate", "--slurp"))

def repo():
    value = os.environ["GITHUB_REPOSITORY"]
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", value), "Invalid repository")
    return "repos/" + value

def pr():
    n = os.environ["PR_NUMBER"]
    require(re.fullmatch(r"[1-9][0-9]*", n), "Invalid PR number")
    return api(f"{repo()}/pulls/{n}")

def head(p):
    value = p["head"]["sha"]
    require(SHA.fullmatch(value), "Invalid head")
    return value

def is_ai(p):
    author = p["user"]["login"].lower()
    expected = os.environ["AUTOMATION_PR_AUTHOR"].lower()
    return author == expected or p["head"]["ref"].startswith("ai/issue-")

def check_pr(p):
    require(p["state"] == "open" and not p["merged"], "PR not open")
    require(p["base"]["ref"] == os.environ["APPROVED_BASE"], "Unapproved base")
    require(p["head"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"], "Fork PR")
    require(p["user"]["login"].lower() == os.environ["AUTOMATION_PR_AUTHOR"].lower(), "Unexpected PR author")
    match = re.fullmatch(r"ai/issue-([1-9][0-9]*)", p["head"]["ref"])
    require(match, "Unapproved AI branch")
    require("<!-- central-ai-generated-pr -->" in (p.get("body") or "") or
            re.search(r"Created automatically by OpenCode from issue #[0-9]+", p.get("body") or ""),
            "Missing Central provenance")
    require(not p["draft"], "Draft PR is not ready for acceptance")
    issue = api(f"{repo()}/issues/{match[1]}")
    require(issue["state"] == "open" and issue["user"]["login"].lower() == OWNER
            and not issue.get("pull_request") and bool((issue.get("body") or "").strip()),
            "Linked issue is not active and authorised")
    require((issue.get("status") or {}).get("category") in ("planned", "started"), "Linked issue not in active status")
    return issue

# A short acceptance refers to the latest immutable, trusted PR-specific
# gate notice, not whatever head happens to exist when a queued job starts.
# The old gate notice is supported for PRs opened before this release.
LEGACY_NOTICE = re.compile(
    r"When the functionality and CI pass, request independent code review of this exact commit:\n\n"
    r"`/ai review ([0-9a-f]{40})`\n\nA new commit requires fresh acceptance\. The review does not merge the PR\.")
NOTICE = re.compile(
    r"<!-- adversarial-review-head: ([0-9a-f]{40}) -->\n"
    r"When the functionality and CI pass, comment `/ai review` to request independent code review\.\n\n"
    r"Accepted preview commit: `\1`\. A new commit requires fresh acceptance\. The review does not merge the PR\.")

def latest_notice():
    notes = []
    for page in pages(f"{repo()}/issues/{os.environ['PR_NUMBER']}/comments?per_page=100"):
        for c in page:
            if c["user"]["login"] != "github-actions[bot]" or c["user"]["type"] != "Bot":
                continue
            match = NOTICE.fullmatch(c["body"]) or LEGACY_NOTICE.fullmatch(c["body"])
            if match:
                notes.append((c, match[1]))
    if not notes:
        return None
    return max(notes, key=lambda n: (n[0]["created_at"], n[0]["id"]))

def assert_comment(p):
    cid = os.environ["COMMENT_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", cid), "Invalid comment id")
    c = api(f"{repo()}/issues/comments/{cid}")
    require(os.environ["TRIGGER_ACTOR"].lower() == OWNER and
            c["user"]["login"].lower() == OWNER and c["user"]["type"] == "User",
            "Only authorised human can accept functionality")
    require(c["issue_url"].endswith("/issues/" + os.environ["PR_NUMBER"]), "Comment belongs to different PR")
    require(c["created_at"] == c["updated_at"], "Edited acceptance is not supported")
    command = c["body"].strip()
    if command == "/ai review":
        note = latest_notice()
        require(note is not None, "No trusted review-ready notice; wait for the gate or use the explicit SHA command")
        notice, accepted_sha = note
        require(notice["created_at"] == notice["updated_at"] and notice["created_at"] < c["created_at"],
                "Review-ready notice must precede acceptance; post a fresh /ai review after the gate")
        require(accepted_sha == head(p), "PR head changed after the review-ready notice; review the new preview and retry")
    else:
        require(command == "/ai review " + head(p), "Use /ai review or /ai review followed by the exact current 40-character head SHA")
    return cid

def checks_green(p):
    sha = head(p)
    rows = [r for page in pages(f"{repo()}/commits/{sha}/check-runs?filter=latest&per_page=100")
            for r in page["check_runs"]]
    # Caller specifies real authoritative check names. Unknown or missing names
    # are not treated as success; the review status is not a check run.
    names = json.loads(os.environ["REQUIRED_CHECKS"])
    require(isinstance(names, list) and names and all(isinstance(n, str) and n for n in names), "Configure required CI check names")
    for name in names:
        matches = [r for r in rows if r["name"] == name]
        require(matches and all(r["status"] == "completed" and r["conclusion"] == "success" for r in matches),
                "Authoritative CI is missing, pending or failing; retry after it passes")
    require(p["mergeable"] is True, "PR mergeability is not verified")

def status(sha, state, description):
    require(SHA.fullmatch(sha), "Invalid status SHA")
    gh(f"{repo()}/statuses/{sha}", "-X", "POST", "-f", f"context={CONTEXT}",
       "-f", f"state={state}", "-f", f"description={description[:140]}",
       "-f", f"target_url={os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")

def previous(sha):
    return [r for page in pages(f"{repo()}/commits/{sha}/statuses?per_page=100")
            for r in page if r["context"] == CONTEXT and r["creator"]["login"] == "github-actions[bot]"]

def comment(body):
    gh(f"{repo()}/issues/{os.environ['PR_NUMBER']}/comments", "-X", "POST", "-f", "body=" + body)

def gate():
    p = pr()
    sha = head(p)
    require(p["state"] == "open" and p["base"]["ref"] == os.environ["APPROVED_BASE"], "Not an open PR to approved base")
    require(sha == os.environ["EVENT_HEAD"], "Stale PR event")
    prior = previous(sha)
    if is_ai(p):
        if not prior or prior[0]["description"].startswith("Not a Central AI PR"):
            status(sha, "pending", "Awaiting human functional acceptance and AI review")
        note = latest_notice()
        if note and note[1] == sha and note[0]["created_at"] == note[0]["updated_at"]:
            return
        comment(f"<!-- adversarial-review-head: {sha} -->\n"
                "When the functionality and CI pass, comment `/ai review` to request independent code review.\n\n"
                f"Accepted preview commit: `{sha}`. A new commit requires fresh acceptance. The review does not merge the PR.")
    else:
        # A fork can propose the same commit SHA as an AI PR; it must never
        # mint a non-AI pass on that shared SHA. Only trusted same-repo authors
        # receive the explicit non-AI policy, and existing statuses stay intact.
        require(p["head"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"] and
                p["user"]["login"].lower() in (OWNER, "dependabot[bot]"),
                "Non-AI PR requires explicit maintainer handling")
        if not prior:
            status(sha, "success", "Not a Central AI PR (explicit non-AI policy)")

def contents(path, sha):
    # API path is encoded by component; never interpret names as shell or code.
    from urllib.parse import quote
    data = api(f"{repo()}/contents/{quote(path, safe='/')}?ref={sha}")
    require(data.get("type") == "file" and data.get("encoding") == "base64", "Unsupported or oversized file")
    return base64.b64decode(data["content"], validate=False).decode("utf-8")

def evidence(p, issue):
    sha = head(p)
    base = p["base"]["sha"]
    require(SHA.fullmatch(base), "Invalid base SHA")
    files = [f for page in pages(f"{repo()}/pulls/{p['number']}/files?per_page=100") for f in page]
    require(0 < len(files) == p["changed_files"] <= 50, "Changed-file inventory incomplete or too large")
    compare = api(f"{repo()}/compare/{base}...{sha}")
    merge_base = compare["merge_base_commit"]["sha"]
    require(SHA.fullmatch(merge_base), "Invalid merge base")
    def tree_modes(commit):
        tree = api(f"{repo()}/git/trees/{commit}?recursive=1")
        require(not tree["truncated"], "Git tree inventory is truncated")
        return {x["path"]: x["mode"] for x in tree["tree"]}
    before_modes, after_modes = tree_modes(merge_base), tree_modes(sha)
    data = {"issue": issue["body"], "pr_description": p.get("body"), "base": base,
            "head": sha, "merge_base": merge_base, "files": []}
    for f in files:
        path = f["filename"]
        require(f["status"] in ("added", "removed", "modified", "renamed"), "Unsupported file change")
        if f["status"] != "added":
            require(before_modes.get(f.get("previous_filename", path)) in ("100644", "100755"), "Unsupported old file type")
        if f["status"] != "removed":
            require(after_modes.get(path) in ("100644", "100755"), "Unsupported new file type")
        before = None if f["status"] == "added" else contents(f.get("previous_filename", path), merge_base)
        after = None if f["status"] == "removed" else contents(path, sha)
        data["files"].append({"path": path, "old_path": f.get("previous_filename", path),
                              "before": before, "after": after, "patch": f.get("patch")})
        require(len(json.dumps(data).encode()) <= MAX_EVIDENCE, "Review evidence exceeds budget; split the PR")
    # Read trusted base conventions when present, not instructions from PR head.
    try:
        data["base_agents"] = contents("AGENTS.md", base)
    except subprocess.CalledProcessError:
        data["base_agents"] = None
    require(len(json.dumps(data).encode()) <= MAX_EVIDENCE, "Review evidence exceeds budget")
    return data

def authorise():
    p = pr()
    issue = check_pr(p)
    cid = assert_comment(p)
    checks_green(p)
    require(not any(r["description"].startswith(f"Review {cid} ") for r in previous(head(p))),
            "This immutable acceptance comment has already been processed; use a new comment to retry")
    data = evidence(p, issue)
    current = pr()
    require(head(current) == head(p) and current["base"]["sha"] == p["base"]["sha"], "PR changed while collecting evidence")
    out = Path(os.environ["REVIEW_INPUT"])
    out.mkdir()
    (out / "evidence.json").write_text(json.dumps(data, ensure_ascii=False))
    (out / "issue.json").write_text(json.dumps(issue))
    (out / "issue.md").write_text(issue["body"])
    selection = subprocess.check_output(["bash", str(ROOT / "scripts/opencode-ai-task/select-model.sh")],
        env={**os.environ, "SPEC_FILE": str(out / "issue.md"), "ISSUE_LABELS_FILE": str(out / "issue.json"),
             "MODEL_CONFIG": str(ROOT / "config/models.conf")}, text=True)
    selected = dict(line.split("=", 1) for line in selection.splitlines())
    require(selected["variant"] == "high", "Missing high reasoning variant")
    (out / "model.txt").write_text(selected["model"] + "#high")
    # No raw issue metadata needs to cross the trust boundary.
    (out / "issue.json").unlink()
    (out / "issue.md").unlink()
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"sha={head(p)}\nbase={p['base']['sha']}\n")
    status(head(p), "pending", f"Review {cid} in progress")

def result(text, expected_paths):
    require(len(text.encode()) <= MAX_RESULT, "Review output too large")
    obj = json.loads(text)
    require(isinstance(obj, dict) and set(obj) == {"verdict", "coverage", "findings", "limitations"}, "Invalid review schema")
    require(obj["verdict"] in ("pass", "changes_required", "incomplete"), "Invalid review verdict")
    require(isinstance(obj["coverage"], list) and all(isinstance(p, str) for p in obj["coverage"]) and
            len(set(obj["coverage"])) == len(obj["coverage"]) and set(obj["coverage"]) <= set(expected_paths), "Invalid coverage")
    require(isinstance(obj["limitations"], list) and len(obj["limitations"]) <= 20 and
            all(isinstance(x, str) and 0 < len(x) <= 1000 for x in obj["limitations"]), "Invalid limitations")
    require(isinstance(obj["findings"], list) and len(obj["findings"]) <= 30, "Invalid findings")
    for finding in obj["findings"]:
        require(isinstance(finding, dict) and set(finding) == {"severity", "path", "line", "evidence", "impact", "correction"}, "Invalid finding")
        require(finding["severity"] in ("critical", "high", "medium", "low") and finding["path"] in expected_paths
                and type(finding["line"]) is int and finding["line"] > 0, "Invalid finding location")
        require(all(isinstance(finding[k], str) and 0 < len(finding[k]) <= 2000 for k in ("evidence", "impact", "correction")), "Invalid finding text")
    blocking = any(f["severity"] != "low" for f in obj["findings"])
    if obj["verdict"] == "pass":
        require(not blocking and not obj["limitations"] and set(obj["coverage"]) == set(expected_paths),
                "A pass requires complete coverage and no blocking findings or limitations")
    if obj["verdict"] == "changes_required":
        require(blocking, "Changes required needs material evidence")
    return obj

def publish():
    p = pr()
    check_pr(p)
    cid = assert_comment(p)
    require(head(p) == os.environ["REVIEW_SHA"] and p["base"]["sha"] == os.environ["REVIEW_BASE"],
            "Review is stale")
    sha = head(p)
    state = "failure"
    description = f"Review {cid} incomplete or failed"
    if os.environ["REVIEW_JOB_RESULT"] == "success":
        checks_green(p)
        # Obtain expected coverage from the trusted live PR rather than the model.
        expected = [f["filename"] for page in pages(f"{repo()}/pulls/{p['number']}/files?per_page=100") for f in page]
        require(len(expected) == p["changed_files"], "Incomplete current file inventory")
        try:
            obj = result(Path(os.environ["REVIEW_RESULT"]).read_text(), expected)
        except (ValueError, OSError, TypeError, KeyError):
            obj = None
        if obj:
            verdict = obj["verdict"]
            # JSON code block with backticks escaped prevents model-produced
            # mentions/HTML markers from becoming automation commands.
            rendered = json.dumps(obj, ensure_ascii=True, indent=2).replace("\x60", r"\u0060").replace("@", r"\u0040")
            comment(f"### Independent AI review: {verdict}\nReviewed commit: \x60{sha}\x60\n\n"
                    + "\x60\x60\x60json\n" + rendered + "\n\x60\x60\x60\n\n"
                    + ("Manual merge remains required." if verdict == "pass" else
                       "Address material findings using the existing revision workflow, then accept the new preview and comment /ai review."))
            state = "success" if verdict == "pass" else "failure"
            description = f"Review {cid} {verdict}"
    current = pr()
    require(head(current) == sha and current["base"]["sha"] == p["base"]["sha"] and current["state"] == "open",
            "PR changed before publication")
    status(sha, state, description)
    require(state == "success", "Adversarial review did not pass")

if __name__ == "__main__":
    try:
        {"gate": gate, "authorise": authorise, "publish": publish}[sys.argv[1]]()
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # Do not emit untrusted API/model content into Actions command logs.
        print("Review operation failed:", type(exc).__name__, str(exc) if isinstance(exc, ValueError) else "", file=sys.stderr)
        sys.exit(1)
