#!/usr/bin/env python3
"""Read-only paired-task delivery report using GitHub API and advisory numeric logs."""
import argparse
import collections
from datetime import datetime, timezone
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode


def _load_model_id():
    candidate = Path(__file__).resolve().parent / "opencode-ai-task" / "model_id.py"
    spec = importlib.util.spec_from_file_location("central_model_id", candidate)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODEL_ID = _load_model_id().MODEL_RE

STAMP = r"(?:\d{4}-\d{2}-\d{2}T\S+\s+)?"
METRIC = re.compile(r"^" + STAMP + r"(CENTRAL_AGENT_METRICS|CENTRAL_GRAPHIFY_METRICS) (\{.*\})$")
PROMPT = re.compile(r"^" + STAMP + r"CENTRAL_GRAPHIFY_PROMPT available=(true|false)$")
BUDGET = re.compile(r"^" + STAMP + r"CENTRAL_VALIDATION_BUDGET (\{.*\})$")
REVIEW_ATTEMPT = re.compile(r"^" + STAMP + r"CENTRAL_REVIEW_ATTEMPT schema=1 attempt=(\d{1,2}) "
                           r"model=(" + MODEL_ID.pattern + r") repair=(true|false) outcome=(valid|invalid)$")
AGENT_STEPS = {"Implement the task", "Independent on-demand code review (read-only, no GitHub token)"}
TOKEN_FIELDS = ("input", "output", "reasoning", "cache_read", "cache_write", "total")


def gh(endpoint, raw=False):
    text = subprocess.check_output(["gh", "api", "--method", "GET", endpoint],
                                   text=True, encoding="utf-8", errors="replace", timeout=90)
    return text if raw else json.loads(text)


def pages(endpoint, key=None):
    sep = "&" if "?" in endpoint else "?"
    result = []
    for page in range(1, 101):
        data = gh(f"{endpoint}{sep}per_page=100&page={page}")
        items = data[key] if key else data
        result.extend(items)
        if len(items) < 100:
            return result
    raise ValueError("Pagination limit reached")


def elapsed(start, end):
    if not start or not end:
        return None
    seconds = (datetime.fromisoformat(end.replace("Z", "+00:00")) -
               datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds()
    return round(seconds, 3) if seconds >= 0 else None


def parse_metrics(log):
    agents, graphs, prompts = [], [], []
    for line in log.splitlines():
        line = line.strip()
        match = METRIC.fullmatch(line)
        if match:
            try:
                record = json.loads(match[2])
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("schema") == 1:
                if match[1] == "CENTRAL_AGENT_METRICS":
                    agents.append(record)
                else:
                    graphs.append(record)
        else:
            match = PROMPT.fullmatch(line)
            if match:
                prompts.append(match[1] == "true")
    return agents, graphs, prompts


def parse_budgets(log):
    records = []
    for line in log.splitlines():
        match = BUDGET.fullmatch(line.strip())
        if not match:
            continue
        try:
            obj = json.loads(match[1])
            if (obj.get("schema") == 1 and obj.get("mode") in
                    ("implementation", "revision", "remediation") and
                    all(type(obj.get(k)) is int and obj[k] >= 0 for k in
                        ("reserve_seconds", "focused_command_seconds", "attempt_elapsed_seconds"))):
                records.append(obj)
        except (ValueError, TypeError, AttributeError):
            pass
    return records


def parse_review_attempts(log):
    """Trusted per-attempt review outcomes; malformed or model text is dropped."""
    rows, seen = [], set()
    for line in log.splitlines():
        stripped = line.strip()
        match = REVIEW_ATTEMPT.fullmatch(stripped)
        if not match:
            continue
        stamp = re.match(r"^(\d{4}-\d{2}-\d{2}T\S+)", stripped)
        row = (int(match[1]), match[2], match[3] == "true", match[4])
        if row not in seen:
            seen.add(row)
            rows.append({"attempt": row[0], "model": row[1], "repair": row[2],
                         "outcome": row[3], "at": stamp[1] if stamp else None})
    return rows


def wilson(valid, total, z=1.96):
    """95% Wilson interval for a bounded proportion, or None without a sample."""
    if not total:
        return None
    p = valid / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denominator
    return [round(max(0.0, centre - margin), 3), round(min(1.0, centre + margin), 3)]


def review_validity(attempts, records):
    """Per-model valid-verdict rate, repair success, duration and calls per valid result."""
    durations = collections.defaultdict(float)
    for record in records:
        seconds = record.get("stream_seconds")
        if (record.get("mode") == "review" and isinstance(record.get("model"), str)
                and type(seconds) in (int, float) and seconds >= 0):
            durations[(record.get("attempt"), record["model"])] += seconds
    groups = collections.defaultdict(lambda: {
        "attempts": 0, "valid": 0, "repair_attempts": 0, "repair_valid": 0,
        "observed_seconds": None, "trend": []})
    for row in attempts:
        group = groups[row["model"]]
        group["attempts"] += 1
        group["valid"] += row["outcome"] == "valid"
        group["repair_attempts"] += row["repair"]
        group["repair_valid"] += row["repair"] and row["outcome"] == "valid"
        group["trend"].append({"at": row.get("at"), "attempt": row["attempt"],
                               "repair": row["repair"], "outcome": row["outcome"]})
        seconds = durations.get((row["attempt"], row["model"]))
        if seconds is not None:
            group["observed_seconds"] = round((group["observed_seconds"] or 0) + seconds, 3)
    for group in groups.values():
        group["valid_rate"] = round(group["valid"] / group["attempts"], 3) if group["attempts"] else None
        group["denominator"] = group["attempts"]
        group["confidence_95"] = wilson(group["valid"], group["attempts"])
        # Small samples are reported, never treated as a reliable rate.
        group["small_sample"] = group["attempts"] < 20
        group["undated_attempts"] = sum(row["at"] is None for row in group["trend"])
        group["trend"] = sorted((row for row in group["trend"] if row["at"]),
                                key=lambda row: row["at"])
        group["calls_per_valid_result"] = (round(group["attempts"] / group["valid"], 3)
                                           if group["valid"] else None)
        group["repair_success_rate"] = (round(group["repair_valid"] / group["repair_attempts"], 3)
                                        if group["repair_attempts"] else None)
    return dict(groups)


def delivery_events(comments):
    """Count only trusted, explicit PR lifecycle records; unknown stays null."""
    revisions, remediations, deferrals, checkpoints, assessments = [], [], [], [], []
    for c in trusted_comments(comments):
        body = c.get("body") or ""
        line, _, rest = body.partition("\n")
        match = re.fullmatch(r"<!-- central-ai-revision comment=(\d+) status=([a-z-]+) run=(\d+) -->", line)
        if match:
            revisions.append({"comment": int(match[1]), "status": match[2], "run": int(match[3])})
        match = re.fullmatch(r"<!-- central-ai-remediation pr=(\d+) episode=([0-9a-f]{40}) attempt=(\d+) max=(\d+) status=([a-z_-]+) run=(\d+) head=([0-9a-f]{40})(?: kind=([a-z]+) identity=([0-9a-f]{64}))?(?: signature=([0-9a-f]{64}))?(?: signatures=([0-9a-f,]+))? -->", line)
        if match:
            remediations.append({"episode": match[2], "attempt": int(match[3]), "status": match[5],
                                 "kind": match[8] or "ci", "identity": match[9] or ""})
        if line.startswith("<!-- central-ai-merge-deferred "):
            reason = re.search(r"\breason=([a-z-]+)", line)
            deferrals.append(reason[1] if reason else "unavailable")
        if "checkpoint" in line or "checkpoint" in body[:160]:
            checkpoints.append({"at": c.get("created_at"), "reason": "checkpoint"})
        if re.match(r"<!-- central-ai-assessments v=[12] ", line) and c.get("created_at") == c.get("updated_at"):
            try:
                record = json.loads(rest)
                telemetry = record["telemetry"]
                if telemetry["review_mode"] in ("full", "incremental"):
                    assessments.append({"at": c.get("created_at"), "mode": telemetry["review_mode"],
                                        "counts": telemetry.get("assessment_counts"),
                                        "verdict_change_reasons": telemetry.get("verdict_change_reasons", [])})
            except (ValueError, KeyError, TypeError):
                pass
    return {"revision_attempts": len({r["run"] for r in revisions if r["run"]}),
            "remediation_attempts": len({(r["episode"], r["attempt"], r["kind"], r["identity"]) for r in remediations}),
            "merge_deferral_reasons": deferrals, "checkpoints": checkpoints,
            "assessment_history": assessments,
            "full_reviews": sum(r["mode"] == "full" for r in assessments),
            "incremental_reviews": sum(r["mode"] == "incremental" for r in assessments)}


def trusted_comments(comments):
    return [c for c in comments if c.get("user", {}).get("login") == "github-actions[bot]"
            and c.get("user", {}).get("type") == "Bot"
            and (c.get("body") or "").startswith("<!-- central-ai-")]


def linked_runs(repo, comments):
    result = set()
    for c in trusted_comments(comments):
        body = c["body"]
        marker = body.split("-->", 1)[0]
        result.update(int(x) for x in re.findall(r"\brun=(\d+)\b", marker))
        result.update(int(x) for x in re.findall(
            r"https://github\.com/" + re.escape(repo) + r"/actions/runs/(\d+)", body, re.I))
    return result


def review_history(comments, head):
    history = []
    for c in trusted_comments(comments):
        body = c["body"]
        verdict = re.search(r"^### Independent AI review:\s*([^\n]+)", body, re.M)
        if not verdict:
            continue
        reviewed = re.search(r"^Reviewed commit:\s*[\x60]?([0-9a-f]{40})", body, re.M)
        counts = collections.Counter(re.findall(r"^\s*(P[0-3])\b", body, re.M))
        criteria = collections.Counter(re.findall(r"^\s*(MET|UNMET|UNVERIFIED|ADVISORY):", body, re.M))
        history.append({"at": c.get("created_at"), "verdict": verdict[1].strip(),
                        "head": reviewed[1] if reviewed else None,
                        "findings": {p: counts[p] for p in ("P0", "P1", "P2", "P3")},
                        "criteria": dict(criteria), "url": c.get("html_url")})
    history.sort(key=lambda r: r["at"] or "")
    exact = [r for r in history if r["head"] == head]
    return {"reviews": history, "latest_exact_head": exact[-1] if exact else None}


def aggregate(records, missing_jobs):
    result = {}
    for mode in ("implementation", "revision", "remediation", "review", "all"):
        selected = [r for r in records if mode == "all" or r.get("mode") == mode]
        fields = {}
        for k in TOKEN_FIELDS:
            vals = [r.get("observed_tokens", {}).get(k) for r in selected]
            known = [v for v in vals if type(v) is int and v >= 0]
            fields[k] = {"observed_sum": sum(known) if known else None,
                         "complete": bool(selected) and not missing_jobs and all(
                             r.get("stream_complete") is True and
                             type(r.get("observed_tokens", {}).get(k)) is int and
                             r.get("token_steps", {}).get(k) == r.get("step_finishes")
                             for r in selected)}
        costs = [r["reported_cost_usd"] for r in selected
                 if type(r.get("reported_cost_usd")) in (float, int)]
        invocations = [r.get("model_invocations") for r in selected]
        tools = collections.Counter()
        shell = collections.Counter()
        for r in selected:
            tools.update(r.get("tool_calls", {}))
            shell.update(r.get("shell_heuristics", {}))
        result[mode] = {"observed_attempts": len(selected), "observed_tokens": fields,
                        "model_invocations_observed": sum(v for v in invocations if type(v) is int)
                            if any(type(v) is int for v in invocations) else None,
                        "model_invocations_complete": bool(selected) and not missing_jobs and
                            all(r.get("stream_complete") is True and
                                type(r.get("model_invocations")) is int for r in selected),
                        "reported_cost_usd_not_billing": round(sum(costs), 9) if costs else None,
                        "reported_cost_complete": bool(selected) and not missing_jobs and all(
                            r.get("stream_complete") is True and r.get("reported_cost_usd") is not None
                            and r.get("cost_steps") == r.get("step_finishes") for r in selected),
                        "observed_tool_calls": dict(tools), "observed_shell_heuristics": dict(shell)}
    return result


def arm(repo, issue, initial_run, pr_number, extras):
    prefix = "repos/" + repo
    initial = gh(f"{prefix}/actions/runs/{initial_run}")
    spec = gh(f"{prefix}/issues/{issue}")
    warnings = []
    if not pr_number:
        candidates = pages(f"{prefix}/pulls?" + urlencode(
            {"state": "all", "head": f"{repo.split('/')[0]}:ai/issue-{issue}"}))
        pr_number = candidates[0]["number"] if len(candidates) == 1 else None
        if len(candidates) > 1:
            warnings.append("Multiple PR candidates; supply an explicit PR number.")
    pr = gh(f"{prefix}/pulls/{pr_number}") if pr_number else None
    if pr and pr.get("head", {}).get("ref") != f"ai/issue-{issue}":
        raise ValueError(f"PR #{pr_number} does not match issue #{issue}")
    comments = pages(f"{prefix}/issues/{pr_number}/comments") if pr else []
    runs = {initial_run, *extras} | linked_runs(repo, comments)
    start = initial.get("created_at") or initial.get("run_started_at")
    records, graph_records, jobs, missing_jobs, budgets, review_attempts = [], [], [], [], [], []
    for run_id in sorted(runs):
        try:
            rows = pages(f"{prefix}/actions/runs/{run_id}/jobs?filter=all", "jobs")
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            warnings.append(f"Run {run_id}: job list unavailable.")
            missing_jobs.append({"run": run_id, "job": None})
            continue
        for job in rows:
            steps = [s for s in job.get("steps", []) if s.get("name") in AGENT_STEPS
                     and s.get("started_at") and s.get("conclusion") != "skipped"]
            if not steps:
                continue
            seconds = [elapsed(s.get("started_at"), s.get("completed_at")) for s in steps]
            setup = [s for s in job.get("steps", [])
                     if "Graphify" in s.get("name", "") and "graph" in s.get("name", "").lower()
                     and s.get("conclusion") != "skipped"
                     and "Summarize" not in s.get("name", "")]
            row = {"run": run_id, "job": job["id"], "name": job["name"],
                   "conclusion": job.get("conclusion"), "agent_step_seconds": seconds,
                   "graph_setup_steps": [{"name": s["name"], "seconds": elapsed(
                       s.get("started_at"), s.get("completed_at"))} for s in setup]}
            try:
                log = gh(f"{prefix}/actions/jobs/{job['id']}/logs", raw=True)
                a, g, p = parse_metrics(log)
                budgets.extend(parse_budgets(log))
                review_attempts.extend(parse_review_attempts(log))
            except (subprocess.SubprocessError, OSError, ValueError):
                a, g, p = [], [], []
            if not a:
                missing_jobs.append({"run": run_id, "job": job["id"]})
            row["agent_records"] = a
            row["graph_records"] = g
            row["graph_prompt_available"] = p
            records.extend(a)
            graph_records.extend(g)
            jobs.append(row)
    timeline = pages(f"{prefix}/issues/{pr_number}/timeline") if pr else []
    ready = sorted(e["created_at"] for e in timeline
                   if e.get("event") == "ready_for_review" and e.get("created_at"))
    head = pr["head"]["sha"] if pr else None
    checks = []
    if head:
        try:
            check_rows = pages(f"{prefix}/commits/{head}/check-runs", "check_runs")
            checks = [{"name": c.get("name"), "conclusion": c.get("conclusion"),
                       "status": c.get("status")} for c in check_rows]
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            warnings.append("Exact-head checks unavailable.")
    if missing_jobs:
        warnings.append("Missing/expired or older agent logs: usage totals are partial, not zero.")
    if pr and not ready and not pr.get("draft"):
        warnings.append("PR is not draft but no readiness transition was recorded; timing unknown.")
    agent_seconds = [s for j in jobs for s in j["agent_step_seconds"]]
    stage_seconds = {}
    for mode in ("implementation", "revision", "remediation", "review"):
        values = [r.get("stream_seconds") for r in records if r.get("mode") == mode]
        known = [v for v in values if type(v) in (int, float) and v >= 0]
        stage_seconds[mode] = round(sum(known), 3) if known else None
    return {
        "issue": issue, "initial_run": initial_run, "initial_base_sha": initial.get("head_sha"),
        "initial_workflow": initial.get("path"), "initial_event": initial.get("event"),
        "initial_conclusion": initial.get("conclusion"),
        "initial_workflow_seconds": elapsed(start, initial.get("updated_at"))
        if initial.get("status") == "completed" else None,
        "pr": pr_number, "pr_state": (("merged" if pr.get("merged_at") else
                    "closed_without_merge" if pr.get("state") == "closed" else
                    "draft" if pr.get("draft") else "open_ready") if pr else "no_pr"),
        "pr_head": head, "first_ready_at": ready[0] if ready else None,
        "seconds_to_first_ready": elapsed(start, ready[0]) if ready else None,
        "seconds_to_latest_ready": elapsed(start, ready[-1]) if ready else None,
        "seconds_to_merge": elapsed(start, pr.get("merged_at")) if pr else None,
        "observation_seconds": elapsed(start, (pr.get("closed_at") if pr else None)
                                       or datetime.now(timezone.utc).isoformat()),
        "total_delivery_seconds": elapsed(start, (pr.get("merged_at") or pr.get("closed_at")) if pr else None),
        "final_delivery_outcome": (("merged" if pr.get("merged_at") else
                                    "closed_without_merge" if pr.get("state") == "closed" else None) if pr else None),
        "observed_agent_step_seconds": sum(s for s in agent_seconds if s is not None)
        if any(s is not None for s in agent_seconds) else None,
        "agent_execution_seconds_by_stage": stage_seconds,
        "validation_budget_records": budgets,
        "branch_synchronization_count": None,
        "deduplicated_recovery_attempts": None,
        "lifecycle_events": delivery_events(comments),
        "graph_records": graph_records, "usage": aggregate(records, missing_jobs),
        "review_validity": review_validity(review_attempts, records),
        "review": review_history(comments, head), "exact_head_checks": checks,
        "jobs": jobs, "missing_agent_telemetry_jobs": missing_jobs,
        "warnings": warnings, "correlated_runs": sorted(runs),
    }, spec.get("title"), spec.get("body")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True)
    for side in ("a", "b"):
        p.add_argument(f"--{side}-issue", type=int, required=True)
        p.add_argument(f"--{side}-run", type=int, required=True)
        p.add_argument(f"--{side}-pr", type=int)
        p.add_argument(f"--{side}-extra-run", type=int, action="append", default=[])
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        p.error("Expected owner/repository")
    a, at, ab = arm(args.repo, args.a_issue, args.a_run, args.a_pr, args.a_extra_run)
    b, bt, bb = arm(args.repo, args.b_issue, args.b_run, args.b_pr, args.b_extra_run)
    print(json.dumps({"schema": 1, "repo": args.repo,
                      "same_current_issue_text": (at, ab) == (bt, bb),
                      "same_initial_base": bool(a["initial_base_sha"]) and
                      a["initial_base_sha"] == b["initial_base_sha"],
                      "a": a, "b": b,
                      "caveat": "Advisory observed data; run linkage and telemetry may be incomplete. "
                      "Readiness is not merge or proof of correctness. No causal inference from one pair."},
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
