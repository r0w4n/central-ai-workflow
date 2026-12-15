"""Durable, trusted issue requirements captured before an AI task starts.

The claim is a GitHub Actions bot issue comment. Its payload is compressed only
to fit GitHub's comment limit; the digest covers the uncompressed canonical
JSON. A missing, edited, or malformed claim fails closed.
"""
import base64
import binascii
import hashlib
import json
import re
import subprocess
import sys
import zlib

MARKER = re.compile(r"<!-- central-ai-issue-claim v=1 issue=([1-9][0-9]*) sha256=([0-9a-f]{64}) -->")
PR_MARKER = re.compile(r"<!-- central-ai-issue-claim id=([1-9][0-9]*) sha256=([0-9a-f]{64}) -->")
MAX_PAYLOAD = 250_000
MAX_COMMENT = 60_000
NOTICE = ("Central AI claimed this issue. Later issue edits and comments are follow-up work; "
          "file a new issue for them. Once the resulting pull request is ready, "
          "convert it to draft to hold delivery.")


def require(value, message):
    if not value:
        raise ValueError(message)


def api(path, *args):
    return json.loads(subprocess.check_output(["gh", "api", path, *args], timeout=40))


def pages(path):
    return json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", path], timeout=40))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def issue_path(repo, number):
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo), "Invalid repository")
    require(type(number) is int and number > 0, "Invalid issue number")
    return f"repos/{repo}/issues/{number}"


def trusted(comment, repo, number):
    user = comment.get("user") or {}
    return (user.get("login") == "github-actions[bot]" and user.get("type") == "Bot"
            and comment.get("issue_url") == f"https://api.github.com/{issue_path(repo, number)}"
            and type(comment.get("id")) is int and comment["id"] > 0
            and comment.get("created_at") and comment["created_at"] == comment.get("updated_at"))


def decode(comment, repo, number, expected_digest=None):
    require(trusted(comment, repo, number), "Issue claim is not an unedited trusted comment")
    lines = (comment.get("body") or "").splitlines()
    require(len(lines) == 3, "Invalid issue claim structure")
    match = MARKER.fullmatch(lines[0])
    require(match and int(match[1]) == number, "Issue claim does not match linked issue")
    require(expected_digest is None or match[2] == expected_digest, "Issue claim digest changed")
    require(lines[1].startswith("<!-- payload=") and lines[1].endswith(" -->"),
            "Invalid issue claim payload marker")
    payload = lines[1][len("<!-- payload="):-len(" -->")]
    require(len(payload) <= MAX_COMMENT, "Issue claim exceeds size limit")
    try:
        compressed = base64.b64decode(payload, validate=True)
        body = zlib.decompressobj()
        raw = body.decompress(compressed, MAX_PAYLOAD + 1)
        require(len(raw) <= MAX_PAYLOAD and body.eof and not body.unused_data,
                "Issue claim payload is too large or incomplete")
        value = json.loads(raw)
    except (ValueError, binascii.Error, zlib.error, json.JSONDecodeError) as exc:
        raise ValueError("Invalid issue claim payload") from exc
    require(digest(value) == match[2], "Issue claim content changed")
    require(type(value) is dict and set(value) == {"issue", "repository", "title", "body", "author", "comments", "labels"}
            and value["issue"] == number and value["repository"] == repo
            and isinstance(value["title"], str) and bool(value["title"].strip())
            and isinstance(value["body"], str) and bool(value["body"].strip())
            and isinstance(value["author"], str) and isinstance(value["comments"], list)
            and isinstance(value["labels"], list) and all(type(x) is dict and set(x) == {"name"}
                                                          and isinstance(x["name"], str) for x in value["labels"]),
            "Invalid issue claim fields")
    require(all(type(c) is dict and set(c) == {"id", "body", "html_url", "created_at", "author", "author_type"}
                and type(c["id"]) is int and isinstance(c["body"], str)
                and isinstance(c["author"], str) for c in value["comments"]),
            "Invalid issue claim comments")
    return value, match[2]


def load(repo, number, claim_id, expected_digest=None):
    require(type(claim_id) is int and claim_id > 0, "Invalid issue claim ID")
    comment = api(f"repos/{repo}/issues/comments/{claim_id}")
    return decode(comment, repo, number, expected_digest)


def marker_from_pr(pr_body):
    matches = PR_MARKER.findall(pr_body or "")
    require(len(matches) <= 1 and ("central-ai-issue-claim" not in (pr_body or "") or len(matches) == 1),
            "Missing or ambiguous issue claim marker")
    return (int(matches[0][0]), matches[0][1]) if matches else None


def owner_comments(author, comments):
    rows = []
    for comment in comments:
        user = comment.get("user") or {}
        if user.get("login", "").lower() != author.lower() or user.get("type") != "User":
            continue
        rows.append({"id": comment["id"], "body": comment.get("body") or "",
                     "html_url": comment.get("html_url"), "created_at": comment.get("created_at"),
                     "author": user["login"], "author_type": user["type"]})
    return sorted(rows, key=lambda row: row["id"])


def claim(repo, number, expected_author, trigger):
    path = issue_path(repo, number)
    comments = [c for page in pages(path + "/comments?per_page=100") for c in page]
    existing = [c for c in comments if (c.get("user") or {}).get("login") == "github-actions[bot]"
                and MARKER.match((c.get("body") or "").split("\n", 1)[0])]
    if existing:
        require(len(existing) == 1, "Multiple issue claims need owner attention")
        value, checksum = decode(existing[0], repo, number)
        require(value["author"].lower() == expected_author.lower(), "Existing claim belongs to another issue author")
        return existing[0]["id"], checksum, value
    issue = api(path)
    require(issue.get("state") == "open" and not issue.get("pull_request")
            and (trigger == "admitted"
                 or (issue.get("user") or {}).get("login", "").lower() == expected_author.lower()),
            "Issue is not open and owner-authored")
    labels = [x if isinstance(x, str) else x["name"] for x in issue.get("labels", [])]
    require("ai-task" in labels, "Issue is no longer an AI task at claim time")
    status = (issue.get("status") or {}).get("category")
    # "admitted" is a dispatch whose trusted admission claim was verified against
    # this exact issue snapshot; the owner status gate is replaced by that claim.
    require(trigger in ("labeled", "admitted") or (trigger == "status_changed" and status == "planned")
            or (trigger == "dispatch" and status in ("planned", "started")),
            "Issue status is no longer valid for this trigger at claim time")
    snapshot_comments = [c for page in pages(path + "/comments?per_page=100") for c in page]
    value = {"issue": number, "repository": repo, "title": issue.get("title") or "",
             "body": issue.get("body") or "", "author": issue["user"]["login"],
             "comments": owner_comments(expected_author, snapshot_comments),
             "labels": [{"name": x} for x in labels]}
    require(value["title"].strip() and value["body"].strip(), "Issue requirements are empty")
    require(len(canonical(value)) <= MAX_PAYLOAD, "Issue contract exceeds the claim payload limit")
    checksum = digest(value)
    payload = base64.b64encode(zlib.compress(canonical(value), level=9)).decode()
    body = (f"<!-- central-ai-issue-claim v=1 issue={number} sha256={checksum} -->\n"
            f"<!-- payload={payload} -->\n{NOTICE}")
    require(len(body.encode()) <= MAX_COMMENT, "Issue contract exceeds the claim comment limit")
    # This matching read is the claim boundary. The comment durably records
    # that snapshot. A later issue edit is follow-up work, even if it arrives
    # while GitHub is processing the comment write.
    before = api(path)
    require((before.get("title"), before.get("body")) == (value["title"], value["body"]),
            "Issue changed while claiming; retry authorization")
    require(before.get("state") == "open"
            and (before.get("status") or {}).get("category") == status
            and [x if isinstance(x, str) else x["name"] for x in before.get("labels", [])] == labels
            and (not issue.get("updated_at") or issue.get("updated_at") == before.get("updated_at")),
            "Issue metadata changed while claiming; retry authorization")
    result = api(path + "/comments", "-X", "POST", "-f", "body=" + body)
    decoded, recorded = decode(result, repo, number, checksum)
    require(decoded == value and recorded == checksum, "Claim write was not verified")
    return result["id"], checksum, value


if __name__ == "__main__":
    mode, repository, raw_number, *rest = sys.argv[1:]
    number = int(raw_number)
    if mode == "claim" and len(rest) == 2:
        claim_id, checksum, _ = claim(repository, number, rest[0], rest[1])
        print(f"claim_id={claim_id}\nclaim_sha256={checksum}")
    elif mode == "read" and len(rest) == 2:
        value, _ = load(repository, number, int(rest[0]), rest[1])
        print(json.dumps(value))
    elif mode == "read-pr" and len(rest) == 1:
        pr = api(f"repos/{repository}/pulls/{int(rest[0])}")
        marker = marker_from_pr(pr.get("body"))
        if marker is None:
            raise SystemExit(3)
        value, _ = load(repository, number, *marker)
        print(json.dumps(value))
    else:
        raise SystemExit("usage: issue_contract.py claim REPO ISSUE AUTHOR TRIGGER | read REPO ISSUE CLAIM_ID SHA256 | read-pr REPO ISSUE PR")
