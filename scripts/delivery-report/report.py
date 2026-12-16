#!/usr/bin/env python3
"""One deterministic operational delivery-status record per pull request.

The reporter is observational. It never authorises work, dispatches a
workflow, changes a merge decision or invokes a model. It merges bounded
records into a single trusted sticky PR comment and is safe to call from any
trusted workflow stage.

The comment contains a hidden machine-readable state block and a compact
human-readable rendering. Every update re-reads and merges the current state
before writing, so a stale execution cannot replace a newer stage summary and
duplicate events do not create another comment.
"""
import argparse
import base64
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import time
import zlib
from datetime import datetime, timedelta, timezone

STATE_VERSION = 1
MAX_STATE_BYTES = 200_000
_SEQUENCE = itertools.count(1)
COMMENT_MARKER = "<!-- central-ai-delivery-status pr={pr} -->"
STATE_RE = re.compile(r"<!-- central-ai-delivery-state v=1 ([A-Za-z0-9+/=]+) -->")
BRANCH_RE = re.compile(r"ai/issue-[1-9][0-9]*")

STATUSES = ("queued", "waiting", "started", "succeeded", "failed",
            "cancelled", "skipped", "blocked")
STAGES = ("authorisation", "early-pr", "implementation", "artifact-validation",
          "publication", "independent-review", "revision", "ci-remediation",
          "branch-sync", "reconciliation", "handover", "merge")
MAX_RECORDS = 160
MAX_HISTORY = 12
MAX_FAILURES = 6
MAX_REASON = 300
MAX_NEXT = 300
MAX_MODEL = 120


def now_iso(value=None):
    moment = value or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value):
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def clean(value, limit):
    text = " ".join(str(value or "").split())
    return text[:limit]


def safe_text(value, limit):
    """Bounded single-line text that cannot create a GitHub mention."""
    return clean(value, limit).replace("@", "[at]")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def stage(value):
    text = clean(value, 60).lower().replace(" ", "-").replace("_", "-")
    require(text, "stage is required")
    require(text in STAGES, f"unsupported stage '{text}'")
    return text


def status(value):
    text = clean(value, 20).lower()
    require(text in STATUSES, f"invalid status '{text}'")
    return text


def marker(pr):
    return COMMENT_MARKER.format(pr=pr)


def run_key(record):
    return (int(record.get("run_id") or 0), int(record.get("attempt") or 0))


def record_key(record):
    return (record["stage"], int(record.get("run_id") or 0),
            int(record.get("attempt") or 0), record.get("job") or "")


def record_authority(record):
    """How strongly a record may represent its stage for the same run."""
    status_value = record.get("status")
    if record.get("source") == "explicit":
        if status_value in ("blocked", "succeeded", "failed", "cancelled", "skipped", "waiting"):
            return 6
        return 3
    if status_value in ("succeeded", "failed", "cancelled", "skipped"):
        return 5
    if status_value == "started":
        return 3
    return 1


def record_priority(record):
    return (run_key(record), record_authority(record),
            int(record.get("sequence") or 0), record.get("updated_at") or "")


def merge_record(records, incoming):
    """Merge one record without letting an older execution replace a newer one."""
    key = record_key(incoming)
    kept = []
    replaced = False
    for existing in records:
        if record_key(existing) != key:
            kept.append(existing)
            continue
        # A same-run observation cannot erase an explicit blocker. Only a
        # newer explicit outcome can resolve or replace that decision.
        if (not existing.get("job") and existing.get("source") == "explicit"
                and existing.get("status") == "blocked"
                and not (incoming.get("source") == "explicit"
                         and incoming.get("status") in ("blocked", "succeeded"))):
            kept.append(existing)
        elif (not existing.get("job") and existing.get("source") == "explicit"
                and existing.get("status") == "succeeded"
                and incoming.get("status") in ("queued", "waiting", "started", "skipped")):
            kept.append(existing)
        elif record_priority(incoming) >= record_priority(existing):
            kept.append(incoming)
        else:
            kept.append(existing)
        replaced = True
    if not replaced:
        kept.append(incoming)
    return kept


def latest_per_stage(records):
    summaries, terminal_jobs = {}, {}
    for record in records:
        if record.get("job"):
            # A failed/cancelled job is terminal evidence for its run. Keep it
            # available in case the run-level summary is still nonterminal.
            if (record.get("status") in ("failed", "cancelled")
                    and record_authority(record) >= 5):
                current = terminal_jobs.get(record["stage"])
                if current is None or record_priority(record) > record_priority(current):
                    terminal_jobs[record["stage"]] = record
            continue
        current = summaries.get(record["stage"])
        if current is None or record_priority(record) > record_priority(current):
            summaries[record["stage"]] = record
    for stage_name, job in terminal_jobs.items():
        summary = summaries.get(stage_name)
        # Only settle a nonterminal summary of the SAME execution. A newer
        # retry keeps precedence, and an explicit success is never replaced.
        if (summary is not None and run_key(job) == run_key(summary)
                and summary.get("status") in ("queued", "waiting", "started")):
            summaries[stage_name] = job
    return summaries


def explicit_outcomes(records):
    """Keep the last explicit blocking decision or success for each stage.

    A retry starting or a workflow merely concluding successfully is not
    evidence that a previous explicit blocker has been resolved.
    """
    outcomes = {}
    for row in records:
        if row.get("job") or row.get("source") != "explicit":
            continue
        if row.get("status") not in ("blocked", "succeeded"):
            continue
        previous = outcomes.get(row["stage"])
        if previous is None or record_priority(row) > record_priority(previous):
            outcomes[row["stage"]] = row
    return outcomes


def unresolved_blockers(records):
    return [row for row in explicit_outcomes(records).values()
            if row["status"] == "blocked"]


def is_stale(records, incoming):
    """True when this execution is older than the stage's current execution."""
    latest = latest_per_stage(records).get(incoming["stage"])
    if latest is None:
        return False
    if run_key(incoming) != run_key(latest):
        return run_key(incoming) < run_key(latest)
    return False


def prune(records):
    ordered = sorted(records, key=record_priority, reverse=True)
    # Keep every current stage summary first, then the newest detail records.
    summaries = sorted(latest_per_stage(records).values(), key=record_priority, reverse=True)
    keep = []
    keys = set()
    # Preserve explicit resolutions as well as blockers, so pruning cannot
    # resurrect a resolved historical blocker.
    anchors = list(explicit_outcomes(records).values())
    for record in summaries + anchors + ordered:
        if len(keep) >= MAX_RECORDS:
            break
        key = record_key(record)
        if key in keys:
            continue
        keep.append(record)
        keys.add(key)
    return sorted(keep, key=lambda r: (run_key(r), r.get("job") or "", r["stage"]))


def bounded_state(state, limit=50_000):
    """Drop detail records until the encoded state safely fits one comment."""
    records = prune(state.get("records", []))
    state = {**state, "records": records}
    while len(encode_state(state)) > limit and len(records) > 12:
        summaries = {record_key(r) for r in latest_per_stage(records).values()}
        summaries.update(record_key(r) for r in explicit_outcomes(records).values())
        droppable = [r for r in records if record_key(r) not in summaries]
        if not droppable:
            break
        remove = min(droppable, key=record_priority)
        records = [r for r in records if r is not remove]
        state["records"] = records
    return state


def empty_state(pr):
    return {"v": STATE_VERSION, "pr": int(pr), "records": []}


def parse_state(body, pr):
    match = STATE_RE.search(body or "")
    if not match:
        return None
    try:
        compressed = base64.b64decode(match[1], validate=True)
        inflater = zlib.decompressobj()
        raw = inflater.decompress(compressed, MAX_STATE_BYTES + 1)
        if len(raw) > MAX_STATE_BYTES or not inflater.eof or inflater.unused_data:
            return None
        state = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, zlib.error):
        return None
    if not isinstance(state, dict) or state.get("v") != STATE_VERSION or state.get("pr") != int(pr):
        return None
    if not isinstance(state.get("records"), list):
        return None
    rows = []
    for row in state["records"]:
        if not isinstance(row, dict):
            continue
        if not isinstance(row.get("stage"), str) or not isinstance(row.get("status"), str):
            continue
        if row["status"] not in STATUSES:
            continue
        if re.fullmatch(r"[a-z][a-z0-9-]{0,59}", row["stage"]) is None:
            continue
        try:
            row["run_id"] = int(row.get("run_id") or 0)
            row["attempt"] = int(row.get("attempt") or 0)
        except (TypeError, ValueError):
            continue
        if not isinstance(row.get("job"), str):
            row["job"] = ""
        rows.append(row)
    state["records"] = rows
    return state


def encode_state(state):
    payload = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    return base64.b64encode(zlib.compress(payload, 9)).decode()


def duration_text(seconds):
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def duration_seconds(started, completed):
    first, last = parse_iso(started), parse_iso(completed)
    if first is None or last is None:
        return None
    return max(0, int((last - first).total_seconds()))


ICONS = {"queued": "⏳", "waiting": "⏸", "started": "▶", "succeeded": "✅",
         "failed": "❌", "cancelled": "⛔", "skipped": "⏭", "blocked": "🚫"}


def link(label, url):
    if isinstance(url, str) and url.startswith(("https://github.com/", "https://api.github.com/")):
        return f"[{label}]({url})"
    return ""


def current_records(records):
    """Records belonging to the latest execution of each stage."""
    latest = latest_per_stage(records)
    keys = {(record["stage"], run_key(record)) for record in latest.values()}
    return [record for record in records if (record["stage"], run_key(record)) in keys]



# Current snapshot evidence is advisory, not a new merge gate.
SNAPSHOT_SHA = re.compile(r"[0-9a-f]{40}")
CHECK_STATES = ("failed", "action_required", "cancelled", "skipped", "unknown",
                "running", "queued", "passed", "missing")


def identity(p):
    return {"head": p["head"]["sha"], "base": p["base"]["sha"],
            "base_ref": p["base"]["ref"]}


def pr_state(p):
    return "merged" if p.get("merged") else "open" if p.get("state") == "open" else "closed"


def valid_snapshot(value):
    return (isinstance(value, dict)
            and all(isinstance(value.get(k), str) and SNAPSHOT_SHA.fullmatch(value[k])
                    for k in ("head", "base"))
            and isinstance(value.get("base_ref"), str)
            and value.get("pr_state") in ("open", "closed", "merged")
            and isinstance(value.get("checks"), list) and len(value["checks"]) <= 50
            and all(isinstance(row, dict) and isinstance(row.get("name"), str)
                    and row.get("status") in CHECK_STATES
                    and isinstance(row.get("url"), str) for row in value["checks"])
            and all(isinstance(value.get(k), str) for k in
                    ("ci", "review", "review_reason", "eligibility",
                     "eligibility_reason", "hold", "recovery", "observed_at"))
            and isinstance(value.get("implementation_pending"), bool))


def same_identity(snapshot, p):
    return valid_snapshot(snapshot) and all(
        snapshot[k] == v for k, v in identity(p).items())


def initial_snapshot(p):
    return {**identity(p), "pr_state": pr_state(p), "checks": [], "ci": "unknown",
            "review": "unknown", "review_reason": "Awaiting reconciliation",
            "eligibility": "unknown", "eligibility_reason": "Awaiting reconciliation",
            "hold": "", "recovery": "", "observed_at": "",
            "implementation_pending": "<!-- central-ai-implementation-pending -->" in (p.get("body") or "")}


def required_check_rows(required, rows, sha, repo):
    """Match the same exact names/head and all-green rule as review.py."""
    require(isinstance(required, list) and 0 < len(required) <= 50
            and all(isinstance(n, str) and n.strip() for n in required)
            and len(set(required)) == len(required), "Invalid required check configuration")
    result = []
    url_pattern = re.compile(r"https://github\.com/" + re.escape(repo)
                             + r"/(?:actions/runs/[0-9]+(?:/job/[0-9]+)?|runs/[0-9]+)")
    for name in required:
        matched = [r for r in rows if r.get("head_sha") == sha and r.get("name") == name]
        states = []
        for row in matched:
            if row.get("status") == "in_progress":
                states.append("running")
            elif row.get("status") in ("queued", "requested", "waiting", "pending"):
                states.append("queued")
            elif row.get("status") == "completed":
                states.append({"success": "passed", "failure": "failed", "timed_out": "failed",
                               "cancelled": "cancelled", "skipped": "skipped",
                               "action_required": "action_required"}.get(row.get("conclusion"), "unknown"))
            else:
                states.append("unknown")
        # Duplicate check names must all be successful to report a pass.
        state = next((s for s in CHECK_STATES if s in states), "missing")
        url = next((r["details_url"] for r in matched
                    if isinstance(r.get("details_url"), str)
                    and url_pattern.fullmatch(r["details_url"])), "")
        result.append({"name": clean(name, 120), "status": state, "url": url})
    return result


def ci_summary(checks):
    states = {r["status"] for r in checks}
    if not states:
        return "unknown"
    if states == {"passed"}:
        return "passed"
    if states & {"failed", "cancelled", "action_required"}:
        return "not-passed"
    if "running" in states:
        return "running"
    if "queued" in states:
        return "queued"
    return "waiting"


def build_snapshot(p, required, rows, repo, engineering, delivery, hold="", recovery=""):
    checks = required_check_rows(required, rows, p["head"]["sha"], repo)
    return {**initial_snapshot(p), "checks": checks, "ci": ci_summary(checks),
            "review": engineering[0], "review_reason": clean(engineering[1], MAX_REASON),
            "eligibility": delivery[0], "eligibility_reason": clean(delivery[1], MAX_REASON),
            "hold": clean(hold, MAX_REASON), "recovery": clean(recovery, MAX_REASON),
            "observed_at": now_iso()}


def snapshot_text(value):
    # Metadata is text, not trusted Markdown.
    return (safe_text(value, MAX_REASON).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace("|", "&#124;").replace("[", "&#91;")
            .replace("]", "&#93;").replace(chr(96), "&#96;").replace("*", "&#42;"))


def lifecycle_lines(snapshot, blockers):
    if not valid_snapshot(snapshot):
        return []
    ci, engineering, eligibility = (snapshot[k] for k in ("ci", "review", "eligibility"))
    if snapshot["pr_state"] == "merged":
        state, nxt = "Merged", "Delivery complete."
    elif snapshot["pr_state"] == "closed":
        state, nxt = "Closed", "No automatic delivery while the pull request is closed."
    elif snapshot["hold"]:
        state, nxt = "Held", snapshot["hold"]
    elif blockers:
        state, nxt = "Blocked (last recorded Central blocker)", "Inspect the unresolved blocker below."
    elif snapshot["recovery"]:
        state, nxt = "Recovery recorded", snapshot["recovery"]
    elif snapshot["implementation_pending"]:
        state, nxt = "Waiting for implementation", "Await publication before consumer CI and review."
    elif ci == "not-passed":
        state, nxt = "CI has not passed", "Await recovery or escalation; inspect non-passing checks."
    elif ci in ("running", "queued"):
        state, nxt = ("Running" if ci == "running" else "Queued"), "Await required consumer CI."
    elif ci != "passed":
        state, nxt = "Waiting for CI evidence", "Await the next reconciliation of this snapshot."
    elif engineering != "success":
        state, nxt = "Waiting for independent review", snapshot["review_reason"]
        if engineering in ("failure", "error"):
            state = "Review has not passed"
    elif eligibility != "success":
        state, nxt = "Waiting for merge eligibility", snapshot["eligibility_reason"]
        if eligibility in ("failure", "error"):
            state = "Merge policy has not passed"
    else:
        state, nxt = "AI gates passed", "Await native GitHub merge requirements and delivery."
    lines = [f"**Lifecycle:** {state}", f"**Next:** {snapshot_text(nxt)}",
             f"**Snapshot:** HEAD {snapshot['head'][:12]} · base {snapshot['base'][:12]}",
             "**CI / review evidence observed:** " + (snapshot["observed_at"] or "not yet reconciled"),
             "", "| Current-snapshot gate | Status | Evidence |", "| --- | --- | --- |"]
    for row in snapshot["checks"]:
        lines.append(f"| {snapshot_text(row['name'])} | {row['status']} | "
                     + (link("check", row["url"]) or "—") + " |")
    if not snapshot["checks"]:
        lines.append("| Required consumer CI | awaiting evidence | — |")
    for label, value, reason in (("Independent review", engineering, snapshot["review_reason"]),
                                 ("AI merge eligibility", eligibility, snapshot["eligibility_reason"])):
        display = "waiting for CI" if label == "Independent review" and value == "pending" and ci != "passed" else value
        lines.append(f"| {label} | {snapshot_text(display)} | {snapshot_text(reason)} |")
    lines += ["", "Native GitHub merge requirements are separate. Central execution history follows.", ""]
    return lines


def refresh_lifecycle(p, required, rows, repo, engineering, delivery, hold="", recovery=""):
    snapshot = build_snapshot(p, required, rows, repo, engineering, delivery, hold, recovery)
    args = argparse.Namespace(repo=repo, pr=p["number"], workflow_url="")
    return commit_records(args, [], snapshot=snapshot)


def render(state, workflow_url=""):
    records = state.get("records", [])
    latest = latest_per_stage(records)
    summaries = sorted(latest.values(), key=lambda r: record_priority(r), reverse=True)
    blockers = sorted(unresolved_blockers(records), key=record_priority, reverse=True)
    failures = [row for row in summaries if row["status"] in ("blocked", "failed", "cancelled")]
    latest_activity = summaries[0] if summaries else None
    current = (blockers or failures or summaries or [None])[0]
    active_source = current_records(records)
    updated = max((r.get("updated_at") or "" for r in records), default="")
    lines = [marker(state["pr"]), "### Central AI delivery status", ""]
    snapshot = state.get("snapshot")
    has_snapshot = valid_snapshot(snapshot)
    lines.extend(lifecycle_lines(snapshot, blockers))
    current_label = "Last reported Central stage" if has_snapshot else "Current"
    if current:
        bits = [f"**{current_label}:** {current['stage']} · {current.get('status')}"]
        if int(current.get("attempt") or 0) > 1:
            bits.append(f"· attempt {current['attempt']}")
        if current.get("round") and current["round"] not in ("", "0"):
            bits.append(f"· round {current['round']}")
        if current.get("updated_at"):
            bits.append(f"· {current['updated_at']}")
        evidence = link("run", current.get("run_url")) or ""
        job = link("job", current.get("job_url"))
        if evidence:
            bits.append("· " + evidence)
        if job:
            bits.append("· " + job)
        lines.append(" ".join(bits))
        if latest_activity is not None and record_key(latest_activity) != record_key(current):
            activity = (f"**Latest activity:** {latest_activity['stage']} · "
                        f"{latest_activity['status']}")
            evidence = link("run", latest_activity.get("run_url"))
            lines.append(activity + (f" · {evidence}" if evidence else ""))
        if blockers:
            lines.append("An explicit blocker remains unresolved until the affected stage reports success.")
    else:
        lines.append(f"**{current_label}:** no reported execution yet")
    active = [r for r in active_source if r.get("job") and r.get("status") in ("started", "queued", "waiting")]
    active = sorted(active, key=record_priority, reverse=True)[:6]
    if active:
        lines.append("**Active:** " + ", ".join(
            f"`{r.get('job')}` ({r.get('status')})" for r in active))
    lines.append(f"**Updated:** {updated or (snapshot.get('observed_at') or 'not yet observed' if has_snapshot else now_iso())}")
    lines.append("")
    lines.append("| Stage | Status | Latest | Duration | Model | Evidence |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for record in summaries[:12]:
        stamp = record.get("completed_at") or record.get("started_at") or record.get("updated_at") or ""
        evidence = " ".join(x for x in (link("run", record.get("run_url")),
                                        link("job", record.get("job_url"))) if x) or "—"
        model = f"`{record['model']}#{record.get('effort') or 'high'}`" if record.get("model") else "—"
        durations = [r.get("duration") for r in records
                     if r.get("stage") == record["stage"] and run_key(r) == run_key(record)
                     and r.get("duration") is not None]
        duration = record.get("duration")
        if duration is None and durations:
            duration = max(durations)
        label = record["stage"]
        if int(record.get("attempt") or 0) > 1:
            label += f" · a{record['attempt']}"
        if record.get("round") and record["round"] not in ("", "0"):
            label += f" · r{record['round']}"
        lines.append(f"| {label} | {ICONS.get(record.get('status'), '')} "
                     f"{record.get('status')} | {stamp} | "
                     f"{duration_text(duration) or '—'} | {model} | {evidence} |")
    # Show unresolved explicit blockers first, including those from an older
    # attempt of a stage currently retrying. Keep other failures as detail.
    failure_rows = sorted(
        [r for r in active_source if r.get("status") in ("failed", "blocked", "cancelled")],
        key=record_priority, reverse=True)
    failures = []
    seen = set()
    for row in blockers + failure_rows:
        key = record_key(row)
        if key not in seen:
            failures.append(row)
            seen.add(key)
    failures = failures[:MAX_FAILURES]
    if failures:
        lines += ["", "**Failures, retries and blockers**"]
        for record in failures:
            reason = safe_text(record.get("reason"), MAX_REASON)
            nxt = safe_text(record.get("next"), MAX_NEXT)
            detail = f"- `{record['stage']}` {record.get('status')}"
            if record in blockers:
                detail += " (unresolved)"
            if reason:
                detail += f": {reason}"
            if nxt:
                detail += f" Next: {nxt}"
            evidence = link("run", record.get("run_url"))
            job_evidence = link("job", record.get("job_url"))
            if evidence or job_evidence:
                detail += " · " + " ".join(x for x in (evidence, job_evidence) if x)
            lines.append(detail)
    waiting = [r for r in active_source if r.get("status") in ("waiting", "queued")]
    waiting = sorted(waiting, key=record_priority, reverse=True)[:MAX_FAILURES]
    if waiting:
        lines += ["", "**Waiting**"]
        for record in waiting:
            lines.append(f"- `{record['stage']}` {record.get('status')}"
                         + (f": {safe_text(record.get('reason'), MAX_REASON)}" if record.get("reason") else ""))
    history = sorted(records, key=record_priority, reverse=True)[:MAX_HISTORY]
    if history:
        lines += ["", "<details><summary>Recent executions</summary>", ""]
        for record in history:
            stamp = record.get("updated_at") or record.get("started_at") or ""
            extra = f" · {record['job']}" if record.get("job") else ""
            lines.append(f"- {stamp} · `{record['stage']}`{extra} · {record.get('status')}"
                         + (f" · {safe_text(record.get('reason'), 120)}" if record.get("reason") else ""))
        lines += ["", "</details>"]
    if workflow_url:
        lines += ["", f"Evidence: {workflow_url}"]
    lines += ["", f"<!-- central-ai-delivery-state v=1 {encode_state(state)} -->", ""]
    return "\n".join(lines)


def make_record(args, source, status_value, started_at=None, completed_at=None,
                duration=None, reason=None, next_action=None, job_url="", workflow="",
                job=None):
    run_id = args.run_id or 0
    attempt = args.attempt or 1
    moment = parse_iso(args.now) if args.now else datetime.now(timezone.utc)
    return {
        "stage": stage(args.stage),
        "status": status(status_value),
        "run_id": int(run_id),
        "attempt": int(attempt),
        "workflow": clean(workflow or args.workflow, 120),
        "job": clean(job, 120) if job is not None else clean(args.job, 120),
        "source": source,
        "started_at": started_at,
        "completed_at": completed_at,
        "duration": duration,
        "run_url": args.run_url or "",
        "job_url": job_url or "",
        "model": clean(args.model, MAX_MODEL),
        "effort": clean(args.effort, 20),
        "round": clean(args.round, 20),
        "reason": clean(reason if reason is not None else args.reason, MAX_REASON),
        "next": clean(next_action if next_action is not None else args.next, MAX_NEXT),
        "updated_at": now_iso(moment),
        "sequence": int(moment.timestamp() * 1_000_000) + next(_SEQUENCE),
    }


# --- GitHub access -----------------------------------------------------------

def gh(endpoint, *args):
    result = subprocess.run(["gh", "api", endpoint, *args], text=True,
                            capture_output=True, check=False, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(clean(result.stderr, 500) or f"gh api {endpoint} failed")
    return result.stdout


def api_json(endpoint, *args):
    return json.loads(gh(endpoint, *args))


def api_pages(endpoint):
    pages = json.loads(gh(endpoint, "--paginate", "--slurp"))
    return [row for page in pages for row in page]


def list_comments(repo, pr):
    rows = api_pages(f"repos/{repo}/issues/{pr}/comments?per_page=100")
    return [row for row in rows
            if isinstance(row, dict) and (row.get("user") or {}).get("login") == "github-actions[bot]"
            and (row.get("user") or {}).get("type") == "Bot"
            and (row.get("body") or "").startswith(marker(pr))]


def load_comment(repo, pr):
    rows = list_comments(repo, pr)
    if not rows:
        return None
    rows.sort(key=lambda row: row.get("id") or 0)
    if len(rows) > 1:
        print(f"::warning::Multiple delivery-status comments exist for PR #{pr}; updating the newest.",
              file=sys.stderr)
    return rows[-1]


def write_comment(repo, pr, existing, body):
    if existing is not None:
        comment_id = existing.get("id")
        require(isinstance(comment_id, int) and comment_id > 0, "delivery-status comment ID is invalid")
        gh(f"repos/{repo}/issues/comments/{comment_id}", "-X", "PATCH", "-f", f"body={body}")
        return comment_id
    created = api_json(f"repos/{repo}/issues/{pr}/comments", "-X", "POST", "-f", f"body={body}")
    comment_id = created.get("id") if isinstance(created, dict) else None
    require(isinstance(comment_id, int) and comment_id > 0, "created delivery-status comment ID is invalid")
    return comment_id


def verify_pr(repo, pr, for_start):
    data = api_json(f"repos/{repo}/pulls/{pr}")
    require(isinstance(data, dict) and data.get("number") == int(pr), "pull request does not match")
    head = data.get("head") or {}
    head_repo = (head.get("repo") or {}).get("full_name")
    if for_start:
        require(head_repo == repo, "pull request head is not this repository")
    else:
        require(head_repo in (None, "", repo), "pull request head is another repository")
    require(isinstance(head.get("ref"), str) and BRANCH_RE.fullmatch(head["ref"]),
            "pull request is not an approved AI branch")
    if for_start:
        require(data.get("state") == "open" and not data.get("merged"),
                "pull request is not open for new reporting")
    return data


def commit_records(args, incoming, snapshot=None):
    """Merge records into the sticky comment with bounded concurrent retries."""
    repo = args.repo
    for _ in range(3):
        existing = load_comment(repo, args.pr)
        state = None
        if existing is not None:
            state = parse_state(existing.get("body"), args.pr)
            if state is None:
                print("::warning::Existing delivery-status state is unreadable; rebuilding it.",
                      file=sys.stderr)
        state = state or empty_state(args.pr)
        previous = state.get("snapshot")
        # Publication/sync initialize a pending snapshot even before CI has
        # registered. Every subsequent write invalidates stale HEAD/base evidence.
        initialize = any(r.get("stage") in ("publication", "branch-sync")
                         and r.get("status") == "succeeded" for r in incoming)
        if snapshot is not None or valid_snapshot(previous) or initialize:
            live = verify_pr(repo, args.pr, for_start=False)
            pending = initial_snapshot(live)
            if not same_identity(previous, live):
                state["snapshot"] = pending
            elif (previous["implementation_pending"] != pending["implementation_pending"]
                  and pending["pr_state"] == "open"):
                state["snapshot"] = pending
            else:
                state["snapshot"] = {**previous, "pr_state": pending["pr_state"]}
            if (snapshot is not None and same_identity(snapshot, live)
                    and pending["pr_state"] == "open"
                    and snapshot["implementation_pending"] == pending["implementation_pending"]):
                old = state["snapshot"]
                # Identical evidence does not churn the sticky comment.
                if ({k: v for k, v in snapshot.items() if k != "observed_at"} !=
                        {k: v for k, v in old.items() if k != "observed_at"}):
                    if not old.get("observed_at") or snapshot["observed_at"] >= old["observed_at"]:
                        state["snapshot"] = snapshot
        records = state["records"]
        for record in incoming:
            if not is_stale(records, record):
                records = merge_record(records, record)
        state = bounded_state({**state, "records": records})
        body = render(state, args.workflow_url)
        if existing is not None and (existing.get("body") or "") == body:
            return 0
        if valid_snapshot(state.get("snapshot")):
            live = verify_pr(repo, args.pr, for_start=False)
            if (not same_identity(state["snapshot"], live)
                    or state["snapshot"]["pr_state"] != pr_state(live)):
                continue
        write_comment(repo, args.pr, existing, body)
        # A concurrent writer may have replaced the comment between the read
        # and the write. Verify our bounded records survived; retry if not.
        latest = load_comment(repo, args.pr)
        final = parse_state(latest.get("body"), args.pr) if latest else None
        if valid_snapshot(state.get("snapshot")):
            live = verify_pr(repo, args.pr, for_start=False)
            if (not same_identity(state["snapshot"], live)
                    or state["snapshot"]["pr_state"] != pr_state(live)):
                continue
        if (final is not None and final.get("snapshot") == state.get("snapshot") and all(
                any(record_key(row) == record_key(want) for row in final["records"])
                for want in incoming)):
            return 0
    print("::warning::Delivery-status update could not be confirmed after concurrent retries.",
          file=sys.stderr)
    return 0


def publish(args, record):
    return commit_records(args, [record])


# --- reconcile from authoritative Actions data -------------------------------

JOB_STATUS = {
    "success": "succeeded",
    "failure": "failed",
    "timed_out": "failed",
    "startup_failure": "failed",
    "stale": "cancelled",
    "cancelled": "cancelled",
    "skipped": "skipped",
    "neutral": "skipped",
    "action_required": "waiting",
}


def job_record(args, job, run):
    status_value = job.get("status") or ""
    conclusion = job.get("conclusion") or ""
    if status_value != "completed":
        mapped = "started" if status_value == "in_progress" else "queued"
        completed = None
        duration = None
    else:
        mapped = JOB_STATUS.get(conclusion, "failed")
        completed = job.get("completed_at")
        duration = duration_seconds(job.get("started_at"), completed)
    reason = ""
    if mapped in ("failed", "cancelled", "waiting"):
        reason = f"github job conclusion: {conclusion or status_value}"
    return make_record(
        args, "reconcile", mapped,
        started_at=job.get("started_at"), completed_at=completed, duration=duration,
        reason=reason, next_action=args.next,
        job_url=job.get("html_url") or "", workflow=run.get("name") or args.workflow,
        job=job.get("name") or "")


def reconcile(args):
    repo = args.repo
    verify_pr(repo, args.pr, for_start=False)
    run_id = str(args.run_id or "").strip()
    require(run_id.isdigit() and int(run_id) > 0, "run_id is required for reconciliation")
    run = api_json(f"repos/{repo}/actions/runs/{run_id}")
    require(isinstance(run, dict) and run.get("id") == int(run_id), "workflow run does not match")
    linked = run.get("pull_requests") or []
    if linked:
        require(any(int(row.get("number") or 0) == args.pr for row in linked if isinstance(row, dict)),
                "workflow run is not associated with this pull request")
    jobs = api_pages(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")
    jobs = [row for row in jobs if isinstance(row, dict) and row.get("run_id") == int(run_id)
            and (row.get("run_attempt") is None or int(row.get("run_attempt")) == int(args.attempt))]
    args.workflow = run.get("name") or args.workflow
    status_value = run.get("status") or ""
    conclusion = run.get("conclusion") or ""
    if status_value == "completed":
        mapped = JOB_STATUS.get(conclusion, "failed")
        completed = run.get("updated_at")
    else:
        mapped = "started"
        completed = None
    incoming = [make_record(
        args, "reconcile", mapped,
        started_at=run.get("run_started_at") or run.get("created_at"),
        completed_at=completed,
        duration=duration_seconds(run.get("run_started_at") or run.get("created_at"), completed),
        reason=f"workflow conclusion: {conclusion}" if conclusion else "",
        next_action=args.next, job_url=args.job_url,
        workflow=run.get("name") or args.workflow, job="")]
    incoming.extend(job_record(args, job, run) for job in jobs)
    return commit_records(args, incoming)


# --- Read-only delivery diagnosis -------------------------------------------

DIAG_SCHEMA = 1
MAX_DIAG_BYTES = 512_000
MAX_RETAINED_BYTES = 2_000_000
DEFAULT_RETENTION_DAYS = 30
MAX_DIAG_TRANSITIONS = 80
MAX_DIAG_FAILURES = 20
MAX_DIAG_LINKS = 40
TARGET_RE = re.compile(
    r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(issues|pull)/([1-9][0-9]*)")
EVIDENCE_URL_RE = re.compile(r"https://(?:github\.com|api\.github\.com)/[A-Za-z0-9_.\-/]+")
PRIVATE_PATTERNS = (
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
     "[redacted-token]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[redacted-key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted-key]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [redacted]"),
    (re.compile(r"(?i)\b(token|secret|password|authorization)\s*[:=]\s*\S+"),
     r"\1=[redacted]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
     "[redacted-email]"),
)
KNOWN_CAUSES = ("owner-hold", "human-veto", "checks", "review", "timeout", "cancelled",
                "conflict", "signature", "base", "publication", "validation",
                "permission", "capacity", "queue", "merge")


def redact(value, limit=MAX_REASON):
    """Bounded single-line text with credentials and addresses removed."""
    text = clean(value, max(limit * 4, limit))
    for pattern, replacement in PRIVATE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text.replace("@", "[at]")[:limit]


def safe_evidence_url(value):
    if not isinstance(value, str):
        return ""
    url = value.strip().split("#", 1)[0].split("?", 1)[0]
    return url[:300] if EVIDENCE_URL_RE.fullmatch(url) else ""


def parse_target(value=None, repo=None, kind=None, number=None):
    """Accept an issue/PR URL or an explicit repository and number."""
    if value:
        match = TARGET_RE.fullmatch(clean(value, 300))
        if match:
            return {"repository": match[1],
                    "kind": "issue" if match[2] == "issues" else "pr",
                    "number": int(match[3])}
        raise ValueError("Expected a GitHub issue or pull request URL")
    if (isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
            and kind in ("issue", "pr") and type(number) is int and number > 0):
        return {"repository": repo, "kind": kind, "number": number}
    raise ValueError("Provide an issue/PR URL or --repo with --pr/--issue")


def trusted_comment(comment):
    user = comment.get("user") or {}
    body = comment.get("body")
    return (user.get("login") == "github-actions[bot]" and user.get("type") == "Bot"
            and isinstance(body, str) and body.startswith("<!-- central-ai-"))


def owner_comment(comment):
    user = comment.get("user") or {}
    return (user.get("type") in ("User", "Organization")
            and user.get("login") not in (None, "github-actions[bot]")
            and isinstance(comment.get("body"), str))


def marker_facts(comments):
    """Structured lifecycle facts from trusted markers only; no raw bodies."""
    facts = {"revisions": [], "remediations": [], "merge_declined": [],
             "merge_deferred": [], "reviews": [], "recovery_escalated": 0,
             "chain_status": []}
    seen = set()
    for comment in comments:
        if not trusted_comment(comment):
            continue
        body = comment["body"]
        if body in seen:
            continue
        seen.add(body)
        line = body.partition("\n")[0]
        url = safe_evidence_url(comment.get("html_url"))
        match = re.fullmatch(
            r"<!-- central-ai-revision comment=(\d+) status=([a-z-]+) run=(\d+) -->", line)
        if match:
            facts["revisions"].append({"comment": int(match[1]), "status": match[2],
                                       "run": int(match[3]), "evidence": url})
        match = re.fullmatch(
            r"<!-- central-ai-remediation pr=(\d+) episode=([0-9a-f]{40}) attempt=(\d+) "
            r"max=(\d+) status=([a-z_-]+) run=(\d+).*", line)
        if match:
            facts["remediations"].append({"attempt": int(match[3]), "max": int(match[4]),
                                          "status": match[5], "run": int(match[6]),
                                          "evidence": url})
        match = re.search(r"\breason=([a-z-]+)", line)
        if line.startswith("<!-- central-ai-merge-declined "):
            facts["merge_declined"].append(match[1] if match else "unavailable")
        if line.startswith("<!-- central-ai-merge-deferred "):
            facts["merge_deferred"].append(match[1] if match else "unavailable")
        if re.match(r"<!-- central-ai-chain-status ", line):
            heading = re.search(r"^###\s*(.+)$", body, re.M)
            run_match = re.search(r"\brun=(\d+)", line)
            facts["chain_status"].append({"run": int(run_match[1]) if run_match else None,
                "outcome": redact(heading[1], 160) if heading else "unavailable",
                "evidence": url})
        if line.startswith("<!-- central-ai-chain-recovery-escalated "):
            facts["recovery_escalated"] += 1
        verdict = re.search(r"^### Independent AI review:\s*([^\n]+)", body, re.M)
        if verdict:
            reviewed = re.search(r"^Reviewed commit:\s*`?([0-9a-f]{40})", body, re.M)
            counts = {p: len(re.findall(r"^\s*" + p + r"\b", body, re.M))
                      for p in ("P0", "P1", "P2", "P3")}
            facts["reviews"].append({
                "at": comment.get("created_at"), "outcome": redact(verdict[1].strip(), 80),
                "head": reviewed[1] if reviewed else None,
                "findings": counts, "evidence": url})
    facts["reviews"].sort(key=lambda row: row.get("at") or "")
    return facts


def owner_facts(comments):
    commands = []
    for comment in comments:
        if not owner_comment(comment):
            continue
        body = comment.get("body") or ""
        for command in re.findall(r"(?m)^\s*(/ai\s+[a-z-]+)", body):
            commands.append({"command": redact(command, 40),
                             "evidence": safe_evidence_url(comment.get("html_url"))})
    return {"commands": commands, "holds": sum(
        c["command"] == "/ai no-merge" or c["command"] == "/ai hold" for c in commands)}


def _moment(value=None):
    parsed = parse_iso(value) if isinstance(value, str) else value
    if parsed is None:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _seconds(start, end):
    if start is None or end is None:
        return None
    value = int((end - start).total_seconds())
    return value if value >= 0 else None


def _transition(record):
    return {"at": record.get("updated_at") or None, "stage": record["stage"],
            "status": record["status"], "run": int(record.get("run_id") or 0),
            "attempt": int(record.get("attempt") or 0),
            "workflow": redact(record.get("workflow"), 120),
            "job": redact(record.get("job"), 120),
            "source": record.get("source") or "unavailable",
            "model": redact(record["model"], MAX_MODEL) if record.get("model") else None,
            "duration_seconds": (record.get("duration")
                                 if type(record.get("duration")) is int
                                 and record["duration"] >= 0 else
                                 duration_seconds(record.get("started_at"),
                                                  record.get("completed_at"))),
            "reason": redact(record.get("reason")) if record.get("reason") else None,
            "next": redact(record.get("next")) if record.get("next") else None,
            "evidence": safe_evidence_url(record.get("job_url"))
            or safe_evidence_url(record.get("run_url"))}


def _cause_kind(reason):
    lowered = (reason or "").lower()
    return next((known for known in KNOWN_CAUSES if known in lowered), "other")


def diagnose(repo, pr, state, comments=(), issue=None, now=None):
    """Reconstruct one delivery from existing records, without new authority.

    Missing evidence is null with an ``unavailable`` provenance, never zero or
    success. This function only reads supplied evidence and returns data.
    """
    moment = _moment(now)
    comments = [c for c in comments if isinstance(c, dict)]
    records = [r for r in (state or {}).get("records", []) if isinstance(r, dict)]
    state_available = state is not None
    pr = pr if isinstance(pr, dict) else None
    pr_number = (pr or {}).get("number") or (state or {}).get("pr")
    if state_available and pr_number is not None and state.get("pr") not in (None, pr_number):
        state_available, records = False, []
    unique_map = {}
    for row in records:
        key = record_key(row)
        if key not in unique_map or record_priority(row) > record_priority(unique_map[key]):
            unique_map[key] = row
    unique = list(unique_map.values())
    latest = latest_per_stage(unique)
    stale, fresh = [], []
    for row in unique:
        current = latest.get(row["stage"])
        (stale if current is not None and run_key(row) < run_key(current) else fresh).append(row)
    fresh.sort(key=lambda r: (r.get("updated_at") or "", run_key(r),
                              int(r.get("sequence") or 0)))
    transitions = [_transition(row) for row in fresh]
    truncated_transitions = len(transitions) > MAX_DIAG_TRANSITIONS
    transitions = transitions[-MAX_DIAG_TRANSITIONS:]
    head = ((pr or {}).get("head") or {}).get("sha")
    base = ((pr or {}).get("base") or {}).get("sha")
    branch = ((pr or {}).get("head") or {}).get("ref")
    pr_number = (pr or {}).get("number") or ((state or {}).get("pr") if state_available else None)
    issue_match = re.fullmatch(r"ai/issue-([1-9][0-9]*)", branch or "")
    runs = sorted({(int(r.get("run_id") or 0), int(r.get("attempt") or 0))
                   for r in fresh if int(r.get("run_id") or 0)})
    correlation = {
        "issue": int(issue_match[1]) if issue_match else None,
        "pr": pr_number, "head": head or None, "base": base or None,
        "runs": [{"run": run, "attempt": attempt} for run, attempt in runs],
        "central_revision": None,
        "central_revision_provenance": "unavailable",
        "snapshot_scoped": True,
    }
    stable_key = f"{repo}#{pr_number or 'pr-unavailable'}@{head or 'head-unavailable'}"
    lifecycle = marker_facts(comments)
    owner = owner_facts(comments)

    blockers = sorted(unresolved_blockers(unique), key=record_priority, reverse=True)
    blockers_out = [{"stage": row["stage"], "status": row["status"],
                     "run": int(row.get("run_id") or 0),
                     "attempt": int(row.get("attempt") or 0),
                     "reason": redact(row.get("reason")) if row.get("reason") else None,
                     "next": redact(row.get("next")) if row.get("next") else None,
                     "evidence": safe_evidence_url(row.get("job_url"))
                     or safe_evidence_url(row.get("run_url"))} for row in blockers]
    stage_rows = [{"stage": name, "status": latest[name]["status"],
                   "run": int(latest[name].get("run_id") or 0),
                   "attempt": int(latest[name].get("attempt") or 0),
                   "at": latest[name].get("updated_at") or None,
                   "provenance": "observed"} for name in sorted(latest)]
    merged_at = parse_iso((pr or {}).get("merged_at"))
    closed_at = parse_iso((pr or {}).get("closed_at"))
    if pr is None:
        terminal = {"value": None, "provenance": "unavailable",
                    "basis": "Pull request metadata was not supplied."}
    elif (pr.get("merged") or merged_at):
        terminal = {"value": "merged", "provenance": "observed",
                    "basis": "GitHub pull request merged state."}
    elif pr.get("state") == "closed":
        terminal = {"value": "closed_without_merge", "provenance": "observed",
                    "basis": "GitHub pull request closed state."}
    else:
        terminal = {"value": "open", "provenance": "observed",
                    "substate": "blocked" if blockers_out else "pending",
                    "basis": "GitHub pull request open state; merge is not implied."}

    if blockers_out:
        first = blockers_out[0]
        next_action = {"action": first["next"] or
                       f"Inspect the {first['stage']} stage evidence and its workflow run.",
                       "owner": "automation", "stage": first["stage"],
                       "provenance": "observed" if first["next"] else "inferred"}
    elif terminal["value"] == "merged":
        next_action = {"action": None, "owner": "none", "stage": "merge",
                       "provenance": "observed"}
    elif terminal["value"] == "closed_without_merge":
        next_action = {"action": "Owner decision: reopen or close the related issue.",
                       "owner": "owner", "stage": "merge", "provenance": "observed"}
    elif terminal["provenance"] == "unavailable":
        next_action = {"action": "Unavailable: inspect the pull request runs directly.",
                       "owner": "automation", "stage": None, "provenance": "unavailable"}
    elif state_available:
        next_action = {"action": "Inspect the latest nonterminal stage; no explicit blocker is recorded.",
                       "owner": "automation", "stage": stage_rows[-1]["stage"] if stage_rows else None,
                       "provenance": "inferred"}
    else:
        next_action = {"action": "Unavailable: the delivery-status state is missing or unreadable.",
                       "owner": "automation", "stage": None, "provenance": "unavailable"}

    failures, seen = [], set()
    for row in blockers:
        reason = row.get("reason") or ""
        signature = f"{row['stage']}:blocked:{_cause_kind(reason)}"
        if signature not in seen:
            seen.add(signature)
            failures.append({"signature": signature, "stage": row["stage"],
                             "classification": "observed", "cause": redact(reason) or None,
                             "hypothesis": None,
                             "related_issues": [f"#{n}" for n in
                                                sorted(set(re.findall(r"#([0-9]{1,7})", reason)))],
                             "next": redact(row.get("next")) if row.get("next") else None,
                             "evidence": safe_evidence_url(row.get("job_url"))
                             or safe_evidence_url(row.get("run_url"))})
    for stage_name, row in latest.items():
        if row.get("status") not in ("failed", "cancelled"):
            continue
        reason = row.get("reason") or ""
        signature = f"{stage_name}:{row['status']}:{_cause_kind(reason)}"
        if signature in seen:
            continue
        seen.add(signature)
        failures.append({"signature": signature, "stage": stage_name,
                         "classification": "observed" if row.get("source") == "explicit"
                         else "inferred", "cause": redact(reason) or None,
                         "hypothesis": None if row.get("source") == "explicit" else
                         "Terminal job state; the underlying cause is not retained.",
                         "related_issues": [f"#{n}" for n in
                                            sorted(set(re.findall(r"#([0-9]{1,7})", reason)))],
                         "next": redact(row.get("next")) if row.get("next") else None,
                         "evidence": safe_evidence_url(row.get("job_url"))
                         or safe_evidence_url(row.get("run_url"))})
    truncated_failures = len(failures) > MAX_DIAG_FAILURES
    failures = failures[:MAX_DIAG_FAILURES]

    stage_names = list(dict.fromkeys([*STAGES, *(r["stage"] for r in unique)]))
    attempts, durations = {}, {}
    for name in stage_names:
        rows = [r for r in unique if r["stage"] == name]
        attempts[name] = {"records": len(rows),
                          "runs": len({run_key(r) for r in rows}),
                          "provenance": "observed" if rows else "unavailable"}
        known = [r["duration"] if type(r.get("duration")) is int and r["duration"] >= 0
                 else duration_seconds(r.get("started_at"), r.get("completed_at"))
                 for r in rows]
        known = [value for value in known if value is not None]
        durations[name] = {"observed_seconds": sum(known) if known else None,
                           "records": len(rows), "with_duration": len(known),
                           "complete": bool(rows) and len(known) == len(rows)}
    starts = [parse_iso(r.get("started_at") or r.get("updated_at")) for r in fresh]
    starts = [value for value in starts if value is not None]
    start = min(starts) if starts else None
    end = merged_at or closed_at or (moment if pr and pr.get("state") == "open" else None)
    delivery_seconds = _seconds(start, end)

    models = [r["model"] for r in unique if isinstance(r.get("model"), str) and r["model"]]
    model_values = sorted({redact(value, MAX_MODEL) for value in models})
    links = []
    for value in ([r.get("run_url") for r in unique] + [r.get("job_url") for r in unique]
                  + [c.get("html_url") for c in comments]):
        url = safe_evidence_url(value)
        if url and url not in links:
            links.append(url)
    truncated_links = len(links) > MAX_DIAG_LINKS
    links = links[:MAX_DIAG_LINKS]

    def provenance(observed, inferred=False):
        return "observed" if observed else "inferred" if inferred else "unavailable"

    provenance_map = {
        "pr_identity": provenance(pr is not None),
        "state": provenance(state_available),
        "transitions": provenance(bool(fresh)),
        "models": provenance(bool(unique)),
        "attempts": provenance(bool(unique)),
        "durations": provenance(any(row["observed_seconds"] is not None
                                    for row in durations.values())),
        "causal_failures": provenance(state_available),
        "next_action": next_action["provenance"],
        "terminal_disposition": terminal["provenance"],
        "reliability_metrics": provenance(bool(comments) or bool(unique), True),
    }
    observed = [k for k, v in provenance_map.items() if v == "observed"]
    inferred = [k for k, v in provenance_map.items() if v == "inferred"]
    unavailable = [k for k, v in provenance_map.items() if v == "unavailable"]
    completeness = {"score": round(len(observed) / len(provenance_map), 3),
                    "observed": observed, "inferred": inferred, "unavailable": unavailable}

    intervention_count = (len(owner["commands"]) + len(lifecycle["merge_declined"])
                          + lifecycle["recovery_escalated"])
    issue_created = parse_iso((issue or {}).get("created_at"))
    orphan_age = _seconds(issue_created, moment) if issue_created and pr is None else None
    reliability = {
        "manual_intervention_count": intervention_count,
        "manual_intervention_denominator": {"pull_requests": 1 if pr else 0,
                                            "comments_observed": len(comments)},
        "orphan_age_seconds": orphan_age,
        "orphan_age_provenance": "observed" if orphan_age is not None else "unavailable",
        "delivery_seconds": delivery_seconds,
        "delivery_seconds_provenance": "observed" if delivery_seconds is not None else "unavailable",
        "attempts_per_pr": round(len(unique) / max(1, len({r["stage"] for r in unique})), 3)
        if unique else None,
        "coverage": "Trusted delivery state and bot markers plus fetched owner comments; "
                    "uncommented interventions and expired artifacts are unavailable.",
    }

    warnings = []
    if not state_available:
        warnings.append("Delivery-status state is missing or unreadable; transitions and "
                        "attempts are unavailable, not zero.")
    if len(records) > len(unique):
        warnings.append(f"{len(records) - len(unique)} duplicate delivery record(s) merged.")
    if stale:
        warnings.append(f"{len(stale)} stale delivery record(s) from older runs ignored.")
    if any(row["head"] is None for row in lifecycle["reviews"]):
        warnings.append("A review outcome has no reviewed head; rejected-review evidence "
                        "is incomplete (see the #215 regression case).")
    if truncated_transitions or truncated_failures or truncated_links:
        warnings.append("Diagnostic lists were truncated to their bounded size.")
    if pr is not None and pr_number is None:
        warnings.append("Pull request number is unavailable; correlation is incomplete.")
    if not comments:
        warnings.append("No comments were supplied; lifecycle markers and owner "
                        "interventions are unavailable.")

    return {
        "schema": DIAG_SCHEMA,
        "generated_at": now_iso(moment),
        "target": {"repository": repo, "kind": "pr" if pr_number else "issue",
                   "number": pr_number,
                   "url": f"https://github.com/{repo}/pull/{pr_number}" if pr_number
                   else f"https://github.com/{repo}/issues/{(issue or {}).get('number')}"
                   if (issue or {}).get("number") else None},
        "stable_key": stable_key,
        "correlation": correlation,
        "state": {"available": state_available, "stages": stage_rows,
                  "blockers": blockers_out,
                  "latest_activity": transitions[-1] if transitions else None},
        "next_action": next_action,
        "transitions": transitions,
        "ignored_events": {"duplicates": len(records) - len(unique), "stale": len(stale)},
        "models": {"observed": model_values,
                   "records_without_model": len(unique) - len(models),
                   "provenance": provenance(bool(unique))},
        "attempts": {"by_stage": attempts, "observed_total": len(unique),
                     "provenance": provenance(bool(unique))},
        "durations": {"by_stage": durations, "delivery_seconds": delivery_seconds,
                      "delivery_seconds_provenance": reliability["delivery_seconds_provenance"]},
        "causal_failures": failures,
        "lifecycle": lifecycle,
        "evidence_links": links,
        "terminal_disposition": terminal,
        "provenance": provenance_map,
        "completeness": completeness,
        "reliability_metrics": reliability,
        "warnings": warnings,
        "truncated": truncated_transitions or truncated_failures or truncated_links,
    }


def bounded_diagnosis(record, limit=MAX_DIAG_BYTES):
    """Keep one retained record bounded without inventing omitted evidence."""
    if len(json.dumps(record, sort_keys=True)) <= limit:
        return record
    result = json.loads(json.dumps(record))
    result["truncated"] = True
    for key, cap in (("transitions", 20), ("causal_failures", 5), ("evidence_links", 10)):
        if isinstance(result.get(key), list) and len(result[key]) > cap:
            result[key] = result[key][-cap:] if key == "transitions" else result[key][:cap]
    while len(json.dumps(result, sort_keys=True)) > limit and result.get("transitions"):
        rows = result["transitions"]
        result["transitions"] = rows[len(rows) // 2:] if len(rows) > 1 else []
    omitted = []
    runs = (result.get("correlation") or {}).get("runs")
    if isinstance(runs, list) and len(runs) > 10:
        omitted.append(f"correlation.runs[{len(runs) - 10}:]")
        result["correlation"]["runs"] = runs[-10:]
    for section in ("attempts", "durations"):
        mapping = (result.get(section) or {}).get("by_stage")
        if isinstance(mapping, dict) and len(mapping) > 20:
            omitted.append(f"{section}.by_stage[{len(mapping) - 20}:]")
            result[section]["by_stage"] = {k: mapping[k] for k in list(mapping)[:20]}
    if omitted:
        result.setdefault("omitted", []).extend(omitted)
    if len(json.dumps(result, sort_keys=True)) > limit:
        essential = ("schema", "generated_at", "target", "stable_key", "correlation",
                     "terminal_disposition", "next_action", "provenance", "completeness",
                     "retention")
        compact = {key: result[key] for key in essential if key in result}
        compact["truncated"] = True
        compact["omitted"] = ["detail sections removed to fit the retention limit"]
        result = compact
    return result


def retain(record, directory, now=None, max_age_days=DEFAULT_RETENTION_DAYS):
    """Write one private, expiring diagnostic record outside ephemeral temp."""
    moment = _moment(now)
    require(type(max_age_days) is int and 1 <= max_age_days <= 365,
            "Retention days must be between 1 and 365")
    folder = os.path.abspath(directory)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    require(not os.path.islink(folder), "Retention directory must not be a symlink")
    require(os.path.isdir(folder), "Retention path is not a directory")
    info = os.stat(folder)
    require(info.st_uid == os.getuid(), "Retention directory has an unexpected owner")
    require(not info.st_mode & 0o022,
            "Retention directory must not be group or world writable")
    expires = moment + timedelta(days=max_age_days)
    stored = {**record, "retention": {
        "created_at": now_iso(moment), "expires_at": now_iso(expires),
        "max_age_days": max_age_days}}
    payload = json.dumps(bounded_diagnosis(stored), sort_keys=True, indent=2).encode()
    require(len(payload) <= MAX_RETAINED_BYTES, "Diagnostic record exceeds the retention limit")
    target = record.get("target") or {}
    repository = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(target.get("repository") or "unknown"))
    number = re.sub(r"[^0-9]+", "", str(target.get("number") or "unknown")) or "unknown"
    path = os.path.join(folder, "delivery-diagnosis-"
                       f"{repository}-{number}-{moment.strftime('%Y%m%dT%H%M%SZ')}"
                       f"-{zlib.crc32(payload):08x}.json")
    temporary = path + ".tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    os.chmod(path, 0o600)
    return path, stored["retention"]


def read_retained(path, now=None):
    """Read only a private, unexpired record; return (record, None) or (None, reason)."""
    try:
        info = os.lstat(path)
    except OSError:
        return None, "missing"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None, "unsafe file type"
    if info.st_uid != os.getuid():
        return None, "unexpected owner"
    if info.st_mode & 0o077:
        return None, "unsafe permissions"
    if info.st_size > MAX_RETAINED_BYTES:
        return None, "oversized"
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read(MAX_RETAINED_BYTES + 1))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "unreadable"
    if not isinstance(data, dict) or data.get("schema") != DIAG_SCHEMA:
        return None, "unsupported schema"
    retention = data.get("retention") or {}
    expires = parse_iso(retention.get("expires_at"))
    if expires is None:
        return None, "missing expiry"
    if expires <= _moment(now):
        return None, "expired"
    return data, None


def resolve_pr(repo, target):
    if target["kind"] == "pr":
        return target["number"]
    owner = repo.split("/")[0]
    rows = api_pages(f"repos/{repo}/pulls?state=all&per_page=100&head={owner}:ai/issue-{target['number']}")
    candidates = [row for row in rows if isinstance(row, dict)
                  and ((row.get("head") or {}).get("ref") == f"ai/issue-{target['number']}")]
    if not candidates:
        raise ValueError("No pull request found for the issue")
    candidates.sort(key=lambda row: (row.get("state") == "open", row.get("number") or 0))
    return candidates[-1]["number"]


def diagnose_command(args):
    started = time.monotonic()
    if args.input:
        with open(args.input, "rb") as handle:
            raw = handle.read(MAX_RETAINED_BYTES + 1)
        require(len(raw) <= MAX_RETAINED_BYTES, "Diagnostic fixture is oversized")
        data = json.loads(raw)
        require(isinstance(data, dict), "Diagnostic fixture must be a JSON object")
        repo = args.repo or data.get("repo")
        require(isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo),
                "Diagnostic fixture needs a repository")
        pr = data.get("pr") if isinstance(data.get("pr"), dict) else None
        pr_number = args.pr or (pr or {}).get("number") or data.get("pr_number")
        state = data.get("state")
        if isinstance(data.get("state_body"), str) and pr_number:
            state = parse_state(data["state_body"], int(pr_number))
        comments = data.get("comments") or []
        issue = data.get("issue")
        now = args.now or data.get("now")
    else:
        target = parse_target(args.target, args.repo,
                              "pr" if args.pr else "issue" if args.issue else None,
                              args.pr or args.issue)
        repo = target["repository"]
        pr_number = resolve_pr(repo, target)
        pr = api_json(f"repos/{repo}/pulls/{pr_number}")
        comments = api_pages(f"repos/{repo}/issues/{pr_number}/comments?per_page=100")
        existing = load_comment(repo, pr_number)
        state = parse_state(existing.get("body"), pr_number) if existing else None
        issue = None
        now = args.now
    result = diagnose(repo, pr, state, comments, issue, now)
    result = bounded_diagnosis(result, args.limit)
    if not args.input:
        result["diagnosis_duration_seconds"] = round(time.monotonic() - started, 3)
    if args.retain_dir:
        path, retention = retain(result, args.retain_dir, now, args.max_age_days)
        result["retention"] = {**retention, "stored": True, "file": os.path.basename(path)}
    payload = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                             0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload + "\n")
        os.chmod(args.output, 0o600)
    else:
        print(payload)
    return 0


# --- CLI ---------------------------------------------------------------------

def parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", required=True)
    common.add_argument("--pr", required=True, type=int)
    common.add_argument("--stage", required=True)
    common.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "0"))
    common.add_argument("--attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    common.add_argument("--workflow", default=os.environ.get("GITHUB_WORKFLOW", ""))
    common.add_argument("--job", default=os.environ.get("GITHUB_JOB", ""))
    common.add_argument("--run-url", default="")
    common.add_argument("--job-url", default="")
    common.add_argument("--workflow-url", default="")
    common.add_argument("--model", default="")
    common.add_argument("--effort", default="")
    common.add_argument("--round", default="")
    common.add_argument("--reason", default="")
    common.add_argument("--next", default="")
    common.add_argument("--now", default="")
    common.add_argument("--dry-run", action="store_true")

    root = argparse.ArgumentParser(description=__doc__)
    subs = root.add_subparsers(dest="command", required=True)
    start = subs.add_parser("start", parents=[common])
    start.add_argument("--status", default="started")
    stage_cmd = subs.add_parser("stage", parents=[common])
    stage_cmd.add_argument("--status", required=True)
    sub = subs.add_parser("reconcile", parents=[common])
    sub.add_argument("--status", default="")
    diag = subs.add_parser("diagnose")
    diag.add_argument("target", nargs="?")
    diag.add_argument("--repo")
    diag.add_argument("--pr", type=int)
    diag.add_argument("--issue", type=int)
    diag.add_argument("--input", help="Replayable JSON evidence fixture")
    diag.add_argument("--output")
    diag.add_argument("--retain-dir")
    diag.add_argument("--max-age-days", type=int, default=DEFAULT_RETENTION_DAYS)
    diag.add_argument("--now")
    diag.add_argument("--limit", type=int, default=MAX_DIAG_BYTES)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "diagnose":
        try:
            return diagnose_command(args)
        except (ValueError, KeyError, TypeError, RuntimeError, OSError,
                subprocess.SubprocessError, json.JSONDecodeError) as exc:
            print(f"Delivery diagnosis unavailable: {redact(exc, 300)}", file=sys.stderr)
            return 1
    try:
        if args.command == "reconcile":
            return reconcile(args)
        # Outcome hooks may execute after GitHub closes the PR. Never infer
        # terminal state from a job's exit status: deferred merges can succeed.
        terminal = None
        if args.command == "stage" and stage(args.stage) in ("merge", "reconciliation"):
            live = verify_pr(args.repo, args.pr, for_start=False)
            if pr_state(live) != "open":
                terminal = initial_snapshot(live)
            else:
                verify_pr(args.repo, args.pr, for_start=True)
        else:
            verify_pr(args.repo, args.pr, for_start=True)
        record = make_record(args, "explicit", args.status, job="")
        if args.dry_run:
            print(json.dumps(record, indent=2, sort_keys=True))
            return 0
        if terminal is not None:
            return commit_records(args, [record], snapshot=terminal)
        return publish(args, record)
    except (ValueError, KeyError, TypeError, RuntimeError, OSError,
            subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f"::warning::Delivery reporting skipped: {clean(exc, 500)}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
