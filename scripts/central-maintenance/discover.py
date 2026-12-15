#!/usr/bin/env python3
"""Turn verified delivery-liveness findings into deduplicated Central issues.

The only evidence source is the watchdog report artifact produced by a
successful audit run on the default branch. The script never re-implements
detection and never trusts arbitrary issue text: issue bodies written here carry
a marker, and existing issues are matched by that marker only.

Creation is bounded and deduplicated by a stable fingerprint. No label is
applied: an issue is a record for trusted admission, not authority by itself.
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
SOURCE = "delivery-watchdog"
MAX_ISSUES = 3
ACTIONABLE = ("unacknowledged", "orphaned", "stalled", "escalated")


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
        if state not in ACTIONABLE or not isinstance(identity, str) or not identity:
            continue
        blocker = obligation.get("blocker") or {}
        evidence = [url for url in blocker.get("evidence") or []
                    if isinstance(url, str) and url.startswith("https://")]
        rows.append({
            "kind": "obligation",
            "fingerprint": digest("obligation", identity),
            "title": f"[P1] delivery liveness: {obligation.get('kind', 'work')} {identity}",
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
        "title": "[P2] delivery liveness: watchdog observation is degraded",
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


def body(row, run_url, repository, discovery_run_url=""):
    marker_line = (f"<!-- central-ai-maintenance-evidence v=1 fingerprint={row['fingerprint']} "
                   f"source={SOURCE} -->")
    lines = [marker_line, "## Delivery liveness finding", "",
             f"- Repository: `{repository}`",
             f"- Evidence run: {run_url}"]
    if discovery_run_url:
        lines.append(f"- Discovery run: {discovery_run_url}")
    lines += [
             f"- Obligation: `{row['identity']}` ({row['kind']})",
             f"- State: `{row['state']}`",
             f"- Owner of the next action: `{row['owner'] or 'unknown'}`",
             f"- Blocker: {row['blocker'] or 'not reported'}"]
    if row.get("unknowns"):
        lines.append("- Unknown observations: " + ", ".join(row["unknowns"]))
    if row["evidence"]:
        lines.append("- Evidence:")
        lines += [f"  - {url}" for url in row["evidence"][:10]]
    lines += ["", f"Smallest next action: {row['next_action'] or 'inspect the run'}",
              "", "This issue was created from a trusted watchdog report. It carries no "
              "`ai-task` label; admission is a separate trusted decision."]
    text = "\n".join(lines)
    require(len(text.encode()) <= 50_000, "Issue body too large")
    return text


def existing(repository, runner):
    query = quote(f"repo:{repository} is:open central-ai-maintenance-evidence in:body")
    found = json.loads(runner(["api", f"search/issues?q={query}&per_page=100"]) or "null")
    rows = {}
    for item in (found or {}).get("items") or []:
        if item.get("pull_request"):
            continue
        match = MARKER.match(((item.get("body") or "").splitlines() or [""])[0])
        if match and match[2] == SOURCE:
            rows.setdefault(match[1], []).append(item.get("number"))
    return rows


def plan(rows, known):
    actions = []
    for row in rows:
        numbers = known.get(row["fingerprint"]) or []
        actions.append({"action": "reuse" if numbers else "create",
                        "row": row, "issues": sorted(numbers)})
    creates = [entry for entry in actions if entry["action"] == "create"]
    for entry in creates[MAX_ISSUES:]:
        entry["action"] = "deferred"
    return actions


def apply(actions, repository, run_url, runner, discovery_run_url=""):
    created = []
    for entry in actions:
        if entry["action"] != "create":
            continue
        payload = json.dumps({"title": entry["row"]["title"],
                              "body": body(entry["row"], run_url, repository,
                                           discovery_run_url)})
        issue = json.loads(runner(
            ["api", f"repos/{repository}/issues", "-X", "POST", "--input", "-"],
            payload) or "null")
        created.append(issue.get("number"))
    return created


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
        rows = findings(json.loads(Path(args.report).read_text(encoding="utf-8")))
        actions = plan(rows, existing(repository, gh))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError,
            subprocess.SubprocessError) as exc:
        print(f"::error::Maintenance discovery failed: {exc}", file=sys.stderr)
        return 2
    print(f"discovered={len(rows)} "
          f"create={sum(1 for e in actions if e['action'] == 'create')} "
          f"reuse={sum(1 for e in actions if e['action'] == 'reuse')} "
          f"deferred={sum(1 for e in actions if e['action'] == 'deferred')}")
    if args.apply:
        created = apply(actions, repository, args.run_url, gh,
                        args.discovery_run_url)
        print("created=" + ",".join(str(number) for number in created))
    return 0


if __name__ == "__main__":
    sys.exit(main())
