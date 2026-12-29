#!/usr/bin/env python3
"""Bounded redrive policy for stuck Central AI deliveries (#681).

One deterministic policy owns the `/ai redrive` owner command, the durable
redrive attempt ledger, failure-history collection and the explicit refusal of
non-Central work. Automatic retries reuse the same attempt ledger and history.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

MAX_REDRIVE_ATTEMPTS = 3
SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
NUM = r"[1-9][0-9]*"
MARKER = re.compile(
    rf"<!-- central-ai-redrive pr=({NUM}) key=({DIGEST}) attempt=({NUM}) "
    rf"max=({NUM}) trigger=([a-z-]+:[0-9]+) -->")
AI_BRANCH = re.compile(r"^ai/issue-([0-9]+)$")
OWNER_COMMAND = "/ai redrive"


def episode_key(pr_number: int, head: str, base: str) -> str:
    """Stable identity for one head/base attempt budget on a PR."""
    return hashlib.sha256(
        f"redrive-v1\0{pr_number}\0{head}\0{base}".encode()).hexdigest()


def trusted(comment: dict, p: dict) -> bool:
    repo = ((p.get("base") or {}).get("repo") or {}).get("full_name") or ""
    return ((comment.get("user") or {}).get("login") == "github-actions[bot]"
            and (comment.get("user") or {}).get("type") == "Bot"
            and comment.get("issue_url") ==
            f"https://api.github.com/repos/{repo}/issues/{p['number']}")


def first(comment: dict) -> str:
    return (comment.get("body") or "").split("\n", 1)[0]


def redrive_attempts(comments, p, key: str) -> int:
    """Highest durable redrive attempt for this PR head/base."""
    used = 0
    for comment in comments or []:
        if not trusted(comment, p):
            continue
        match = MARKER.fullmatch(first(comment))
        if match and int(match[1]) == p["number"] and match[2] == key:
            used = max(used, int(match[3]))
    return used


def next_attempt(comments, p, key: str, limit: int = MAX_REDRIVE_ATTEMPTS) -> dict:
    used = redrive_attempts(comments, p, key)
    allowed = used < limit
    return {"allowed": allowed, "used": used, "max": limit,
            "attempt": used + 1 if allowed else used,
            "exhausted": not allowed}


def already_recorded(comments, p, key: str, trigger: str) -> int:
    """The attempt already recorded for this exact trigger, if any (idempotent)."""
    for comment in comments or []:
        if not trusted(comment, p):
            continue
        match = MARKER.fullmatch(first(comment))
        if match and int(match[1]) == p["number"] and match[2] == key \
                and match[5] == trigger:
            return int(match[3])
    return 0


def is_centrally_owned(pr: dict, repository: str, approved_base: str,
                       expected_author: str) -> bool:
    """The same five ownership conditions every recovery surface enforces."""
    head = pr.get("head") or {}
    body = pr.get("body") or ""
    marker = ("<!-- central-ai-generated-pr -->" in body
              or bool(re.search(r"Created automatically by OpenCode from issue #[0-9]+", body)))
    return ((pr.get("user") or {}).get("login") == expected_author
            and AI_BRANCH.fullmatch(head.get("ref") or "") is not None
            and (head.get("repo") or {}).get("full_name") == repository
            and (pr.get("base") or {}).get("ref") == approved_base
            and marker)


def owner_authority(comment: dict, pr: dict, *, repository: str,
                    approved_base: str, expected_author: str, owner: str,
                    actor: str) -> dict:
    """Authorise one `/ai redrive` comment, refusing non-Central work visibly."""
    user = comment.get("user") or {}
    login = (user.get("login") or "")
    is_owner = (login.lower() == (owner or "").lower()
                and user.get("type") == "User"
                and (actor or "").lower() == (owner or "").lower())
    body = (comment.get("body") or "").strip()
    if not is_owner:
        # Non-owner commands stay silent, consistent with `/ai revise`.
        return {"proceed": False, "acknowledge": "silent",
                "reason": "redrive author is not authorised"}
    if not is_centrally_owned(pr, repository, approved_base, expected_author):
        # Explicit refusal for non-Central work (#677 ownership scoping).
        return {"proceed": False, "acknowledge": "public",
                "reason": "redrive refused: pull request is not Central's work "
                          "(automation author, AI branch, same-repository head, "
                          "approved base and generated marker were not all verified)"}
    if (pr.get("state") != "open" or pr.get("merged")):
        return {"proceed": False, "acknowledge": "public",
                "reason": "redrive refused: pull request is not open"}
    if comment.get("created_at") != comment.get("updated_at"):
        return {"proceed": False, "acknowledge": "public",
                "reason": "edited /ai redrive comments are not accepted"}
    if comment.get("issue_url", "").rstrip("/").rsplit("/", 1)[-1] != str(pr.get("number")):
        return {"proceed": False, "acknowledge": "silent",
                "reason": "redrive comment belongs to a different pull request"}
    if body != OWNER_COMMAND:
        return {"proceed": False, "acknowledge": "public",
                "reason": "the /ai redrive command takes no arguments; use /ai revise <feedback> for new instructions"}
    return {"proceed": True, "acknowledge": "public",
            "reason": "owner requested a bounded redrive"}


def bounded(text: str, limit: int = 300) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text or "").strip()[:limit]


UNTRUSTED_SECTION = re.compile(r"(?m)^#{4}\s+\S")
STATUS_MARKER = re.compile(
    r"^<!-- central-ai-(revision|advisory-review|remediation) ")


def failure_history(comments, p, limit: int = 8) -> list[str]:
    """Bounded trusted failure history from durable Central status records only.

    Only the trusted prefix before any fenced model text or level-4
    summary/diagnosis section is read. The record marker must identify a
    Central revision, review or remediation status comment, and an advisory
    review contributes only when it carries a failure record, so model-authored
    prose in a bot comment cannot become trusted redrive instructions.
    """
    found = []
    rows = [c for c in comments or [] if trusted(c, p) and type(c.get("id")) is int]
    for comment in sorted(rows, key=lambda c: c["id"]):
        body = comment.get("body") or ""
        marker = STATUS_MARKER.match(body)
        if not marker:
            continue
        first_line = body.split("\n", 1)[0]
        # A ready-for-review remediation record carries no trusted typed
        # evidence. Older records print the agent-authored summary without a
        # section heading, so never read any of their body as history.
        if marker[1] == "remediation" and " status=ready-for-review " in first_line:
            continue
        prefix = re.split(r"(?m)^\s*(?:```|~~~)", body, maxsplit=1)[0]
        section = UNTRUSTED_SECTION.search(prefix)
        if section:
            prefix = prefix[:section.start()]
        if marker[1] == "advisory-review" and not any(
                line.startswith(("Failure evidence:", "- Failure:", "- Detail:"))
                for line in prefix.splitlines()):
            continue
        lines = []
        for line in prefix.splitlines():
            if re.match(r"^(?:Model:|Failure evidence:)\s", line):
                lines.append(bounded(line.strip(), 300))
            elif line.startswith("- Failure:") or line.startswith("- Detail:"):
                lines.append(bounded(line.strip(), 300))
            elif "Incomplete work preserved on branch" in line:
                lines.append(bounded(line.strip(), 300))
        if lines:
            heading = next((line.strip("# ").strip() for line in prefix.splitlines()
                            if line.startswith("### ")), "failure record")
            entry = f"{bounded(heading, 80)}: " + "; ".join(dict.fromkeys(lines))
            if entry not in found:
                found.append(entry)
    return found[-limit:]


def history_text(items) -> str:
    if not items:
        return "No prior typed failure record is available on this pull request."
    return "\n".join(f"- {item}" for item in items)


def record_body(pr_number: int, key: str, attempt: int, max_attempts: int,
                trigger: str, history) -> str:
    lines = [
        f"<!-- central-ai-redrive pr={pr_number} key={key} attempt={attempt} "
        f"max={max_attempts} trigger={trigger} -->",
        f"### AI redrive: attempt {attempt} of {max_attempts}",
        "",
        "The same task contract continues from preserved state with no new owner feedback.",
        "Prior failure history carried into this attempt:",
        "",
        history_text(history),
        "",
        "The PR branch is not changed by this record; the trusted workflow revalidates "
        "authorisation and scope before any agent runs.",
    ]
    return "\n".join(lines)


def gh_json(endpoint: str):
    output = subprocess.check_output(["gh", "api", endpoint], text=True)
    return json.loads(output)


def post_comment(repository: str, pr_number: int, body: str):
    payload = json.dumps({"body": body})
    output = subprocess.check_output(
        ["gh", "api", f"repos/{repository}/issues/{pr_number}/comments",
         "-X", "POST", "--input", "-"], input=payload, text=True)
    return json.loads(output)


def load_state(repository: str, pr_number: int):
    pr = gh_json(f"repos/{repository}/pulls/{pr_number}")
    comments = []
    page = 1
    while True:
        batch = gh_json(f"repos/{repository}/issues/{pr_number}/comments?per_page=100&page={page}")
        comments.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return pr, comments


def cmd_owner(args) -> None:
    repository = os.environ["REPOSITORY"]
    owner = os.environ.get("REQUIRED_AUTHOR") or os.environ.get("OWNER", "")
    if not owner:
        raise ValueError("authorised owner is required")
    pr, comments = load_state(repository, int(args.pr))
    comment = gh_json(f"repos/{repository}/issues/comments/{args.comment}")
    decision = owner_authority(
        comment, pr, repository=repository,
        approved_base=os.environ.get("APPROVED_BASE", ""),
        expected_author=os.environ.get("EXPECTED_PR_AUTHOR", ""),
        owner=owner, actor=os.environ.get("TRIGGER_ACTOR", ""))
    if not decision["proceed"]:
        print(f"proceed=false reason={decision['reason']} acknowledge={decision['acknowledge']}")
        return
    key = episode_key(pr["number"], pr["head"]["sha"], pr["base"]["sha"])
    trigger = f"comment:{args.comment}"
    existing = already_recorded(comments, pr, key, trigger)
    if existing:
        print(f"proceed=true reason=redrive request already recorded attempt={existing}")
        print(f"redrive_attempt={existing}")
        return
    plan = next_attempt(comments, pr, key)
    if not plan["allowed"]:
        reason = (f"redrive limit reached ({plan['used']} of {plan['max']} attempts on this "
                  "head); inspect the failure history on the PR, push a new commit, or use "
                  "/ai revise with feedback")
        print(f"proceed=false reason={reason} acknowledge=public")
        return
    history = failure_history(comments, pr)
    body = record_body(pr["number"], key, plan["attempt"], plan["max"], trigger, history)
    post_comment(repository, pr["number"], body)
    print(f"proceed=true reason={decision['reason']}")
    print(f"redrive_attempt={plan['attempt']}")


def cmd_history(args) -> None:
    repository = os.environ.get("REPOSITORY") or args.repository
    pr, comments = load_state(repository, int(args.pr))
    text = history_text(failure_history(comments, pr))
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        print(text)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    owner = sub.add_parser("owner")
    owner.add_argument("--pr", required=True)
    owner.add_argument("--comment", required=True)
    owner.set_defaults(func=cmd_owner)
    history = sub.add_parser("history")
    history.add_argument("--pr", required=True)
    history.add_argument("--repository", default="")
    history.add_argument("--output", default="")
    history.set_defaults(func=cmd_history)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"redrive operation failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
