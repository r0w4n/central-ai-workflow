#!/usr/bin/env python3
"""Trusted native merge-commit synchronization for idle AI PRs."""
import base64
import hashlib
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
DIGEST = re.compile(r"[0-9a-f]{64}")
CONFLICT_MARKER = re.compile(
    r"<!-- central-ai-sync-conflict pr=([1-9][0-9]*) head=([0-9a-f]{40}) "
    r"base=([0-9a-f]{40})(?: identity=([0-9a-f]{64}))? -->")
DISPATCH_MARKER = re.compile(
    r"<!-- central-ai-sync-dispatch pr=([1-9][0-9]*) head=([0-9a-f]{40}) "
    r"base=([0-9a-f]{40})(?: identity=([0-9a-f]{64}))? attempt=([1-9][0-9]*) -->")
# A reservation that no worker consumed is retried after this window. The
# per-conflict and per-head caps below are the delivery safety budget, not the
# coding attempt budget owned by the remediation workflow.
DISPATCH_GRACE_SECONDS = 900
MAX_DISPATCHES_PER_CONFLICT = 3
MAX_DISPATCHES_PER_HEAD = 6
CONFLICT_STALE_SECONDS = 7200
# Continuous wake-ups (default-branch pushes, schedules and completion events)
# must not spend synchronization or conflict-remediation work on owner-held work.
# A manual dispatch and the ready-for-review handover remain available so the
# landing lane can still be updated on demand.
CONTINUOUS_EVENTS = ("push", "schedule", "workflow_run")
# Conflict markers are structural; their commit labels and the clean context
# around them are not part of a retry identity.
MARKER = re.compile(rb"^(<{7}|={7}|\|{7}|>{7})(?: .*)?$")


def conflict_sections(blob):
    """Conflicting sections only, or None when the markers are not verifiable.

    Preserves sides, ordering, multiplicity and content. Clean surrounding edits
    and line offsets cannot change the result. Binary, delete/rename and
    ambiguous marker states fall back to the conservative full content.
    """
    lines = blob.splitlines(keepends=True)
    if b"\0" in blob:
        # Binary or otherwise non-textual merges are not safely parseable.
        return None
    sections, index = [], 0
    while index < len(lines):
        token = MARKER.match(lines[index].rstrip(b"\r\n"))
        if not token or token[1] != b"<<<<<<<":
            index += 1
            continue
        inner = []
        index += 1
        while index < len(lines):
            token = MARKER.match(lines[index].rstrip(b"\r\n"))
            inner.append((token[1] if token else None, lines[index]))
            if token and token[1] == b">>>>>>>":
                break
            index += 1
        markers = [row[0] for row in inner if row[0]]
        if (not inner or inner[-1][0] != b">>>>>>>"
                or markers.count(b">>>>>>>") != 1 or markers.count(b"=======") != 1
                or markers.count(b"|||||||") > 1 or b"<<<<<<<" in markers):
            return None
        sections.append(b"<<<<<<<\n" + b"".join(
            token + b"\n" if token else line for token, line in inner))
        index += 1
    return sections or None


def conflict_identity_content(blob):
    sections = conflict_sections(blob)
    if sections is None:
        return b"unparsed\0" + blob
    return b"".join(b"section\0" + section + b"\0" for section in sections)


def valid(p):
    return (eligible(p, os.environ["GITHUB_REPOSITORY"], os.environ["APPROVED_BASE"],
                     os.environ["AUTOMATION_PR_AUTHOR"])
            and p["base"]["repo"]["full_name"] == os.environ["GITHUB_REPOSITORY"])


WAKE_TITLE = re.compile(
    r"^(?:Central AI review PR #|AI review PR #|AI task PR #|"
    r"Close AI CI remediation for PR #)([1-9][0-9]*)$")
WAKE_ISSUE = re.compile(r"^AI task issue #([1-9][0-9]*)(?: claim [1-9][0-9]*)?$")
ISSUE_BRANCH = re.compile(r"ai/issue-([1-9][0-9]*)$")


def completion_target():
    """PRs a completed run can unblock, or None when it is not attributable.

    A completion wakeup exists to resume work that the finished run deferred.
    Fanning out every open AI PR for each completion multiplies no-op jobs in
    the per-PR queues and delays the PR that actually needs to converge. Only
    the run title, which Central itself sets, is trusted here; an unknown or
    unreadable payload keeps the conservative full sweep so a missed parse
    cannot strand a branch.
    """
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return None
    run = payload.get("workflow_run") if isinstance(payload, dict) else None
    title = run.get("display_title") if isinstance(run, dict) else None
    if not isinstance(title, str):
        return None
    title = title.strip()
    match = WAKE_TITLE.fullmatch(title)
    if match:
        return {"prs": {int(match[1])}, "issues": set()}
    match = WAKE_ISSUE.fullmatch(title)
    if match:
        return {"prs": set(), "issues": {int(match[1])}}
    return None


def woken(p, target):
    """Whether this completion can affect the PR; None targets every PR."""
    if target is None:
        return True
    if p["number"] in target["prs"]:
        return True
    match = ISSUE_BRANCH.fullmatch(p["head"]["ref"])
    return bool(match and int(match[1]) in target["issues"])


def owner_held(p):
    """An explicit owner hold: merge label or an owner-converted draft.

    Automation publishes AI pull requests as drafts; that is a delivery state,
    not an owner hold. Continuous synchronization still skips any draft, but
    conflict remediation and a genuinely required refresh may target it.
    Unreadable draft provenance is treated as held (fail closed).
    """
    labels = {label.get("name") if isinstance(label, dict) else label
              for label in p.get("labels") or []}
    if "ai-no-merge" in labels:
        return True
    if not p.get("draft"):
        return False
    try:
        return review.owner_draft_hold(p)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"PR #{p['number']}: draft ownership unavailable ({review.diagnostic(exc)}); "
              "treating it as an owner hold")
        return True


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
    target = completion_target() if event == "workflow_run" else None
    prs = [p for page in review.pages(f"{review.repo()}/pulls?state=open&base={base}&per_page=100") for p in page]
    numbers = []
    for p in prs:
        if event == "pull_request_target" and str(p["number"]) != os.environ["EVENT_PR"]:
            continue
        if not woken(p, target):
            print(f"PR #{p['number']} skipped: the completed run did not target it")
            continue
        if event in CONTINUOUS_EVENTS and owner_held(p):
            # Keep owner-held work intact and quiet until the owner resumes it;
            # manual dispatch and the ready handover remain available.
            print(f"PR #{p['number']} skipped: owner-held draft or merge hold")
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
        issue_match = WAKE_ISSUE.fullmatch(title)
        if issue_match and issue_match[1] == issue:
            return True
        match = re.fullmatch(r"AI task (PR) #([1-9][0-9]*)", title)
        if not match:
            # Unattributable runs are not assumed to belong to this PR. The
            # per-PR branch concurrency group already serialises writers for
            # the same PR; treating every active task as this one starves sync
            # for unrelated PRs indefinitely.
            continue
        if match[2] == str(p["number"]):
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


def comments_for(n):
    return [c for page in review.pages(f"{review.repo()}/issues/{n}/comments?per_page=100") for c in page]


def recorded_identity(p, comments, head, base):
    """Reuse the trusted conflict identity already published for this snapshot."""
    for c in comments:
        match = CONFLICT_MARKER.fullmatch((c.get("body") or "").split("\n", 1)[0])
        if (match and app_comment(c, p) and match[1] == str(p["number"])
                and match[2] == head and match[3] == base and match[4]):
            return match[4]
    return None


def conflict_identity(p, comments, head, base):
    """Content identity of this exact conflict, reusing or recomputing it."""
    return recorded_identity(p, comments, head, base) or probe_conflict(head, base)


def reserve_conflict(p, comments, base, identity):
    """Reserve one bounded conflict dispatch; return (dispatched, reason, next).

    Only conflict-kind remediation state may pause conflict recovery: a CI
    escalation or CI retry describes a different lifecycle and never suppresses
    this handoff. Identical conflict content is deduplicated across base churn
    by the content identity, and the per-head cap bounds all identities.
    """
    n, head = p["number"], p["head"]["sha"]
    review.require(SHA.fullmatch(head) and SHA.fullmatch(base) and DIGEST.fullmatch(identity),
                   "Invalid conflict dispatch identity")
    states = [(c, m) for c in comments if trusted(c, p)
              and (m := REMEDIATION.fullmatch((c.get("body") or "").split("\n", 1)[0]))
              and m[1] == str(n) and m[8] == "conflict"]
    if states:
        c, latest = max(states, key=lambda row: row[0]["id"])
        if latest[9] == identity:
            if latest[5] == "escalated":
                return (False, "conflict remediation was escalated for this exact conflict",
                        "owner action: review the escalation comment; resolve the conflict manually or change the source")
            updated = datetime.fromisoformat(c["updated_at"].replace("Z", "+00:00"))
            if (latest[5] == "in_progress"
                    and (datetime.now(timezone.utc) - updated).total_seconds() < CONFLICT_STALE_SECONDS):
                return (False, "conflict remediation is already running for this conflict",
                        "no owner action until the running remediation publishes or fails")
    reservations = [(c, m) for c in comments if app_comment(c, p)
                    and (m := DISPATCH_MARKER.fullmatch((c.get("body") or "").split("\n", 1)[0]))
                    and m[1] == str(n)]
    # Legacy reservations without identity bound the same exact snapshot.
    current = [(c, m) for c, m in reservations
               if m[2] == head and m[3] == base and m[4] in (None, identity)]
    if current:
        stamp = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c, _ in current)
        if (datetime.now(timezone.utc) - stamp).total_seconds() < DISPATCH_GRACE_SECONDS:
            return (False, "conflict remediation was already requested recently",
                    "no owner action; the queued conflict remediation run delivers the request")
    attempt = max((int(m[5]) for _, m in current), default=0)
    if attempt >= MAX_DISPATCHES_PER_CONFLICT or len(reservations) >= MAX_DISPATCHES_PER_HEAD:
        marker = (f"<!-- central-ai-sync-dispatch-exhausted pr={n} head={head} "
                  f"base={base} identity={identity} -->")
        if not any(app_comment(c, p) and (c.get("body") or "").startswith(marker) for c in comments):
            review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
                      "body=" + marker + "\nConflict dispatch recovery exhausted; inspect remediation runs before retrying manually.")
        return (False, "conflict dispatch recovery is exhausted for this head",
                "owner action: inspect the remediation runs; resolve manually or change the source")
    review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
              "body=" + f"<!-- central-ai-sync-dispatch pr={n} head={head} base={base} "
                       f"identity={identity} attempt={attempt + 1} -->\n"
                       "Reserved bounded conflict remediation dispatch.")
    return (True, f"bounded conflict remediation requested (attempt {attempt + 1})", "")


def report_conflict(p, base, identity, comments=None):
    n, head = p["number"], p["head"]["sha"]
    comments = comments_for(n) if comments is None else comments
    marker = f"<!-- central-ai-sync-conflict pr={n} head={head} base={base} identity={identity} -->"
    if not any(app_comment(c, p) and
               (c.get("body") or "").split("\n", 1)[0] == marker for c in comments):
        review.gh(f"{review.repo()}/issues/{n}/comments", "-X", "POST", "-f",
                  "body=" + marker + "\n### Automatic branch synchronization found a merge conflict\n\n"
                  "The pull request remains unchanged. This conflict snapshot can retry a bounded "
                  "remediation; identical conflict content is not retried on base churn. "
                  "A maintainer can resolve it manually if needed.")
    dispatched, reason, next_step = reserve_conflict(p, comments, base, identity)
    if dispatched:
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"conflict=true\nhead={head}\nbase={base}\nidentity={identity}\n")
    return dispatched, reason, next_step


def git_probe(root, args, env):
    # Never print command output: merge diagnostics may contain untrusted
    # filenames, and transport errors may contain authentication details.
    try:
        return subprocess.run(["git", "-C", str(root), *args], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=90).returncode
    except (OSError, subprocess.TimeoutExpired):
        raise review.ReviewPolicyError("Exact-snapshot Git conflict probe unavailable") from None


def git_capture(root, args, env):
    """Run a read-only Git command and return it without ever logging output."""
    try:
        return subprocess.run(["git", "-C", str(root), *args], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=90, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise review.ReviewPolicyError("Exact-snapshot Git conflict probe unavailable") from None


def pinned_conflict_identity(root, head, base, env):
    """Content identity of the exact merge conflict, or None when it merges cleanly.

    Only the conflicted paths' merged content contributes, with conflict-marker
    commit labels removed. Advancing the base in unrelated files therefore keeps
    the identity, while a materially changed conflict produces a new one. The
    tree is read from the pinned objects; nothing is checked out or written.
    """
    review.require(SHA.fullmatch(head) and SHA.fullmatch(base),
                   "Invalid exact conflict snapshot")
    review.require(git_probe(root, ["merge-base", base, head], env) == 0,
                   "Exact-snapshot conflict probe has no verified common history")
    result = git_capture(root, ["merge-tree", "--write-tree", "-z", base, head], env)
    review.require(result.returncode in (0, 1),
                   "Exact-snapshot merge-tree failed; conflict not verified")
    if result.returncode == 0:
        return None
    records = result.stdout.split(b"\0")
    tree = records[0].decode("ascii", "replace") if records else ""
    review.require(re.fullmatch(r"[0-9a-f]{40,64}", tree) is not None,
                   "Exact-snapshot merge-tree returned no tree")
    conflicted = {}
    for record in records[1:]:
        match = re.fullmatch(rb"[0-7]{6} [0-9a-f]+ [1-3]\t(.+)", record, re.S)
        if match:
            conflicted.setdefault(match[1], []).append(record)
    review.require(bool(conflicted), "Exact-snapshot conflict has no conflicted paths")
    digest = hashlib.sha256()
    for path in sorted(conflicted):
        blob = git_capture(root, ["cat-file", "blob", f"{tree}:{os.fsdecode(path)}"], env)
        content = (conflict_identity_content(blob.stdout) if blob.returncode == 0
                   else b"\n".join(conflicted[path]))
        digest.update(path + b"\0" + content + b"\0")
    return digest.hexdigest()


def pinned_merge_conflict(root, head, base, env):
    return pinned_conflict_identity(root, head, base, env) is not None


def probe_conflict(head, base):
    """Exact conflict identity, or None when the pinned pair merges cleanly.

    Fallback only after a rejected native update and stale dirty metadata.
    Fetch exactly the pinned objects into a fresh bare repository using
    the caller token with Contents read scope. No checkout, hooks, consumer
    configuration, custom merge drivers, or App publication credential.
    """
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
        return pinned_conflict_identity(root, head, base, env)


def update_error_status(exc):
    # Preserve a bounded, safe diagnostic without exposing arbitrary remote
    # error strings or credentials as GitHub workflow commands.
    stderr = getattr(exc, "stderr", b"") or b""
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")
    match = re.search(r"\bHTTP ([1-5][0-9]{2})\b", stderr)
    return "HTTP " + match[1] if match else type(exc).__name__


def dispatch_conflict(p, base, identity, comments):
    """Report the exact conflict and either dispatch or explain the pause."""
    dispatched, reason, next_step = report_conflict(p, base, identity, comments)
    if dispatched:
        outcome(p["number"], "conflicted", f"head {p['head']['sha']} against {base}")
    else:
        outcome(p["number"], "blocked", f"{reason}; next: {next_step}")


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
            outcome(n, "deferred", "active independent review or merge episode; "
                                    "synchronisation resumes when it completes")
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
            if p.get("mergeable") is False and p.get("mergeable_state") == "dirty":
                rows = comments_for(n)
                identity = conflict_identity(p, rows, head, base)
                latest = current(n)
                if latest["head"]["sha"] != head or base_tip() != base:
                    p = latest
                    break
                if identity:
                    dispatch_conflict(latest, base, identity, rows)
                    return
                # Dirty metadata can outlive the actual conflict. Only an
                # exact clean merge proceeds to the native update below.
                p = latest
                break
            if p.get("mergeable") is True or p["base"]["sha"] != base:
                # Native update-branch resolves the live base server-side and
                # rejects conflicts; stale mergeability cannot authorize AI.
                break
            time.sleep(min(2 ** settle, 10))
        else:
            raise review.ReviewPolicyError("Mergeability stayed unknown; retry on next reconciliation")
        if p["head"]["sha"] != head or base_tip() != base:
            continue
        refresh = review.branch_refresh_required(p, base)
        if refresh == "unknown":
            outcome(n, "deferred", "branch state could not be refreshed safely (unknown)")
            return
        required = refresh in ("base-diverged", "native-up-to-date")
        if (refresh == ""
                and os.environ.get("GITHUB_EVENT_NAME") in CONTINUOUS_EVENTS):
            # #614: neither automation drafts nor ready/armed heads may be
            # churned merely because main advanced. The shared refresh
            # decision already proved the movement is additive and compatible,
            # so an update-branch would only restart CI, invalidate a
            # successful review and create a fresh obligation. A real native
            # up-to-date rule, a diverged base or a conflict is handled
            # above/below; manual dispatch still updates on request.
            outcome(n, "deferred", "compatible base movement; no branch update "
                                   "is required under the loose-base contract")
            return
        if os.environ.get("CONTINUOUS_UPDATE", "true") != "true" and not required:
            # ACK-D (#366): stop continuous branch updates while keeping the
            # conflict detection and remediation above. Manual dispatch and
            # the ready handover remain available to update on request; a
            # genuinely required refresh is still performed once.
            outcome(n, "deferred", "continuous synchronization disabled; "
                                   "manual dispatch or ready handover may update")
            return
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
                # REST PR base.sha may remain stale even though the native
                # update sees the live branch. Do not trust dirty on its own.
                # Independently compute mergeability of the exact pinned pair.
                rows = comments_for(n)
                identity = conflict_identity(latest, rows, head, base)
                latest = current(n)
                if latest["head"]["sha"] != head or base_tip() != base:
                    continue
                if identity:
                    dispatch_conflict(latest, base, identity, rows)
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
