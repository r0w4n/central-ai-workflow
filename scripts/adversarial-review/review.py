#!/usr/bin/env python3
"""Trusted, text-only adversarial review orchestration. Never execute PR code."""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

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
    issue = api(f"{repo()}/issues/{match[1]}")
    require(issue["state"] == "open" and issue["user"]["login"].lower() == OWNER
            and not issue.get("pull_request") and bool((issue.get("body") or "").strip()),
            "Linked issue is not active and authorised")
    return issue

def assert_comment(p):
    cid = os.environ["COMMENT_ID"]
    require(re.fullmatch(r"[1-9][0-9]*", cid), "Invalid comment id")
    c = api(f"{repo()}/issues/comments/{cid}")
    require(os.environ["TRIGGER_ACTOR"].lower() == OWNER and
            c["user"]["login"].lower() == OWNER and c["user"]["type"] == "User",
            "Only authorised human can request review")
    require(c["issue_url"].endswith("/issues/" + os.environ["PR_NUMBER"]), "Comment belongs to different PR")
    require(c["created_at"] == c["updated_at"], "Edited review commands are not supported")
    command = c["body"].strip()
    require(command in ("/ai review", "/ai review " + head(p)), "Use /ai review or /ai review followed by the current full head SHA")
    return cid

def marker(cid):
    require(re.fullmatch(r"[1-9][0-9]*", cid), "Invalid comment id")
    return f"<!-- central-ai-advisory-review comment={cid} -->"


def trusted_claim(c, cid):
    return (c["user"]["login"] == "github-actions[bot]" and c["user"]["type"] == "Bot"
            and c["issue_url"].endswith("/issues/" + os.environ["PR_NUMBER"])
            and c["body"].startswith(marker(cid) + "\n"))


def claim(cid, sha):
    require(not any(trusted_claim(c, cid)
                    for page in pages(f"{repo()}/issues/{os.environ['PR_NUMBER']}/comments?per_page=100")
                    for c in page), "Review command already processed; post a new comment to retry")
    body = f"{marker(cid)}\n### Independent AI review: in progress\nRequested commit: `{sha}`."
    row = json.loads(gh(f"{repo()}/issues/{os.environ['PR_NUMBER']}/comments",
                        "-X", "POST", "-f", "body=" + body))
    claim_id = str(row["id"])
    require(re.fullmatch(r"[1-9][0-9]*", claim_id), "Invalid claim id")
    return claim_id


def finish(cid, claim_id, body):
    require(re.fullmatch(r"[1-9][0-9]*", claim_id), "Invalid claim id")
    endpoint = f"{repo()}/issues/comments/{claim_id}"
    require(trusted_claim(api(endpoint), cid), "Untrusted review claim")
    gh(endpoint, "-X", "PATCH", "-f", "body=" + marker(cid) + "\n" + body)


def same_snapshot(p, sha, base):
    return p["state"] == "open" and head(p) == sha and p["base"]["sha"] == base


def contents(path, sha):
    # API path is encoded by component; never interpret names as shell or code.
    from urllib.parse import quote
    data = api(f"{repo()}/contents/{quote(path, safe='/')}?ref={sha}")
    require(data.get("type") == "file" and data.get("encoding") == "base64", "Unsupported or oversized file")
    return base64.b64decode(data["content"], validate=False).decode("utf-8")

def discussion(endpoint, cid=None):
    """Keep source identity and content; exclude the current review's own traffic."""
    rows = []
    for page in pages(endpoint + "?per_page=100"):
        for c in page:
            if cid is not None and (str(c["id"]) == cid or trusted_claim_candidate(c, cid)):
                continue
            rows.append({k: c.get(k) for k in (
                "id", "body", "html_url", "created_at", "updated_at", "submitted_at",
                "state", "path", "line", "original_line", "commit_id", "in_reply_to_id")})
            user = c.get("user") or {}
            rows[-1]["author"] = user.get("login")
            rows[-1]["author_type"] = user.get("type")
            rows[-1]["author_association"] = c.get("author_association")
            require(len(json.dumps(rows).encode()) <= MAX_EVIDENCE,
                    "Discussion exceeds review evidence budget")
    return sorted(rows, key=lambda c: c["id"])


def trusted_claim_candidate(c, cid):
    # The current acknowledgement changes when we publish; do not hash it.
    user = c.get("user") or {}
    return (user.get("login") == "github-actions[bot]"
            and user.get("type") == "Bot"
            and (c.get("body") or "").startswith(marker(cid) + "\n"))


def review_context(p, issue, cid):
    issue_number = int(re.fullmatch(r"ai/issue-([1-9][0-9]*)", p["head"]["ref"])[1])
    n = p["number"]
    return {
        "issue": issue["body"],
        "issue_number": issue_number,
        "issue_url": issue.get("html_url"),
        "issue_comments": discussion(f"{repo()}/issues/{issue_number}/comments"),
        "pr_description": p.get("body"),
        "pr_comments": discussion(f"{repo()}/issues/{n}/comments", cid),
        "pr_reviews": discussion(f"{repo()}/pulls/{n}/reviews"),
        "pr_review_comments": discussion(f"{repo()}/pulls/{n}/comments"),
        "requirements_owner": OWNER,
    }


def context_digest(context):
    return hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()


def evidence(p, issue, context=None):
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
    context = context if context is not None else review_context(p, issue, os.environ["COMMENT_ID"])
    data = {**context, "base": base, "head": sha, "merge_base": merge_base, "files": []}
    require(len(json.dumps(data).encode()) <= MAX_EVIDENCE, "Discussion exceeds review evidence budget")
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
    cid = assert_comment(p)
    issue = check_pr(p)
    sha, base = head(p), p["base"]["sha"]
    claim_id = claim(cid, sha)
    try:
        context = review_context(p, issue, cid)
        data = evidence(p, issue, context)
        require(same_snapshot(pr(), sha, base), "PR changed while collecting evidence")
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
        (out / "issue.json").unlink()
        (out / "issue.md").unlink()
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"sha={sha}\nbase={base}\nclaim_id={claim_id}\ncontext_digest={context_digest(context)}\n")
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        finish(cid, claim_id, f"### Independent AI review: incomplete\nRequested commit: `{sha}`\n\n"
               "Evidence preparation failed or the PR changed. See the workflow log; post a new review command to retry.")
        raise


def result(text, expected_paths):
    require(len(text.encode()) <= MAX_RESULT, "Review output too large")
    obj = json.loads(text)
    require(isinstance(obj, dict) and set(obj) == {"verdict", "coverage", "requirements", "findings", "limitations"}, "Invalid review schema")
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
    require(isinstance(obj["requirements"], list) and 0 < len(obj["requirements"]) <= 60,
            "Missing or oversized acceptance assessment")
    for criterion in obj["requirements"]:
        require(isinstance(criterion, dict) and set(criterion) ==
                {"requirement", "source", "status", "evidence", "correction"}, "Invalid requirement assessment")
        require(criterion["status"] in ("met", "unmet", "unverified"), "Invalid requirement status")
        require(all(isinstance(criterion[k], str) and 0 < len(criterion[k]) <= 2000
                    for k in ("requirement", "source", "evidence")), "Invalid requirement evidence")
        require(isinstance(criterion["correction"], str) and len(criterion["correction"]) <= 2000
                and (criterion["status"] != "unmet" or bool(criterion["correction"].strip())),
                "Unmet requirement needs actionable correction")
    unmet = any(c["status"] == "unmet" for c in obj["requirements"])
    unverified = any(c["status"] == "unverified" for c in obj["requirements"])
    blocking = any(f["severity"] != "low" for f in obj["findings"])
    if obj["verdict"] == "pass":
        require(not blocking and not unmet and not unverified and not obj["limitations"]
                and set(obj["coverage"]) == set(expected_paths),
                "A pass requires complete coverage, met requirements and no blocking findings or limitations")
    if obj["verdict"] == "changes_required":
        require(blocking or unmet, "Changes required needs material evidence or an unmet requirement")
    return obj

def publish():
    cid, claim_id = os.environ["COMMENT_ID"], os.environ["REVIEW_CLAIM_ID"]
    sha, base = os.environ["REVIEW_SHA"], os.environ["REVIEW_BASE"]
    require(SHA.fullmatch(sha) and SHA.fullmatch(base), "Invalid reviewed revision")
    heading = f"Reviewed commit: `{sha}` (base `{base}`)."
    stale = "### Independent AI review: stale\n" + heading + "\n\nThe PR changed or closed during review. Post a new /ai review."
    p = pr()
    if not same_snapshot(p, sha, base):
        finish(cid, claim_id, stale)
        return
    obj = None
    try:
        issue = check_pr(p)
        assert_comment(p)
        if context_digest(review_context(p, issue, cid)) != os.environ["REVIEW_CONTEXT_DIGEST"]:
            finish(cid, claim_id, "### Independent AI review: stale\n" + heading +
                   "\n\nIssue or PR discussion changed during review. Post a new /ai review.")
            return
        if os.environ["REVIEW_JOB_RESULT"] == "success":
            expected = [f["filename"] for page in pages(f"{repo()}/pulls/{p['number']}/files?per_page=100") for f in page]
            require(len(expected) == p["changed_files"], "Incomplete current file inventory")
            obj = result(Path(os.environ["REVIEW_RESULT"]).read_text(), expected)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    if not same_snapshot(pr(), sha, base):
        finish(cid, claim_id, stale)
        return
    if obj is None:
        finish(cid, claim_id, "### Independent AI review: incomplete\n" + heading +
               "\n\nReview execution or validation failed. See the workflow log and retry with a new comment.")
        raise ValueError("Review execution or validation failed")
    lines = [f"Coverage: {len(obj['coverage'])} changed file(s) reviewed."]
    for criterion in obj["requirements"]:
        lines += ["", f"{criterion['status'].upper()}: {criterion['requirement']}",
                  f"Source: {criterion['source']}", f"Evidence: {criterion['evidence']}"]
        if criterion["correction"]:
            lines.append(f"Correction: {criterion['correction']}")
    for f in obj["findings"]:
        lines += ["", f"{f['severity'].upper()}: {f['path']}:{f['line']}",
                  f"Evidence: {f['evidence']}", f"Impact: {f['impact']}", f"Correction: {f['correction']}"]
    if not obj["findings"]:
        lines += ["", "No findings reported."]
    for limitation in obj["limitations"]:
        lines += ["", "Limitation: " + limitation]
    rendered = "\n".join(lines).replace("\x60", "[backtick]").replace("@", "[at]")
    finish(cid, claim_id, f"### Independent AI review: {obj['verdict']}\n{heading}\n\n"
           + "\x60\x60\x60text\n" + rendered + "\n\x60\x60\x60\n\n"
           + "Advisory only. No code or merge status was changed. A human decides the next step.")


if __name__ == "__main__":
    try:
        {"authorise": authorise, "publish": publish}[sys.argv[1]]()
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # Do not emit untrusted API/model content into Actions command logs.
        print("Review operation failed:", type(exc).__name__, str(exc) if isinstance(exc, ValueError) else "", file=sys.stderr)
        sys.exit(1)
