#!/usr/bin/env python3
"""Turn verified delivery-liveness findings into one rolling Central alert.

The only evidence source is the watchdog report artifact produced by a
successful audit run on the default branch. The script never re-implements
detection and never trusts arbitrary issue text: reports written by the earlier
per-obligation reporter carry a marker, and those are matched by that marker
only.

Reporting is a single rolling alert (the same pattern the heartbeat observer
uses): it opens or updates while the report has an actionable obligation and
closes when the report is clear. Reports filed by the earlier per-stall
behaviour are closed automatically once their obligation is verified resolved.
No label is applied: an issue is a record, not authority by itself.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

MARKER = re.compile(
    r"^<!-- central-ai-maintenance-evidence v=1 fingerprint=([0-9a-f]{64}) source=([a-z-]+) -->$")
ALERT_MARKER = "<!-- central-ai-maintenance-alert v=1 source=delivery-watchdog -->"
ALERT_TITLE = "Delivery liveness: actionable obligations"
SOURCE = "delivery-watchdog"
# The discovery workflow writes with the repository's GitHub Actions token, so
# the only issue it may adopt as the rolling alert is one this automation
# identity authored. A marker quoted into a foreign issue is not authority.
TRUSTED_AUTHOR = "github-actions[bot]"
ACTIONABLE = ("unacknowledged", "orphaned", "stalled", "escalated")
# A state that is neither actionable nor verified. Unknown is not health.
UNRESOLVED = ACTIONABLE + ("unknown",)
MAX_EVIDENCE = 10
# Bounds for the rolling alert body. A large stall backlog must still produce
# one bounded alert instead of aborting the run on an oversized issue body.
MAX_BODY_BYTES = 50_000
MAX_ROWS = 50
MAX_EVIDENCE_TOTAL = 100
MAX_UNKNOWNS = 10
MAX_FIELD = 500
OMITTED_RESERVE = 200


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(kind, identity):
    return hashlib.sha256(f"{kind}\0{identity}".encode()).hexdigest()


def obligation_findings(report):
    rows = []
    for obligation in report.get("obligations") or []:
        state = obligation.get("state")
        identity = obligation.get("id")
        if state not in UNRESOLVED or not isinstance(identity, str) or not identity:
            continue
        blocker = obligation.get("blocker") or {}
        evidence = [url for url in blocker.get("evidence") or []
                    if isinstance(url, str) and url.startswith("https://")]
        rows.append({
            "kind": "obligation",
            "fingerprint": digest("obligation", identity),
            "identity": identity,
            "state": state,
            "blocker": str(blocker.get("detail") or ""),
            "evidence": evidence,
            "next_action": str(obligation.get("next_action") or ""),
            "owner": str(obligation.get("owner") or ""),
        })
    return rows


def degraded_finding(report):
    unknowns = [item for item in report.get("unknowns") or [] if isinstance(item, str)]
    if not unknowns:
        return None
    return {
        "kind": "degraded",
        "fingerprint": digest("degraded", SOURCE),
        "identity": "watchdog-observation",
        "state": "unknown",
        "blocker": "The audit could not observe everything; unknown is not health.",
        "evidence": [],
        "next_action": "Inspect the watchdog report and restore the missing reads.",
        "owner": "automation",
        "unknowns": sorted(unknowns),
    }


def findings(report):
    require(isinstance(report, dict), "Report must be an object")
    require(report.get("schema") == 1, "Unsupported report schema")
    require(isinstance(report.get("repository"), str), "Report has no repository")
    rows = obligation_findings(report)
    degraded = degraded_finding(report)
    if degraded:
        rows.append(degraded)
    return sorted(rows, key=lambda row: (row["kind"] != "obligation", row["fingerprint"]))


def bounded(value, limit=MAX_FIELD):
    """A single field, truncated so one long value cannot consume the body."""
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def row_lines(row, evidence_left):
    """Markdown for one finding, with its fields and evidence bounded."""
    lines = [f"### `{bounded(row.get('identity'))}` ({bounded(row.get('kind'))})", "",
             f"- State: `{bounded(row.get('state'))}`",
             f"- Owner of the next action: `{bounded(row.get('owner')) or 'unknown'}`",
             f"- Blocker: {bounded(row.get('blocker')) or 'not reported'}"]
    unknowns = [bounded(item) for item in (row.get("unknowns") or [])[:MAX_UNKNOWNS]]
    if unknowns:
        lines.append("- Unknown observations: " + ", ".join(unknowns))
    evidence = [bounded(url)
                for url in (row.get("evidence") or [])[:min(MAX_EVIDENCE, evidence_left)]]
    if evidence:
        lines.append("- Evidence:")
        lines += [f"  - {url}" for url in evidence]
    lines.append(f"- Smallest next action: {bounded(row.get('next_action')) or 'inspect the run'}")
    return lines


def alert_body(rows, run_url, repository, discovery_run_url=""):
    """One rolling alert body: the current findings, bounded and labelled.

    Rows, evidence and field lengths are capped and the body is built against a
    byte budget, so even a very large stall backlog yields a useful alert with
    an omitted-count summary rather than an oversized payload.
    """
    header = [ALERT_MARKER, "## Delivery liveness alert", "",
              "The watchdog found actionable or unverifiable delivery obligations. "
              "This is the single rolling alert; it closes automatically when the report is clear.",
              "",
              f"- Repository: `{bounded(repository)}`",
              f"- Evidence run: {bounded(run_url)}"]
    if discovery_run_url:
        header.append(f"- Discovery run: {bounded(discovery_run_url)}")
    footer = ["", "This alert carries no `ai-task` label; admission is a separate trusted decision."]
    budget = MAX_BODY_BYTES - len("\n".join(footer).encode()) - OMITTED_RESERVE
    lines = list(header)
    used = len("\n".join(header).encode())
    shown = 0
    evidence_left = MAX_EVIDENCE_TOTAL
    for row in rows[:MAX_ROWS]:
        block = row_lines(row, evidence_left)
        cost = len(("\n" + "\n".join(block)).encode())
        if used + cost > budget:
            break
        lines += [""] + block
        used += cost
        evidence_left = max(0, evidence_left
                            - min(len(row.get("evidence") or []), MAX_EVIDENCE))
        shown += 1
    omitted = len(rows) - shown
    if omitted:
        lines += ["", f"{omitted} more finding(s) omitted from this alert; see the evidence run."]
    lines += footer
    text = "\n".join(lines)
    require(len(text.encode()) <= MAX_BODY_BYTES, "Alert body too large")
    return text


def issue_identity(body):
    match = re.search(r"^- Obligation: `([^`]+)`", body or "", re.MULTILINE)
    return match.group(1) if match else ""


def open_reports(repository, runner):
    """Open per-obligation reports from the earlier reporter, with identity.

    Only issues authored by the trusted automation identity are adopted: the
    marker is public, so a foreign issue quoting it must not be commented on or
    closed by this automation.
    """
    query = quote(f"repo:{repository} is:open central-ai-maintenance-evidence in:body")
    found = json.loads(runner(["api", f"search/issues?q={query}&per_page=100"]) or "null")
    rows = []
    for item in (found or {}).get("items") or []:
        if item.get("pull_request"):
            continue
        if (item.get("user") or {}).get("login") != TRUSTED_AUTHOR:
            continue
        match = MARKER.match(((item.get("body") or "").splitlines() or [""])[0])
        if match and match[2] == SOURCE:
            rows.append({"number": item.get("number"),
                         "fingerprint": match[1],
                         "identity": issue_identity(item.get("body"))})
    return rows


def existing(repository, runner):
    """Fingerprint -> open issue numbers, kept for callers of the old shape."""
    rows = {}
    for record in open_reports(repository, runner):
        rows.setdefault(record["fingerprint"], []).append(record["number"])
    return rows


def alert_issue(repository, runner):
    """The open rolling alert, if this automation identity owns it.

    Only an issue authored by the trusted identity, titled as the alert and
    starting with the exact marker is adopted. Anyone can quote the public
    marker into their own issue; that must neither hijack nor suppress the
    canonical alert.
    """
    query = quote(f"repo:{repository} is:open central-ai-maintenance-alert in:body")
    found = json.loads(runner(["api", f"search/issues?q={query}&per_page=100"]) or "null")
    for item in (found or {}).get("items") or []:
        if item.get("pull_request"):
            continue
        author = (item.get("user") or {}).get("login")
        body = item.get("body") or ""
        if (author == TRUSTED_AUTHOR and item.get("title") == ALERT_TITLE
                and (body.splitlines() or [""])[0] == ALERT_MARKER):
            return item.get("number")
    return None


def obligation_states(report):
    return {row.get("id"): row.get("state")
            for row in report.get("obligations") or []
            if isinstance(row.get("id"), str) and row["id"]}


def report_is_degraded(report):
    """A report is degraded when any observation or obligation is unknown.

    The watchdog's own summary sets ``degraded`` for both unreadable
    observations and obligations whose state is ``unknown``, and it may emit
    such obligations with an empty ``unknowns`` list. Unknown is not health, so
    every one of those signals keeps absence from counting as resolution.
    """
    summary = report.get("summary")
    if isinstance(summary, dict) and summary.get("degraded"):
        return True
    if any(isinstance(item, str) for item in report.get("unknowns") or []):
        return True
    return any(isinstance(row, dict) and row.get("state") == "unknown"
               for row in report.get("obligations") or [])


def resolutions(report, records):
    """Old reports that the current report verifies resolved.

    Absence closes a report only when the observation is complete: a degraded
    read could simply have missed the obligation, so it stays open.
    """
    states = obligation_states(report)
    degraded = report_is_degraded(report)
    rows = []
    for record in records:
        identity = record.get("identity")
        if not identity:
            continue
        if identity == "watchdog-observation":
            if not degraded:
                rows.append({**record, "state": None,
                             "reason": "the watchdog observation is no longer degraded"})
            continue
        state = states.get(identity)
        if state is not None and state not in UNRESOLVED:
            rows.append({**record, "state": state,
                         "reason": f"the obligation is now `{state}`"})
        elif state is None and not degraded:
            rows.append({**record, "state": None,
                         "reason": "the obligation is no longer reported"})
    return rows


def alert_plan(rows, alert_number):
    if rows:
        return {"action": "update" if alert_number else "create", "issue": alert_number}
    if alert_number:
        return {"action": "close", "issue": alert_number}
    return {"action": "none", "issue": None}


def resolution_comment(record, run_url):
    state = record.get("state")
    detail = f"- Current state: `{state}`" if state else "- Current state: not reported"
    return "\n".join([
        "## Delivery liveness report resolved", "",
        f"The obligation `{record['identity']}` is no longer actionable, so this "
        "report is closed automatically.", "",
        f"- {record['reason']}",
        detail,
        f"- Resolving evidence: {run_url}", "",
        "No owner triage is needed. The rolling delivery-liveness alert tracks any "
        "remaining obligations."])


def comment_and_close(number, repository, run_url, runner, record=None):
    text = (resolution_comment(record, run_url) if record else
            "\n".join(["## Delivery liveness alert resolved", "",
                       "The watchdog report is clear, so the rolling alert is closed automatically.",
                       "", f"- Resolving evidence: {run_url}"]))
    runner(["api", f"repos/{repository}/issues/{number}/comments",
            "-X", "POST", "--input", "-"], json.dumps({"body": text}))
    runner(["api", f"repos/{repository}/issues/{number}",
            "-X", "PATCH", "--input", "-"],
           json.dumps({"state": "closed", "state_reason": "completed"}))


def apply(report, rows, records, alert_number, repository, run_url, runner,
          discovery_run_url=""):
    """Open/update/close the rolling alert and retire verified old reports."""
    plan = alert_plan(rows, alert_number)
    created = []
    if plan["action"] == "create":
        payload = json.dumps({"title": ALERT_TITLE,
                              "body": alert_body(rows, run_url, repository,
                                                 discovery_run_url)})
        issue = json.loads(runner(
            ["api", f"repos/{repository}/issues", "-X", "POST", "--input", "-"],
            payload) or "null")
        plan["issue"] = issue.get("number")
        created.append(plan["issue"])
    elif plan["action"] == "update":
        runner(["api", f"repos/{repository}/issues/{plan['issue']}",
                "-X", "PATCH", "--input", "-"],
               json.dumps({"body": alert_body(rows, run_url, repository,
                                              discovery_run_url)}))
    elif plan["action"] == "close":
        comment_and_close(plan["issue"], repository, run_url, runner)

    closed = []
    for record in resolutions(report, records):
        comment_and_close(record["number"], repository, run_url, runner, record)
        closed.append(record["number"])
    return {"alert": plan, "created": created, "closed": sorted(closed)}


def gh(args, input_text=None):
    result = subprocess.run(["gh", *args], text=True, input=input_text,
                            capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"gh {' '.join(args[:2])} failed: {result.stderr.strip()[:800]}")
    return result.stdout


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--discovery-run-url", default="")
    parser.add_argument("--repository", default="")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    import os
    repository = args.repository or os.environ.get("GITHUB_REPOSITORY", "")
    try:
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        rows = findings(report)
        records = open_reports(repository, gh)
        alert_number = alert_issue(repository, gh)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError,
            subprocess.SubprocessError) as exc:
        print(f"::error::Maintenance discovery failed: {exc}", file=sys.stderr)
        return 2
    plan = alert_plan(rows, alert_number)
    print(f"discovered={len(rows)} alert={plan['action']} "
          f"open_reports={len(records)}")
    if args.apply:
        result = apply(report, rows, records, alert_number, repository,
                       args.run_url, gh, args.discovery_run_url)
        print("alert_issue=" + str(result["alert"].get("issue")))
        print("created=" + ",".join(str(number) for number in result["created"]))
        print("closed=" + ",".join(str(number) for number in result["closed"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
