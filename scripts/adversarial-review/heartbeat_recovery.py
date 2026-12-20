#!/usr/bin/env python3
"""Re-dispatch a consumer scheduler whose heartbeat stopped firing.

GitHub scheduled workflows can silently stop. The delivery watchdog already
observes the watchdog and reconciler heartbeats; this module consumes that
same evidence and, inside the existing confirmed recovery pass, requests the
dead workflow through the GitHub dispatch API. It is not a second controller:
there is no new schedule, no opt-in switch, and the target is the workflow the
caller already registered for heartbeat evidence.

Every step is durable. A trusted marker on the rolling heartbeat alert records
detection, each dispatch attempt and the terminal outcome, so a restarted or
repeated sweep reads the record instead of creating a second worker. Retries are
bounded by an attempt cap and a backoff window; only budget exhaustion or an
authority/permission rejection escalates, and the escalation names the blocker.
When the heartbeat returns, the episode is recorded as recovered; the existing
delivery observer owns closing the rolling alert on a healthy heartbeat.
"""
import base64
import binascii
import json
import os
import re
import time
from datetime import datetime, timezone

import liveness
import review

ALERT_TITLE = "Delivery watchdog heartbeat missed or unknown"
ALERT_TITLE_PREFIX = "Delivery watchdog heartbeat"
ALERT_MARKER = "<!-- central-ai-heartbeat-alert v=1 -->"
COMPONENTS = ("watchdog", "reconciler")
# One episode may request at most this many dispatches before the owner sees a
# terminal escalation. Backoff grows with the attempt so a broken workflow is
# not hammered every sweep.
MAX_ATTEMPTS = 3
RETRY_AFTER_SECONDS = 30 * 60
BACKOFF_SECONDS = (0, 30 * 60, 60 * 60)
VERIFY_ATTEMPTS = 3
VERIFY_DELAY_SECONDS = 5
RUN_PAGE_SIZE = 20
# States that describe a still-open episode. ``recovered`` closes it, so a
# later miss starts a fresh episode with a fresh attempt budget.
OPEN_STATES = frozenset(("requested", "escalated"))
AUTHORITY = re.compile(r"403|401|forbidden|permission|not accessible|"
                       r"resource not accessible|404|422", re.I)
# A dispatch carrying an input the target does not declare is answered with
# 422 "Unexpected inputs". That is a retry without the input, not an authority
# failure: treating it as terminal would strand a scheduler recovery.
UNEXPECTED_INPUT = re.compile(r"unexpected inputs?|inputs? not (?:defined|declared)",
                              re.I)
# The workflow declaration is read from the API; a transient failure must not
# be mistaken for "the target declares no inputs".
SOURCE_ATTEMPTS = 3
# A recovered scheduler must actually apply. The registered heartbeat workflow
# declares the standard dispatch switch (Central's own reconciliation sweep
# defaults it to a report-only run), so recovery requests an applying run.
RECOVERY_INPUTS = {"dry_run": "false"}
WRITE_ERRORS = (ValueError, OSError, review.subprocess.SubprocessError)
READ_ERRORS = (ValueError, KeyError, TypeError, OSError,
               review.subprocess.SubprocessError)


class _BudgetExhausted(Exception):
    """The pass write budget is spent; nothing further is written."""

RECORD = re.compile(
    r"<!-- central-ai-heartbeat-recovery component=([a-z]+) "
    r"workflow=([A-Za-z0-9_.-]+) state=([a-z-]+) at=(\S+) attempt=([0-9]+)"
    r"(?: run=([1-9][0-9]*))?(?: detail=(.*?))? -->")


def record_body(component, workflow, state, at, attempt, run=None, detail=""):
    """Encode one durable heartbeat-recovery record. It carries no authority."""
    if not re.fullmatch(r"[a-z]+", component or ""):
        raise ValueError("Invalid heartbeat component")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.yml", workflow or ""):
        raise ValueError("Invalid heartbeat workflow")
    if state not in OPEN_STATES | {"recovered"}:
        raise ValueError("Invalid heartbeat recovery state")
    text = (f"<!-- central-ai-heartbeat-recovery component={component} "
            f"workflow={workflow} state={state} at={at} attempt={attempt}")
    if run is not None:
        text += f" run={run}"
    if detail:
        text += " detail=" + " ".join(str(detail).split())[:300].replace("-->", "")
    return text + " -->"


def parse_records(comments):
    """Latest trusted record per component from the alert's comment list."""
    records = {}
    for index, comment in enumerate(comments or []):
        match = RECORD.match(liveness.marker(comment))
        if not match:
            continue
        component, workflow, state, at, attempt, run, detail = match.groups()
        stamp = liveness.parse_time(at) or liveness.comment_time(comment)
        key = (stamp or datetime.min.replace(tzinfo=timezone.utc),
               comment.get("id") or index)
        previous = records.get(component)
        if previous is not None and key < previous["_key"]:
            continue
        records[component] = {"component": component, "workflow": workflow,
                              "state": state, "at": at,
                              "attempt": int(attempt),
                              "run": run, "detail": detail or "",
                              "_key": key}
    for row in records.values():
        row.pop("_key", None)
    return records


def dispatch_args(base, inputs=None):
    """workflow_dispatch arguments for a recovery run.

    GitHub rejects a dispatch that carries an input the target workflow does
    not declare, so only positively declared inputs are sent. ``inputs=None``
    keeps the historical full recovery payload for direct callers.
    """
    if inputs is None:
        inputs = RECOVERY_INPUTS
    args = ["-X", "POST", "-f", f"ref={base}"]
    for key, value in sorted(inputs.items()):
        args += ["-f", f"inputs[{key}]={value}"]
    return args


def workflow_source(api, repository, workflow, attempts=SOURCE_ATTEMPTS):
    """The registered workflow's file text, or None when it cannot be read.

    A transient API or contents failure is retried a bounded number of times:
    returning None is the signal that the declaration is genuinely unknown, and
    callers must not treat that as "the target declares no inputs".
    """
    if api is None:
        return None
    attempts = max(int(attempts or 1), 1)
    for attempt in range(attempts):
        try:
            meta = api(f"repos/{repository}/actions/workflows/{workflow}") or {}
            path = meta.get("path") or ""
            if path:
                row = api(f"repos/{repository}/contents/{path}") or {}
                content = row.get("content") or ""
                if content:
                    return base64.b64decode(content).decode("utf-8", "replace")
        except READ_ERRORS + (binascii.Error,):
            pass
        if attempt + 1 < attempts:
            time.sleep(min(2 ** attempt, 5))
    return None


def declared_inputs(source, names):
    """Dispatch inputs the workflow declares under ``workflow_dispatch``.

    This is a narrow textual check of the trigger block, not a YAML parser:
    an input that is not declared in that block is never sent.
    """
    if not source:
        return {}
    lines = source.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)workflow_dispatch\s*:\s*(?:#.*)?$", line)
        if not match:
            continue
        base = len(match.group(1))
        declared = set()
        for following in lines[index + 1:]:
            stripped = following.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(following) - len(following.lstrip())
            if indent <= base:
                break
            key = re.match(r"^([A-Za-z0-9_-]+)\s*:", stripped)
            if key:
                declared.add(key.group(1))
        return {name: value for name, value in names.items() if name in declared}
    return {}


def plan(heartbeat, records, now, workflows=None, max_attempts=MAX_ATTEMPTS,
         retry_after=RETRY_AFTER_SECONDS):
    """Pure decision per heartbeat component from current evidence.

    ``dispatch`` requests the registered workflow, ``escalate`` writes the
    terminal record, ``clear`` records recovery, and ``none`` is an explicit
    no-op with its reason. A healthy or unknown heartbeat never dispatches:
    unknown is missing evidence, not proof that the scheduler died.
    """
    workflows = workflows or {}
    decisions = []
    for component in COMPONENTS:
        beat = (heartbeat or {}).get(component) or {}
        state = beat.get("state") or "unknown"
        record = records.get(component) or {}
        workflow = workflows.get(component) or record.get("workflow") or ""
        row = {"component": component, "workflow": workflow,
               "heartbeat": state, "record": record.get("state") or ""}
        if state == "healthy":
            if record.get("state") in OPEN_STATES:
                decisions.append({**row, "action": "clear",
                                  "result": "heartbeat-recovered"})
            else:
                decisions.append({**row, "action": "none", "result": "healthy"})
            continue
        if state != "missed":
            decisions.append({**row, "action": "none", "result": "unknown"})
            continue
        if not workflow:
            decisions.append({**row, "action": "escalate", "attempt": 0,
                              "result": "escalated-no-workflow",
                              "detail": "no heartbeat workflow is registered"})
            continue
        if record.get("state") == "escalated":
            decisions.append({**row, "action": "none",
                              "result": "deduplicated-escalated"})
            continue
        requested = liveness.parse_time(record.get("at"))
        attempt = int(record.get("attempt") or 0)
        if record.get("state") == "requested" and requested is not None:
            age = liveness.seconds_between(now, requested)
            if attempt >= max_attempts:
                decisions.append({**row, "action": "escalate", "attempt": attempt,
                                  "result": "escalated-budget",
                                  "detail": f"{attempt} of {max_attempts} dispatch "
                                            "attempts produced no heartbeat"})
                continue
            backoff = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
            wait = max(int(retry_after), backoff)
            if age < wait:
                decisions.append({**row, "action": "none",
                                  "result": "deduplicated-backoff",
                                  "attempt": attempt})
                continue
        decisions.append({**row, "action": "dispatch", "attempt": attempt + 1,
                          "result": "planned"})
    return decisions


def workflow_runs(pages):
    rows = []
    for page in pages or []:
        if isinstance(page, dict):
            rows.extend(page.get("workflow_runs") or [])
        elif isinstance(page, list):
            rows.extend(row for row in page if isinstance(row, dict))
    return rows


def find_alert(pages, repository):
    for page in pages(f"repos/{repository}/issues?state=open&per_page=100") or []:
        for item in page or []:
            if not isinstance(item, dict) or item.get("pull_request"):
                continue
            if (item.get("user") or {}).get("login") != "github-actions[bot]":
                # The title is public text; only the automation identity's own
                # issue may carry durable recovery records.
                continue
            if str(item.get("title") or "").startswith(ALERT_TITLE_PREFIX):
                return item
    return None


def alert_comments(pages, repository, number):
    return [comment for page in pages(
        f"repos/{repository}/issues/{number}/comments?per_page=100") or []
            for comment in page or [] if isinstance(comment, dict)]


def recover(report, repository, api, pages, gh, base="main", workflows=None,
            max_attempts=MAX_ATTEMPTS, retry_after=RETRY_AFTER_SECONDS,
            verify_attempts=VERIFY_ATTEMPTS, verify_delay=VERIFY_DELAY_SECONDS,
            max_writes=None, now=None, current_run=None):
    """Execute the bounded heartbeat recovery plan. All I/O is injected.

    Returns one row per component decision, each with the number of GitHub
    writes it performed. ``max_writes`` shares the recovery pass budget across
    alert creation, durable records and dispatch requests; ``None`` keeps the
    historical unbounded behaviour for direct callers. ``api`` reads the
    registered workflow declaration so only supported dispatch inputs are
    sent. ``current_run`` is the recovery pass's own run id (``GITHUB_RUN_ID``
    by default): it is never mistaken for an in-flight dispatched worker.
    """
    now = now or datetime.now(timezone.utc)
    current_run = str(current_run or os.environ.get("GITHUB_RUN_ID") or "")

    def is_current(run):
        return bool(current_run) and str(run.get("id")) == current_run
    heartbeat = report.get("heartbeat") or {}
    # Alert discovery and comment reads are ordinary GitHub reads. A transient
    # or rate-limited failure must not raise out of the recovery pass and lose
    # every later action: without the durable records no dispatch is safe, so
    # report the unreadable alert per component and let the pass continue.
    try:
        alert = find_alert(pages, repository)
        number = alert.get("number") if isinstance(alert, dict) else None
        comments = ([c for c in alert_comments(pages, repository, number)
                     if liveness.trusted(c, repository, number)] if number else [])
    except READ_ERRORS as exc:
        detail = review.diagnostic(exc)
        return [{"component": component,
                 "workflow": (workflows or {}).get(component) or "",
                 "heartbeat": ((heartbeat or {}).get(component) or {}).get("state")
                 or "unknown",
                 "record": "", "action": "none", "result": "alert-unavailable",
                 "detail": detail, "writes": 0}
                for component in COMPONENTS]
    records = parse_records(comments)
    decisions = plan(heartbeat, records, now, workflows, max_attempts, retry_after)
    results = []
    spent = 0

    def charge():
        if max_writes is not None and spent >= max_writes:
            raise _BudgetExhausted()

    def write(body):
        nonlocal spent
        charge()
        gh(f"repos/{repository}/issues/{number}/comments",
           "-X", "POST", "-f", "body=" + body)
        spent += 1

    def ensure_alert():
        nonlocal number, spent
        if number:
            return
        charge()
        raw = gh(f"repos/{repository}/issues", "-X", "POST",
                 "-f", f"title={ALERT_TITLE}",
                 "-f", "body=" + ALERT_MARKER + "\nThe delivery heartbeat "
                 "stopped and recovery is requesting its workflow.")
        spent += 1
        created = json.loads(raw or b"{}")
        number = created.get("number")
        if not number:
            raise ValueError("Heartbeat alert issue was not created")

    def record(result, body):
        """Write one durable record; a failed write is reported, not raised."""
        try:
            write(body)
        except _BudgetExhausted:
            result["result"] += ":unrecorded-budget"
        except WRITE_ERRORS as exc:
            result["result"] += ":unrecorded"
            result["detail"] = review.diagnostic(exc)

    def dispatch(workflow, inputs, may_fallback):
        """POST one workflow dispatch, retrying once without rejected inputs.

        Returns ``(error, posts)``: the blocking exception (or None) and the
        number of successful POSTs. When the declaration could not be read the
        applying payload is sent first; a target that does not declare it
        answers 422 "Unexpected inputs", which is retried as a plain dispatch
        instead of being escalated as an authority failure.
        """
        endpoint = f"repos/{repository}/actions/workflows/{workflow}/dispatches"
        payloads = [inputs]
        if may_fallback and inputs:
            payloads.append({})
        error = None
        for index, payload in enumerate(payloads):
            try:
                gh(endpoint, *dispatch_args(base, payload))
                return None, 1
            except WRITE_ERRORS as exc:
                error = exc
                if (index + 1 < len(payloads)
                        and UNEXPECTED_INPUT.search(str(exc))):
                    continue
                break
        return error, 0

    dispatched = {}
    inputs_by_workflow = {}
    for row in decisions:
        result = dict(row)
        before = spent
        try:
            if row["action"] == "none":
                continue
            try:
                ensure_alert()
            except _BudgetExhausted:
                result["result"] = "budget-exhausted"
                continue
            except WRITE_ERRORS as exc:
                result["result"] = "alert-unavailable"
                result["detail"] = review.diagnostic(exc)
                continue
            if row["action"] == "clear":
                result["result"] = "recovered"
                record(result, record_body(
                    row["component"], row["workflow"], "recovered",
                    liveness.iso(now), row.get("attempt") or 0))
                continue
            if row["action"] == "escalate":
                result["result"] = row.get("result") or "escalated-budget"
                record(result, record_body(
                    row["component"], row["workflow"] or "unknown.yml",
                    "escalated", liveness.iso(now), row.get("attempt") or 0,
                    detail=row.get("detail") or "heartbeat recovery "
                    "budget exhausted"))
                continue
            workflow = row["workflow"]
            if workflow in dispatched:
                result["result"] = "deduplicated-this-run"
                continue
            try:
                runs = workflow_runs(pages(
                    f"repos/{repository}/actions/workflows/{workflow}"
                    f"/runs?per_page={RUN_PAGE_SIZE}"))
            except (ValueError, KeyError, TypeError, OSError,
                    review.subprocess.SubprocessError):
                runs = []
            # The recovery pass runs inside the workflow it may be recovering
            # (Central's reconciliation sweep registers itself as both
            # heartbeat targets). Its own in-progress run is not an in-flight
            # dispatched worker, so it must never make the dispatch unreachable.
            if any(run.get("status") in liveness.ACTIVE_RUN and not is_current(run)
                   for run in runs):
                result["result"] = "deduplicated-active"
                continue
            seen = {str(run.get("id")) for run in runs
                    if run.get("id") is not None and not is_current(run)}
            attempt = int(row.get("attempt") or 1)
            # A dispatch needs room for the durable intent and the request
            # itself; without both, keep the budget for the rest of the pass.
            if max_writes is not None and spent + 2 > max_writes:
                result["result"] = "budget-exhausted"
                continue
            # The durable intent is written before the POST: a lost response
            # must consume the attempt rather than replay it on the next sweep.
            try:
                write(record_body(row["component"], workflow, "requested",
                                  liveness.iso(now), attempt))
            except _BudgetExhausted:
                result["result"] = "budget-exhausted"
                continue
            except WRITE_ERRORS as exc:
                result["result"] = "write-failed"
                result["detail"] = review.diagnostic(exc)
                continue
            dispatched[workflow] = True
            if workflow not in inputs_by_workflow:
                source = workflow_source(api, repository, workflow)
                if source is None:
                    # The declaration is unknown. A plain dispatch would start
                    # the target's report-only default, which still concludes
                    # successfully and would make a silent non-recovery look
                    # healthy. Request the applying run and drop the input only
                    # on an explicit rejection by the target.
                    inputs_by_workflow[workflow] = (dict(RECOVERY_INPUTS), True)
                else:
                    inputs_by_workflow[workflow] = (
                        declared_inputs(source, RECOVERY_INPUTS), False)
            inputs, may_fallback = inputs_by_workflow[workflow]
            error, posts = dispatch(workflow, inputs, may_fallback)
            spent += posts
            if error is not None:
                detail = review.diagnostic(error)
                raw = str(error)
                if AUTHORITY.search(raw):
                    result["result"] = "escalated-permission"
                    result["detail"] = raw or detail
                    record(result, record_body(
                        row["component"], workflow, "escalated",
                        liveness.iso(now), attempt,
                        detail="dispatch rejected: " + (raw or detail)))
                else:
                    # Keep a durable outcome so the alert distinguishes a
                    # failed attempt from one still in flight.
                    result["result"] = "dispatch-failed"
                    result["detail"] = detail
                    record(result, record_body(
                        row["component"], workflow, "requested",
                        liveness.iso(now), attempt,
                        detail="dispatch failed: " + detail))
                continue
            verified = ""
            for poll in range(verify_attempts):
                if poll and verify_delay:
                    time.sleep(verify_delay)
                try:
                    after = workflow_runs(pages(
                        f"repos/{repository}/actions/workflows/{workflow}"
                        f"/runs?per_page={RUN_PAGE_SIZE}"))
                except (ValueError, KeyError, TypeError, OSError,
                        review.subprocess.SubprocessError):
                    break
                fresh = [run for run in after
                         if str(run.get("id")) not in seen and not is_current(run)]
                if fresh:
                    verified = str(fresh[0].get("id"))
                    break
            if verified:
                result["result"] = "dispatched-verified:" + verified
                record(result, record_body(
                    row["component"], workflow, "requested",
                    liveness.iso(now), attempt, run=verified))
            else:
                # The POST succeeded but no run is visible yet. The next sweep
                # decides; this is not a verified recovery.
                result["result"] = "dispatched-unverified"
                record(result, record_body(
                    row["component"], workflow, "requested",
                    liveness.iso(now), attempt,
                    detail="dispatch unverified: no run visible yet"))
        finally:
            result["writes"] = spent - before
            results.append(result)
    # Alert closure stays with the delivery observer, which already closes the
    # rolling alert when the heartbeat is healthy. Recording recovery here ends
    # the episode without creating a second issue-closure authority.
    return results


def target_workflows():
    """Registered heartbeat workflows from the caller's existing inputs."""
    return {"watchdog": os.environ.get("WATCHDOG_WORKFLOW", ""),
            "reconciler": os.environ.get("RECONCILER_WORKFLOW", "")}


def render_markdown(results):
    if not results:
        return ""
    lines = ["", "## Heartbeat recovery", "",
             "| Component | Heartbeat | Action | Result |",
             "| --- | --- | --- | --- |"]
    for row in results:
        lines.append(f"| {row['component']} | {row['heartbeat']} | "
                     f"{row['action']} | {row['result']} |")
    return "\n".join(lines) + "\n"
