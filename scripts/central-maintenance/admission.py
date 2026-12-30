#!/usr/bin/env python3
"""Trusted admission claims for autonomous Central maintenance (#237).

The scheduler runs from protected Central ``main`` and admits one bounded
implementation attempt by posting an issue comment. The comment is a
``github-actions[bot]`` claim that binds:

- the repository and issue number,
- a digest of the live issue snapshot (title, body and sorted labels),
- a bounded attempt number, creation time and expiry,
- the scheduler workflow run that created it.

The task workflow verifies the exact claim comment referenced by its dispatch
input before authorising a bot-triggered implementation. A foreign author, an
edited or malformed comment, a changed issue, a removed ``ai-task`` label, an
expired claim or a mismatched comment id all fail closed. Issue comments and PR
content are untrusted data: only an unedited comment authored by the repository
automation identity can confer admission.

This module is deliberately pure. The caller fetches GitHub JSON and passes
files; no network access happens here.
"""
import argparse
import base64
import binascii
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone

MARKER = re.compile(
    r"<!-- central-ai-admission v=1 issue=([1-9][0-9]*) sha256=([0-9a-f]{64}) -->")
RELEASE = re.compile(r"<!-- central-ai-admission-released claim=([1-9][0-9]*) -->")
PAYLOAD = re.compile(r"<!-- payload=([A-Za-z0-9+/=]+) -->")
TRUSTED_AUTHOR = "github-actions[bot]"
MAX_PAYLOAD = 10_000
MAX_ATTEMPTS = 3
DEFAULT_TTL_MINUTES = 120


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def parse_time(value):
    require(isinstance(value, str) and value, "Invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid timestamp") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def format_time(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def issue_path(repository, number):
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repository or ""), "Invalid repository")
    require(type(number) is int and number > 0, "Invalid issue number")
    return f"repos/{repository}/issues/{number}"


def issue_snapshot(issue):
    require(type(issue.get("number")) is int and issue["number"] > 0,
            "Invalid issue number")
    labels = sorted(label if isinstance(label, str) else (label.get("name") or "")
                    for label in issue.get("labels") or [])
    return {"title": issue.get("title") or "", "body": issue.get("body") or "",
            "labels": labels}


def snapshot_sha256(issue):
    return digest(issue_snapshot(issue))


def make_payload(issue, repository, run_id, run_url, created_at,
                 ttl_minutes=DEFAULT_TTL_MINUTES, attempt=1,
                 requirements_sha256=None, requirements_policy=None):
    issue_path(repository, issue["number"])
    require(type(run_id) is int and run_id > 0, "Invalid run id")
    require(re.fullmatch(r"https://\S+", run_url or ""), "Invalid run url")
    require(type(attempt) is int and 1 <= attempt <= MAX_ATTEMPTS,
            f"Attempt must be between 1 and {MAX_ATTEMPTS}")
    require(type(ttl_minutes) is int and ttl_minutes > 0, "Invalid ttl")
    payload = {
        "schema": 1,
        "repository": repository,
        "issue": issue["number"],
        "attempt": attempt,
        "created_at": format_time(created_at),
        "expires_at": format_time(created_at + timedelta(minutes=ttl_minutes)),
        "run_id": run_id,
        "run_url": run_url,
        "snapshot_sha256": snapshot_sha256(issue),
    }
    # The effective requirement identity is optional so historical payloads
    # keep decoding. When present it binds the frozen claim to the exact
    # reconciled owner decisions and policy revision selected before admission.
    if requirements_sha256 is not None or requirements_policy is not None:
        require(isinstance(requirements_sha256, str)
                and re.fullmatch(r"[0-9a-f]{64}", requirements_sha256),
                "Invalid requirements digest")
        require(isinstance(requirements_policy, str) and requirements_policy,
                "Invalid requirements policy revision")
        payload["requirements_sha256"] = requirements_sha256
        payload["requirements_policy"] = requirements_policy
    return payload


def render(payload):
    raw = canonical(payload)
    require(len(raw) <= MAX_PAYLOAD, "Admission payload too large")
    encoded = base64.b64encode(raw).decode()
    return (
        f"<!-- central-ai-admission v=1 issue={payload['issue']} sha256={digest(payload)} -->\n"
        f"<!-- payload={encoded} -->\n"
        "Central maintenance admission. It authorises at most one bounded "
        "implementation attempt for the bound issue snapshot. Editing the issue, "
        "expiry, a removed ai-task label or a non-automation author invalidates it.\n")


def decode(comment, repository, number, expected_id=None):
    user = comment.get("user") or {}
    require(user.get("login") == TRUSTED_AUTHOR and user.get("type") == "Bot",
            "Admission is not authored by the automation identity")
    require(comment.get("issue_url") ==
            f"https://api.github.com/{issue_path(repository, number)}",
            "Admission targets another issue")
    require(type(comment.get("id")) is int and comment["id"] > 0,
            "Invalid admission id")
    if expected_id is not None:
        require(comment["id"] == expected_id, "Admission comment id does not match")
    require(comment.get("created_at") and
            comment["created_at"] == comment.get("updated_at"),
            "Admission was edited")
    lines = (comment.get("body") or "").splitlines()
    require(len(lines) >= 2, "Invalid admission structure")
    match = MARKER.fullmatch(lines[0])
    require(match and int(match[1]) == number,
            "Admission does not match the issue")
    payload_match = PAYLOAD.fullmatch(lines[1])
    require(payload_match, "Invalid admission payload marker")
    try:
        raw = base64.b64decode(payload_match[1], validate=True)
        payload = json.loads(raw)
    except (binascii.Error, json.JSONDecodeError) as exc:
        raise ValueError("Invalid admission payload") from exc
    require(digest(payload) == match[2], "Admission content changed")
    require(payload.get("schema") == 1 and
            payload.get("repository") == repository and
            payload.get("issue") == number, "Admission payload mismatch")
    return payload


def trusted_comment(comment, repository, number):
    """An unedited automation comment bound to this exact repository issue."""
    comment = comment or {}
    user = comment.get("user") or {}
    return (user.get("login") == TRUSTED_AUTHOR and user.get("type") == "Bot"
            and type(comment.get("id")) is int and comment["id"] > 0
            and comment.get("issue_url") ==
            f"https://api.github.com/{issue_path(repository, number)}"
            and bool(comment.get("created_at"))
            and comment.get("created_at") == comment.get("updated_at"))


SLOT_DISPOSITION = re.compile(
    r"<!-- central-ai-slot-disposition issue=([1-9][0-9]*) key=([0-9a-f]{64}) "
    r"head=([0-9a-f]{40}) branch=ai/issue-([1-9][0-9]*) "
    r"snapshot=([0-9a-f]{64}) blockers=([0-9a-f]{64})"
    r"(?: admission=([1-9][0-9]*|none))? -->")


def slot_dispositions(comments, repository, number):
    for comment in comments:
        if not trusted_comment(comment, repository, number):
            continue
        first = (comment.get("body") or "").split("\n", 1)[0]
        match = SLOT_DISPOSITION.fullmatch(first)
        if match and int(match[1]) == int(match[4]) == number:
            yield comment, match


def released_ids(comments, repository, number):
    """Trusted, immutable receipts revoke the corresponding claim, not its history."""
    releases = {
        int(match[1]) for comment in comments
        if trusted_comment(comment, repository, number)
        and (match := RELEASE.fullmatch((comment.get("body") or "").split("\n", 1)[0]))
    }
    releases.update(int(match[7]) for _, match in
                    slot_dispositions(comments, repository, number)
                    if match[7] and match[7] != "none")
    return releases


def verify(issue, comment, repository, now, expected_id=None, comments=()):

    payload = decode(comment, repository, issue.get("number"), expected_id)
    require(comment["id"] not in released_ids(comments, repository, issue["number"]),
            "Admission was released")
    # A fresh admission for preserved work supersedes every older claim. A
    # stale writer holding an old comment id can no longer publish.
    for later in claim_list(comments, repository, issue["number"], now):
        if later["released"] or later["id"] == comment["id"]:
            continue
        if (later["created_at"], later["id"]) > (payload["created_at"], comment["id"]):
            raise ValueError("Admission was superseded by a newer admission")
    require(issue.get("state") == "open", "Issue is not open")
    require("ai-task" in issue_snapshot(issue)["labels"],
            "Issue no longer has the ai-task label")
    require(payload.get("snapshot_sha256") == snapshot_sha256(issue),
            "Issue changed after admission")
    created = parse_time(payload["created_at"])
    expires = parse_time(payload["expires_at"])
    require(created <= now < expires, "Admission is not current")
    return payload


def claim_list(comments, repository, number, now):
    claims = []
    released = released_ids(comments, repository, number)
    for comment in comments:
        try:
            payload = decode(comment, repository, number)
        except ValueError:
            continue
        claims.append({
            "id": comment["id"],
            "attempt": payload["attempt"],
            "created_at": payload["created_at"],
            "expires_at": payload["expires_at"],
            "snapshot_sha256": payload["snapshot_sha256"],
            "released": comment["id"] in released,
            "active": comment["id"] not in released and parse_time(payload["expires_at"]) > now,
        })
    return sorted(claims, key=lambda item: (item["created_at"], item["id"]))


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def now_or_default(value):
    return parse_time(value) if value else datetime.now(timezone.utc)


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)

    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("--issue", required=True)

    claim = commands.add_parser("claim")
    claim.add_argument("--issue", required=True)
    claim.add_argument("--repository", required=True)
    claim.add_argument("--run-id", type=int, required=True)
    claim.add_argument("--run-url", required=True)
    claim.add_argument("--now")
    claim.add_argument("--ttl-minutes", type=int, default=DEFAULT_TTL_MINUTES)
    claim.add_argument("--attempt", type=int, default=1)

    verify_command = commands.add_parser("verify")
    verify_command.add_argument("--issue", required=True)
    verify_command.add_argument("--comment", required=True)
    verify_command.add_argument("--comments", help="Live issue comments, including release receipts")
    verify_command.add_argument("--repository", required=True)
    verify_command.add_argument("--now")
    verify_command.add_argument("--comment-id", type=int)

    listing = commands.add_parser("list")
    listing.add_argument("--comments", required=True)
    listing.add_argument("--repository", required=True)
    listing.add_argument("--issue", type=int, required=True)
    listing.add_argument("--now")

    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            print(f"snapshot_sha256={snapshot_sha256(load(args.issue))}")
            return 0
        if args.command == "claim":
            payload = make_payload(load(args.issue), args.repository, args.run_id,
                                   args.run_url, now_or_default(args.now),
                                   args.ttl_minutes, args.attempt)
            sys.stdout.write(render(payload))
            return 0
        if args.command == "verify":
            issue = load(args.issue)
            try:
                payload = verify(issue, load(args.comment), args.repository,
                                 now_or_default(args.now), args.comment_id,
                                 load(args.comments) if args.comments else ())
            except ValueError as exc:
                print(f"admitted=false reason={exc}")
                return 1
            print(f"admitted=true comment_id={args.comment_id or ''} "
                  f"attempt={payload['attempt']} expires_at={payload['expires_at']}")
            return 0
        for entry in claim_list(load(args.comments), args.repository,
                                args.issue, now_or_default(args.now)):
            print(json.dumps(entry, sort_keys=True))
        return 0
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
