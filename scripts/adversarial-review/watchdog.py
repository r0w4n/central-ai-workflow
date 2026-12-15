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
from datetime import datetime, timezone
from pathlib import Path

import liveness
import review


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


def read_heartbeat(api, endpoint):
    """One bounded read per heartbeat.

    Pagination must never be used with a small page size here: a busy workflow
    would make ``--paginate`` walk hundreds of pages and time out, which is an
    unknown observation, not evidence that the heartbeat is missing.
    """
    heartbeat = {}
    for name, key, workflow in (
            ("watchdog", "watchdog_last_success", os.environ.get("WATCHDOG_WORKFLOW", "delivery-watchdog.yml")),
            ("reconciler", "reconciler_last_success", os.environ.get("RECONCILER_WORKFLOW", "reconcile-review.yml"))):
        try:
            page = api(f"{endpoint}/actions/workflows/{workflow}/runs?status=success&per_page=1")
            runs = page.get("workflow_runs") or []
            heartbeat[key] = runs[0].get("updated_at") if runs else None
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
    recent_runs = []
    try:
        run_page = api(f"{endpoint}/actions/runs?per_page=100")
        recent_runs = [row for row in run_page.get("workflow_runs") or []
                       if isinstance(row, dict)]
        if (run_page.get("total_count") or 0) > len(recent_runs):
            unknowns.append("workflow run index truncated to the latest 100")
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
        if len(linked) > 20:
            unknowns.append(f"linked run evidence truncated for PR #{number}")
        for run_id in sorted(linked, key=int)[-20:]:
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
        for run_row in newest[:10]:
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
        if len(row["runs"]) > 10:
            unknowns.append(f"job detail truncated for PR #{number}")
        try:
            row["reviews"] = flatten_pages(pages(
                f"{endpoint}/pulls/{number}/reviews?per_page=100"))
        except (ValueError, OSError, review.subprocess.SubprocessError):
            unknowns.append(f"reviews unavailable for PR #{number}")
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
    issues = []
    try:
        issues = [issue for issue in flatten_pages(pages(
            f"{endpoint}/issues?labels=ai-task&state=open&per_page=100"))
            if not issue.get("pull_request")]
    except (ValueError, OSError, review.subprocess.SubprocessError):
        unknowns.append("ai-task issue discovery unavailable")
    heartbeat = read_heartbeat(api, endpoint)
    return {"repository": repository, "owner": owner, "automation_author": automation,
            "approved_base": base, "base_tip": base_tip, "required_checks": required,
            "now": liveness.iso(now), "pull_requests": observed, "issues": issues,
            "heartbeat": heartbeat, "unknowns": unknowns}


WRITE_CAP = 3
# A dispatch is an at-most-once request, not a verified recovery. Durable
# intent comments bound retries across restarts and ambiguous API responses.
MAX_DISPATCH_ATTEMPTS = 3
DISPATCH_GRACE_SECONDS = 15 * 60


def dispatch_records(comments, obligation, workflow):
    """Trusted durable dispatch intents for one obligation and workflow."""
    rows = []
    for comment in comments or []:
        match = liveness.DISPATCH.fullmatch(liveness.marker(comment))
        if match and match[1] == obligation and match[2] == workflow:
            rows.append({"attempt": int(match[3]), "comment": comment})
    return sorted(rows, key=lambda row: row["comment"].get("id") or 0)


def seconds_since(now, stamp):
    return max(0, int((now - stamp).total_seconds())) if stamp else 0


def dispatch_body(row, workflow, attempt):
    obligation = row["obligation"]
    if "-->" in obligation or "\n" in obligation:
        raise ValueError("Obligation id cannot be encoded in a durable marker")
    return "\n".join([
        f"<!-- central-ai-obligation-dispatch obligation={obligation} "
        f"workflow={workflow} attempt={attempt} -->",
        "### AI recovery dispatch requested",
        "",
        f"- Obligation: `{obligation}`",
        f"- Workflow: `{workflow}`",
        f"- Attempt: {attempt} of {MAX_DISPATCH_ATTEMPTS}",
        "",
        "This records dispatch intent before the request. It is not proof that "
        "the obligation recovered; the next audit verifies the outcome.",
    ])


def dispatch_exhausted_body(row, workflow):
    """Terminal durable record for a dispatch that spent its bounded attempts."""
    obligation = row["obligation"]
    if "-->" in obligation or "\n" in obligation:
        raise ValueError("Obligation id cannot be encoded in a durable marker")
    lines = [f"<!-- central-ai-obligation-outcome obligation={obligation} state=escalated -->",
             "### AI delivery obligation: recovery dispatch exhausted", "",
             f"Recovery dispatch for `{workflow}` reached the durable attempt "
             f"bound ({MAX_DISPATCH_ATTEMPTS}) without a verified resolution.",
             f"- Obligation: `{obligation}`",
             f"- Owner: {row['owner']}",
             f"- State observed: {row['state']}", "",
             "Owner: inspect the obligation evidence and decide whether to resume "
             "manually. Automatic retries have stopped."]
    links = [link for link in row.get("evidence") or [] if str(link).startswith("https://")]
    if links:
        lines += ["", "Evidence:"] + [f"- {link}" for link in links[:5]]
    return "\n".join(lines)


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


# Explicit per-kind routing. Each safely recoverable kind names the existing
# authorised mechanism; kinds without one escalate with their blocker instead
# of inventing a new controller. A caller must configure the matching workflow
# before a dispatch is attempted (see ``recover_live``).
RECOVERY_ROUTES = {
    "command": {"eligible": "reconcile-existing-recovery",
                "ineligible": "acknowledge-terminal-outcome"},
    "pr": {"eligible": "reconcile-existing-recovery", "ineligible": "escalate"},
    "ci": {"eligible": "ci-remediation", "ineligible": "escalate"},
    "sync": {"eligible": "sync-existing-recovery", "ineligible": "escalate"},
    "issue": {"eligible": "escalate-issue-admission", "ineligible": "escalate"},
}
# Actions that may request an already-authorised workflow instead of only
# writing an outcome. Everything else is a durable outcome or escalation.
DISPATCH_ACTIONS = frozenset(("reconcile-existing-recovery", "ci-remediation",
                             "sync-existing-recovery"))


def route_action(row):
    routes = RECOVERY_ROUTES.get(row["kind"])
    if not routes:
        return "escalate"
    return routes["eligible" if row.get("eligible") else "ineligible"]


def recovery_plan(report):
    """Bounded, idempotent actions for the authorised recovery pass."""
    plan = []
    for row in report["obligations"]:
        if row["state"] not in liveness.ACTIONABLE:
            continue
        action = route_action(row)
        plan.append({"obligation": row["id"], "action": action, "kind": row["kind"],
                     "repository": row["repository"], "number": row["number"],
                     "owner": row["owner"], "state": row["state"],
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
    """
    max_actions = min(max_actions, 10)
    done = []
    for row in plan:
        if len(done) >= max_actions:
            break
        state = ("rejected" if row["action"] == "acknowledge-terminal-outcome"
                 else "escalated")
        intended = None if row["action"] in DISPATCH_ACTIONS else state
        try:
            if existing_outcome(read_comments(row), row["obligation"], intended):
                continue
            outcome = dispatch(row) if row["action"] in DISPATCH_ACTIONS and dispatch else None
            if outcome is None:
                write(row, outcome_body(row, state))
                outcome = f"wrote-{state}"
        except (ValueError, OSError, review.subprocess.SubprocessError) as exc:
            outcome = "failed: " + review.diagnostic(exc)
        done.append({"obligation": row["obligation"], "action": row["action"],
                     "result": outcome})
    return done


def recover_live(report, dispatch_workflow="", max_actions=WRITE_CAP, dispatch_workflows=None):
    """Perform the bounded plan against this repository with trusted credentials.

    ``dispatch_workflows`` maps an obligation kind to an already-authorised
    workflow. ``dispatch_workflow`` remains the default for command/PR review
    work. Every write pass is serialised by the caller's workflow concurrency
    group; the intent check below narrows, but cannot by itself eliminate, the
    window between two concurrent readers.
    """
    repository = os.environ["GITHUB_REPOSITORY"]
    if dispatch_workflows is not None and not isinstance(dispatch_workflows, dict):
        raise ValueError("dispatch-workflows must be a JSON object")
    workflows = dict(dispatch_workflows or {})
    if dispatch_workflow:
        workflows.setdefault("command", dispatch_workflow)
        workflows.setdefault("pr", dispatch_workflow)
    cache = {}

    def read_comments(row, fresh=False):
        if row["repository"] != repository:
            raise ValueError("Recovery target is outside this repository")
        key = (row["repository"], row["number"])
        if fresh or key not in cache:
            cache[key] = liveness.trusted_comments(
                [c for page in review.pages(
                    f"repos/{row['repository']}/issues/{row['number']}/comments?per_page=100")
                 for c in page], row["repository"], row["number"])
        return cache[key]

    def write(row, body):
        if row["repository"] != repository or type(row["number"]) is not int or row["number"] <= 0:
            raise ValueError("Recovery target is outside this repository")
        output = review.gh(f"repos/{row['repository']}/issues/{row['number']}/comments",
                           "-X", "POST", "-f", "body=" + body)
        try:
            return (json.loads(output) or {}).get("id")
        except (TypeError, ValueError):
            return None

    dispatched = set()

    def dispatch(row):
        workflow = workflows.get(row["kind"])
        if not workflow:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow):
            raise ValueError("Invalid dispatch workflow")
        if workflow in dispatched:
            return "deduplicated-this-run"
        if row["repository"] != repository:
            raise ValueError("Recovery target is outside this repository")
        comments = read_comments(row)
        records = dispatch_records(comments, row["obligation"], workflow)
        attempts = max((record["attempt"] for record in records), default=0)
        runs = workflow_runs(review.pages(
            f"repos/{row['repository']}/actions/workflows/{workflow}/runs?per_page=20"))
        if any(run.get("status") in liveness.ACTIVE_RUN for run in runs):
            return "deduplicated-active"
        now = datetime.now(timezone.utc)
        if records:
            latest = liveness.comment_time(records[-1]["comment"])
            delivered = [run for run in runs
                         if latest and (liveness.parse_time(run.get("created_at"))
                                        or liveness.run_time(run) or now) >= latest]
            age = seconds_since(now, latest)
            if delivered:
                # A run exists, so the request was delivered. A completed
                # run that did not resolve the obligation has spent this
                # attempt; a recent one still gets its grace period.
                if age < DISPATCH_GRACE_SECONDS or any(
                        run.get("status") in liveness.ACTIVE_RUN for run in delivered):
                    return "dispatch-observed"
            elif age < DISPATCH_GRACE_SECONDS:
                return "deduplicated-pending"
        if attempts >= MAX_DISPATCH_ATTEMPTS:
            # Stop retrying and leave a durable incident record so the next
            # audit surfaces it instead of the failure disappearing.
            write(row, dispatch_exhausted_body(row, workflow))
            return "dispatch-exhausted"
        # Record intent before the POST: an ambiguous response, a lost run
        # or a restarted runner must not create an unbounded retry loop.
        dispatched.add(workflow)
        attempt = attempts + 1
        intent_id = write(row, dispatch_body(row, workflow, attempt))
        if intent_id is None:
            # The intent exists but its identity is unverified: do not risk a
            # duplicate POST. The grace period bounds the next attempt.
            return "deduplicated-pending"
        # A concurrent writer may have recorded a later intent between our
        # read and write. Only the highest intent may dispatch, so a pair of
        # racing passes cannot both request the same worker.
        after = dispatch_records(read_comments(row, fresh=True),
                                 row["obligation"], workflow)
        if any((record["comment"].get("id") or 0) > intent_id for record in after):
            return "deduplicated-concurrent"
        review.gh(f"repos/{row['repository']}/actions/workflows/{workflow}/dispatches",
                  "-X", "POST", "-f", f"ref={os.environ.get('APPROVED_BASE', 'main')}")
        return f"dispatched-attempt-{attempt}"
    return execute_recovery(recovery_plan(report), read_comments, write, dispatch, max_actions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", default="audit",
                        choices=("audit", "heartbeat", "self-check", "recover-plan",
                                 "recover", "aggregate"))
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
                        help="recover: existing workflow to request for eligible command/PR work")
    parser.add_argument("--dispatch-workflows", default="{}",
                        help="recover: JSON mapping of obligation kind to an authorised workflow")
    parser.add_argument("--registry", help="aggregate: consumer registry JSON file")
    parser.add_argument("--registry-root", default=".",
                        help="aggregate: root for relative report paths")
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
    if args.mode == "recover" and args.confirm:
        if not 0 < args.max_writes <= 10:
            raise ValueError("max-writes must be between 1 and 10")
        report["recovery_result"] = recover_live(
            report, args.dispatch_workflow, args.max_writes,
            json.loads(args.dispatch_workflows))
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(liveness.render_markdown(report), encoding="utf-8")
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
