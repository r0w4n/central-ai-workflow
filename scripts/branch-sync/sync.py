#!/usr/bin/env python3
"""Trusted native merge-commit synchronization for idle AI PRs."""
import base64
import json
import os
import re
import sys
import subprocess
import tempfile
import time
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adversarial-review"))
import review
from recovery_policy import eligible, active_for, REMEDIATION, trusted, checkpoint_recovered

SHA = re.compile(r"[0-9a-f]{40}")


def valid(p):
    return (eligible(p, os.environ["GITHUB_REPOSITORY"], os.environ["APPROVED_BASE"],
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
        review.require(event in ("schedule", "workflow_dispatch", "workflow_run"), "Unexpected sync event")
    if event == "workflow_run":
        review.require(os.environ.get("EVENT_ACTION") == "completed", "Unexpected workflow completion event")
    prs = [p for page in review.pages(f"{review.repo()}/pulls?state=open&base={base}&per_page=100") for p in page]
    numbers = []
    for p in prs:
        if event == "pull_request_target" and str(p["number"]) != os.environ["EVENT_PR"]:
            continue
        if valid(p):
            numbers.append(p["number"])
        else:
            print(f"PR #{p['number']} skipped: unsupported provenance, branch, or repository")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write("prs=" + json.dumps(numbers, separators=(",", ":")) + "\n")
    print(f"Found {len(numbers)} AI pull requests for branch synchronization")


def current(n):
    p = review.api(f"{review.repo()}/pulls/{n}")
    review.require(valid(p), "PR no longer eligible for synchronization")
    review.require(str(p["number"]) == str(n) and SHA.fullmatch(p["head"]["sha"])
                   and SHA.fullmatch(p["base"]["sha"]), "Invalid PR snapshot")
    return p


def base_tip():
    return review.base_tip()


def outcome(n, state, detail):
    print(f"PR #{n}: {state}: {detail}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as out:
            out.write(f"action={state}\ndetail={detail}\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            out.write(f"PR #{n}: **{state}** — {detail}\n")


def active_task_for(runs, p):
    issue = p["head"]["ref"].split("-")[-1]
    for row in runs:
        title = row.get("display_title") or ""
        match = re.fullmatch(r"AI task (issue|PR) #([1-9][0-9]*)", title)
        close = re.fullmatch(r"Close AI CI remediation for PR #([1-9][0-9]*)", title)
        if close and close[1] != str(p["number"]):
            continue
        # Older callers have no structured run name. Defer conservatively.
        if not match or (match[1] == "issue" and match[2] == issue) or (
                match[1] == "PR" and match[2] == str(p["number"])):
            return True
    return False


def busy(p):
    # The sync job already holds the PR writer queue. Check review runs (which
    # also have unlocked read-only stages) and initial implementation runs
    # (which use the issue key) before touching a published draft.
    task = os.environ["CALLER_WORKFLOW"]
    router = os.environ.get("REVIEW_ROUTER", "adversarial-review.yml")
    review.require(all(re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", f) for f in (task, router)),
                   "Invalid workflow filename")
    original = os.environ["GH_TOKEN"]
    os.environ["GH_TOKEN"] = os.environ["ACTIONS_READ_TOKEN"]
    try:
        def runs(filename):
            return [row for status in ("queued", "in_progress", "waiting", "pending", "requested")
                    for page in review.pages(f"{review.repo()}/actions/workflows/{filename}/runs?status={status}&per_page=100")
                    for row in page["workflow_runs"]]
        return active_task_for(runs(task), p) or active_for(runs(router), p)
    finally:
        os.environ["GH_TOKEN"] = original


def app_comment(c, p):
    return ((c.get("user") or {}).get("login") == os.environ["AUTOMATION_PR_AUTHOR"]
            and (c.get("user") or {}).get("type") == "Bot"
            and c.get("issue_url") == f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/issues/{p['number']}")


def reserve_conflict(p, comments, base):
    # Reserve before dispatch to survive an ambiguous or lost API response.
    # The remediation workflow owns the coding attempt budget; this separate
    # budget bounds delivery retries when no worker takes the reservation.
    n, head = p["number"], p["head"]["sha"]
    records = [(c, REMEDIATION.fullmatch((c.get("body") or "").split("\n", 1)[0]))
               for c in comments if trusted(c, p)]
    states = [(c, m) for c, m in records if m and m[1] == str(n)]
    if states:
        _, latest = max(states, key=lambda row: row[0]["id"])
        if latest[7] == head and latest[5] in ("escalated", "ci-retry"):
            print(f"PR #{n}: remediation already paused for this head")
            return False
    prefix = f"<!-- central-ai-sync-dispatch pr={n} head={head} base={base} attempt="
    reservations = [(c, re.fullmatch(re.escape(prefix) + r"([1-3]) -->", (c.get("body") or "").split("\n", 1)[0]))
                    for c in comments if app_comment(c, p)]
    reservations = [(c, m) for c, m in reservations if m]
    attempt = max((int(m[1]) for _, m in reservations), default=0)
    if reservations:
        stamp = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c, _ in reservations)
        if (datetime.now(timezone.utc) - stamp).total_seconds() < 900:
            print(f"PR #{n}: conflict dispatch already reserved; waiting for delivery")
            return False
    if attempt >= 3:
        marker = f"<!-- central-ai-sync-dispatch-exhausted pr={n} head={head} base={base} -->"
        if not any(app_comment(c, p) and (c.get("body") or "").startswith(marker) for c in comments):
            review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
                      "body=" + marker + "\nConflict dispatch recovery exhausted; inspect remediation runs before retrying manually.")
        return False
    review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
              "body=" + prefix + f"{attempt + 1} -->\nReserved bounded conflict remediation dispatch.")
    return True


def report_conflict(p, base):
    n, head = p["number"], p["head"]["sha"]
    marker = f"<!-- central-ai-sync-conflict pr={n} head={head} base={base} -->"
    comments = [c for page in review.pages(f"{review.repo()}/issues/{n}/comments?per_page=100") for c in page]
    if not any(app_comment(c, p) and
               (c.get("body") or "").split("\n", 1)[0] == marker for c in comments):
        review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
                  "body=" + marker + "\n### Automatic branch synchronization found a merge conflict\n\n"
                  "The PR remains unchanged. The conflict handoff can retry this exact head/base; "
                  "a maintainer can resolve it manually if needed.")
    if not reserve_conflict(p, comments, base):
        return
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"conflict=true\nhead={head}\nbase={base}\n")


def git_probe(root, args, env):
    # Never print command output: merge diagnostics may contain untrusted
    # filenames, and transport errors may contain authentication details.
    try:
        return subprocess.run(["git", "-C", str(root), *args], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=90).returncode
    except (OSError, subprocess.TimeoutExpired):
        raise review.ReviewPolicyError("Exact-snapshot Git conflict probe unavailable") from None


def pinned_merge_conflict(root, head, base, env):
    review.require(SHA.fullmatch(head) and SHA.fullmatch(base),
                   "Invalid exact conflict snapshot")
    review.require(git_probe(root, ["merge-base", base, head], env) == 0,
                   "Exact-snapshot conflict probe has no verified common history")
    rc = git_probe(root, ["merge-tree", "--write-tree", base, head], env)
    review.require(rc in (0, 1), "Exact-snapshot merge-tree failed; conflict not verified")
    return rc == 1


def probe_conflict(head, base):
    # Fallback only after a rejected native update and stale dirty metadata.
    # Fetch exactly the pinned objects into a fresh bare repository using
    # the caller token with Contents read scope. No checkout, hooks, consumer
    # configuration, custom merge drivers, or App publication credential.
    repository = os.environ["GITHUB_REPOSITORY"]
    review.require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
                   and SHA.fullmatch(head) and SHA.fullmatch(base),
                   "Invalid conflict probe repository or snapshot")
    with tempfile.TemporaryDirectory(prefix="central-conflict-") as root:
        env = {"PATH": os.environ["PATH"], "HOME": root, "LC_ALL": "C",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_TERMINAL_PROMPT": "0"}
        review.require(git_probe(root, ["init", "--bare", "--template="], env) == 0,
                       "Could not initialise isolated conflict probe")
        auth = base64.b64encode(
            ("x-access-token:" + os.environ["ACTIONS_READ_TOKEN"]).encode()).decode()
        fetch_env = {**env, "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                     "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth}
        review.require(git_probe(root, ["fetch", "--no-tags", "--no-recurse-submodules",
                                       "--no-auto-gc", f"https://github.com/{repository}.git",
                                       f"{base}:refs/heads/base", f"{head}:refs/heads/head"],
                                 fetch_env) == 0,
                       "Could not fetch exact conflict snapshot read-only")
        return pinned_merge_conflict(root, head, base, env)


def update_error_status(exc):
    # Preserve a bounded, safe diagnostic without exposing arbitrary remote
    # error strings or credentials as GitHub workflow commands.
    stderr = getattr(exc, "stderr", b"") or b""
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")
    match = re.search(r"\bHTTP ([1-5][0-9]{2})\b", stderr)
    return "HTTP " + match[1] if match else type(exc).__name__


def run():
    n = os.environ["PR_NUMBER"]
    review.require(re.fullmatch(r"[1-9][0-9]*", n), "Invalid PR number")
    if not valid(review.api(f"{review.repo()}/pulls/{n}")):
        outcome(n, "skipped", "PR no longer eligible")
        return
    for advance in range(3):
        p = current(n)
        head, base = p["head"]["sha"], base_tip()
        comparison = review.api(f"{review.repo()}/compare/{base}...{head}")
        review.require(comparison.get("status") in ("ahead", "identical", "behind", "diverged"),
                       "Unable to compare PR and base")
        if comparison["status"] in ("ahead", "identical"):
            if base_tip() != base:
                continue
            outcome(n, "current", f"contains authoritative base {base}")
            return
        if busy(p):
            outcome(n, "deferred", "active AI work")
            return
        body = p.get("body") or ""
        if ("<!-- central-ai-implementation-pending -->" in body
                or "<!-- central-ai-checkpoint-pending -->" in body
                or "**Incomplete recovery checkpoint.**" in body):
            comments = [c for page in review.pages(f"{review.repo()}/issues/{n}/comments?per_page=100") for c in page]
            if not checkpoint_recovered(p, comments):
                outcome(n, "deferred", "implementation recovery in progress")
                return
        for settle in range(6):
            p = current(n)
            if p["head"]["sha"] != head or base_tip() != base:
                break
            # Mergeability belongs to the PR snapshot, not necessarily the current ref.
            if p.get("mergeable") is False and p.get("mergeable_state") == "dirty" and p["base"]["sha"] == base:
                outcome(n, "conflicted", f"head {head} against {base}")
                report_conflict(p, base)
                return
            if p.get("mergeable") is True or p["base"]["sha"] != base:
                # Native update-branch resolves the live base server-side and
                # rejects conflicts; stale mergeability cannot authorize AI.
                break
            time.sleep(min(2 ** settle, 10))
        else:
            raise review.ReviewPolicyError("Mergeability stayed unknown; retry on next reconciliation")
        if p["head"]["sha"] != head or base_tip() != base:
            continue
        # This installation token is an App token, so the resulting push wakes
        # consumer PR checks and previews. GitHub rejects a stale expected head.
        try:
            review.gh(f"{review.repo()}/pulls/{n}/update-branch", "-X", "PUT",
                      "-f", f"expected_head_sha={head}")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            print(f"PR #{n}: native update rejected ({update_error_status(exc)}); rechecking pinned snapshot")
            latest = current(n)
            if latest["head"]["sha"] != head or base_tip() != base:
                continue
            if latest.get("mergeable") is False and latest.get("mergeable_state") == "dirty":
                if latest["base"]["sha"] == base:
                    outcome(n, "conflicted", f"head {head} against {base}")
                    report_conflict(latest, base)
                    return
                # REST PR base.sha may remain stale even though the native
                # update sees the live branch. Do not trust dirty on its own.
                # Independently compute mergeability of the exact pinned pair.
                confirmed = probe_conflict(head, base)
                latest = current(n)
                if latest["head"]["sha"] != head or base_tip() != base:
                    continue
                if confirmed:
                    outcome(n, "conflicted", f"head {head} against {base}; exact Git merge-tree confirmed")
                    report_conflict(latest, base)
                    return
                # A stale dirty status with a clean exact merge must not
                # start an AI recovery. Surface the native update rejection.
                raise review.ReviewPolicyError(
                    f"Native update rejected ({update_error_status(exc)}); exact snapshot merges cleanly") from exc
            if advance < 2:
                time.sleep(2 ** advance)
                continue
            raise
        for _ in range(30):
            latest = current(n)
            if latest["head"]["sha"] != head:
                commit = review.api(f"{review.repo()}/commits/{latest['head']['sha']}")
                parents = {row["sha"] for row in commit["parents"]}
                new_base = base_tip()
                # GitHub can merge a newer base after the request. Verify the old
                # head is a parent and the result contains the pinned base.
                review.require(len(parents) == 2 and head in parents and
                               (base in parents or review.base_fresh(latest["head"]["sha"], base)),
                               "Updated head is not the expected normal merge commit")
                if new_base != base:
                    break
                outcome(n, "updated", f"merge commit {latest['head']['sha']}")
                return
            time.sleep(3)
        else:
            raise review.ReviewPolicyError("Update-branch response is pending; retry reconciliation")
    raise review.ReviewPolicyError("Base or head advanced repeatedly; retry reconciliation")


if __name__ == "__main__":
    {"discover": discover, "run": run}[sys.argv[1]]()
