#!/usr/bin/env python3
"""Trusted native merge-commit synchronization for ready AI PRs."""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adversarial-review"))
import review
from recovery_policy import eligible

SHA = re.compile(r"[0-9a-f]{40}")


def valid(p):
    return (p.get("draft") is False
            and eligible(p, os.environ["GITHUB_REPOSITORY"], os.environ["APPROVED_BASE"],
                     os.environ["AUTOMATION_PR_AUTHOR"])
            and p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"])


def discover():
    base = os.environ["APPROVED_BASE"]
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "push":
        review.require(os.environ["GITHUB_REF"] == f"refs/heads/{base}", "Unexpected push ref")
    elif event == "pull_request_target":
        review.require(os.environ["EVENT_ACTION"] == "ready_for_review" and
                       os.environ["EVENT_BASE"] == base, "Unexpected PR handover")
    else:
        review.require(event in ("schedule", "workflow_dispatch"), "Unexpected sync event")
    prs = [p for page in review.pages(f"{review.repo()}/pulls?state=open&base={base}&per_page=100") for p in page]
    numbers = []
    for p in prs:
        if event == "pull_request_target" and str(p["number"]) != os.environ["EVENT_PR"]:
            continue
        if valid(p):
            numbers.append(p["number"])
        else:
            print(f"PR #{p['number']} skipped: draft or unsupported provenance, branch, or repository")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write("prs=" + json.dumps(numbers, separators=(",", ":")) + "\n")
    print(f"Found {len(numbers)} AI pull requests for branch synchronization")


def current(n):
    p = review.api(f"{review.repo()}/pulls/{n}")
    review.require(valid(p), "PR no longer eligible for synchronization")
    review.require(str(p["number"]) == str(n) and SHA.fullmatch(p["head"]["sha"])
                   and SHA.fullmatch(p["base"]["sha"]), "Invalid PR snapshot")
    return p


def report_conflict(p):
    n, head, base = p["number"], p["head"]["sha"], p["base"]["sha"]
    marker = f"<!-- central-ai-sync-conflict pr={n} head={head} base={base} -->"
    comments = [c for page in review.pages(f"{review.repo()}/issues/{n}/comments?per_page=100") for c in page]
    if not any((c.get("user") or {}).get("login") in
               ("github-actions[bot]", os.environ["AUTOMATION_PR_AUTHOR"]) and
               (c.get("user") or {}).get("type") == "Bot" and
               c.get("issue_url") == f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/issues/{n}" and
               (c.get("body") or "").startswith(marker) for c in comments):
        review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
                  "body=" + marker + "\n### Automatic branch synchronization found a merge conflict\n\n"
                  "The PR remains unchanged. The conflict handoff can retry this exact head/base; "
                  "a maintainer can resolve it manually if needed.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"conflict=true\nhead={head}\nbase={base}\n")


def run():
    n = os.environ["PR_NUMBER"]
    review.require(re.fullmatch(r"[1-9][0-9]*", n), "Invalid PR number")
    if not valid(review.api(f"{review.repo()}/pulls/{n}")):
        print(f"PR #{n} became ineligible before the branch queue; skipped")
        return
    for advance in range(3):
        p = current(n)
        head, base = p["head"]["sha"], p["base"]["sha"]
        comparison = review.api(f"{review.repo()}/compare/{base}...{head}")
        review.require(comparison.get("status") in ("ahead", "identical", "behind", "diverged"),
                       "Unable to compare PR and base")
        if comparison["status"] in ("ahead", "identical"):
            print(f"PR #{n} already contains base {base}")
            return
        for settle in range(6):
            p = current(n)
            if p["head"]["sha"] != head or p["base"]["sha"] != base:
                break
            if p.get("mergeable") is False and p.get("mergeable_state") == "dirty":
                report_conflict(p)
                return
            if p.get("mergeable") is True:
                break
            time.sleep(min(2 ** settle, 10))
        else:
            raise review.ReviewPolicyError("Mergeability stayed unknown; retry on next reconciliation")
        if p["head"]["sha"] != head or p["base"]["sha"] != base:
            continue
        # This installation token is an App token, so the resulting push wakes
        # consumer PR checks and previews. GitHub rejects a stale expected head.
        try:
            review.gh(f"{review.repo()}/pulls/{n}/update-branch", "-X", "PUT",
                      "-f", f"expected_head_sha={head}")
        except Exception:
            latest = current(n)
            if latest["head"]["sha"] != head or latest["base"]["sha"] != base:
                continue
            if latest.get("mergeable") is False and latest.get("mergeable_state") == "dirty":
                report_conflict(latest)
                return
            if advance < 2:
                time.sleep(2 ** advance)
                continue
            raise
        for _ in range(30):
            latest = current(n)
            if latest["head"]["sha"] != head:
                commit = review.api(f"{review.repo()}/commits/{latest['head']['sha']}")
                parents = {row["sha"] for row in commit["parents"]}
                review.require(head in parents and base in parents,
                               "Updated head is not the expected normal merge commit")
                if latest["base"]["sha"] != base:
                    break
                print(f"PR #{n} updated with merge commit {latest['head']['sha']}")
                return
            time.sleep(3)
        else:
            raise review.ReviewPolicyError("Update-branch response is pending; retry reconciliation")
    raise review.ReviewPolicyError("Base or head advanced repeatedly; retry reconciliation")


if __name__ == "__main__":
    {"discover": discover, "run": run}[sys.argv[1]]()
