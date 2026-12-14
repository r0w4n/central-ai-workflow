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
import subprocess
import sys
import zlib
from datetime import datetime, timezone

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
    return root


def main(argv=None):
    args = parser().parse_args(argv)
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
