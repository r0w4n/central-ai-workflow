#!/usr/bin/env python3
"""Collect Central backlog state, select work and boundedly admit it (#237).

The scheduler runs from protected Central ``main``. It reads authoritative
GitHub state, delegates ordering to the pure policy in ``schedule.py`` and, only
with ``--apply``, posts an admission claim and dispatches the self-hosted task
workflow for each selected issue. One run fills every free admission slot from a
single severity-ordered queue; terminal grants are reconciled before selection,
and the task workflow revalidates the live issue and exact claim.

No state is kept locally. Deduplication uses the existing AI branch/open pull
request, the unreleased admission claim and a bounded attempt count for the
current issue snapshot.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
_ADVERSARIAL_REVIEW = Path(__file__).resolve().parents[1] / "adversarial-review"
if str(_ADVERSARIAL_REVIEW) not in sys.path:
    sys.path.insert(0, str(_ADVERSARIAL_REVIEW))

import admission  # noqa: E402
import requirements  # noqa: E402
import schedule  # noqa: E402

TASK_WORKFLOW = "central-ai-task.yml"
TASK_WORKFLOW_VARIABLE = "CENTRAL_TASK_WORKFLOW"
# The trusted Central revision whose policy an owner decision was reconciled
# against. The hosted scheduler runs from the protected default branch, so its
# exact commit is authoritative when available.
POLICY_REVISION = (os.environ.get("CENTRAL_SHA")
                   or os.environ.get("GITHUB_SHA") or "unversioned")
MAX_PAGES = 5
RUN_VISIBILITY_GRACE = timedelta(minutes=10)
MAX_CONCURRENT_VARIABLE = "CENTRAL_MAX_CONCURRENT_ADMISSIONS"
OWNER = os.environ.get("AUTHORISED_USER", "r0w4n")
TRUSTED_EVIDENCE_AUTHOR = "github-actions[bot]"
EVIDENCE_MARKER = re.compile(
    r"^<!-- central-ai-maintenance-evidence v=1 fingerprint=([0-9a-f]{64}) source=delivery-watchdog -->$")
EVIDENCE_AUDIT_RUN = re.compile(
    r"^- Evidence run: https://github\.com/([^/\s]+/[^/\s]+)/actions/runs/([1-9][0-9]*)$", re.M)
EVIDENCE_DISCOVERY_RUN = re.compile(
    r"^- Discovery run: https://github\.com/([^/\s]+/[^/\s]+)/actions/runs/([1-9][0-9]*)$", re.M)
EVIDENCE_TITLE = re.compile(r"^\[(P[01])\] ")
EVIDENCE_OBLIGATION = re.compile(r"^- Obligation: `([^`]+)` \(([a-z]+)\)$", re.M)
EVIDENCE_FRESH = timedelta(hours=24)
LIVENESS_WORKFLOW = "Central AI reconciliation sweep"
DISCOVERY_WORKFLOW = "Central AI maintenance discovery"
DISCOVERY_WINDOW = timedelta(minutes=15)
# Bound the transitive read used to detect a title-dependency cycle. A chain
# longer than this is reported as unresolved rather than followed forever.
MAX_TITLE_DEPENDENCY_DEPTH = 20

QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(first: 100, states: OPEN, after: $cursor,
           orderBy: {field: CREATED_AT, direction: ASC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title body state createdAt author { login }
        labels(first: 30) { nodes { name } }
        assignees(first: 10) { nodes { login } }
        blockedBy(first: 50) { nodes { number state } }
      }
    }
  }
}
"""


def gh(args, input_text=None, attempts=4):
    """Retry reads, never replay a write after an ambiguous response."""
    if args[0] == "workflow" or "--method" in args:
        attempts = 1
    for attempt in range(1, attempts + 1):
        result = subprocess.run(["gh", *args], text=True, input=input_text,
                                capture_output=True)
        if result.returncode == 0:
            return result.stdout
        detail = (result.stderr or "").strip()
        # A permission or validation error is permanent: do not retry it.
        permanent = (re.search(r"HTTP (?:400|401|403|404|422)\b", detail)
                     and not re.search(r"rate limit", detail, re.I))
        if permanent or attempt == attempts:
            raise RuntimeError(
                f"gh {' '.join(args[:2])} failed after {attempts} attempts: {detail[:500]}")
        delay = 10 * attempt + random.uniform(0, 3)
        print(f"::warning::Transient GitHub read failure ({detail[:160]}); "
              f"retrying in {delay:.0f}s", file=sys.stderr)
        time.sleep(delay)
    raise AssertionError("unreachable")


def gh_json(args, input_text=None, runner=None):
    return json.loads((runner or gh)(args, input_text) or "null")


def api_pages(path, runner):
    value = gh_json(["api", "--paginate", "--slurp", path], runner=runner)
    return [entry for page in value or [] for entry in page]


def issue_nodes(repository, runner):
    owner, name = repository.split("/", 1)
    nodes, cursor = [], None
    for _ in range(MAX_PAGES):
        args = ["api", "graphql", "-f", f"query={QUERY}",
                "-f", f"owner={owner}", "-f", f"name={name}"]
        if cursor:
            args += ["-f", f"cursor={cursor}"]
        connection = gh_json(args, runner=runner)["data"]["repository"]["issues"]
        nodes.extend(connection["nodes"])
        if not connection["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = connection["pageInfo"]["endCursor"]
    raise ValueError(f"Backlog exceeds {MAX_PAGES * 100} open ai-task issues")


def authorisation(issue, owner):
    """Explicit trusted policy that admits an issue without an owner label.

    Owner-authored, open issues with an explicit P0-P3 marker are authorised.
    Trusted evidence-backed policies are added separately and must validate
    their provenance before returning a policy name.
    """
    if (issue.get("state") or "").lower() != "open":
        return None
    if (issue.get("author") or "").lower() != (owner or "").lower():
        return None
    if not schedule.has_priority(issue):
        return None
    return "owner-priority"


def evidence_authorisation(issue, repository, runner=gh, now=None):
    """Admit a bot-authored discovery issue only when its recorded runs prove it.

    Authority requires a trusted maintenance-evidence marker, a P0-P1 title,
    links to successful default-branch runs of the liveness audit and of the
    discovery workflow in this repository, creation inside the discovery run's
    execution window, freshness of both runs, and an underlying obligation that
    is still open. Issue text alone never suffices.
    """
    if (issue.get("author") or "").lower() != TRUSTED_EVIDENCE_AUTHOR:
        return None
    if not EVIDENCE_TITLE.match(issue.get("title") or ""):
        return None
    body = issue.get("body") or ""
    if not any(EVIDENCE_MARKER.match(line) for line in body.splitlines()):
        return None
    audit = EVIDENCE_AUDIT_RUN.search(body)
    discovery = EVIDENCE_DISCOVERY_RUN.search(body)
    if not audit or not discovery:
        return None
    if (audit[1].lower() != repository.lower()
            or discovery[1].lower() != repository.lower()):
        return None
    runs = {}
    for match, name in ((audit, LIVENESS_WORKFLOW), (discovery, DISCOVERY_WORKFLOW)):
        run = gh_json(
            ["api", f"repos/{repository}/actions/runs/{match[2]}"], runner=runner)
        if (run.get("name") != name or run.get("conclusion") != "success"
                or run.get("head_branch") != "main"):
            return None
        runs[name] = run
    try:
        created = admission.parse_time(issue.get("createdAt"))
        started = admission.parse_time(runs[DISCOVERY_WORKFLOW].get("created_at"))
        finished = admission.parse_time(runs[DISCOVERY_WORKFLOW].get("updated_at"))
    except ValueError:
        return None
    if not started <= created <= finished + DISCOVERY_WINDOW:
        return None
    if now is not None and any(
            now - admission.parse_time(run.get("updated_at")) > EVIDENCE_FRESH
            for run in runs.values()):
        return None
    obligation = EVIDENCE_OBLIGATION.search(body)
    if not obligation:
        return None
    parts = obligation[1].split(":")
    if (len(parts) < 3 or parts[1].lower() != repository.lower()
            or not parts[2].isdigit()):
        return None
    number = int(parts[2])
    if obligation[2] in ("pr", "ci", "sync", "command"):
        live = gh_json(["api", f"repos/{repository}/pulls/{number}"], runner=runner)
        if live.get("state") != "open":
            return None
    elif obligation[2] == "issue":
        live = gh_json(["api", f"repos/{repository}/issues/{number}"], runner=runner)
        if live.get("state") != "open":
            return None
    else:
        return None
    return "trusted-evidence"


def _error_detail(exc):
    """Static diagnostic text from a failed command, never model prose."""
    detail = getattr(exc, "stderr", None)
    if detail is None:
        detail = str(exc)
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", "replace")
    return (detail or "").strip()


def concurrent_limit(repository, runner=gh, environ=None):
    """Resolve the WIP limit and report where the effective value came from.

    An explicit environment value (or CLI argument, resolved by the caller)
    wins. Otherwise the owner-set repository variable is read through the
    GitHub API. A confirmed 404 means the variable is genuinely unset (source
    ``default``). Any other failure - a token permission error or a transport
    failure - is *not* proof of the owner's intent either: apply the finite
    default and report ``repository-variable-unreadable``. The source is always
    in the decision output, so the cap is never silently assumed; failing the
    sweep instead would make the repository variable mandatory, which the
    no-variable-gating contract forbids.
    """
    environ = os.environ if environ is None else environ
    value = environ.get(MAX_CONCURRENT_VARIABLE)
    source = "environment"
    if not value:
        source = "repository-variable"
        value = None
        if repository:
            try:
                value = runner(["variable", "get", MAX_CONCURRENT_VARIABLE,
                                "--repo", repository], None).strip()
            except (subprocess.CalledProcessError, RuntimeError) as exc:
                detail = _error_detail(exc)
                if "404" not in detail:
                    source = "repository-variable-unreadable"
                value = None
        if not value:
            return schedule.DEFAULT_MAX_CONCURRENT, (
                "default" if source == "repository-variable" else source)
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{MAX_CONCURRENT_VARIABLE} must be an integer") from exc
    if not 1 <= limit <= schedule.MAX_CONCURRENT:
        raise ValueError(
            f"{MAX_CONCURRENT_VARIABLE} must be between 1 and "
            f"{schedule.MAX_CONCURRENT}")
    return limit, source


def task_runs(repository, runner, task_workflow=TASK_WORKFLOW):
    """One bounded Actions read; unknown coverage cannot prove a dead claim."""
    try:
        page = gh_json(["api", f"repos/{repository}/actions/workflows/"
                        f"{task_workflow}/runs?event=workflow_dispatch&per_page=100"],
                       runner=runner)
        return page["workflow_runs"], page["total_count"]
    except (RuntimeError, subprocess.CalledProcessError, OSError, ValueError,
            TypeError, KeyError) as exc:
        print(f"::warning::Task run evidence unavailable: {_error_detail(exc)[:200]}",
              file=sys.stderr)
        return None


def claim_outcome(claim, number, now, run_index):
    """Return (active, release reason). Only terminal or covered absent work releases.

    A claim ID in the trusted caller's display title identifies the exact
    dispatch. Older generic titles cannot identify a claim, so require a
    complete time window and no potentially matching live run, after a short
    visibility grace. A live exact run holds its slot even past the grant TTL.
    """
    if claim["released"] or run_index is None:
        return claim["active"], None
    runs, total = run_index
    created = admission.parse_time(claim["created_at"])
    title = f"AI task issue #{number} claim {claim['id']}"
    try:
        candidates = [r for r in runs
                      if admission.parse_time(r["created_at"]) >= created]
        exact = [r for r in candidates if r.get("display_title") == title]
        if exact:
            if any(r.get("status") != "completed" for r in exact):
                return True, None
            # A rerun uses the same run ID; all observed matches must be terminal.
            latest = max(exact, key=lambda r: admission.parse_time(r["updated_at"]))
            return False, (f"task run {latest['id']} completed "
                           f"({latest.get('conclusion') or 'no conclusion'}) without an open PR")
        # Legacy dispatches had the generic title. Never attribute somebody
        # else's run to this claim. Only prove quiescence over the whole window.
        covered = total <= len(runs) or any(
            admission.parse_time(r["created_at"]) <= created for r in runs)
        if not covered or now - created < RUN_VISIBILITY_GRACE:
            return claim["active"], None
        generic = [r for r in candidates if r.get("display_title") == "Central AI task"]
        if any(r.get("status") != "completed" for r in generic):
            return True, None
        if generic or not claim["active"]:
            return False, "no live matching task dispatch or open PR in the observed claim window"
    except (ValueError, TypeError, KeyError):
        pass
    return claim["active"], None


SLOT_EVIDENCE = re.compile(
    r"<!-- central-ai-slot-evidence issue=([1-9][0-9]*) "
    r"head=([0-9a-f]{40}|none) branch=ai/issue-([1-9][0-9]*) "
    r"snapshot=([0-9a-f]{64}) blockers=([0-9a-f]{64}) -->")


def release_body(claim, reason, branch_exists, exhausted, snapshot=None,
                 blockers=None, issue_number=None, head=None):
    lines = [f"<!-- central-ai-admission-released claim={claim['id']} -->",
             "### Central admission released",
             f"Claim {claim['id']}: {reason}. This claim no longer occupies an admission slot."]
    if branch_exists:
        lines.append("The preserved AI branch remains in place without an open pull "
                     "request. A corrected contract or recovered dependency reuses it "
                     "under a fresh admission exactly once; no owner action is required "
                     "unless the bounded budget is exhausted.")
    if exhausted:
        lines.append("Owner attention required: the bounded admission budget is exhausted. "
                     "Inspect the failed task runs, then amend the issue or explicitly "
                     "retry after resolving the blocker.")
    elif not branch_exists:
        lines.append("The scheduler may retry within the remaining admission budget.")
    if snapshot and blockers and issue_number:
        marker_head = head if isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head) else "none"
        lines.append(f"<!-- central-ai-slot-evidence issue={issue_number} "
                     f"head={marker_head} branch=ai/issue-{issue_number} "
                     f"snapshot={snapshot} blockers={blockers} -->")
    return "\n\n".join(lines)


def release_evidence(comments, repository, number, claim_id, head):
    """Authenticated branch release evidence bound to this issue and head."""
    row = None
    branch = f"ai/issue-{number}"
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        return None
    for comment in comments or []:
        if not admission.trusted_comment(comment, repository, number):
            continue
        body = comment.get("body") or ""
        first = body.split("\n", 1)[0]
        if first != f"<!-- central-ai-admission-released claim={claim_id} -->":
            continue
        match = SLOT_EVIDENCE.search(body)
        if not match:
            continue
        if (int(match[1]) != number or int(match[3]) != number
                or match[2] != head):
            continue
        row = {"id": comment.get("id"), "created_at": comment.get("created_at"),
               "snapshot": match[4], "blockers": match[5],
               "head": match[2], "branch": branch}
    return row


def linked_evidence(repository, number, texts, runner):
    """Fetch at most ``MAX_LINKED_ISSUES`` issues explicitly referenced by owner text.

    This is the bounded lookup for cross-issue owner decisions: only issues the
    owner named (``#529``) are read, never the whole backlog, and the result is
    passed to the pure reconciler as evidence. An unreadable reference is
    recorded as blocked evidence for that one item: a dangling ``#n`` must
    never abort the whole sweep.
    """
    found = []
    for linked in requirements.local_references(texts, number, repository):
        if linked not in found:
            found.append(linked)
    evidence = []
    for linked in found[:requirements.MAX_LINKED_ISSUES]:
        try:
            document = gh_json(["api", f"repos/{repository}/issues/{linked}"],
                               runner=runner)
            comments = api_pages(
                f"repos/{repository}/issues/{linked}/comments?per_page=100", runner)
        except (RuntimeError, ValueError, KeyError, TypeError) as exc:
            evidence.append({
                "issue": {"number": linked}, "comments": [],
                "error": (f"linked issue #{linked} could not be read: "
                          f"{' '.join(str(exc).split())[:300]}")})
            continue
        evidence.append({"issue": document, "comments": comments})
    return evidence


def dependency_issue(number, repository, open_nodes, cache, runner):
    """Read one issue for title-dependency resolution, at most once per sweep."""
    if number in open_nodes:
        node = open_nodes[number]
        return {"number": number, "title": node.get("title") or "",
                "state": (node.get("state") or "OPEN").lower(),
                "state_reason": node.get("stateReason"),
                "author": (node.get("author") or {}).get("login")}
    if number in cache:
        return cache[number]
    try:
        document = gh_json(["api", f"repos/{repository}/issues/{number}"],
                           runner=runner)
    except (RuntimeError, ValueError, KeyError, TypeError) as exc:
        detail = _error_detail(exc)
        cache[number] = {
            "number": number,
            "error": (f"issue #{number} does not exist" if "404" in detail else
                      f"issue #{number} could not be read: "
                      f"{' '.join(detail.split())[:200]}")}
        return cache[number]
    if document.get("pull_request"):
        cache[number] = {"number": number,
                         "error": f"#{number} is a pull request, not an issue"}
    else:
        cache[number] = {
            "number": number, "title": document.get("title") or "",
            "state": (document.get("state") or "").lower(),
            "state_reason": document.get("state_reason"),
            "author": (document.get("user") or {}).get("login")}
    return cache[number]


def resolve_title_dependency(source, marker, repository, open_nodes, cache,
                             runner, owner):
    """Resolve one title dependency and detect a cycle along its open chain.

    Only an open dependency can hold admission, so the chain stops at a closed
    issue: its ``state_reason`` decides completed versus not-planned/duplicate.
    Repeating a number in the chain is a cycle; every member reports it instead
    of being admitted.
    """
    result = {"marker": marker["marker"], "number": marker["number"]}
    path, current, first = [source], marker["number"], None
    for _ in range(MAX_TITLE_DEPENDENCY_DEPTH):
        if current in path:
            result.update({
                "state": "open",
                "cycle": path[path.index(current):] + [current]})
            return result
        path.append(current)
        info = dependency_issue(current, repository, open_nodes, cache, runner)
        if info.get("error"):
            if first is None:
                result["error"] = info["error"]
            else:
                result["chain_error"] = info["error"]
            return result
        if first is None:
            first = info
            result["state"] = info["state"]
            result["state_reason"] = info.get("state_reason")
        if info["state"] != "open":
            return result
        if not schedule.marker_authorised({"author": info.get("author")}, owner):
            return result
        following = schedule.dependency_marker(
            {"title": info.get("title") or "", "number": current})
        if following is None:
            return result
        if following.get("error"):
            result["chain_error"] = f"#{current}: {following['error']}"
            return result
        current = following["number"]
    result["error"] = (f"dependency chain exceeds "
                       f"{MAX_TITLE_DEPENDENCY_DEPTH} issues")
    return result


def pr_progress(pull, claims):
    """Trusted PR progress chronology used for a slot lease (#621).

    Only actual content commits, advancing/succeeding checks, a current review
    or a native auto-merge arming refresh the lease. A bot status edit, a
    repeated failure or an unchanged dispatch receipt is deliberately excluded.
    Missing live fields fail closed: the caller must not treat incomplete
    evidence as inactivity.
    """
    if not pull:
        return {"pr_evidence_complete": False}
    complete = ("headRefOid" in pull
                and isinstance(pull.get("statusCheckRollup"), list)
                and isinstance(pull.get("commits"), list)
                and "mergeStateStatus" in pull)
    if not complete:
        return {"pr_evidence_complete": False}
    events = []

    def add(value, reason):
        if not isinstance(value, str) or not value:
            return
        try:
            stamp = schedule.parse_time(value)
        except ValueError:
            return
        events.append((stamp, value, reason))

    commits = [commit for commit in (pull.get("commits") or [])
               if isinstance(commit, dict)]
    for commit in commits:
        add(commit.get("committedDate") or commit.get("authoredDate"),
            "content commit")
    for check in pull.get("statusCheckRollup") or []:
        if not isinstance(check, dict):
            continue
        status = (check.get("status") or "").lower()
        conclusion = (check.get("conclusion") or "").lower()
        state = (check.get("state") or "").lower()
        if conclusion == "success" or state == "success":
            add(check.get("completedAt") or check.get("updatedAt"),
                "required check succeeded")
        elif (status in ("in_progress", "queued", "pending", "waiting", "requested")
              or state in ("pending", "expected")):
            add(check.get("startedAt") or check.get("updatedAt") or check.get("createdAt"),
                "check advancing")
    merge = pull.get("autoMergeRequest")
    if isinstance(merge, dict):
        add(merge.get("createdAt") or merge.get("enabledAt"),
            "native auto-merge armed")
    for review in pull.get("reviews") or []:
        if isinstance(review, dict):
            add(review.get("submittedAt"), "current review")
    is_empty_draft = bool(pull.get("isDraft")) and not commits
    if not events:
        if is_empty_draft:
            created = pull.get("createdAt")
            try:
                if created:
                    schedule.parse_time(created)
                    return {"pr_evidence_complete": True, "pr_progress_at": created,
                            "pr_progress_reason": "empty draft created",
                            "pr_empty_draft": True}
            except ValueError:
                pass
        return {"pr_evidence_complete": True, "pr_progress_at": None,
                "pr_progress_reason": "no trusted PR progress evidence",
                "pr_empty_draft": is_empty_draft}
    _, value, reason = max(events, key=lambda event: event[0])
    return {"pr_evidence_complete": True, "pr_progress_at": value,
            "pr_progress_reason": reason,
            "pr_empty_draft": is_empty_draft}


def existing_slot_disposition(comments, repository, number, key, head):
    """Authenticated slot disposition bound to this issue and preserved head."""
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        return None
    for comment, match in reversed(list(
            admission.slot_dispositions(comments or [], repository, number))):
        if match[3] != head or match[2] != key:
            continue
        return {"id": comment.get("id"),
                "created_at": comment.get("created_at"),
                "key": match[2], "head": match[3],
                "branch": f"ai/issue-{match[4]}",
                "snapshot": match[5],
                "blockers": match[6]}
    return None


def disposition_pending_correction(entry, record, claims):
    """Whether a released item has a verified, not-yet-used correction."""
    if not record or not record.get("snapshot") or record.get("blockers") is None:
        return False
    changed = (entry.get("issue_snapshot_sha256") != record["snapshot"]
               or schedule.blockers_digest(entry) != record["blockers"])
    if not changed:
        return False
    for claim in claims:
        if claim.get("snapshot_sha256") != entry.get("issue_snapshot_sha256"):
            continue
        if record.get("id") and claim.get("id") and claim["id"] > record["id"]:
            return False
        if record.get("created_at") and claim.get("created_at"):
            try:
                if (admission.parse_time(claim["created_at"])
                        > admission.parse_time(record["created_at"])):
                    return False
            except ValueError:
                return False
    return True


def pr_worker_evidence(repository, pull, now, runner):
    """Trusted PR worker evidence beyond the admission claim.

    Revision, review and remediation workers record status on the pull request
    and also exist as live Actions runs on the exact PR head before their first
    status comment. The head-scoped run index must be complete; an unreadable
    or truncated lookup fails closed so the lease is preserved.
    """
    if not pull or not pull.get("number"):
        return {"pr_live_worker": False, "pr_worker_evidence_complete": True,
                "pr_worker_kind": ""}
    head = pull.get("headRefOid") or ""
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", head):
            raise ValueError("PR head is unavailable for worker runs")
        import recovery_driver
        comments = api_pages(
            f"repos/{repository}/issues/{pull['number']}/comments?per_page=100",
            runner)
        page = gh_json(
            ["api", f"repos/{repository}/actions/runs?head_sha={head}&per_page=100"],
            runner=runner)
        if not isinstance(page, dict):
            raise ValueError("workflow run index is invalid")
        runs = [row for row in page.get("workflow_runs") or [] if isinstance(row, dict)]
        total = page.get("total_count")
        if type(total) is not int or total > len(runs):
            raise ValueError("workflow run index for the PR head is incomplete")
        pr = {"number": pull["number"], "state": "open", "merged": False,
              "head": {"sha": head}, "base": {"repo": {"full_name": repository}},
              "runs": runs}
        kind = recovery_driver.active_worker(pr, comments, now)
        if not kind:
            # A revision or remediation receiver dispatches on the approved
            # base, so it need not appear in the PR-head Actions listing.
            episodes = recovery_driver.episode_ledger(comments, pr)
            for row in episodes.values():
                if (row["head"] != head or row["outcome"] not in ("dispatched", "ambiguous")
                        or row["class"] not in ("revision", "ci-remediation",
                                                "conflict-remediation")):
                    continue
                run_id = row.get("receiver_run")
                if run_id is None:
                    created = admission.parse_time(row["comment"]["created_at"])
                    if now - created < timedelta(seconds=recovery_driver.DISPATCH_LEASE_SECONDS):
                        kind = "receiver-reserved"
                        break
                    continue
                run = gh_json(["api", f"repos/{repository}/actions/runs/{run_id}"],
                              runner=runner)
                if (not isinstance(run, dict) or run.get("id") != run_id
                        or run.get("head_sha") != row["base"]
                        or run.get("event") != "workflow_dispatch"
                        or (row["workflow"] and
                            run.get("path") != f".github/workflows/{row['workflow']}")):
                    raise ValueError("PR receiver run could not be verified")
                if run.get("status") in recovery_driver.ACTIVE_RUN:
                    kind = "receiver"
                    break
                if run.get("status") != "completed":
                    raise ValueError("PR receiver run status is unavailable")
        return {"pr_live_worker": bool(kind),
                "pr_worker_evidence_complete": True,
                "pr_worker_kind": kind or ""}
    except (RuntimeError, ValueError, KeyError, TypeError, OSError,
            subprocess.CalledProcessError) as exc:
        print(f"::warning::PR worker evidence unavailable: {_error_detail(exc)[:160]}",
              file=sys.stderr)
        return {"pr_live_worker": False,
                "pr_worker_evidence_complete": False,
                "pr_worker_kind": ""}


def trusted_disarm(repository, number, expected_head, runner, disarm=None):
    """Disarm native auto-merge through the existing trusted armer."""
    if disarm is not None:
        return bool(disarm(repository, number, expected_head))
    import auto_merge
    os.environ.setdefault("GITHUB_REPOSITORY", repository)
    pr = {"number": number}
    current = auto_merge.native(pr)
    live_head = current.get("headRefOid") or (current.get("head") or {}).get("sha")
    if live_head != expected_head:
        raise ValueError("live PR head changed before auto-merge disarm")
    if current.get("autoMergeRequest") is None:
        return False
    import contextlib
    import io
    # The armer prints status and the scheduler writes machine-readable output.
    with contextlib.redirect_stdout(io.StringIO()):
        auto_merge.disarm(pr, current, "stalled-slot-release")
    after = auto_merge.native(pr)
    if after.get("autoMergeRequest") is not None:
        raise ValueError("auto-merge disarm was not confirmed")
    return True


def live_slot_recheck(repository, entry, claims, now, runner):
    """Re-read hold, worker, progress and head evidence before each write."""
    number = entry["number"]
    try:
        live_issue = gh_json(["api", f"repos/{repository}/issues/{number}"],
                             runner=runner)
        if (live_issue.get("state") or "").lower() != "open":
            return "gone", None, None
        live_comments = api_pages(
            f"repos/{repository}/issues/{number}/comments?per_page=100", runner)
        live_claims = admission.claim_list(live_comments, repository, number, now)
        issue_labels = [label if isinstance(label, str)
                        else (label.get("name") or "")
                        for label in live_issue.get("labels") or []]
        assignees = [user.get("login") for user in live_issue.get("assignees") or []
                     if isinstance(user, dict)]
        live_entry = {**entry, "labels": issue_labels,
                      "assignees": assignees,
                      "active_claim": any(claim["active"] for claim in live_claims),
                      "latest_admission": live_claims[-1]["id"] if live_claims else None}
        if live_entry["latest_admission"] != entry.get("latest_admission"):
            return "changed", None, None
    except (RuntimeError, ValueError, KeyError, TypeError, OSError,
            subprocess.CalledProcessError):
        return "changed", None, None
    if not entry.get("open_pr"):
        live_entry["held"] = ("ai-no-merge" in issue_labels or bool(assignees))
        if live_entry["held"] or live_entry["active_claim"] or live_entry.get("pr_live_worker"):
            return "changed", None, None
        return "ok", live_entry, False
    try:
        view = gh_json(
            ["pr", "view", str(entry["open_pr"]), "--repo", repository,
             "--json", "state,number,headRefOid,isDraft,labels,updatedAt,createdAt,"
                       "mergeStateStatus,autoMergeRequest,statusCheckRollup,commits,reviews"],
            runner=runner)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError,
            subprocess.CalledProcessError):
        return "changed", None, None
    if (view.get("state") or "").lower() not in ("open",):
        return "gone", None, None
    live_head = view.get("headRefOid")
    if not entry.get("pr_head") or live_head != entry["pr_head"]:
        return "changed", None, None
    pull = {
        "number": view.get("number") or entry["open_pr"],
        "state": "open", "merged": False,
        "base": {"repo": {"full_name": repository}},
        "headRefOid": live_head,
        "isDraft": view.get("isDraft"),
        "labels": view.get("labels") or [],
        "updatedAt": view.get("updatedAt"),
        "createdAt": view.get("createdAt"),
        "mergeStateStatus": view.get("mergeStateStatus"),
        "autoMergeRequest": view.get("autoMergeRequest"),
        "statusCheckRollup": view.get("statusCheckRollup"),
        "commits": view.get("commits"),
        "reviews": view.get("reviews"),
    }
    progress = pr_progress(pull, claims)
    worker = pr_worker_evidence(repository, pull, now, runner)
    pr_labels = [label.get("name") or "" if isinstance(label, dict) else str(label)
                 for label in pull["labels"]]
    live_entry.update({
        "held": ("ai-no-merge" in issue_labels or "ai-no-merge" in pr_labels
                 or bool(assignees)),
        "open_pr_draft": bool(view.get("isDraft")),
        "open_pr_updated_at": view.get("updatedAt"),
        "pr_head": live_head,
        "pr_created_at": view.get("createdAt"),
        "pr_auto_merge": bool(view.get("autoMergeRequest")),
        **progress, **worker,
    })
    slot = schedule.slot_status(live_entry, now)
    if slot["active"] or slot["state"] != "stalled":
        return "changed", None, None
    return "ok", live_entry, bool(view.get("autoMergeRequest"))


def slot_disposition_body(entry, repository, slot, key, disarmed):
    number = entry["number"]
    pr = entry.get("open_pr")
    snapshot = entry.get("issue_snapshot_sha256") or ""
    blockers = schedule.blockers_digest(entry)
    lines = [f"<!-- central-ai-slot-disposition issue={number} key={key} "
             f"head={entry.get('pr_head')} branch=ai/issue-{number} "
             f"snapshot={snapshot} blockers={blockers} "
             f"admission={entry.get('latest_admission') or 'none'} -->",
             "### Central delivery slot released", "",
             f"- Issue: #{number}",
             f"- Reason: {slot['reason']}",
             f"- Last trusted progress: `{slot.get('progress_at') or 'unknown'}`",
             "- Action: the stalled delivery slot was returned to the scheduler so "
             "authorised eligible work can fill it. No branch, commit or pull request "
             "was deleted, closed or force-pushed."]
    branch = f"ai/issue-{number}"
    if entry.get("branch_exists"):
        lines.append(f"- Preserved branch: `{branch}`")
    if entry.get("pr_head"):
        lines.append(f"- Preserved head: `{entry['pr_head']}`")
    if entry.get("last_claim_at"):
        lines.append(f"- Preserved attempt history: last admission `{entry['last_claim_at']}`")
    if pr:
        lines.append(f"- Pull request: https://github.com/{repository}/pull/{pr}")
        if disarmed:
            lines.append("- Safe merge: native auto-merge was disarmed before this disposition.")
    lines += ["", "Inspect the preserved work. A corrected contract or recovered "
              "dependency reuses the preserved ref under a fresh admission exactly once; "
              "unchanged work is not re-admitted."]
    return "\n".join(lines)


def collect(repository, now, runner=gh,
            max_concurrent_admissions=schedule.DEFAULT_MAX_CONCURRENT,
            max_concurrent_source="default", owner=OWNER, apply=False,
            task_workflow=TASK_WORKFLOW, write_budget=None, disarm=None):
    nodes = issue_nodes(repository, runner)
    open_nodes = {node["number"]: node for node in nodes}
    dependency_cache = {}
    # Read the task runs of the workflow this scheduler actually dispatches:
    # a consumer's caller is not Central's own ``central-ai-task.yml``.
    run_index = task_runs(repository, runner, task_workflow)
    branches = {}
    for entry in api_pages(f"repos/{repository}/branches?per_page=100", runner):
        branches[entry["name"]] = ((entry.get("commit") or {}).get("sha") or "")
    pull_requests = {entry["headRefName"]: entry for entry in
                     gh_json(["pr", "list", "--repo", repository, "--state", "open",
                              "--limit", "100",
                              "--json", "number,headRefName,headRefOid,isDraft,labels,"
                                        "updatedAt,createdAt,mergeStateStatus,"
                                        "autoMergeRequest,statusCheckRollup,commits,reviews"],
                             runner=runner)}
    issues = []
    # Release receipts reconcile dead claims during collection, before any
    # admission is selected. They are writes too, so a shared pass budget must
    # bound them here rather than only bounding the admissions that follow.
    writes = 0
    release_deferred = []
    for node in nodes:
        node_labels = [label["name"] for label in node["labels"]["nodes"]]
        node_author = node["author"]["login"]
        policy = authorisation({**node, "labels": node_labels,
                                "author": node_author}, owner)
        if policy is None and "ai-task" not in node_labels \
                and (node_author or "").lower() == TRUSTED_EVIDENCE_AUTHOR:
            policy = evidence_authorisation(
                {"author": node_author, "title": node["title"],
                 "body": node["body"], "createdAt": node["createdAt"]},
                repository, runner, now)
        if "ai-task" not in node_labels and policy is None:
            # Not an admitted work item: spend no further API reads on it.
            continue
        comments = api_pages(
            f"repos/{repository}/issues/{node['number']}/comments?per_page=100",
            runner)
        claims = admission.claim_list(comments, repository, node["number"], now)
        # Reconcile authenticated owner decisions against this exact issue
        # snapshot before selection. The record is data: schedule.decide blocks
        # an unreconciled item and admit revalidates the same identity.
        requirement_record = requirements.reconcile(
            {"number": node["number"], "title": node["title"],
             "body": node["body"], "user": {"login": node_author}},
            comments, POLICY_REVISION, owner,
            linked=linked_evidence(
                repository, node["number"],
                requirements.owner_texts(
                    node_author, node["body"], comments, owner),
                runner))
        snapshot = admission.snapshot_sha256({**node, "labels": node_labels})
        marker_authorised = schedule.marker_authorised(
            {"author": node_author}, owner)
        title_dependency = None
        if marker_authorised:
            marker = schedule.dependency_marker(
                {"title": node["title"], "number": node["number"]})
            if marker is not None:
                title_dependency = (
                    marker if marker.get("error") else
                    resolve_title_dependency(
                        node["number"], marker, repository, open_nodes,
                        dependency_cache, runner, owner))
        branch = f"ai/issue-{node['number']}"
        pull = pull_requests.get(branch)
        pull_labels = [label["name"] if isinstance(label, dict) else label
                       for label in (pull or {}).get("labels") or []]
        attempts = sum(1 for claim in claims if claim["snapshot_sha256"] == snapshot)
        # Read the task run index before the PR list: a terminal worker cannot
        # be misclassified merely because it published between those reads.
        if not pull:
            for claim in claims:
                # Keep historical expired claims for budgeting; only the latest
                # or still-live grants need release receipts.
                if claim is not claims[-1] and not claim["active"]:
                    continue
                active, reason = claim_outcome(claim, node["number"], now, run_index)
                if reason and not claim["released"]:
                    if not apply:
                        # A dry run simulates the reconciliation without writes.
                        claim["released"] = True
                    elif write_budget is None or writes < write_budget:
                        blockers = schedule.blockers_digest({
                            "title_dependency": title_dependency,
                            "requirements": requirement_record,
                            "blocked_by": node["blockedBy"]["nodes"],
                        })
                        gh_json(["api", "--method", "POST",
                                 f"repos/{repository}/issues/{node['number']}/comments",
                                 "--input", "-"],
                                input_text=json.dumps({"body": release_body(
                                    claim, reason, claim is claims[-1] and branch in branches,
                                    claim is claims[-1] and attempts >= admission.MAX_ATTEMPTS,
                                    snapshot, blockers, node["number"],
                                    branches.get(branch))}), runner=runner)
                        writes += 1
                        claim["released"] = True
                    else:
                        # The claim stays unreleased so a later pass with budget
                        # can reconcile it; the issue is reported, not admitted
                        # twice.
                        release_deferred.append(
                            {"number": node["number"], "claim": claim["id"],
                             "reason": "write-budget-exhausted"})
                claim["active"] = active
        # A live worker keeps its slot even after the grant TTL; reconcile the
        # latest claim against the task run index for a PR as well as a branch.
        for claim in claims:
            if not claim["released"]:
                active, _ = claim_outcome(claim, node["number"], now, run_index)
                claim["active"] = active
        progress = pr_progress(pull, claims)
        worker = pr_worker_evidence(repository, pull, now, runner)
        entry = {
            "number": node["number"],
            "title": node["title"],
            "body": node["body"] or "",
            "labels": node_labels,
            "author": node["author"]["login"],
            "marker_authorised": marker_authorised,
            # Trusted evidence-backed work keeps its P0-P1 ordering; only the
            # owner may use a title marker to add dependency semantics.
            "priority_marker_authorised": (
                marker_authorised
                or (node_author or "").lower() == TRUSTED_EVIDENCE_AUTHOR),
            "title_dependency": title_dependency,
            "ai_label": "ai-task" in node_labels,
            "authorisation": policy,
            "policy_authorised": "ai-task" in node_labels or policy is not None,
            "assignees": [user["login"] for user in node["assignees"]["nodes"]],
            "createdAt": node["createdAt"],
            "state": node["state"],
            "blocked_by": node["blockedBy"]["nodes"],
            "branch_exists": branch in branches,
            "branch_head": branches.get(branch) or "",
            "open_pr": (pull or {}).get("number", 0),
            "open_pr_draft": bool((pull or {}).get("isDraft")),
            "open_pr_updated_at": (pull or {}).get("updatedAt"),
            "pr_head": (pull or {}).get("headRefOid"),
            "pr_created_at": (pull or {}).get("createdAt"),
            "issue_snapshot_sha256": snapshot,
            "pr_auto_merge": bool((pull or {}).get("autoMergeRequest")),
            "pr_live_worker": bool((claims and claims[-1]["active"]
                                    and not claims[-1]["released"])
                                   or worker.get("pr_live_worker")),
            "pr_worker_evidence_complete": worker.get("pr_worker_evidence_complete", True),
            "pr_worker_kind": worker.get("pr_worker_kind", ""),
            **progress,
            "held": "ai-no-merge" in node_labels or "ai-no-merge" in pull_labels,
            "last_claim_at": claims[-1]["created_at"] if claims else None,
            "latest_admission": claims[-1]["id"] if claims else None,
            "active_claim": any(claim["active"] for claim in claims),
            "attempts": attempts,
            "dead_claim": bool(claims and claims[-1]["released"]),
            "requirements": requirement_record,
        }
        slot = schedule.slot_status(entry, now)
        entry["slot_state"] = slot["state"]
        entry["slot_reason"] = slot["reason"]
        entry["slot_progress_at"] = slot.get("progress_at")
        entry["wip_active"] = slot["active"]
        # A stalled slot gets exactly one safe disposition per evidence snapshot:
        # revalidate live evidence before each write, disarm unsafe auto-merge
        # through the trusted armer first, preserve refs and link evidence.
        if (slot["state"] == "stalled" and entry["branch_exists"]
                and not entry["open_pr"] and entry.get("dead_claim") and claims):
            record = release_evidence(comments, repository, node["number"],
                                      claims[-1]["id"], entry.get("branch_head"))
            entry["resume_ready"] = disposition_pending_correction(
                entry, record, claims)
        if slot["state"] == "stalled" and entry["open_pr"]:
            key = schedule.disposition_key(entry, slot["reason"])
            entry["slot_disposition_key"] = key
            record = existing_slot_disposition(
                comments, repository, node["number"], key, entry.get("pr_head"))
            if record:
                entry["slot_disposition"] = "recorded"
                entry["resume_ready"] = disposition_pending_correction(
                    entry, record, claims)
            elif not apply:
                entry["slot_disposition"] = "planned"
            else:
                cost = 2 if entry["pr_auto_merge"] else 1
                if write_budget is not None and writes + cost > write_budget:
                    # Fail closed: without budget to record the safe disposition,
                    # the slot is not returned.
                    entry["wip_active"] = True
                    entry["slot_state"] = "active"
                    entry["slot_reason"] = ("stalled slot disposition deferred: "
                                            "write budget exhausted")
                    release_deferred.append(
                        {"number": node["number"], "claim": None,
                         "reason": "slot-disposition-write-budget-exhausted"})
                else:
                    status, live_entry, armed = live_slot_recheck(
                        repository, entry, claims, now, runner)
                    if status == "gone":
                        entry["slot_disposition"] = "not-needed-pr-closed"
                    elif status != "ok":
                        entry["wip_active"] = True
                        entry["slot_state"] = "active"
                        entry["slot_reason"] = ("live recheck failed, work changed or held; "
                                                "failing closed")
                    else:
                        needed = 2 if armed else 1
                        if write_budget is not None and writes + needed > write_budget:
                            entry["wip_active"] = True
                            entry["slot_state"] = "active"
                            entry["slot_reason"] = ("stalled slot disposition deferred: "
                                                    "write budget exhausted after recheck")
                            release_deferred.append(
                                {"number": node["number"], "claim": None,
                                 "reason": "slot-disposition-write-budget-exhausted"})
                            entry["slot_disposition"] = "deferred"
                            issues.append(entry)
                            continue
                        failed_reason = ""
                        disarmed = False
                        if armed:
                            try:
                                trusted_disarm(repository, entry["open_pr"],
                                               entry["pr_head"], runner, disarm)
                                writes += 1
                                disarmed = True
                            except (RuntimeError, ValueError, OSError,
                                    subprocess.CalledProcessError) as exc:
                                failed_reason = ("auto-merge disarm failed: "
                                                 + _error_detail(exc)[:160])
                        if not failed_reason and armed:
                            # Confirm the disarm and revalidate immediately before
                            # the disposition write.
                            status, live_entry, still_armed = live_slot_recheck(
                                repository, entry, claims, now, runner)
                            if status != "ok" or still_armed:
                                failed_reason = ("evidence changed or disarm unconfirmed "
                                                 "before disposition; failing closed")
                        if not failed_reason:
                            try:
                                runner(["api", "--method", "POST",
                                        f"repos/{repository}/issues/{node['number']}/comments",
                                        "--input", "-"],
                                       json.dumps({"body": slot_disposition_body(
                                           live_entry or entry, repository, slot, key,
                                           disarmed)}))
                                writes += 1
                                entry["slot_disposition"] = "recorded"
                            except (RuntimeError, ValueError, OSError,
                                    subprocess.CalledProcessError) as exc:
                                failed_reason = ("disposition write failed: "
                                                 + _error_detail(exc)[:160])
                        if failed_reason:
                            entry["wip_active"] = True
                            entry["slot_state"] = "active"
                            entry["slot_reason"] = failed_reason + "; failing closed"
        issues.append(entry)
    return {"repository": repository, "owner": owner,
            "now": admission.format_time(now),
            # A sweep fills every free admission slot: max_concurrent bounds the
            # active set and schedule.decide subtracts what is already active.
            "limits": {"max_dispatch": max_concurrent_admissions,
                       "max_attempts": admission.MAX_ATTEMPTS,
                       "max_concurrent_admissions": max_concurrent_admissions,
                       "max_concurrent_source": max_concurrent_source},
            "writes_used": writes,
            "release_deferred": release_deferred,
            "issues": issues}


DISPATCH_REJECTED = re.compile(
    r"<!-- central-ai-dispatch-rejected issue=([1-9][0-9]*) fields=([0-9a-f]{64}) "
    r"caller=([0-9a-f]{64}|unknown) attempts=([1-9][0-9]*)"
    r"(?: revision=([0-9a-f]{64}|unknown))? -->")
DISPATCH_REJECTION_CAP = 3
CENTRAL_REPOSITORY = "r0w4n/central-ai-workflow"


def payload_digest(fields):
    """One digest for the exact request field set Central sends."""
    return hashlib.sha256("\n".join(fields).encode()).hexdigest()


def caller_digest(repository, task_workflow, delivery_ref, runner=gh):
    """Content digest of the installed caller, or 'unknown' when unreadable."""
    try:
        row = gh_json(["api", f"repos/{repository}/contents/.github/workflows/"
                              f"{task_workflow}?ref={delivery_ref}"], runner=runner)
        content = base64.b64decode(row.get("content") or "")
        return hashlib.sha256(content).hexdigest()
    except (RuntimeError, ValueError, KeyError, TypeError, OSError):
        return "unknown"


def dispatch_fields(issue_number):
    """The exact task-dispatch field set, excluding the per-grant admission id."""
    return ["task_mode=implementation", f"issue_number={issue_number}", "dry_run=false"]


def rejected_dispatch(comments, issue_number, repository):
    """Newest rejected-grant record for this issue, across grants.

    The admission id is deliberately not part of the identity: a grant is
    replaced after expiry or release, so a per-grant key could never suppress
    a repeated doomed dispatch.
    """
    rows = []
    for comment in comments or []:
        # Only trusted, unedited automation bound to this issue may suppress.
        if ((comment.get("user") or {}).get("login") != admission.TRUSTED_AUTHOR
                or (comment.get("user") or {}).get("type") != "Bot"
                or comment.get("created_at") != comment.get("updated_at")
                or comment.get("issue_url") !=
                f"https://api.github.com/repos/{repository}/issues/{issue_number}"):
            continue
        first = (comment.get("body") or "").split("\n", 1)[0]
        match = DISPATCH_REJECTED.fullmatch(first)
        if match and int(match[1]) == issue_number:
            rows.append({"comment": comment.get("id"), "fields": match[2],
                         "caller": match[3], "attempts": int(match[4]),
                         "revision": match[5] or "unknown"})
    return max(rows, key=lambda row: row["comment"] or 0) if rows else None


_COMPAT_CACHE = {}


def configured_required_checks(repository, runner=gh):
    """Applicable required-check policy, or None when it cannot be read.

    Prefer the trusted workflow environment; otherwise read the consumer's
    configured repository variable once and parse its JSON list exactly once.
    An unreadable policy is unknown, never a reason to accept an arbitrary
    caller literal.
    """
    raw = os.environ.get("REQUIRED_CHECKS") or os.environ.get("AI_REQUIRED_CHECKS")
    if raw:
        try:
            value = json.loads(raw)
            if isinstance(value, list) and all(isinstance(row, str) for row in value):
                return value
        except ValueError:
            pass
    try:
        raw = (runner or gh)(["variable", "get", "AI_REQUIRED_CHECKS",
                              "--repo", repository], None)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError,
            subprocess.CalledProcessError):
        return None
    if not raw or not str(raw).strip():
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if isinstance(value, list) and all(isinstance(row, str) for row in value):
        return value
    return None


def contract_revision_evidence(report):
    """Stable digest of the installed reusable revision chain, or 'unknown'."""
    if not report or not report.get("complete"):
        return "unknown"
    rows = sorted(report.get("evidence") or [])
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def caller_contract_problems(repository, task_workflow, delivery_ref, runner=gh,
                             transition="implementation", payload=None,
                             required_checks=None, report=None):
    """Problems with the installed caller route, or [] when unreadable/unknown.

    The installed manifest is read from the exact delivery ref the scheduler
    will dispatch to, and validated against the reusable workflow revisions
    that manifest names (including nested permission ceilings and
    repository-local reusable chains). Candidate workflows are never inspected
    as authority. Unreadable or non-workflow content is unknown and falls
    through to the definitive 422 rejection record path instead of blocking a
    valid route. ``report`` optionally receives the verified contract
    evidence (readable caller digest, complete-chain flag and workflow hashes)
    so a later correction can be distinguished from an unchanged route.
    """
    if report is not None:
        report.clear()
        report.update({"readable": False, "complete": False, "evidence": []})
    try:
        row = gh_json(["api", f"repos/{repository}/contents/.github/workflows/"
                              f"{task_workflow}?ref={delivery_ref}"], runner=runner)
        content = base64.b64decode(row.get("content") or "")
        text = content.decode("utf-8")
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, UnicodeDecodeError,
            subprocess.SubprocessError):
        return []
    if report is not None:
        report["caller_sha256"] = hashlib.sha256(content).hexdigest()
    if "workflow_dispatch:" not in text or "\njobs:" not in "\n" + text:
        return []
    if report is not None:
        report["readable"] = True
    script = Path(__file__).resolve().parents[2] / "scripts/check-caller-compatibility.py"
    if not script.exists():
        return []

    class Unavailable(Exception):
        pass

    def fetch(source_repository, workflow, ref):
        try:
            detail = gh_json(
                ["api", f"repos/{source_repository}/contents/"
                         f".github/workflows/{workflow}?ref={ref}"],
                runner=runner)
            payload_bytes = base64.b64decode(detail.get("content") or "")
            value = payload_bytes.decode("utf-8")
        except (RuntimeError, ValueError, KeyError, TypeError, OSError,
                UnicodeDecodeError, subprocess.SubprocessError) as exc:
            raise Unavailable(str(exc)) from exc
        if not value.strip():
            raise Unavailable(
                f"empty reusable workflow {workflow}@{ref} in {source_repository}")
        return value

    try:
        module = _COMPAT_CACHE.get(str(script))
        if module is None:
            spec = importlib.util.spec_from_file_location("caller_compatibility", script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _COMPAT_CACHE[str(script)] = module
        name = f"{repository}/.github/workflows/{task_workflow}"
        if required_checks is None:
            required_checks = configured_required_checks(repository, runner)
        problems = module.live_caller_problems(
            str(Path(__file__).resolve().parents[2]), text, name, fetch,
            task_workflow=task_workflow, transition=transition,
            payload=payload, required_checks=required_checks,
            repository=repository, delivery_ref=delivery_ref,
            evidence=(report.get("evidence") if report is not None else None))
        if report is not None:
            report["complete"] = True
        return problems
    except (Unavailable, LookupError) as exc:
        print("::warning::Caller compatibility preflight unavailable: "
              + _error_detail(exc)[:160], file=sys.stderr)
        return []
    except (OSError, ValueError, ImportError, UnicodeError) as exc:
        # Expected unavailable/unparseable trusted preflight inputs fall
        # through to the definitive 422 rejection record path.
        print("::warning::Caller compatibility preflight unavailable: "
              + _error_detail(exc)[:160], file=sys.stderr)
        return []
    except Exception as exc:
        # Unexpected checker faults must be visible, not silently disable the
        # preflight and fall through as if the route were unknown.
        print("::error::Caller compatibility preflight failed unexpectedly: "
              + _error_detail(exc)[:160], file=sys.stderr)
        raise


def admit(issue, repository, now, run_id, run_url, ttl_minutes, runner=gh,
          delivery_ref="main", owner=OWNER, task_workflow=TASK_WORKFLOW):
    attempts = issue["attempts"]
    # Claim boundary: revalidate the effective requirements against live
    # evidence before any write. A decision that arrived after selection, a
    # changed issue, a removed decision or a different policy revision changes
    # the identity and fails this admission closed instead of freezing stale
    # requirements.
    if issue.get("requirements") is None:
        raise ValueError("Issue requirements were not reconciled")
    requirement_identity = requirements.require_effective(issue["requirements"])
    live = gh_json(["api", f"repos/{repository}/issues/{issue['number']}"],
                   runner=runner)
    # Claim boundary: a title dependency is owner-authored authority, so
    # re-resolve it from the live issue and live dependency state instead of
    # trusting the sweep snapshot. A dependency reopened after collection, or a
    # marker edited in the meantime, fails this admission closed before any
    # claim or dispatch write.
    if schedule.marker_authorised(
            {"author": (live.get("user") or {}).get("login")}, owner):
        marker = schedule.dependency_marker(live)
        if marker is not None:
            record = (marker if marker.get("error") else
                      resolve_title_dependency(
                          live["number"], marker, repository, {}, {}, runner,
                          owner))
            hold = schedule.dependency_reason(record)
            if hold:
                raise ValueError(hold)
    live_comments = api_pages(
        f"repos/{repository}/issues/{issue['number']}/comments?per_page=100",
        runner)
    requirements.verify(
        requirement_identity, live, live_comments,
        POLICY_REVISION, owner,
        linked=linked_evidence(
            repository, issue["number"],
            requirements.owner_texts(
                (live.get("user") or {}).get("login"), live.get("body"),
                live_comments, owner),
            runner))
    # Pre-dispatch contract check: a known incompatible installed route must
    # not consume a grant or a label cycle. Unknown/unparseable manifests fall
    # through to the definitive 422 rejection record path below. The verified
    # contract evidence (installed caller digest and reusable revision chain)
    # also distinguishes a proven correction from an unchanged route.
    digest = payload_digest(dispatch_fields(issue["number"]))
    rejected = rejected_dispatch(live_comments, issue["number"], repository)
    report = {}
    contract = caller_contract_problems(
        repository, task_workflow, delivery_ref, runner,
        transition="implementation", report=report)
    installed = report.get("caller_sha256") or "unknown"
    revision = contract_revision_evidence(report)
    if contract:
        raise ValueError(
            "Installed caller contract is incompatible; dispatch avoided: "
            + "; ".join(contract[:3]))
    # Suppress an identical already-rejected payload before any label or grant
    # write: repeated unchanged wakes must not burn attempts until the route
    # is corrected. A changed installed caller digest or reusable revision
    # chain is verified correction and permits one resume; a readable, fully
    # verified clean route after an unknown rejection is also proven corrected.
    if rejected and rejected["fields"] == digest:
        corrected = False
        if rejected["attempts"] < DISPATCH_REJECTION_CAP:
            if (rejected["caller"] != "unknown" and installed != "unknown"
                    and installed != rejected["caller"]):
                corrected = True
            elif (rejected["revision"] != "unknown" and revision != "unknown"
                  and revision != rejected["revision"]):
                corrected = True
            elif (rejected["caller"] == "unknown" and report.get("complete")
                  and report.get("readable")):
                corrected = True
        if not corrected:
            raise ValueError(
                "An identical dispatch was already rejected with HTTP 422; "
                "correct the installed caller before retrying")
        print(f"Caller or reusable revision changed since the rejected dispatch; "
              f"resuming once for issue #{issue['number']}")
    if not issue.get("ai_label"):
        # The marker is bookkeeping for the rest of the stack. The dispatched
        # run is authorised by the admission claim, not by this label event: a
        # bot-applied label is refused by the authorisation gate.
        runner(["api", "--method", "POST",
                f"repos/{repository}/issues/{issue['number']}/labels",
                "-f", "labels[]=ai-task"], None)
        issue = gh_json(["api", f"repos/{repository}/issues/{issue['number']}"],
                        runner=runner)
        if "ai-task" not in admission.issue_snapshot(issue)["labels"]:
            raise ValueError("ai-task label was not applied")
    payload = admission.make_payload(
        issue, repository, run_id, run_url, now, ttl_minutes, attempts + 1,
        requirements_sha256=requirement_identity,
        requirements_policy=POLICY_REVISION if requirement_identity else None)
    response = gh_json(
        ["api", "--method", "POST",
         f"repos/{repository}/issues/{issue['number']}/comments", "--input", "-"],
        input_text=json.dumps({"body": admission.render(payload)}), runner=runner)
    comment_id = response["id"]
    # A failed response may follow a successful dispatch. Keep the grant and
    # attempt history; reconciliation releases it only with terminal evidence
    # or after expiry. Never delete the attempt or blindly replay the write.
    try:
        runner(["workflow", "run", task_workflow, "--repo", repository,
                "--ref", delivery_ref, "-f", "task_mode=implementation",
                "-f", f"issue_number={issue['number']}", "-f", "dry_run=false",
                "-f", f"admission_comment_id={comment_id}"], None)
    except Exception as exc:
        detail = f"{getattr(exc, 'stderr', '') or ''} {exc}"
        # Only a definitive HTTP 422 is a rejected contract; 403, 5xx and
        # timeouts stay ambiguous and keep the grant.
        if not re.search(r"HTTP 422\b", detail):
            raise
        attempts = (rejected["attempts"] + 1) if rejected else 1
        if installed == "unknown":
            # The caller that produced this rejection is the current one; record
            # it so a later correction is detectable.
            installed = caller_digest(repository, task_workflow, delivery_ref, runner)
        marker = (f"<!-- central-ai-dispatch-rejected issue={issue['number']} "
                  f"fields={digest} caller={installed} attempts={attempts} "
                  f"revision={revision} -->\n"
                  "### Central AI dispatch rejected\n\n"
                  "The installed caller contract refused this dispatch (HTTP 422). "
                  "Identical attempts are suppressed until the installed caller "
                  "or its reusable revision changes.")
        recorded = True
        try:
            runner(["api", "--method", "POST",
                    f"repos/{repository}/issues/{issue['number']}/comments",
                    "--input", "-"], json.dumps({"body": marker}))
        except Exception:
            recorded = False
            print("::warning::Could not record the rejected dispatch; the next wake retries",
                  file=sys.stderr)
        raise ValueError(
            "Dispatch was rejected with HTTP 422; "
            + ("recorded and suppressed until the installed caller is corrected"
               if recorded else "the rejection could not be recorded")
        ) from exc
    return comment_id


def run(repository, now, apply=False, run_id=None, run_url=None,
        ttl_minutes=admission.DEFAULT_TTL_MINUTES, runner=gh, delivery_ref="main",
        max_concurrent_admissions=schedule.DEFAULT_MAX_CONCURRENT,
        max_concurrent_source="default", owner=OWNER,
        task_workflow=TASK_WORKFLOW, max_writes=None, disarm=None):
    if apply and (not run_id or not run_url):
        raise ValueError("run_id and run_url are required with apply")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", task_workflow or ""):
        raise ValueError("Invalid task workflow")
    write_budget = None if max_writes is None else max(int(max_writes), 0)
    backlog = collect(repository, now, runner, max_concurrent_admissions,
                      max_concurrent_source, owner, apply=apply,
                      task_workflow=task_workflow,
                      write_budget=write_budget, disarm=disarm)
    decision = schedule.decide(backlog)
    if apply:
        by_number = {issue["number"]: issue for issue in backlog["issues"]}
        items_by_number = {item["number"]: item for item in decision["items"]}
        # Admit in decision order (severity, then class and age), never in issue
        # number order: the selected list is already the priority queue. One
        # failed admission must not abandon the remaining free slots, so record
        # it visibly and keep filling the queue.
        failures, admitted = [], 0
        # Release receipts written during collection already spent part of the
        # shared budget, so admission only gets what is left.
        remaining = (None if write_budget is None
                     else max(write_budget - int(backlog.get("writes_used") or 0), 0))
        if backlog.get("release_deferred"):
            decision["release_deferred"] = backlog["release_deferred"]
        decision["writes_used"] = int(backlog.get("writes_used") or 0)
        for number in decision["selected"]:
            # One admission writes a claim comment and a dispatch, plus the
            # marker label when the issue does not carry it yet. A shared write
            # budget (the recovery pass) must bound admissions too, so a
            # selected issue that cannot fit is reported, never half-admitted.
            cost = 2 + (0 if by_number[number].get("ai_label") else 1)
            if remaining is not None and cost > remaining:
                decision.setdefault("budget_skipped", []).append(
                    {"number": number, "reason": "write-budget-exhausted",
                     "writes_required": cost, "writes_remaining": remaining})
                continue
            if remaining is not None:
                # Spend the budget before the writes: a failed or ambiguous
                # admission may still have written, so it is never refunded.
                remaining -= cost
            try:
                admit(by_number[number], repository, now, run_id, run_url,
                      ttl_minutes, runner, delivery_ref, owner, task_workflow)
                admitted += 1
            except (RuntimeError, ValueError, KeyError, OSError,
                    subprocess.CalledProcessError) as exc:
                detail = _error_detail(exc)[:300] or type(exc).__name__
                print(f"::warning::Admission for #{number} failed: {detail}",
                      file=sys.stderr)
                decision.setdefault("admission_errors", []).append(
                    {"number": number, "error": detail})
                item = items_by_number.get(number)
                if item is not None:
                    item["state"] = "admission-failed"
                    item["reason"] = f"admission failed: {detail}"
                failures.append(exc)
        # A sweep that admitted nothing has made no progress: keep the original
        # failure semantics. A partial sweep returns its decision with the
        # per-item failures recorded so the next sweep can retry the free slot.
        if failures and not admitted:
            raise failures[0]
    return decision


def main(argv=None):
    parser = argparse.ArgumentParser()
    command = parser.add_subparsers(dest="command", required=True).add_parser("run")
    command.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    command.add_argument("--apply", action="store_true")
    command.add_argument("--run-id", type=int)
    command.add_argument("--run-url")
    command.add_argument("--now")
    command.add_argument("--ttl-minutes", type=int, default=admission.DEFAULT_TTL_MINUTES)
    command.add_argument("--max-concurrent-admissions", type=int)
    command.add_argument("--task-workflow",
                         default=os.environ.get(TASK_WORKFLOW_VARIABLE, TASK_WORKFLOW))
    command.add_argument("--markdown", action="store_true")
    args = parser.parse_args(argv)
    now = (admission.parse_time(args.now) if args.now
           else datetime.now(timezone.utc).replace(microsecond=0))
    try:
        if args.max_concurrent_admissions is not None:
            limit, source = args.max_concurrent_admissions, "argument"
        else:
            limit, source = concurrent_limit(args.repository)
        decision = run(args.repository, now, args.apply, args.run_id,
                       args.run_url, args.ttl_minutes,
                       delivery_ref=os.environ.get("GITHUB_REF_NAME", "main"),
                       max_concurrent_admissions=limit,
                       max_concurrent_source=source,
                       task_workflow=args.task_workflow)
    except (subprocess.CalledProcessError, RuntimeError, KeyError, ValueError) as exc:
        print(f"::error::Central maintenance scheduling failed: {exc}",
              file=sys.stderr)
        return 2
    sys.stdout.write(schedule.markdown(decision) if args.markdown
                     else json.dumps(decision, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
