#!/usr/bin/env python3
"""Collect authoritative delivery evidence and run the independent liveness audit.

Read-only in this slice: the watchdog never dispatches work, merges or writes.
Recovery routing and durable acknowledgements belong to the follow-up child
issue; ``recover-plan`` only renders the bounded plan for review.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Admission claims are minted by the central-maintenance component; reuse its
# pure implementation instead of duplicating the marker and digest format.
_CENTRAL_MAINTENANCE = Path(__file__).resolve().parents[1] / "central-maintenance"
if str(_CENTRAL_MAINTENANCE) not in sys.path:
    sys.path.insert(0, str(_CENTRAL_MAINTENANCE))

import admission  # noqa: E402
import assessments  # noqa: E402
import heartbeat_recovery  # noqa: E402
import liveness  # noqa: E402
import recovery_driver  # noqa: E402
import review  # noqa: E402
import scheduler  # noqa: E402


def flatten_pages(pages):
    """Normalise ``gh api --paginate --slurp`` output, ignoring empty pages."""
    rows = []
    for page in pages or []:
        if page is None:
            continue
        if isinstance(page, list):
            rows.extend(page)
        else:
            rows.append(page)
    return rows


def workflow_runs(pages):
    """Flatten the actions-runs envelope (``workflow_runs``), tolerating lists."""
    rows = []
    for page in pages or []:
        if isinstance(page, dict):
            rows.extend(page.get("workflow_runs") or [])
        elif isinstance(page, list):
            rows.extend(row for row in page if isinstance(row, dict))
    return rows


def workflow_jobs(pages):
    """Flatten the jobs envelope (``jobs``), tolerating lists."""
    rows = []
    for page in pages or []:
        if isinstance(page, dict):
            rows.extend(page.get("jobs") or [])
        elif isinstance(page, list):
            rows.extend(row for row in page if isinstance(row, dict))
    return rows


def is_observer_job(job):
    """Whether a workflow job is the liveness observer, not operational work."""
    name = (job.get("name") or "").strip().lower()
    return (name == "observe" or name.endswith(" / observe")
            or "delivery liveness observer" in name)


def heartbeat_jobs_healthy(jobs):
    """Operational job evidence for one completed run, ignoring the observer.

    The observer can fail the whole workflow run while every job it observes
    succeeded. That failure must not erase the sweep's own success, or a delayed
    schedule deadlocks the heartbeat forever (#671). At least one non-observer
    job must have completed successfully and no non-observer job may have failed
    or been skipped-only. A run whose jobs are unavailable is not evidence.
    """
    if not isinstance(jobs, list) or not jobs:
        return False
    operational = [job for job in jobs
                   if isinstance(job, dict) and not is_observer_job(job)]
    if not operational:
        return False
    succeeded = False
    for job in operational:
        status = (job.get("status") or "completed").lower()
        conclusion = (job.get("conclusion") or "").lower()
        if status != "completed" or conclusion == "skipped":
            continue
        if conclusion != "success":
            return False
        succeeded = True
    return succeeded


# Each heartbeat role is bound to the jobs that own its work. The consolidated
# sweep points both roles at one workflow, but an `issues` wake runs only the
# scheduler and audit jobs: it cannot prove the reconciler is alive.
#
# GitHub names the jobs of a reusable workflow call `<caller> / <child>`. The
# reconciler caller therefore appears as `reconcile / discover_reviews`,
# `reconcile / discover_auto_merge` and so on, and the audit caller as
# `obligations / audit`. An owner entry matches that name or its children.
HEARTBEAT_OWNER_JOBS = {
    "central-ai-reconciliation.yml": {
        "watchdog": ("scheduler", "obligations"),
        "reconciler": ("reconcile",),
    },
    "delivery-watchdog.yml": {
        "watchdog": ("audit",),
    },
    # The standalone reconciler reusable workflow has no caller prefix; every
    # non-observer job is reconciler work.
    "reconcile-review.yml": {
        "reconciler": None,
    },
}


def heartbeat_owner_job(role, workflow, job):
    """Whether a job owns the work behind ``role``'s heartbeat."""
    name = (job.get("name") or "").strip().lower()
    if is_observer_job(job):
        return False
    owners = HEARTBEAT_OWNER_JOBS.get(workflow, {})
    if role in owners:
        expected = owners[role]
        if expected is None:
            return True
        return any(name == owner or name.startswith(owner + " / ")
                   for owner in expected)
    if role == "watchdog":
        return name in ("audit", "scheduler") or "audit" in name or "obligations" in name
    return "reconcile" in name


def heartbeat_role_evidence(jobs, role, workflow):
    """Owner-job evidence for one run: (present, healthy, completion time).

    A skipped owner job means that work did not run in this event, so the run
    carries no evidence for the role. A failed, cancelled or incomplete owner
    job is present and unhealthy. The completion time comes from the owning
    job, not the aggregate run.
    """
    owned = [job for job in jobs or []
             if isinstance(job, dict) and heartbeat_owner_job(role, workflow, job)]
    ran = [job for job in owned
           if (job.get("status") or "completed").lower() == "completed"
           and (job.get("conclusion") or "").lower() != "skipped"]
    if not ran:
        return False, False, None
    completed = []
    for job in ran:
        if (job.get("conclusion") or "").lower() != "success":
            return True, False, None
        stamp = job.get("completed_at")
        if not stamp:
            # Success is proven but its completion time is not. Never borrow
            # the aggregate run's updated_at/created_at, which can reflect the
            # observer or unrelated work; the beat stays unknown.
            return True, True, None
        completed.append(stamp)
    return True, True, max(completed) if completed else None


def heartbeat_run_jobs(api, endpoint, run):
    """Read one run's job conclusions, bounded to a single page.

    A jobs page whose ``total_count`` exceeds the returned rows is incomplete:
    the omitted job could be a failure, so it proves nothing and is reported as
    unknown rather than healthy.
    """
    if isinstance(run.get("jobs"), list):
        return run["jobs"]
    run_id = run.get("id")
    if not run_id:
        return None
    page = api(f"{endpoint}/actions/runs/{run_id}/jobs?per_page=100")
    if isinstance(page, dict):
        jobs = page.get("jobs") or []
        if (page.get("total_count") or 0) > len(jobs):
            raise ValueError(f"job evidence for run {run_id} is truncated")
        return jobs
    if isinstance(page, list):
        return workflow_jobs(page)
    return None


def read_heartbeat(api, endpoint):
    """Bounded heartbeat evidence from trusted per-job conclusions.

    Pagination must never be used with a small page size here: a busy workflow
    would make ``--paginate`` walk hundreds of pages and time out, which is an
    unknown observation, not evidence that the heartbeat is missing. Each role
    binds to the job that owns its work: the newest completed run where that
    job ran decides the role's heartbeat, and the last success time is the
    owning job's completion time. Skipped owner jobs or observer-only failures
    are ignored; a failed owner job is not healthy.
    """
    heartbeat = {}
    for name, key, workflow in (
            ("watchdog", "watchdog_last_success", os.environ.get("WATCHDOG_WORKFLOW", "delivery-watchdog.yml")),
            ("reconciler", "reconciler_last_success", os.environ.get("RECONCILER_WORKFLOW", "reconcile-review.yml"))):
        try:
            value = None
            seen = set()
            found = False
            # Bounded scan across completed pages: a page of observer-only or
            # skipped-only runs must not hide the newest operational run.
            for page_number in range(1, HEARTBEAT_RUN_PAGE_LIMIT + 1):
                query = (f"{endpoint}/actions/workflows/{workflow}/runs"
                         f"?status=completed&per_page={HEARTBEAT_RUN_PAGE_SIZE}")
                if page_number > 1:
                    query += f"&page={page_number}"
                page = api(query)
                raw = [run for run in (page.get("workflow_runs") or [])
                       if isinstance(run, dict)
                       and (run.get("status") or "completed").lower() == "completed"]
                raw.sort(key=lambda run: run.get("updated_at") or run.get("created_at") or "",
                         reverse=True)
                for run in raw:
                    run_id = run.get("id")
                    if run_id is not None:
                        if run_id in seen:
                            continue
                        seen.add(run_id)
                    jobs = heartbeat_run_jobs(api, endpoint, run)
                    present, healthy, completed = heartbeat_role_evidence(
                        jobs, name, workflow)
                    if not present:
                        continue
                    if healthy and completed:
                        value = completed
                    found = True
                    break
                if found or len(raw) < HEARTBEAT_RUN_PAGE_SIZE:
                    break
            heartbeat[key] = value
        except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError) as exc:
            print(f"{name} heartbeat read failed: {review.diagnostic(exc)}", file=sys.stderr)
            heartbeat[key] = None
    return heartbeat


def collect_heartbeat(api=None):
    """Heartbeat evidence only: bounded and safe to run from the observer."""
    api = api or review.api
    repository = os.environ["GITHUB_REPOSITORY"]
    return read_heartbeat(api, "repos/" + repository)


def env_json(name, default):
    raw = os.environ.get(name)
    return json.loads(raw) if raw else default


def collect(limit=50, api=None, pages=None):
    """Build one observation snapshot from authoritative GitHub reads.

    ``fetch``/``api``/``pages`` are injectable for deterministic tests; the
    production defaults are the trusted reads already used by the review stack.
    """
    api = api or review.api
    pages = pages or review.pages
    repository = os.environ["GITHUB_REPOSITORY"]
    endpoint = "repos/" + repository
    base = os.environ.get("APPROVED_BASE", "main")
    owner = os.environ.get("OWNER", review.OWNER)
    automation = os.environ.get("AUTOMATION_PR_AUTHOR", "central-ai-publisher[bot]")
    required = env_json("REQUIRED_CHECKS", [])
    now = datetime.now(timezone.utc)
    unknowns = []
    base_tip = None
    try:
        base_tip = api(f"{endpoint}/git/ref/heads/{base}")["object"]["sha"]
    except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
        unknowns.append("approved base tip unavailable")
    try:
        prs = flatten_pages(pages(f"{endpoint}/pulls?state=open&base={base}&per_page=100"))[:limit]
    except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
        raise ValueError("Pull request discovery failed: " + review.diagnostic(exc))
    if len(prs) >= limit:
        unknowns.append(f"pull request discovery truncated at {limit}")
    settings = {}
    try:
        repository_row = api(endpoint)
        settings["allow_auto_merge"] = repository_row.get("allow_auto_merge")
    except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
        unknowns.append("repository settings unavailable")
    try:
        listed = api(f"{endpoint}/rulesets?per_page=100") or []
        bypass = []
        for rule in [row for row in listed if isinstance(row, dict)
                     and row.get("target") == "branch"][:RULESET_LIMIT]:
            detail = api(f"{endpoint}/rulesets/{rule.get('id')}")
            include = (((detail.get("conditions") or {}).get("ref_name") or {})
                       .get("include") or [])
            if not any(pattern == "~DEFAULT_BRANCH" or pattern == base
                       or str(pattern).endswith("/" + base) for pattern in include):
                continue
            bypass += list(detail.get("bypass_actors") or [])
        settings["bypass_actors"] = bypass
    except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
        unknowns.append("ruleset settings unavailable")
    recent_runs = []
    try:
        run_page = api(f"{endpoint}/actions/runs?per_page={RUN_PAGE_SIZE}")
        recent_runs = [row for row in run_page.get("workflow_runs") or []
                       if isinstance(row, dict)]
        if (run_page.get("total_count") or 0) > len(recent_runs):
            unknowns.append(f"workflow run index truncated to the latest {RUN_PAGE_SIZE}")
    except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
        unknowns.append("workflow run index unavailable")
    runs_by_id = {str(run.get("id")): run for run in recent_runs}
    observed = []
    for pr in prs:
        number = pr.get("number")
        head = (pr.get("head") or {}).get("sha")
        row = {**pr, "comments": [], "runs": [], "checks": []}
        try:
            row["comments"] = flatten_pages(pages(
                f"{endpoint}/issues/{number}/comments?per_page=100"))
        except (ValueError, OSError, review.subprocess.SubprocessError):
            unknowns.append(f"comments unavailable for PR #{number}")
        trusted = liveness.trusted_comments(row["comments"], repository, number)
        linked = liveness.linked_run_ids(trusted)
        if len(linked) > LINKED_RUN_LIMIT:
            unknowns.append(f"linked run evidence truncated for PR #{number}")
        for run_id in sorted(linked, key=int)[-LINKED_RUN_LIMIT:]:
            if run_id in runs_by_id:
                row["runs"].append(runs_by_id[run_id])
                continue
            try:
                row["runs"].append(api(f"{endpoint}/actions/runs/{run_id}"))
            except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
                unknowns.append(f"run {run_id} unavailable for PR #{number}")
        row["runs"] += [run for run in recent_runs
                        if run not in row["runs"]
                        and (run.get("head_sha") == head
                             or number in {r.get("number") for r in run.get("pull_requests") or []
                                           if isinstance(r, dict)})]
        # Job conclusions are not part of the runs envelope; a bounded read is
        # required to see all-skipped successes. Unavailable detail is unknown.
        newest = sorted(row["runs"], key=lambda r: liveness.run_time(r)
                        or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        for run_row in newest[:JOB_DETAIL_LIMIT]:
            if run_row.get("jobs") is not None or not run_row.get("id"):
                continue
            try:
                job_pages = pages(
                    f"{endpoint}/actions/runs/{run_row['id']}/jobs?per_page=100")
                run_row["jobs"] = workflow_jobs(job_pages)
                total = max((page.get("total_count") or 0 for page in job_pages
                             if isinstance(page, dict)), default=0)
                if total > len(run_row["jobs"]):
                    unknowns.append(f"job detail truncated for run {run_row['id']}")
            except (ValueError, OSError, review.subprocess.SubprocessError):
                unknowns.append(f"jobs unavailable for run {run_row['id']}")
        if len(row["runs"]) > JOB_DETAIL_LIMIT:
            unknowns.append(f"job detail truncated for PR #{number}")
        try:
            row["reviews"] = flatten_pages(pages(
                f"{endpoint}/pulls/{number}/reviews?per_page=100"))
        except (ValueError, OSError, review.subprocess.SubprocessError):
            unknowns.append(f"reviews unavailable for PR #{number}")
        if pr.get("draft"):
            # A draft is an owner hold only when the owner converted it.
            # Automation publishes AI drafts, so draft state alone cannot
            # transfer the next action to the owner. Unreadable provenance is
            # recorded as unknown and fails closed in the projection.
            try:
                events = flatten_pages(pages(
                    f"{endpoint}/issues/{number}/timeline?per_page=100"))
                row["owner_draft_hold"] = review.owner_draft_hold_events(events, owner)
            except (ValueError, OSError, review.subprocess.SubprocessError):
                row["owner_draft_hold"] = None
                unknowns.append(f"draft ownership unavailable for PR #{number}")
        if head:
            try:
                commit = api(f"{endpoint}/commits/{head}")
                row["head_committed_at"] = ((commit.get("commit") or {}).get("committer") or {}).get("date")
            except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
                unknowns.append(f"head commit date unavailable for PR #{number}")
            try:
                row["checks"] = flatten_pages(pages(
                    f"{endpoint}/commits/{head}/check-runs?per_page=100&filter=latest"))
                if row["checks"] and isinstance(row["checks"][0], dict) and "check_runs" in row["checks"][0]:
                    row["checks"] = [check for page in row["checks"] for check in page["check_runs"]]
            except (ValueError, OSError, review.subprocess.SubprocessError):
                row["checks_unavailable"] = True
                unknowns.append(f"check runs unavailable for PR #{number}")
            try:
                row["statuses"] = flatten_pages(pages(
                    f"{endpoint}/commits/{head}/statuses?per_page=100"))
            except (ValueError, OSError, review.subprocess.SubprocessError):
                unknowns.append(f"commit statuses unavailable for PR #{number}")
        match = liveness.AI_BRANCH.fullmatch((pr.get("head") or {}).get("ref") or "")
        if match:
            try:
                row["linked_issue"] = api(f"{endpoint}/issues/{match[1]}")
            except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
                unknowns.append(f"linked issue unavailable for PR #{number}")
        if base_tip and (pr.get("base") or {}).get("sha") != base_tip:
            row["behind_base"] = True
        if pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty":
            row["conflict"] = True
        observed.append(row)
    merged = []
    try:
        recent_merged = api(f"{endpoint}/pulls?state=closed&base={base}&sort=updated"
                            f"&direction=desc&per_page={MERGED_LIMIT}") or []
        for row in recent_merged[:MERGED_LIMIT]:
            if not row.get("merged_at"):
                continue
            match = liveness.AI_BRANCH.fullmatch(((row.get("head") or {}).get("ref")) or "")
            if not match:
                continue
            issue_number = int(match[1])
            issue_row = api(f"{endpoint}/issues/{issue_number}")
            merged.append({"number": row.get("number"), "issue": issue_number,
                           "issue_state": issue_row.get("state"),
                           "merged_at": row.get("merged_at"),
                           "html_url": row.get("html_url")})
    except (ValueError, KeyError, TypeError, OSError, review.subprocess.SubprocessError):
        unknowns.append("merged pull request linkage unavailable")
    issues = []
    try:
        issues = [issue for issue in flatten_pages(pages(
            f"{endpoint}/issues?labels=ai-task&state=open&per_page=100"))
            if not issue.get("pull_request")]
    except (ValueError, OSError, review.subprocess.SubprocessError):
        unknowns.append("ai-task issue discovery unavailable")
    # Durable dispatch/outcome records for an issue stranded before PR creation
    # live on the issue itself, so its comments are read by obligation identity.
    for issue in issues:
        number = issue.get("number")
        issue["comments"] = []
        if type(number) is not int:
            continue
        try:
            issue["comments"] = flatten_pages(pages(
                f"{endpoint}/issues/{number}/comments?per_page=100"))
        except (ValueError, OSError, review.subprocess.SubprocessError):
            unknowns.append(f"comments unavailable for issue #{number}")
    heartbeat = read_heartbeat(api, endpoint)
    return {"repository": repository, "owner": owner, "automation_author": automation,
            "approved_base": base, "base_tip": base_tip, "required_checks": required,
            "policy_context": os.environ.get("AI_POLICY_CHECK_CONTEXT", liveness.POLICY_CONTEXT),
            "now": liveness.iso(now), "pull_requests": observed, "issues": issues,
            "recent_runs": recent_runs, "settings": settings,
            "merged_pull_requests": merged,
            "heartbeat": heartbeat, "unknowns": unknowns}


WRITE_CAP = 3
# Bounded evidence reads. Heartbeats are one call per component, linked runs are
# capped by obligation identity, and job detail is read only for the newest
# runs. Anything beyond these bounds is recorded as unknown, never as healthy.
HEARTBEAT_PAGE_SIZE = 1
# Heartbeat evidence needs each run's job conclusions, not only the workflow
# conclusion: the observer job can fail the run while operational jobs succeed.
HEARTBEAT_RUN_PAGE_SIZE = 10
HEARTBEAT_RUN_PAGE_LIMIT = 5
RULESET_LIMIT = 5
MERGED_LIMIT = 5
RUN_PAGE_SIZE = 100
LINKED_RUN_LIMIT = 20
JOB_DETAIL_LIMIT = 10
DISPATCH_RUN_PAGE_SIZE = 20
# A durable intent record is written before the POST, so a restart cannot
# duplicate a worker whose run is not yet visible. Retries stay bounded: one
# more attempt only after the backoff window, up to the attempt cap.
DISPATCH_VERIFY_ATTEMPTS = 3
DISPATCH_VERIFY_DELAY_SECONDS = 5
DISPATCH_MAX_ATTEMPTS = 3
DISPATCH_RETRY_AFTER_SECONDS = 30 * 60
RECOVERY_DISPATCH_ACTIONS = frozenset(liveness.DISPATCH_ACTIONS.values())
# Liveness recovery dispatches only obligations whose mechanism request it can
# fully specify. Implementation continuations carry the admission claim and the
# complete task payload; every other PR transition belongs to the driver or the
# sweep's reconcile handlers.
LIVENESS_DISPATCH_KINDS = frozenset(("implementation", "issue"))


class DispatchUncertain(RuntimeError):
    """The dispatch POST failed ambiguously: a worker may have started."""


def detection_body(obligation, detected):
    """Durable first-detection evidence, separate from the dispatch intent."""
    if "-->" in obligation or "\n" in obligation:
        raise ValueError("Obligation id cannot be encoded in a durable marker")
    return f"<!-- central-ai-obligation-detected obligation={obligation} at={detected} -->"


def dispatch_body(obligation, workflow, state, detected=None, attempt=None, run=None):
    """Encode durable dispatch evidence; never instructions."""
    if "-->" in obligation or "\n" in obligation:
        raise ValueError("Obligation id cannot be encoded in a durable marker")
    parts = [f"<!-- central-ai-obligation-dispatch obligation={obligation} "
             f"workflow={workflow} state={state}"]
    if detected:
        parts.append(f" detected={detected}")
    if attempt is not None:
        parts.append(f" attempt={attempt}")
    if run is not None:
        parts.append(f" run={run}")
    return "".join(parts) + " -->"


def dispatch_escalation_body(row, workflow, attempts):
    """Visible escalation when bounded dispatches never produced admission.

    The first line stays a dispatch record with ``state=escalated``. A later
    pass therefore recognises an exhausted episode instead of replaying the
    request, and no terminal-outcome marker resets the attempt ledger.
    """
    lines = [
        dispatch_body(row["obligation"], workflow, "escalated", attempt=attempts),
        "### AI delivery obligation: no admission claim was created",
        "",
        f"`{attempts}` dispatch attempt(s) of `{workflow}` were recorded for this "
        "obligation, but no admission claim exists for them, so the task workflow "
        "could not authorise an implementation run.",
        "",
        f"- Obligation: `{row['obligation']}`",
        f"- Workflow: `{workflow}`",
        f"- Dispatch attempts: {attempts} of {DISPATCH_MAX_ATTEMPTS}",
    ]
    if row.get("detail"):
        lines.append(f"- Observed state: {row['detail']}")
    if row.get("next_action"):
        lines.append(f"- Next action: {row['next_action']}")
    evidence = [link for link in row.get("evidence") or []
                if str(link).startswith("https://")]
    if evidence:
        lines += ["", "Evidence:"] + [f"- {link}" for link in evidence[:5]]
    lines += [
        "",
        "Recovery stops dispatching for this episode until a new admission "
        "claim appears. Inspect the dispatched runs and remove the blocker "
        "(for example a stale `ai/issue-<n>` branch without an open pull "
        "request) before retrying.",
        "",
        "This durable record is idempotent and changes no code, check or merge state.",
    ]
    return "\n".join(lines)


def parse_dispatch_targets(value):
    """Resolve ``--dispatch-workflow`` to mechanism -> workflow.

    A bare workflow name routes the reconcile mechanism (historical default).
    ``mechanism=workflow.yml`` routes one mechanism, ``*=workflow.yml`` is an
    explicit wildcard, and an obligation ``kind=workflow.yml`` is accepted
    because kinds are the documented inventory. Invalid or conflicting entries
    are rejected, never ignored.
    """
    aliases = {"*": "*"}
    for kind, mechanism in liveness.RECOVERY_MECHANISMS.items():
        aliases[kind] = mechanism
        aliases[mechanism] = mechanism
    targets = {}
    for token in [part.strip() for part in (value or "").split(",") if part.strip()]:
        key, separator, workflow = token.partition("=")
        if not separator:
            key, workflow = "reconcile", key
        key, workflow = key.strip(), workflow.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow):
            raise ValueError("Invalid dispatch workflow: " + workflow)
        if key not in aliases:
            raise ValueError("Unknown dispatch target: " + key)
        mechanism = aliases[key]
        if mechanism in targets and targets[mechanism] != workflow:
            raise ValueError("Conflicting dispatch target for " + mechanism)
        targets[mechanism] = workflow
    return targets


def load_registry(registry, root="."):
    """Resolve a consumer registry to report entries without network access.

    Registry: {"schema": 1, "consumers": [{"repository": "owner/name",
    "report": "relative/or/absolute.json"}]}. A missing or unreadable report is
    an unknown for that consumer, never an omitted or healthy one.
    """
    if not isinstance(registry, dict) or not isinstance(registry.get("consumers"), list):
        raise ValueError("Registry must contain a consumers list")
    entries, seen = [], set()
    for consumer in registry["consumers"]:
        if not isinstance(consumer, dict):
            raise ValueError("Registry consumer must be an object")
        repository, path = consumer.get("repository"), consumer.get("report")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository or ""):
            raise ValueError("Registry consumer repository is invalid")
        if repository in seen:
            raise ValueError("Duplicate registry consumer: " + repository)
        if not isinstance(path, str) or not path:
            raise ValueError("Registry consumer report path is invalid")
        seen.add(repository)
        resolved = Path(path) if Path(path).is_absolute() else Path(root, path)
        try:
            report = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            report = None
        entries.append({"repository": repository, "report": report})
    return entries


def aggregate_reports(entries):
    """One cross-consumer view; a missing report stays visible and unhealthy."""
    rows, obligations, unknowns = [], [], []
    for entry in entries:
        repository, report = entry.get("repository"), entry.get("report")
        if not isinstance(report, dict):
            rows.append({"repository": repository, "healthy": False, "degraded": True,
                         "actionable": 0, "obligations": 0, "heartbeat": {}})
            unknowns.append({"repository": repository, "unknown": "report unavailable"})
            continue
        mismatched = report.get("repository") != repository
        if mismatched:
            unknowns.append({"repository": repository,
                             "unknown": f"report belongs to {report.get('repository')}"})
        summary = report.get("summary") or {}
        rows.append({"repository": repository,
                     "healthy": bool(summary.get("healthy")) and not mismatched,
                     "degraded": bool(summary.get("degraded")) or mismatched,
                     "actionable": int(summary.get("actionable") or 0),
                     "obligations": int(summary.get("obligations") or 0),
                     "heartbeat": {name: beat.get("state") for name, beat
                                   in (report.get("heartbeat") or {}).items()}})
        for row in report.get("obligations") or []:
            obligations.append({**row, "repository": row.get("repository") or repository})
        for unknown in report.get("unknowns") or []:
            unknowns.append({"repository": repository, "unknown": unknown})
    rows.sort(key=lambda row: row["repository"])
    return {"schema": 1,
            "generated_at": max((entry["report"].get("generated_at") for entry in entries
                                 if isinstance(entry.get("report"), dict)
                                 and entry["report"].get("generated_at")), default=None),
            "repositories": rows,
            "summary": {"repositories": len(rows),
                        "healthy": sum(1 for row in rows if row["healthy"]),
                        "degraded": [row["repository"] for row in rows if row["degraded"]],
                        "actionable": sum(row["actionable"] for row in rows)},
            "obligations": sorted(obligations, key=lambda row: row["id"]),
            "unknowns": unknowns}


def render_aggregate_markdown(aggregate):
    lines = ["# Cross-consumer delivery liveness", "",
             f"Generated: `{aggregate['generated_at']}`", "",
             "| Repository | Healthy | Degraded | Actionable | Obligations | Heartbeat |",
             "| --- | --- | --- | --- | --- | --- |"]
    for row in aggregate["repositories"]:
        beat = ", ".join(f"{name}={state}" for name, state in sorted(row["heartbeat"].items()))
        lines.append(f"| {row['repository']} | {'yes' if row['healthy'] else 'no'} "
                     f"| {'yes' if row['degraded'] else 'no'} | {row['actionable']} "
                     f"| {row['obligations']} | {beat or 'unknown'} |")
    lines += ["", f"Repositories: {aggregate['summary']['repositories']}, "
              f"healthy: {aggregate['summary']['healthy']}, "
              f"actionable obligations: {aggregate['summary']['actionable']}."]
    if aggregate["unknowns"]:
        lines += ["", "## Unknowns", ""]
        lines += [f"- {row['repository']}: {row['unknown']}" for row in aggregate["unknowns"]]
    return "\n".join(lines) + "\n"


def recovery_plan(report):
    """Bounded, idempotent actions for the authorised recovery pass.

    Each obligation kind is routed to the existing authorised mechanism that
    owns it. Only actionable rows are planned, so an intentional hold (draft,
    ``ai-no-merge``, veto, manual acceptance, owner clarification) is never
    recovered. The plan requests a mechanism; it does not decide for it.

    One executor owns each transition. Liveness recovery dispatches only the
    implementation continuation, for which it mints the admission claim and
    sends the complete task payload. Every other pull request transition is
    left to the recovery driver (which builds the exact request: reservation,
    exact head/base, remediation payload) or to the sweep's reconcile handlers;
    a bare dispatch here reached workflows without their required inputs.
    """
    plan = []
    for row in report["obligations"]:
        if row["state"] not in liveness.ACTIONABLE:
            continue
        mechanism = liveness.RECOVERY_MECHANISMS.get(row["kind"], "escalate")
        if row["kind"] == "command" and not row["eligible"]:
            action = "acknowledge-terminal-outcome"
        elif (mechanism in liveness.DISPATCH_ACTIONS and row["eligible"]
              and row["kind"] in LIVENESS_DISPATCH_KINDS):
            action = liveness.DISPATCH_ACTIONS[mechanism]
        elif mechanism in liveness.DISPATCH_ACTIONS and row["eligible"]:
            continue
        else:
            action = "escalate"
        issue_number = (row.get("issue_number")
                        or (row["number"] if row["kind"] == "issue" else None))
        plan.append({"obligation": row["id"], "action": action, "kind": row["kind"],
                     "mechanism": mechanism if action != "escalate" else "escalate",
                     "repository": row["repository"], "number": row["number"],
                     "issue_number": issue_number,
                     "owner": row["owner"], "state": row["state"],
                     "progress_at": row.get("progress_at"),
                     "requires_admission": row.get("requires_admission", False),
                     "attempt": row.get("attempt"),
                     "next_action": row["next_action"], "evidence": row["evidence"],
                     "blocker": row["blocker"], "idempotency_key": row["id"]})
    return sorted(plan, key=lambda row: row["obligation"])


def outcome_body(row, state):
    if "-->" in row["obligation"] or "\n" in row["obligation"]:
        raise ValueError("Obligation id cannot be encoded in a durable marker")
    heading = ("AI command not executed" if state == "rejected"
               else "AI delivery obligation: owner attention required")
    lines = [f"<!-- central-ai-obligation-outcome obligation={row['obligation']} state={state} -->",
             f"### {heading}", "",
             row["next_action"] or "Inspect the delivery watchdog health report.", "",
             f"- Obligation: `{row['obligation']}`",
             f"- Owner: {row['owner']}",
             f"- State observed: {row['state']}"]
    detail = (row.get("blocker") or {}).get("detail")
    if detail:
        lines.insert(3, f"- Blocker: {detail}")
    links = [link for link in row.get("evidence") or [] if str(link).startswith("https://")]
    if links:
        lines += ["", "Evidence:"] + [f"- {link}" for link in links[:5]]
    lines += ["", "This durable record is idempotent and changes no code, check or merge state."]
    return "\n".join(lines)


TERMINAL_OUTCOME_STATES = frozenset(("rejected", "held", "escalated", "completed"))


def existing_outcome(comments, obligation, intended=None):
    """A terminal record, or the exact record about to be written, is enough.

    Non-terminal acknowledgements never suppress a later terminal outcome or a
    recovery dispatch.
    """
    for comment in comments or []:
        first = liveness.marker(comment)
        match = liveness.OUTCOME.match(first) or liveness.OBLIGATION_ESCALATION.match(first)
        if not (match and match[1] == obligation):
            continue
        state = match[2] if match.re is liveness.OUTCOME else "escalated"
        if state in TERMINAL_OUTCOME_STATES or state == intended:
            return True
    return False


def execute_recovery(plan, read_comments, write, dispatch=None, max_actions=WRITE_CAP):
    """Execute at most ``max_actions`` idempotent actions.

    ``read_comments``, ``write`` and ``dispatch`` are injected: the audit path
    has no writer, and a duplicate scan is provably a no-op. The caller owns
    repository scoping and trusted credentials.

    Every executed row reports the GitHub writes it can spend, so the shared
    pass budget is counted in writes rather than rows. A dispatch posts the
    durable intent comment and the workflow dispatch, and an implement dispatch
    also mints one admission claim; a plain outcome is one comment. The full
    cost is charged even on failure: a failed or ambiguous POST may still have
    written.
    """
    max_actions = min(max_actions, 10)
    done = []
    for row in plan:
        if len(done) >= max_actions:
            break
        state = ("rejected" if row["action"] == "acknowledge-terminal-outcome"
                 else "escalated")
        dispatchable = row["action"] in RECOVERY_DISPATCH_ACTIONS
        dispatched = dispatchable and dispatch is not None
        writes = ((2 + (1 if row.get("requires_admission") else 0))
                  if dispatched else 1)
        intended = None if dispatchable else state
        try:
            if existing_outcome(read_comments(row), row["obligation"], intended):
                continue
            if dispatchable and dispatch is not None:
                outcome = dispatch(row)
            else:
                write(row, outcome_body(row, state))
                outcome = f"wrote-{state}"
        except DispatchUncertain as exc:
            # The dispatch POST may have reached GitHub. Record it as unknown
            # so the driver never duplicates a possibly-started worker.
            outcome = "uncertain: " + str(exc)
        except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
            # Everything before the POST is a definite failure: no worker was
            # requested, so the driver may still recover this pull request.
            outcome = "failed: " + failure_detail(exc)
        done.append({"obligation": row["obligation"], "action": row["action"],
                     "repository": row.get("repository"), "number": row.get("number"),
                     "result": outcome, "writes": writes})
    return done


def mint_continuation_admission(repository, issue_number, attempt=None):
    """Mint one trusted admission claim for a bounded fresh continuation.

    A fresh attempt has no checkpoint resume for the task gate to trust, so the
    protected recovery pass posts the same single-attempt admission claim the
    maintenance scheduler uses. The claim binds the live issue snapshot and
    expires; the task workflow revalidates it against the live issue before it
    authorises the dispatch. Returns the comment id to pass as a dispatch input.
    """
    if repository != os.environ.get("GITHUB_REPOSITORY"):
        raise ValueError("Admission target is outside this repository")
    if type(issue_number) is not int or issue_number <= 0:
        raise ValueError("Admission requires a positive issue number")
    run_id = int(os.environ.get("GITHUB_RUN_ID") or 0)
    if run_id <= 0:
        raise ValueError("GITHUB_RUN_ID is required to mint an admission claim")
    issue = review.api(f"repos/{repository}/issues/{issue_number}")
    server = (os.environ.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    bounded = min(max(int(attempt or 1), 1), admission.MAX_ATTEMPTS)
    payload = admission.make_payload(
        issue, repository, run_id,
        f"{server}/{repository}/actions/runs/{run_id}",
        datetime.now(timezone.utc), attempt=bounded)
    raw = review.gh(f"repos/{repository}/issues/{issue_number}/comments",
                    "-X", "POST", "-f", "body=" + admission.render(payload))
    created = json.loads(raw or b"{}")
    claim_id = created.get("id")
    if type(claim_id) is not int or claim_id <= 0:
        raise ValueError("Admission comment was not created")
    return claim_id


def admission_task_workflow(dispatch_workflow="", routes=""):
    """The consumer task caller backlog admission may dispatch, if installed.

    The installed recovery caller already declares its task workflow for
    continuation dispatches. Reusing that declaration keeps the consumer
    footprint thin: there is no new input, variable or switch, and a repository
    without a task route simply has no backlog admission to run.
    """
    try:
        targets = parse_dispatch_targets(dispatch_workflow) if dispatch_workflow else {}
    except ValueError:
        targets = {}
    workflow = targets.get("implement") or targets.get("*") or ""
    if not workflow and routes:
        try:
            resolved = driver_routes(routes)
        except ValueError:
            resolved = {}
        workflow = resolved.get("remediate") or resolved.get("revise") or ""
    return workflow if re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow or "") else ""


def backlog_admission(repository, task_workflow, owner="r0w4n", now=None,
                      max_concurrent=None, max_concurrent_source=None,
                      run_id=None, run_url=None, delivery_ref=None,
                      runner=None, thresholds=None, max_writes=None):
    """Fill every free admission slot from the severity-ordered backlog.

    This is the same deterministic scheduler Central runs for itself, reused by
    a consumer's recovery sweep so a slot freed by a merge is backfilled
    without waiting for a new issue event. The effective WIP limit and its
    source are returned with the decision; an unreadable cap applies the finite
    default and is reported by source, never silently assumed.
    """
    now = now or datetime.now(timezone.utc)
    runner = runner or scheduler.gh
    thresholds = thresholds or {}
    try:
        if max_concurrent is None:
            configured = thresholds.get("max_concurrent_admissions")
            if configured not in (None, "", 0, "0"):
                max_concurrent = int(configured)
                max_concurrent_source = "argument"
            else:
                max_concurrent, max_concurrent_source = scheduler.concurrent_limit(
                    repository, runner)
        run_id = run_id or int(os.environ.get("GITHUB_RUN_ID") or 0)
        server = (os.environ.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        run_url = run_url or f"{server}/{repository}/actions/runs/{run_id}"
        delivery_ref = delivery_ref or os.environ.get("GITHUB_REF_NAME") or "main"
        decision = scheduler.run(
            repository, now, apply=True, run_id=run_id, run_url=run_url,
            runner=runner, delivery_ref=delivery_ref,
            max_concurrent_admissions=max_concurrent,
            max_concurrent_source=max_concurrent_source, owner=owner,
            task_workflow=task_workflow, max_writes=max_writes)
    except (ValueError, RuntimeError, KeyError, OSError,
            scheduler.subprocess.SubprocessError) as exc:
        # A ValueError here is our own static policy text (an unreadable cap or
        # an invalid limit); anything else is reduced to a safe diagnostic.
        detail = str(exc) if isinstance(exc, ValueError) else review.diagnostic(exc)
        return {"ok": False, "error": detail,
                "max_concurrent_source": max_concurrent_source}
    return {"ok": True, "selected": decision["selected"],
            "active_admissions": decision["active_admissions"],
            "max_concurrent_admissions": decision["max_concurrent_admissions"],
            "max_concurrent_source": decision.get("max_concurrent_source"),
            "admission_errors": decision.get("admission_errors") or [],
            "budget_skipped": decision.get("budget_skipped") or [],
            "writes_used": decision.get("writes_used") or 0,
            "release_deferred": decision.get("release_deferred") or []}


def render_backlog_markdown(result):
    lines = ["", "### Backlog admission", ""]
    if not result.get("ok"):
        lines.append(f"- Failed: {result.get('error') or 'unknown error'}")
        if result.get("max_concurrent_source"):
            lines.append(f"- Limit source: {result['max_concurrent_source']}")
        return "\n".join(lines) + "\n"
    lines.append(f"- Work in progress: {result['active_admissions']}/"
                 f"{result['max_concurrent_admissions']} active admission(s) "
                 f"(limit source: {result.get('max_concurrent_source') or 'unknown'})")
    lines.append("- Selected: " + (", ".join(
        f"#{number}" for number in result.get("selected") or []) or "nothing eligible"))
    for entry in result.get("release_deferred") or []:
        lines.append(f"- Deferred release for #{entry['number']} claim "
                     f"{entry['claim']}: {entry['reason']}")
    for entry in result.get("admission_errors") or []:
        lines.append(f"- Admission failed for #{entry['number']}: {entry['error']}")
    for entry in result.get("budget_skipped") or []:
        lines.append(f"- Not admitted #{entry['number']}: {entry['reason']} "
                     f"({entry['writes_required']} write(s) required, "
                     f"{entry['writes_remaining']} left)")
    return "\n".join(lines) + "\n"


def recover_live(report, dispatch_workflow="", max_actions=WRITE_CAP, plan=None,
                 defer_issues=False):
    """Perform the bounded plan against this repository with trusted credentials.

    ``plan`` is injectable for exercising the dispatch closure on one obligation;
    production callers always use the plan derived from the live report.
    ``defer_issues`` hands fresh issue intake to the backlog scheduler instead of
    minting an independent admission here.
    """
    repository = os.environ["GITHUB_REPOSITORY"]
    cache = {}

    def read_comments(row):
        if row["repository"] != repository:
            raise ValueError("Recovery target is outside this repository")
        key = (row["repository"], row["number"])
        if key not in cache:
            cache[key] = liveness.trusted_comments(
                [c for page in review.pages(
                    f"repos/{row['repository']}/issues/{row['number']}/comments?per_page=100")
                 for c in page], row["repository"], row["number"])
        return cache[key]

    def write(row, body):
        if row["repository"] != repository or type(row["number"]) is not int or row["number"] <= 0:
            raise ValueError("Recovery target is outside this repository")
        try:
            review.gh(f"repos/{row['repository']}/issues/{row['number']}/comments",
                      "-X", "POST", "-f", "body=" + body)
        except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
            raise operation_failure(f"Write comment on #{row['number']}", exc) from exc

    dispatch = None
    if dispatch_workflow:
        try:
            targets = parse_dispatch_targets(dispatch_workflow)
            target_error = ""
        except ValueError as exc:
            # Report a bad target per obligation instead of aborting the whole
            # bounded pass; nothing is dispatched for it.
            targets, target_error = {}, review.diagnostic(exc)
        dispatched = {}

        def dispatch(row):
            if target_error:
                raise ValueError(target_error)
            workflow = targets.get(row.get("mechanism")) or targets.get("*")
            if not workflow:
                raise ValueError("No dispatch workflow configured for "
                                 + str(row.get("mechanism")))
            if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow):
                raise ValueError("Invalid dispatch workflow")
            if row["repository"] != repository:
                raise ValueError("Recovery target is outside this repository")
            now = datetime.now(timezone.utc)
            comments = read_comments(row)
            record = liveness.recovery_records(
                {row["number"]: comments}, repository,
                numbers=[row["number"]]).get(row["obligation"]) or {}
            if record.get("resolved_at") is not None:
                # A terminal outcome closes the cycle; the next one starts fresh.
                record = {}
            detected = liveness.parse_time(record.get("detected_at"))
            requested = liveness.parse_time(record.get("dispatched_at"))
            attempt = record.get("dispatch_attempt") or 0

            def claims_since(moment):
                """Admission claims minted at or after a durable record."""
                claims = admission.claim_list(comments, row["repository"],
                                              row["number"], now)
                if moment is None:
                    return claims
                return [claim for claim in claims
                        if (liveness.parse_time(claim.get("created_at")) or now) >= moment]

            def note_detection():
                """Record first detection before a deferred dispatch.

                A pass that observes an actionable obligation but cannot (or
                must not) dispatch it still leaves durable evidence, so a later
                dispatch carries the earlier detection time instead of making
                detection and dispatch the same instant.
                """
                nonlocal detected
                if detected is None:
                    detected = now
                    write(row, detection_body(row["obligation"], liveness.iso(now)))
                return detected

            if requested is not None:
                if record.get("dispatch_state") == "escalated":
                    # The escalation is durable and idempotent. Only new
                    # authority (an admission claim minted after it) starts a
                    # fresh bounded cycle; otherwise a restart is a no-op.
                    if not claims_since(requested):
                        note_detection()
                        return "deduplicated-escalated"
                    record = {}
                    requested = None
                    attempt = 0
                else:
                    age = (now - requested).total_seconds()
                    if attempt >= DISPATCH_MAX_ATTEMPTS:
                        note_detection()
                        if not claims_since(detected or requested):
                            # Bounded dispatches without a claim are a visible
                            # failure, not another silent no-op.
                            write(row, dispatch_escalation_body(
                                row, workflow, attempt))
                            dispatched[workflow] = "escalated"
                            return "escalated-no-admission"
                        return "dispatch-attempts-exhausted"
                    if age < DISPATCH_RETRY_AFTER_SECONDS:
                        # A durable request already exists and no run has been
                        # proven absent for long enough: never create a second
                        # worker after a restart or an ambiguous POST.
                        note_detection()
                        dispatched[workflow] = "durable"
                        return "deduplicated-durable"
            if workflow in dispatched:
                note_detection()
                return "deduplicated-this-run"
            runs = workflow_runs(review.pages(
                f"repos/{row['repository']}/actions/workflows/{workflow}"
                f"/runs?per_page={DISPATCH_RUN_PAGE_SIZE}"))
            if any(run.get("status") in liveness.ACTIVE_RUN for run in runs):
                note_detection()
                dispatched[workflow] = "active"
                return "deduplicated-active"
            seen = {str(run.get("id")) for run in runs if run.get("id") is not None}
            args = ["-X", "POST", "-f", f"ref={os.environ.get('APPROVED_BASE', 'main')}"]
            if row.get("mechanism") == "implement":
                issue_number = row.get("issue_number")
                if type(issue_number) is not int or issue_number <= 0:
                    raise ValueError("Implementation dispatch requires a positive issue number")
                # A fresh attempt has no checkpoint resume the gate can trust;
                # mint the single-attempt admission claim before recording the
                # dispatch so a failed claim is not mistaken for a request.
                if row.get("requires_admission"):
                    claim_id = mint_continuation_admission(
                        row["repository"], issue_number, row.get("attempt"))
                    args += ["-f", f"inputs[admission_comment_id]={claim_id}"]
                # The task entry point defaults workflow_dispatch to a dry run,
                # and only a non-dry implementation dispatch starts the agent.
                # Send the complete payload the existing continuation uses.
                args += ["-f", f"inputs[issue_number]={issue_number}",
                         "-f", "inputs[task_mode]=implementation",
                         "-f", "inputs[dry_run]=false"]
            # Record intent (with first detection) before the POST. This is the
            # durable evidence a restarted process consults; the run list alone
            # is not enough while a just-created run is still invisible.
            write(row, dispatch_body(row["obligation"], workflow, "requested",
                                     liveness.iso(detected or now), attempt + 1))
            dispatched[workflow] = "requested"
            try:
                review.gh(f"repos/{row['repository']}/actions/workflows/{workflow}/dispatches",
                          *args)
            except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
                # The POST itself failed. It may still have been accepted, so
                # raise the one ambiguity signal the caller must never replay.
                raise DispatchUncertain(review.diagnostic(exc)) from exc
            for poll in range(DISPATCH_VERIFY_ATTEMPTS):
                if poll and DISPATCH_VERIFY_DELAY_SECONDS:
                    time.sleep(DISPATCH_VERIFY_DELAY_SECONDS)
                try:
                    after = workflow_runs(review.pages(
                        f"repos/{row['repository']}/actions/workflows/{workflow}"
                        f"/runs?per_page={DISPATCH_RUN_PAGE_SIZE}"))
                except (ValueError, KeyError, TypeError, OSError,
                        review.subprocess.SubprocessError):
                    return "dispatched-unverified"
                fresh = [run for run in after if str(run.get("id")) not in seen]
                if fresh:
                    dispatched[workflow] = "verified"
                    return f"dispatched-verified:{fresh[0].get('id')}"
            # The POST succeeded but no run is visible yet. This is a dispatch,
            # not a verified recovery; the next audit decides.
            return "dispatched-unverified"
    plan = recovery_plan(report) if plan is None else list(plan)
    # Central's own reconciliation sweep has a serialized, severity-ordered
    # admission scheduler. Its issue intake must not mint independent claims
    # here (including retries of a released/exhausted claim). A consumer sweep
    # that runs the same scheduler for this repository defers its issue intake
    # too; existing-PR continuations keep their routes either way.
    if defer_issues or os.environ.get("WATCHDOG_WORKFLOW") == "central-ai-reconciliation.yml":
        deferred = [{"obligation": row["obligation"], "action": row["action"],
                     "repository": row["repository"], "number": row["number"],
                     "result": "scheduler-owned"} for row in plan if row["kind"] == "issue"]
        plan = [row for row in plan if row["kind"] != "issue"]
    else:
        deferred = []
    # A dead consumer scheduler is recovered before ordinary obligations: no
    # other dispatch can make progress while the loop that wakes them is gone.
    # This reuses the heartbeat evidence in the report and the registered
    # watchdog/reconciler workflow names, so there is no opt-in switch and no
    # parallel controller. It only runs when a heartbeat is actually missed.
    heartbeat_result = []
    if any((beat or {}).get("state") == "missed"
           for beat in (report.get("heartbeat") or {}).values()):
        heartbeat_result = heartbeat_recovery.recover(
            report, repository, review.api, review.pages, review.gh,
            base=os.environ.get("APPROVED_BASE", "main"),
            workflows=heartbeat_recovery.target_workflows(),
            max_writes=max_actions)
    # One pass has one write budget: heartbeat recovery runs first, so only
    # what it left is available to the obligation recovery below.
    heartbeat_writes = sum(int(row.get("writes") or 0)
                           for row in heartbeat_result)
    return (heartbeat_result
            + execute_recovery(plan, read_comments, write, dispatch,
                               max(max_actions - heartbeat_writes, 0))
            + deferred)


DRIVER_MAX_ACTIONS = 3
# Where a fresh driver episode is routed. Review, handover and completion are
# owned by the sweep's own reconcile job (SWEEP_OWNED) and are never dispatched
# from here; remediation and revision have direct task-caller entry points.
DRIVER_ROUTES = {
    "remediate": "central-ai-task.yml",
    "revise": "central-ai-task.yml",
}


def driver_routes(value=""):
    """Mechanism routes for the recovery driver; defaults cover every mechanism."""
    routes = dict(DRIVER_ROUTES)
    for item in (value or "").split(","):
        item = item.strip()
        if not item:
            continue
        mechanism, _, workflow = item.partition("=")
        if not mechanism.strip() or not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow.strip()):
            raise ValueError(f"Invalid driver route: {item}")
        routes[mechanism.strip()] = workflow.strip()
    return routes


def driver_inputs(request):
    """Only inputs the dispatched caller declares. It revalidates live state."""
    raw = request.get("inputs") or {}
    mechanism = request.get("mechanism")
    if mechanism == "remediate":
        # The caller declares remediation_event as checks-failed/checks-passed
        # only; a conflict is bound by its exact head/base inputs.
        values = {"task_mode": "remediation", "pr_number": raw.get("pr_number"),
                  "remediation_event": "checks-failed", "dry_run": "false"}
        if request.get("transition") == "conflict":
            values["conflict_head"] = raw.get("conflict_head")
            values["conflict_base"] = raw.get("conflict_base")
    elif mechanism == "revise":
        values = {"task_mode": "revision", "pr_number": raw.get("pr_number"),
                  "dry_run": "false"}
        # Owner evidence is "<kind>:<comment id>:<timestamp>"; revision mode
        # takes the immutable feedback comment id.
        match = re.fullmatch(r"[a-z]+:([1-9][0-9]*):.*", raw.get("owner_evidence") or "")
        if match:
            values["comment_id"] = match[1]
        for key in ("comment_id", "continuation_handoff_id"):
            value = raw.get(key)
            if isinstance(value, (str, int)) and re.fullmatch(r"[1-9][0-9]*", str(value)):
                values[key] = str(value)
        if values.get("continuation_handoff_id") and not values.get("comment_id"):
            values["comment_id"] = values["continuation_handoff_id"]
        if not values.get("comment_id"):
            # A revision dispatch without the immutable feedback comment or
            # authenticated continuation handoff cannot pass the revision gate
            # (#601/#623); never send a doomed request.
            raise ValueError(
                "Revision dispatch requires trusted comment_id or "
                "continuation_handoff_id evidence")
    else:
        values = {}
    return {key: value for key, value in values.items() if value not in (None, "")}


# Classes whose transition is executed by the sweep's own reconcile job (review
# routing, handover retry, auto-merge arming and bounded completion). The driver
# cannot name them in a dispatch, so it reports them without consuming an
# episode: a later pass re-evaluates instead of losing the transition.
SWEEP_OWNED = frozenset(("review", "handover", "clean-completion"))


def driver_plan(observation, now=None, policy_revision="", max_writes=DRIVER_MAX_ACTIONS,
                exclude=frozenset(), policy_identity=None, routes=None):
    """One bounded transition per fresh recovery episode, from one observation.

    Read-only: the durable episode ledger makes a duplicate sweep explicit, so
    a repeated plan contains nothing already handled. ``exclude`` targets were
    already acted on in this pass, and the cap applies after that exclusion.
    Budget is counted in GitHub writes: a dispatch episode is the intent
    comment, the dispatch and the receiver-binding record (three), an
    escalation is one comment.
    Sweep-owned classes are reported with ``action="sweep"`` and never consume
    an episode; an armed held or escalated PR is reported for disarm.
    A pull request Central does not own (#677) is an explicit skip with no
    episode; episodes recorded before the ownership gate are released with
    one superseding terminal record per key (one write each).
    """
    now = now or liveness.parse_time(observation.get("now")) \
        or datetime.now(timezone.utc)
    classifications = recovery_driver.classify_observation(
        observation, now, policy_revision=policy_revision,
        review_mode=assessments.review_policy(), base_contains=review.base_contains,
        policy_identity=policy_identity)
    repository = observation.get("repository")
    excluded = set(exclude)
    plan, spent = [], 0

    def report(row, pull, action, skip="", decision=None, request=None):
        # Every considered pull request is reported, including the ones that
        # are deliberately skipped: a recovery pass must never succeed silently.
        return {"number": row["number"], "class": row["class"],
                "reason": row["reason"], "pull": pull,
                "owner_decision": row.get("owner_decision") or "",
                "action": action, "skip": skip, "classification": row,
                "decision": decision, "request": request}

    for row in classifications:
        number = row.get("number")
        pull = next((p for p in observation.get("pull_requests") or []
                     if p.get("number") == number), None)
        if pull is None:
            continue
        comments = pull.get("comments") or []
        if (repository, number) in excluded:
            plan.append(report(row, pull, "skip", "excluded"))
            continue
        if row["class"] == "not-owned":
            # Not Central's work (#677): no episode and no dispatch. Episodes
            # recorded before the ownership gate are released once, with the
            # originals retained as audit history. Only the releases that fit
            # the remaining budget are planned this pass: successive sweeps
            # drain a larger backlog instead of starving on it forever.
            pending = recovery_driver.pending_releases(comments, pull)
            if not pending:
                plan.append(report(row, pull, "skip", "not-owned"))
                continue
            budget_left = max_writes - spent
            if budget_left <= 0:
                plan.append(report(row, pull, "skip", "budget"))
                continue
            planned = pending[:budget_left]
            plan.append(report(row, pull, "release",
                               decision={"pending": planned,
                                         "deferred": len(pending) - len(planned)}))
            spent += len(planned)
            continue
        request = recovery_driver.dispatch_request(row)
        effective = (routes or {}).get((request or {}).get("mechanism") or "") \
            or (request or {}).get("workflow") or ""
        if effective:
            row = {**row, "effective_workflow": effective}
        terminal = recovery_driver.terminal_decision(row, comments, pull)
        if pull.get("auto_merge") is not None and (
                row["class"] in ("held", "escalated") or terminal.get("disarm_required")):
            plan.append(report(row, pull, "disarm", decision=None,
                               request=terminal.get("request")))
            continue
        if row["class"] not in recovery_driver.EPISODE_CLASSES:
            # Completed (merged/closed) work has no obligation and no owner
            # action; every other class is an explicit, reasoned skip.
            if row["class"] != "completed":
                plan.append(report(row, pull, "skip", row["class"]))
            continue
        if row["class"] in SWEEP_OWNED:
            plan.append(report(row, pull, "sweep", request=request))
            continue
        decision = recovery_driver.episode_decision(
            row, comments, pull, now, observation=observation)
        action = decision.get("action")
        if action == "escalate":
            cost = 1
            if spent + cost > max_writes:
                plan.append(report(row, pull, "skip", "budget", decision,
                                   request=None))
                continue
            plan.append(report(row, pull, "escalate", decision=decision,
                               request=None))
            spent += cost
            continue
        if action != "create":
            plan.append(report(row, pull, "skip", action or "none", decision,
                               request))
            continue
        cost = 1 if request is None else 3
        if spent + cost > max_writes:
            plan.append(report(row, pull, "skip", "budget", decision, request))
            continue
        plan.append(report(row, pull, "dispatch" if request else "escalate",
                           decision=decision, request=request))
        spent += cost
    return plan


def _compat_runner(args, input_text=None):
    """Read installed manifests through the same trusted API client."""
    if len(args) >= 2 and args[0] == "api":
        raw = review.gh(args[1])
        return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    if args[:2] == ["variable", "get"] and len(args) >= 3:
        repository = ""
        if "--repo" in args:
            index = args.index("--repo")
            if index + 1 < len(args):
                repository = args[index + 1]
        if repository:
            raw = review.gh(
                f"repos/{repository}/actions/variables/{args[2]}")
            document = json.loads(raw.decode("utf-8", "replace")
                                  if isinstance(raw, bytes) else (raw or "{}"))
            if isinstance(document, dict) and "value" in document:
                return str(document.get("value") or "")
    raise ValueError("unsupported compatibility preflight read")


def driver_contract(request, repository, workflow, ref, inputs):
    transition = {"revise": "revision", "remediate": "remediation"}.get(
        request.get("mechanism"))
    evidence = {}
    problems = scheduler.caller_contract_problems(
        repository, workflow, ref, runner=_compat_runner,
        transition=transition, payload=inputs, report=evidence) if transition else []
    return problems, evidence


def driver_dispatch(request, routes, repository, base):
    """Dispatch with exact caller inputs and retain GitHub's own run identity."""
    mechanism = (request or {}).get("mechanism") or ""
    workflow = routes.get(mechanism) or (request or {}).get("workflow") or ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow):
        raise ValueError("Invalid driver recovery workflow")
    inputs = driver_inputs(request)
    problems, evidence = driver_contract(
        request, repository, workflow, request.get("base_sha") or base, inputs)
    if problems:
        raise ValueError("Installed caller contract is incompatible; dispatch avoided: "
                         + "; ".join(problems[:3]))
    args = ["-X", "POST", "-f", "ref=" + base, "-F", "return_run_details=true"]
    for key, value in sorted(inputs.items()):
        args += ["-f", f"inputs[{key}]={value}"]
    try:
        raw = review.gh(f"repos/{repository}/actions/workflows/{workflow}/dispatches", *args)
    except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        if isinstance(detail, str):
            detail = detail.encode()
        detail = (detail + b" " + str(exc).encode()).decode("utf-8", "replace")
        # Only a definitive client rejection proves no worker started. Timeouts,
        # transport failures and 5xx responses stay ambiguous for the caller.
        if isinstance(exc, ValueError) or (
                re.search(r"HTTP (?:400|401|403|404|422)\b", detail)
                and not re.search(r"rate limit", detail, re.I)):
            raise operation_failure(f"Dispatch of {workflow}", exc) from exc
        raise
    try:
        details = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        details = {}
    run_id = details.get("workflow_run_id") if isinstance(details, dict) else None
    return {"workflow": workflow, "inputs": inputs,
            "run": run_id if type(run_id) is int and run_id > 0 else None,
            "caller": scheduler.contract_revision_evidence(evidence)}


def verified_receiver_correction(repository, base, classification, latest, intent,
                                 run, workflow):
    """Require a demonstrable installed-input or permission defect and its repair."""
    original_ref = run.get("head_sha") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", original_ref):
        return False
    request = recovery_driver.dispatch_request(classification)
    if not request:
        return False
    recovery_driver.dispatch_evidence(request, classification, intent["id"])
    try:
        inputs = driver_inputs(request)
    except ValueError:
        return False
    previous, previous_evidence = driver_contract(
        request, repository, workflow, original_ref, inputs)
    # A content change or a currently valid route does not explain a past
    # rejection. Retry only when validation can identify a prior defect.
    if not previous or not previous_evidence.get("complete"):
        return False
    # If historical reusable refs may have moved, only a defect in the outer
    # dispatch declaration is provable from the receiver's pinned commit alone.
    recorded = latest.get("caller")
    historical = scheduler.contract_revision_evidence(previous_evidence)
    caller = f"{repository}/.github/workflows/{workflow}::workflow_dispatch:"
    if recorded in ("", None, "unknown") or historical != recorded:
        if not any(problem.startswith(caller) for problem in previous):
            return False
    current, current_evidence = driver_contract(
        request, repository, workflow, base, inputs)
    return not current and bool(current_evidence.get("complete"))


def driver_budget(recovery_result, max_writes):
    """Remaining driver actions and targets the liveness recovery acted on.

    One pass has one write budget: a pull request that already received a
    liveness action must not also receive a driver transition. A definitely
    failed pre-dispatch action did not act on the pull request, so it must not
    suppress the driver's fallback recovery; it still spends its write. An
    ambiguous dispatch (``uncertain:``) may have started a worker and keeps
    suppressing the driver.
    """
    rows = [row for row in recovery_result or ()
            if row.get("result") != "scheduler-owned"]
    acted = {(row.get("repository"), row.get("number")) for row in rows
             if row.get("number") is not None
             and not str(row.get("result") or "").startswith("failed:")}
    # A row reports the GitHub writes it can spend: heartbeat recovery and a
    # dispatch row (intent comment, dispatch POST, optional admission claim)
    # know theirs; a plain obligation row is one write. A definitely failed
    # pre-dispatch action still spends its write but is not in ``acted``.
    spent = sum(int(row.get("writes", 1)) for row in rows)
    return max(int(max_writes) - spent, 0), acted


def recovery_failures(report):
    """Actionable recovery rows that ended in a definite failure or exhaustion.

    A green workflow conclusion must not conceal these: ``main`` exits non-zero
    after the evidence is written, so the pass is visibly incomplete instead of
    reporting success. An ambiguous dispatch stays a distinct recorded state
    and is included because it needs reconciliation, never a blind replay. A
    definite rejection with retry budget remaining is recorded in the episode
    ledger and retried by the next sweep, so it is not a final failure here;
    ``dispatch-attempts-exhausted`` is a wait state because a fresh admission
    claim exists and the next audit escalates if no worker starts.
    """
    failures = []
    for row in report.get("recovery_result") or ():
        result = str(row.get("result") or "")
        if result.startswith(("failed:", "uncertain:")):
            failures.append((row.get("number"), result))
    for row in report.get("driver_result") or ():
        reason = str(row.get("reason") or "")
        if reason.startswith("failed:") or reason in ("dispatch-exhausted",
                                                     "dispatch-ambiguous"):
            failures.append((row.get("number"), reason))
    backlog = report.get("backlog_admission") or {}
    if backlog and not backlog.get("ok"):
        failures.append(("backlog", f"admission failed: {backlog.get('error') or 'unknown'}"))
    return failures


def failure_detail(exc):
    """Bounded, actionable failure text for a recovery row.

    ``diagnostic`` deliberately reduces an API failure to a category. The last
    stderr line of a failed gh call names the HTTP status or validation error,
    which is what makes the recorded failure correctable; keep it short and
    never echo a request body. A local validation error keeps its own message.
    """
    detail = review.diagnostic(exc)
    if isinstance(exc, review.subprocess.CalledProcessError):
        stderr = exc.stderr or b""
        if isinstance(stderr, str):
            stderr = stderr.encode()
        lines = [line.strip() for line in
                 stderr.decode("utf-8", "replace").splitlines() if line.strip()]
        if lines:
            detail += " (" + lines[-1][:200] + ")"
    elif str(exc).strip():
        text = str(exc).strip().splitlines()[0]
        if text != detail:
            detail += " (" + text[:200] + ")"
    return detail


def operation_failure(label, exc):
    """A ValueError naming the operation that failed, for the recovery row."""
    return ValueError(f"{label} failed: {failure_detail(exc)}")


def drive_live(observation, routes, max_actions=DRIVER_MAX_ACTIONS, now=None,
               exclude=frozenset()):
    """Execute the driver inside this recovery pass.

    One bounded transition per fresh episode. The episode record is written
    before its dispatch, so a lost response consumes the attempt instead of
    replaying it, and a duplicate sweep converges on a no-op. ``exclude``
    holds targets another handler already acted on in this pass.
    """
    repository = observation.get("repository") or ""
    if repository != os.environ.get("GITHUB_REPOSITORY"):
        raise ValueError("Driver target is outside this repository")
    base = observation.get("approved_base") or os.environ.get("APPROVED_BASE", "main")

    def read_receiver_run(run_id):
        try:
            return review.api(f"repos/{repository}/actions/runs/{run_id}")
        except (ValueError, OSError, review.subprocess.SubprocessError):
            return None

    def verify_correction(classification, latest, intent, run, workflow):
        return verified_receiver_correction(
            repository, base, classification, latest, intent, run, workflow)

    observation = {**observation, "read_receiver_run": read_receiver_run,
                   "verify_receiver_correction": verify_correction}
    plan = driver_plan(observation, now, os.environ.get("CENTRAL_SHA") or "",
                       max_actions, exclude,
                       policy_identity=assessments.review_policy_identity(),
                       routes=routes)
    results = []
    cache = {}

    def read_comments(number):
        if number not in cache:
            try:
                cache[number] = [c for page in review.pages(
                    f"repos/{repository}/issues/{number}/comments?per_page=100") for c in page]
            except (ValueError, KeyError, TypeError, OSError,
                    review.subprocess.SubprocessError) as exc:
                raise operation_failure(f"Read comments on #{number}", exc) from exc
        return cache[number]

    for item in plan:
        number = item["number"]
        if item.get("action") == "skip":
            results.append({"number": number, "class": item["class"],
                            "reason": item["reason"], "writes": 0,
                            "skip": item.get("skip") or "none"})
            continue
        if item.get("action") == "sweep":
            results.append({"number": number, "class": item["class"],
                            "reason": item["reason"], "writes": 0,
                            "sweep_owned": True})
            continue
        if item.get("action") == "disarm":
            # The sweep's armer owns the actual disarm: it invalidates a hold,
            # manual acceptance or a trusted escalation before arming.
            results.append({"number": number, "class": item["class"],
                            "reason": item["reason"], "writes": 0,
                            "disarm_required": True})
            continue
        if item.get("action") == "release":
            # A pull request Central does not own (#677): release every
            # episode recorded before the ownership gate, exactly once.
            writes = 0

            def write_release(body, number=number):
                nonlocal writes
                writes += 1
                try:
                    review.gh(f"repos/{repository}/issues/{number}/comments",
                              "-X", "POST", "-f", "body=" + body)
                except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
                    raise operation_failure(f"Write comment on #{number}", exc) from exc

            try:
                released = recovery_driver.release_episodes(
                    item["pull"], lambda number=number: read_comments(number),
                    write_release,
                    records=(item.get("decision") or {}).get("pending"))
            except (ValueError, KeyError, TypeError, OSError,
                    review.subprocess.SubprocessError) as exc:
                results.append({"number": number, "class": item["class"],
                                "reason": "failed: " + failure_detail(exc),
                                "writes": writes})
                continue
            deferred = (item.get("decision") or {}).get("deferred") or 0
            results.append({"number": number, "class": item["class"],
                            "reason": item["reason"], "dispatched": False,
                            "released": released, "writes": writes,
                            **({"release_deferred": deferred} if deferred else {})})
            continue

        writes = 0

        def write(body, number=number):
            nonlocal writes
            # Count before the call: a failed or ambiguous POST may still have
            # written, so it is never treated as free.
            writes += 1
            try:
                review.gh(f"repos/{repository}/issues/{number}/comments",
                          "-X", "POST", "-f", "body=" + body)
            except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
                raise operation_failure(f"Write comment on #{number}", exc) from exc

        def dispatch(request, number=number):
            nonlocal writes
            writes += 1
            return driver_dispatch(request, routes, repository, base)

        try:
            result = recovery_driver.execute_episode(
                item["pull"], item["classification"], item["decision"],
                lambda number=number: read_comments(number), write, dispatch)
        except (ValueError, KeyError, TypeError, OSError,
                review.subprocess.SubprocessError) as exc:
            result = {"dispatched": False, "reason": "failed: " + failure_detail(exc)}
        results.append({"number": number, "class": item["class"],
                        "reason": item["reason"], **result, "writes": writes})
    return results


def render_driver_markdown(results):
    lines = ["", "## Recovery driver", "",
             "| PR | Class | Result |", "| --- | --- | --- |"]
    for row in results:
        result = row.get("result") or {}
        reason = row.get("reason") or "none"
        released = row.get("released")
        detail = ("armer disarms before delivery" if row.get("disarm_required")
                  else f"released {len(released)} claimed episode(s) on a pull request "
                       "Central does not own" if released is not None
                  else f"reconcile handlers own the transition ({reason})"
                  if row.get("sweep_owned")
                  else f"skipped ({row['skip']}): {reason}" if row.get("skip")
                  else f"dispatched `{result.get('workflow')}`" if row.get("dispatched")
                  else reason)
        lines.append(f"| #{row['number']} | `{row['class']}` | {detail} |")
    if not results:
        lines.append("| - | - | No open AI pull request this pass |")
    return "\n".join(lines) + "\n"


ALERT_TITLE = "Delivery liveness alert"
ALERT_LIMIT = 50


def alert_plan(report, existing=None):
    """Maintain ONE rolling alert issue instead of filing per stall.

    Returns ``action`` (none/create/update/close), ``title`` and ``body``. The
    alert carries no authority: recovery stays with the watchdog's plan, and
    the issue closes by itself once no actionable obligation remains.
    """
    rows = [row for row in (list(report.get("obligations") or [])
                            + list(report.get("advisories") or []))
            if isinstance(row, dict) and row.get("state") in liveness.ACTIONABLE]
    if not rows:
        return {"action": "close" if existing else "none", "title": ALERT_TITLE, "body": ""}
    lines = [f"<!-- central-ai-liveness-alert rows={len(rows)} -->",
             "Unresolved delivery-liveness obligations. The watchdog owns recovery; "
             "this issue is the rolling alert and closes automatically when clear.", ""]
    for row in rows[:ALERT_LIMIT]:
        lines.append(f"- `{row.get('id')}` **{row.get('state')}**: {row.get('detail') or ''}"
                     f" (next: {row.get('next_action') or 'n/a'})")
    if len(rows) > ALERT_LIMIT:
        lines.append(f"- and {len(rows) - ALERT_LIMIT} more")
    return {"action": "update" if existing else "create", "title": ALERT_TITLE,
            "body": "\n".join(lines)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", default="audit",
                        choices=("audit", "heartbeat", "self-check", "recover-plan",
                                 "recover", "aggregate", "alert-plan"))
    parser.add_argument("--input", help="Replay a captured observation JSON instead of live reads")
    parser.add_argument("--output", help="Write the JSON report here")
    parser.add_argument("--markdown", help="Write the Markdown report here")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--thresholds", default="{}")
    parser.add_argument("--allow-unknown", action="store_true",
                        help="self-check: warn instead of failing when a heartbeat is unknown")
    parser.add_argument("--confirm", action="store_true",
                        help="recover: perform the bounded writes instead of only reporting")
    parser.add_argument("--max-writes", type=int, default=WRITE_CAP)
    parser.add_argument("--dispatch-workflow", default="",
                        help="recover: existing workflow to request, or comma-separated "
                             "mechanism=workflow.yml routes for eligible orphaned work")
    parser.add_argument("--existing", type=int, default=0,
                        help="alert-plan: existing rolling alert issue number")
    parser.add_argument("--registry", help="aggregate: consumer registry JSON file")
    parser.add_argument("--registry-root", default=".",
                        help="aggregate: root for relative report paths")
    parser.add_argument("--driver-routes", default="",
                        help="recover: comma-separated mechanism=workflow.yml overrides "
                             "for the always-on recovery driver")
    args = parser.parse_args(argv)
    thresholds = json.loads(args.thresholds)
    if args.mode == "heartbeat":
        payload = {"component": "delivery-watchdog", "status": "success",
                   "at": liveness.iso(datetime.now(timezone.utc)),
                   "run": os.environ.get("GITHUB_RUN_ID")}
        text = json.dumps(payload, indent=2, sort_keys=True)
        print(text)
        if args.output:
            Path(args.output).write_text(text + "\n", encoding="utf-8")
        return 0
    if args.mode == "recover" and args.input:
        raise ValueError("Recovery requires live observations")
    if args.mode == "alert-plan":
        if not args.input:
            raise ValueError("Alert planning requires a captured report")
        plan = alert_plan(json.loads(Path(args.input).read_text(encoding="utf-8")),
                          args.existing or None)
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0
    if args.mode == "aggregate":
        if not args.registry:
            raise ValueError("Aggregate requires a registry")
        aggregate = aggregate_reports(load_registry(
            json.loads(Path(args.registry).read_text(encoding="utf-8")), args.registry_root))
        text = json.dumps(aggregate, indent=2, sort_keys=True)
        print(text)
        if args.output:
            Path(args.output).write_text(text + "\n", encoding="utf-8")
        if args.markdown:
            Path(args.markdown).write_text(render_aggregate_markdown(aggregate), encoding="utf-8")
        return 0
    if args.mode == "self-check" and not args.input:
        observation = {"repository": os.environ.get("GITHUB_REPOSITORY"),
                       "now": liveness.iso(datetime.now(timezone.utc)),
                       "heartbeat": collect_heartbeat()}
    elif args.input:
        observation = json.loads(Path(args.input).read_text(encoding="utf-8"))
        if not observation.get("now"):
            raise ValueError("Replayed observation must include now")
    else:
        observation = collect(args.limit)
    mode = ("recover" if args.mode == "recover" and args.confirm
            else "recover-plan" if args.mode in ("recover-plan", "recover") else "audit")
    report = liveness.audit(observation, thresholds, mode=mode)
    if args.mode in ("recover-plan", "recover"):
        report["recovery_plan"] = recovery_plan(report)
    backlog_workflow = ""
    if args.mode == "recover" and args.confirm \
            and os.environ.get("WATCHDOG_WORKFLOW") != "central-ai-reconciliation.yml":
        backlog_workflow = admission_task_workflow(
            args.dispatch_workflow, args.driver_routes)
    if args.mode == "recover" and args.confirm:
        if not 0 < args.max_writes <= 10:
            raise ValueError("max-writes must be between 1 and 10")
        report["recovery_result"] = recover_live(
            report, args.dispatch_workflow, args.max_writes,
            defer_issues=bool(backlog_workflow))
        # Recovery is not opt-in (#496): a confirmed recovery pass always runs
        # the bounded driver, sharing the one write budget.
        budget, acted = driver_budget(report["recovery_result"], args.max_writes)
        report["driver_result"] = drive_live(
            observation, driver_routes(args.driver_routes),
            min(budget, DRIVER_MAX_ACTIONS), exclude=acted)
        # Backlog admission is the issue-intake owner for this repository: a
        # merge that freed a slot is backfilled on this wake-up instead of
        # waiting for a new issue event. It shares the one recovery-pass write
        # budget with obligation, heartbeat and driver recovery (documented as
        # covering the whole pass), so it only gets what they left.
        if backlog_workflow:
            driver_writes = sum(int(row.get("writes", 0))
                                for row in report["driver_result"])
            report["backlog_admission"] = backlog_admission(
                os.environ.get("GITHUB_REPOSITORY", ""), backlog_workflow,
                owner=(os.environ.get("OWNER")
                       or os.environ.get("AUTHORISED_USER") or "r0w4n"),
                thresholds=thresholds,
                max_writes=max(budget - driver_writes, 0))
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    if args.markdown:
        markdown = liveness.render_markdown(report)
        heartbeat_rows = [row for row in report.get("recovery_result") or []
                          if isinstance(row, dict) and "component" in row]
        if heartbeat_rows:
            markdown += heartbeat_recovery.render_markdown(heartbeat_rows)
        if report.get("driver_result") is not None:
            markdown += render_driver_markdown(report["driver_result"])
        if report.get("backlog_admission") is not None:
            markdown += render_backlog_markdown(report["backlog_admission"])
        Path(args.markdown).write_text(markdown, encoding="utf-8")
    if args.mode == "recover" and args.confirm:
        failures = recovery_failures(report)
        if failures:
            # The evidence above is already written; make the incomplete pass
            # visible instead of ending with a successful conclusion.
            print("Delivery recovery was incomplete: " + ", ".join(
                f"#{number} {reason}" for number, reason in failures),
                file=sys.stderr)
            return 1
    if args.mode == "self-check":
        states = {name: beat["state"] for name, beat in report["heartbeat"].items()}
        if "missed" in states.values():
            print("Heartbeat missed: " + json.dumps(states), file=sys.stderr)
            return 1
        if "unknown" in states.values() and not args.allow_unknown:
            print("Heartbeat unknown (not evidence of health): " + json.dumps(states), file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, json.JSONDecodeError) as exc:
        print("Delivery watchdog failed:", review.diagnostic(exc), file=sys.stderr)
        sys.exit(1)
