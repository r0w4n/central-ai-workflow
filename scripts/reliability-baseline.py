#!/usr/bin/env python3
"""Read-only reliability baseline from existing GitHub delivery telemetry.

Reuses the parsing helpers of compare-ai-delivery.py. It performs GET requests
only, writes no repository state and never gates a merge. Run it with a token
that can read issues, pull requests, comments and Actions runs.

  python3 scripts/reliability-baseline.py --repo OWNER/REPO \
    --since 2026-12-01 --until 2026-12-12 --output baseline.json

Unknown values stay null. Counts are observed records, not proof of
correctness; reported model cost is an estimate, not billing.
"""
import argparse
import collections
import importlib.util
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "compare_delivery", ROOT / "scripts/compare-ai-delivery.py")
compare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compare)
TEST_SPEC = importlib.util.spec_from_file_location(
    "hosted_test_results", ROOT / "scripts/test-results.py")
test_results = importlib.util.module_from_spec(TEST_SPEC)
TEST_SPEC.loader.exec_module(test_results)
CONTRACT_SPEC = importlib.util.spec_from_file_location(
    "issue_contract", ROOT / "scripts/adversarial-review/issue_contract.py")
issue_contract = importlib.util.module_from_spec(CONTRACT_SPEC)
CONTRACT_SPEC.loader.exec_module(issue_contract)

BOT = {"login": "github-actions[bot]", "type": "Bot"}
CLAIM = re.compile(r"^<!-- central-ai-advisory-review comment=([1-9][0-9]*) -->$")
CHAIN_STATUS = re.compile(r"^<!-- central-ai-chain-status run=([1-9][0-9]*) -->$")
RECOVERY = re.compile(r"^<!-- central-ai-chain-recovery-escalated head=([0-9a-f]{40}) base=([0-9a-f]{40})")
DECLINED = re.compile(r"^<!-- central-ai-merge-declined head=(?P<head>[0-9a-f]{40}) base=(?P<base>[0-9a-f]{40}) reason=(?P<reason>[a-z-]+) -->$")
DEFERRED = re.compile(r"^<!-- central-ai-merge-deferred head=(?P<head>[0-9a-f]{40}) base=(?P<base>[0-9a-f]{40}) reason=(?P<reason>[a-z-]+) -->$")
ATTEMPT = re.compile(r"^<!-- central-ai-merge-attempt head=(?P<head>[0-9a-f]{40}) base=(?P<base>[0-9a-f]{40}) claim=(?P<claim>[1-9][0-9]*) -->$")
CLARIFICATION = re.compile(r"^<!-- central-ai-owner-clarification head=[0-9a-f]{40} base=[0-9a-f]{40} -->$")
ASSESSMENTS = re.compile(
    r"^<!-- central-ai-assessments v=[0-9]+ claim=(?P<claim>[0-9]+) "
    r"head=(?P<head>[0-9a-f]{40}) base=(?P<base>[0-9a-f]{40})")
BASE_SYNC = re.compile(r"(?i)^merge (?:remote-tracking )?branch '[^']+' into ")
MANUAL = "<!-- central-ai-human-acceptance-required -->"
OUTCOMES = ("pass", "changes_required", "incomplete", "timed out", "stale")
AI_WORKFLOW = re.compile(
    r"(?i)(opencode|ai task|adversarial|reconcil|branch sync|synchroniz|"
    r"remediation|graphify|central ai)")


def stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def hours(start, end):
    if not start or not end:
        return None
    return round((stamp(end) - stamp(start)).total_seconds() / 3600, 3)


def percentile(values, fraction):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return round(values[lower] + (values[upper] - values[lower]) * (position - lower), 3)


def reason_text(counts):
    return ", ".join(f"{key}={value}" for key, value in counts.items()) or "none observed"


OWNER_LOGIN = "r0w4n"

# Versioned ordinal complexity band. It is deliberately separate from priority
# and is never derived from elapsed time, retries or the final outcome.
COMPLEXITY_SCHEMA = 1
COMPLEXITY_ORDINAL = {"simple": 1, "medium": 2, "complex": 3}
CONFIG_START = re.compile(r"^<!--\s*ai-task-config\s*$")
CONFIG_END = re.compile(r"^\s*-->\s*$")


def parse_complexity(body):
    """Strictly read the documented complexity field from a contract body.

    Mirrors the deterministic model-selection parser: one closed block, no
    unknown fields and no duplicates. Anything ambiguous is unknown rather
    than a guessed band.
    """
    lines = (body or "").splitlines()
    starts = [index for index, line in enumerate(lines) if CONFIG_START.fullmatch(line)]
    if len(starts) > 1:
        return None, "duplicate ai-task-config blocks"
    if not starts:
        return None, "no ai-task-config block"
    end = None
    for index in range(starts[0] + 1, len(lines)):
        if CONFIG_END.fullmatch(lines[index]):
            end = index
            break
    if end is None:
        return None, "unclosed ai-task-config block"
    values = []
    for line in lines[starts[0] + 1:end]:
        if not line.strip():
            continue
        field, separator, value = line.partition(": ")
        if not separator or field != "complexity":
            return None, "invalid ai-task-config line"
        values.append(value)
    if len(values) > 1:
        return None, "complexity is specified more than once"
    if not values:
        return None, "no complexity field"
    if values[0] not in COMPLEXITY_ORDINAL:
        return None, "unsupported complexity"
    return values[0], None


CRITERION = re.compile(r"(?m)^\s*[-*]\s*\[[ xX]\]\s+")
RATIONALE_SIGNALS = (
    ("dependencies", re.compile(r"(?i)\bdependenc(?:y|ies)\b|\bdepends on\b|\bblocked by\b")),
    ("risk", re.compile(r"(?i)\brisks?\b|\bsecurity\b|\bfail(?:s|ed)?[- ]closed\b")),
    ("validation", re.compile(r"(?i)\bvalidat(?:e|ed|ion)\b|\btests?\b|\btesting\b|\bCI\b")),
)


def contract_rationale(body, band):
    """A brief rationale from the contract, never from time, retries or outcome.

    The contract declares only the band, so the rationale summarises the scope,
    acceptance criteria and whether dependencies, risk and validation are
    described. It is descriptive evidence, not a second classification.
    """
    text = body or ""
    title = next((line.lstrip("#").strip() for line in text.splitlines()
                  if line.startswith("#") and line.lstrip("#").strip()), None)
    criteria = len(CRITERION.findall(text))
    scope = f"scope '{title}'" if title else "scope not titled"
    acceptance = (f"{criteria} acceptance criteria" if criteria
                  else "acceptance criteria not itemised")
    signals = "; ".join(
        f"{name} {'described' if pattern.search(text) else 'not described'}"
        for name, pattern in RATIONALE_SIGNALS)
    return f"declared {band}: {scope}; {acceptance}; {signals}"


def claimed_contract(comments, repo, number, pr=None):
    """The trusted pre-implementation contract snapshot, if one exists.

    Returns (contract, revision, error). An invalid claim is an error, not a
    reason to fall back to the mutable current issue body. When a pull request
    records its claim, historical claims for other deliveries are irrelevant.
    """
    claims = [c for c in comments
              if issue_contract.MARKER.fullmatch((c.get("body") or "").split("\n", 1)[0])]
    if not claims:
        return None, None, None
    try:
        marker = issue_contract.marker_from_pr((pr or {}).get("body"))
    except ValueError:
        return None, None, "pull request claim marker is malformed"
    if marker is not None:
        claims = [c for c in claims if c.get("id") == marker[0]]
        if len(claims) != 1:
            return None, None, "pull request claim marker does not identify one issue claim"
    elif len(claims) > 1:
        return None, None, "multiple issue claims"
    try:
        value, checksum = issue_contract.decode(claims[0], repo, number)
    except ValueError:
        return None, None, "issue claim is not a trusted unedited contract"
    return value, checksum, None


def complexity_record(current_body, claim=None, revision=None, claim_error=None):
    """One versioned classification with its source, confidence and unknowns."""
    current, current_reason = parse_complexity(current_body)
    current_rationale = (contract_rationale(current_body, current) if current
                         else f"unknown: {current_reason}")
    record = {"schema": COMPLEXITY_SCHEMA, "band": "unclassified", "ordinal": None,
              "source": "unknown", "revision": None, "retrospective": True,
              "confidence": "unknown", "rationale": current_rationale,
              "current_contract_band": current or "unclassified",
              "current_contract_rationale": current_rationale,
              "current_contract_changed": None}
    if claim_error:
        record.update(source="issue-claim-invalid", revision=revision,
                      rationale=f"unknown: {claim_error}")
        return record
    if claim is not None:
        band, reason = parse_complexity(claim.get("body"))
        record.update(band=band or "unclassified", ordinal=COMPLEXITY_ORDINAL.get(band),
                      source="issue-claim", revision=revision, retrospective=False,
                      confidence="high" if band else "unknown",
                      rationale=(contract_rationale(claim.get("body"), band) if band
                                 else f"unknown: {reason}"),
                      current_contract_changed=(band or None) != (current or None))
        return record
    if current:
        record.update(band=current, ordinal=COMPLEXITY_ORDINAL[current],
                      source="issue-body", confidence="medium")
    return record


def cohort_summary(records):
    merged = [r for r in records if r["terminal_reason"] == "merged"]
    terminal = [r for r in records if r["terminal_reason"] != "pending"]
    times = [r["hours_to_merge"] for r in merged if r["hours_to_merge"] is not None]
    return {
        "issues": len(records),
        "with_pr": sum(r["pr"] is not None for r in records),
        "merged": len(merged),
        "terminal": len(terminal),
        "in_flight": sum(r["terminal_reason"] == "pending" for r in records),
        "merge_rate_of_terminal": round(len(merged) / len(terminal), 4) if terminal else None,
        "time_to_merge_hours": {"count": len(times), "missing": len(merged) - len(times),
                                "median": percentile(times, 0.5),
                                "p95": percentile(times, 0.95)},
        "review_claims": sum(r["facts"]["claims"] for r in records),
        "revision_attempts": sum(r["facts"]["revision_attempts"] for r in records),
        "merge_attempts": sum(r["facts"].get("merge_attempts", 0) for r in records),
        "owner_commands": sum(r["facts"]["owner_commands"] for r in records),
        "retrospective_classifications": sum(
            (r.get("complexity") or {}).get("retrospective", True) for r in records),
    }


def complexity_cohorts(records):
    """Compare like with like; an absent classification stays its own cohort."""
    groups = collections.defaultdict(list)
    for record in records:
        complexity = record.get("complexity") or {}
        groups[complexity.get("band") or "unclassified"].append(record)
    return {
        "schema": COMPLEXITY_SCHEMA,
        "bands": {band: cohort_summary(rows) for band, rows in sorted(groups.items())},
        "note": "Complexity comes from the frozen issue claim when one exists, otherwise "
                "from the current issue body marked retrospective with lower confidence. "
                "Missing, changed or ambiguous metadata stays unclassified and is never "
                "inferred from priority, elapsed time, retries or outcome. Compare within "
                "a band; small bands are not evidence of an improvement.",
    }


def owner_rows(comments):
    return [c for c in comments
            if (c.get("user") or {}).get("type") == "User"
            and (c.get("user") or {}).get("login", "").lower() == OWNER_LOGIN]


def trusted_bot_comment(comment):
    """Only the Actions bot's markers are durable automation records.

    PR comments are untrusted task data: an arbitrary user must not be able to
    fabricate a hold, recovery, clarification or merge-attempt record.
    """
    user = comment.get("user") or {}
    return user.get("login") == BOT["login"] and user.get("type") == BOT["type"]


def ordered(records):
    """Distinct marker records in chronological order, with stable ties."""
    return sorted(records.values(),
                  key=lambda r: (r.get("at") is None, r.get("at") or "",
                                 r.get("head") or "", r.get("base") or "",
                                 r.get("reason") or "", r.get("claim") or 0))


def marker_records(comments, pattern, fields):
    """Deduplicate trusted structured markers without inventing missing values."""
    records = {}
    for c in comments:
        if not trusted_bot_comment(c):
            continue
        match = pattern.fullmatch((c.get("body") or "").split("\n", 1)[0])
        if not match:
            continue
        row = {name: match[name] for name in fields}
        if "claim" in row:
            row["claim"] = int(row["claim"])
        row["at"] = c.get("created_at")
        key = tuple(row[name] for name in fields)
        if (key not in records
                or (row["at"] and (not records[key]["at"] or row["at"] < records[key]["at"]))):
            records[key] = row
    return ordered(records)


def pr_facts(comments, labels):
    """Trusted lifecycle facts from one PR's comment stream."""
    outcomes = collections.Counter()
    claims = 0
    statuses = []
    recovery = manual = clarification = False
    for c in comments:
        body = c.get("body") or ""
        line, _, rest = body.partition("\n")
        if not trusted_bot_comment(c):
            continue
        if CLAIM.fullmatch(line):
            claims += 1
            match = re.search(r"^### Independent AI review: ([a-z_ ]+)$", rest, re.M)
            if match:
                value = match[1].strip()
                outcomes[value if value in OUTCOMES else "other"] += 1
        if CHAIN_STATUS.fullmatch(line):
            match = re.search(r"^### Bounded AI review: (.+)$", body, re.M)
            if match:
                statuses.append(match[1].strip())
        recovery = recovery or bool(RECOVERY.match(line))
        manual = manual or MANUAL in body
        clarification = clarification or bool(CLARIFICATION.fullmatch(body.split("\n")[-1]))
    events = compare.delivery_events(comments)
    attempts = marker_records(comments, ATTEMPT, ("head", "base", "claim"))
    deferrals = marker_records(comments, DEFERRED, ("head", "base", "reason"))
    declines = marker_records(comments, DECLINED, ("head", "base", "reason"))
    owner = owner_rows(comments)
    commands = [c.get("body", "").strip() for c in owner
                if c.get("body", "").strip().startswith("/ai ")]
    review_commands = sum(bool(re.match(r"^/ai review(?:\s|$)", c)) for c in commands)
    revise_commands = sum(bool(re.match(r"^/ai revise(?:\s|$)", c)) for c in commands)
    holds = sorted(label["name"] for label in labels
                   if isinstance(label, dict) and isinstance(label.get("name"), str)
                   and label["name"].lower() == "ai-no-merge")
    return {
        "claims": claims,
        "review_outcomes": {key: outcomes[key] for key in OUTCOMES},
        "review_other_outcomes": outcomes["other"],
        "revision_attempts": events["revision_attempts"],
        "remediation_attempts": events["remediation_attempts"],
        "chain_statuses": statuses,
        "recovery_escalated": recovery,
        "merge_attempts": len(attempts),
        "merge_attempt_records": attempts,
        "merge_attempt_snapshots": len({(r["head"], r["base"]) for r in attempts}),
        "merge_deferrals": deferrals,
        "merge_declined": declines,
        "merge_declined_reasons": [r["reason"] for r in declines],
        "merge_deferred_reasons": [r["reason"] for r in deferrals],
        "owner_hold": bool(holds),
        "owner_comments": len(owner),
        "owner_commands": len(commands),
        "owner_revise_commands": revise_commands,
        "owner_review_commands": review_commands,
        "owner_recovery_command_observed": bool(review_commands or revise_commands),
        "manual_acceptance": manual,
        "owner_clarification": clarification,
    }


def terminal_reason(pr, facts):
    """Separate a deliberate hold or pending work from a failed loop."""
    if pr is None:
        return "no-pr"
    if pr.get("merged_at"):
        return "merged"
    if pr.get("state") != "open":
        return "closed-unmerged"
    if facts["owner_clarification"]:
        return "owner-clarification"
    if facts["manual_acceptance"]:
        return "manual-acceptance"
    if facts["owner_hold"]:
        return "owner-hold"
    if facts["recovery_escalated"] or any("escalated to human" in s for s in facts["chain_statuses"]):
        return "review-escalated"
    if facts["merge_declined_reasons"]:
        return "merge-declined:" + facts["merge_declined_reasons"][-1]
    if facts["merge_deferred_reasons"]:
        return "merge-deferred:" + facts["merge_deferred_reasons"][-1]
    return "pending"


def run_minutes(run):
    if run.get("status") != "completed":
        return None
    start = run.get("run_started_at") or run.get("created_at")
    duration = hours(start, run.get("updated_at"))
    return None if duration is None else duration * 60


def run_span(run):
    """A completed run's interval, or None when its evidence is unavailable."""
    if run.get("status") != "completed":
        return None
    start = stamp(run.get("run_started_at") or run.get("created_at"))
    end = stamp(run.get("updated_at"))
    if not start or not end or end < start:
        return None
    return start, end


def union_minutes(spans):
    """Wall-clock minutes covered by at least one interval, counted once."""
    total = 0.0
    start = end = None
    for lower, upper in sorted(spans):
        if end is None or lower > end:
            if end is not None:
                total += (end - start).total_seconds() / 60
            start, end = lower, upper
        elif upper > end:
            end = upper
    if end is not None:
        total += (end - start).total_seconds() / 60
    return total


def workflow_minutes(runs, ai_pattern):
    total_spans, ai_spans = [], []
    unknown = 0
    for run in runs:
        span = run_span(run)
        if span is None:
            unknown += 1
            continue
        total_spans.append(span)
        if ai_pattern.search(run.get("name") or ""):
            ai_spans.append(span)
    total = sum((end - start).total_seconds() / 60 for start, end in total_spans)
    ai = sum((end - start).total_seconds() / 60 for start, end in ai_spans)
    return {"total_runner_minutes": round(total, 1) if total_spans else None,
            "ai_system_runner_minutes": round(ai, 1) if ai_spans else None,
            "total_wall_clock_minutes": round(union_minutes(total_spans), 1) if total_spans else None,
            "ai_system_wall_clock_minutes": round(union_minutes(ai_spans), 1) if ai_spans else None,
            "control_plane_share": round(ai / total, 4) if total else None,
            "runs_observed": len(runs), "runs_counted": len(total_spans),
            "runs_unknown": unknown, "complete": bool(total_spans) and unknown == 0,
            "note": "Runner minutes sum each completed run because parallel jobs use "
                    "separate runners; wall-clock minutes are the union of run intervals, "
                    "so concurrent work is counted once. Incomplete runs, expired logs and "
                    "missing timestamps stay unknown, never zero."}


TASK_TITLE = re.compile(r"^AI task (issue|PR) #([1-9][0-9]*)$")


def run_matches_pr(run, pr, issue):
    """Whether a run can be attributed to this PR without guessing."""
    if run.get("head_branch") == f"ai/issue-{issue}":
        return True
    if any(isinstance(row, dict) and row.get("number") == pr
           for row in run.get("pull_requests") or []):
        return True
    match = TASK_TITLE.match(run.get("display_title") or "")
    return bool(match and ((match[1] == "issue" and int(match[2]) == issue)
                           or (match[1] == "PR" and int(match[2]) == pr)))


def attribute_test_evidence(evidence, records, runs, ai_pattern, mapping):
    """Attribute observed AI runner time to failing test signatures.

    Mapping an artifact label to a PR is caller-supplied. Attribution is an
    observation (the PR had both this failure and this AI work), never proof
    that the remediation was caused by the signature. Wall-clock minutes are
    estimates, not billing, and unattributed time stays separate.
    """
    by_pr = {row["pr"]: row for row in records if row["pr"] is not None}
    rows = []
    attributed_minutes = 0.0
    attributed_attempts = 0
    for test in evidence["tests"]:
        if test["final"] != "failed" and test["classification"] != "failure-to-pass":
            continue
        prs = sorted({int(mapping[label]) for label in test["labels"]
                      if label in mapping and mapping[label].isdigit()})
        unmapped = sorted(label for label in test["labels"] if label not in mapping)
        minutes, attempts, unknown_prs = 0.0, 0, []
        for number in prs:
            record = by_pr.get(number)
            if record is None:
                unknown_prs.append(number)
                continue
            attempts += record["facts"]["remediation_attempts"]
            minutes += sum(value for run in runs
                           if run_matches_pr(run, number, record["issue"])
                           and ai_pattern.search(run.get("name") or "")
                           and (value := run_minutes(run)) is not None)
        attributed_minutes += minutes
        attributed_attempts += attempts
        rows.append({"test": test["test"], "project": test["project"], "prs": prs,
                     "unmapped_labels": unmapped, "unknown_prs": unknown_prs,
                     "remediation_attempts": attempts,
                     "ai_runner_minutes": round(minutes, 1),
                     "classification": test["classification"]})
    total_ai = workflow_minutes(runs, ai_pattern)["ai_system_runner_minutes"]
    return {"per_test": rows,
            "attributed_ai_runner_minutes": round(attributed_minutes, 1),
            "unattributed_ai_runner_minutes": (
                None if total_ai is None else round(max(0, total_ai - attributed_minutes), 1)),
            "attributed_remediation_attempts": attributed_attempts,
            "note": "Label-to-PR mapping is caller supplied; minutes are wall-clock estimates, "
                    "not billing. Co-occurrence is not causation, and unattributed time is separate."}


METRIC_LINE = re.compile(r"^CENTRAL_AGENT_METRICS\s+(\{.*\})\s*$")


def load_agent_metrics(mapping):
    """Aggregate trusted agent metric records per pull request.

    The caller supplies PR=FILE mappings because the metric line itself has no
    PR identity. Each PR is counted once; missing values stay unknown and a
    file that cannot be read is reported, never turned into zeros. Reported
    cost is the CLI estimate, not provider billing.
    """
    rows, errors, seen = [], [], set()
    for item in mapping:
        number, separator, path = item.partition("=")
        if not separator or not number.isdigit() or int(number) in seen:
            raise ValueError("agent metrics require unique PR=FILE mappings")
        seen.add(int(number))
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            errors.append({"pr": int(number), "error": "metric file is unreadable"})
            continue
        seconds, cost, attempts = 0.0, 0.0, 0
        tokens = collections.Counter()
        tokens_unknown = cost_unknown = False
        for line in text.splitlines():
            match = METRIC_LINE.match(line)
            if not match:
                continue
            try:
                doc = json.loads(match[1])
            except ValueError:
                continue
            if not isinstance(doc, dict):
                continue
            attempts += 1
            if isinstance(doc.get("stream_seconds"), (int, float)):
                seconds += doc["stream_seconds"]
            observed = doc.get("observed_tokens") or {}
            for key in ("input", "output", "reasoning", "cache_read", "cache_write", "total"):
                value = observed.get(key) if isinstance(observed, dict) else None
                if isinstance(value, (int, float)):
                    tokens[key] += value
                else:
                    tokens_unknown = True
            if isinstance(doc.get("reported_cost_usd"), (int, float)):
                cost += doc["reported_cost_usd"]
            else:
                cost_unknown = True
        rows.append({"pr": int(number), "attempts": attempts,
                     "agent_seconds": round(seconds, 1),
                     "observed_tokens": dict(sorted(tokens.items())),
                     "tokens_unknown": tokens_unknown,
                     "reported_cost_usd": None if cost_unknown else round(cost, 6),
                     "cost_unknown": cost_unknown})
    return {"by_pr": rows, "errors": errors,
            "note": "Active agent seconds and provider usage are only as complete as the "
                    "supplied metric logs; reported cost is the CLI estimate, not billing."}


def first_attempt_to_merge_hours(facts, merged_at):
    """Hours from the first trusted merge attempt to the merge, or None.

    The first attempt is the earliest verified eligibility snapshot. It can
    include legitimate waits, so this measures friction only when combined
    with the reason-coded records and an evidenced attribution.
    """
    attempts = facts.get("merge_attempt_records") or []
    return hours(attempts[0]["at"] if attempts else None, merged_at)


def merge_friction(records, merged):
    """Merge attempts, reason-coded decisions and eligibility-to-merge time.

    A merge-attempt marker is written by the trusted gate after it verified the
    exact head, base, checks and review. The first attempt is therefore an
    eligibility snapshot, not proof that the wait was avoidable: base updates,
    required checks and owner holds are legitimate.
    """
    attempted = [r for r in records if r["pr"] and r["facts"].get("merge_attempts", 0)]
    delays = [r["hours_first_merge_attempt_to_merge"] for r in merged
              if r.get("hours_first_merge_attempt_to_merge") is not None]
    deferrals = collections.Counter(
        reason for r in records for reason in r["facts"].get("merge_deferred_reasons", []))
    declines = collections.Counter(
        reason for r in records for reason in r["facts"].get("merge_declined_reasons", []))
    return {
        "merge_attempts": sum(r["facts"].get("merge_attempts", 0) for r in records if r["pr"]),
        "prs_with_merge_attempt": len(attempted),
        "prs_with_multiple_merge_attempts": sum(
            r["facts"].get("merge_attempts", 0) > 1 for r in attempted),
        "prs_with_multiple_merge_snapshots": sum(
            r["facts"].get("merge_attempt_snapshots", 0) > 1 for r in attempted),
        "first_merge_attempt_to_merge_hours": {
            "count": len(delays), "missing": len(merged) - len(delays),
            "median": percentile(delays, 0.5), "p95": percentile(delays, 0.95)},
        "deferred_reasons": dict(sorted(deferrals.items())),
        "declined_reasons": dict(sorted(declines.items())),
        "note": "Only trusted Actions-bot markers are counted. A merge attempt is "
                "reserved after eligibility checks; first-attempt-to-merge includes "
                "legitimate base, check and hold waits and is not by itself avoidable "
                "friction. Missing timestamps stay missing, never zero.",
    }


def review_snapshots(comments):
    """Pair trusted review claims with the head/base their assessment records.

    Review and assessment markers do not share an id, so a review is paired
    only when the very next trusted marker in the stream is its assessments
    record. Anything else stays an explicit unknown snapshot; the head/base
    values themselves are exact.
    """
    stream = []
    for c in comments:
        if not trusted_bot_comment(c):
            continue
        line = (c.get("body") or "").split("\n", 1)[0]
        at = c.get("created_at")
        if CLAIM.fullmatch(line):
            stream.append((at, "review", None))
        else:
            match = ASSESSMENTS.match(line)
            if match:
                stream.append((at, "assessment", (match["head"], match["base"])))
    stream.sort(key=lambda row: (row[0] is None, row[0] or ""))
    paired, unpaired, times = [], 0, []
    for index, (at, kind, snapshot) in enumerate(stream):
        if kind != "review":
            continue
        if at:
            times.append(at)
        following = stream[index + 1] if index + 1 < len(stream) else None
        if following and following[1] == "assessment":
            paired.append(following[2])
        else:
            unpaired += 1
    counts = collections.Counter(paired)
    return {"reviews": len(paired) + unpaired,
            "paired": len(paired), "unpaired": unpaired,
            "pairing": "a review is paired only with the immediately following "
                       "trusted assessments marker; the values are exact but the "
                       "markers share no id",
            "distinct_snapshots": len(counts),
            "repeated_snapshots": {f"{snapshot[0][:8]}..{snapshot[1][:8]}": count
                                   for snapshot, count in counts.items() if count > 1},
            "first_at": min(times) if times else None,
            "last_at": max(times) if times else None}


def reconstruct_pr(pr, comments=(), commits=(), events=()):
    """One PR's observed delivery stages from unmodified GitHub REST objects.

    Read-only inputs only. Attribution is deliberately conservative: an owner
    hold or a required base update is legitimate and is not called avoidable;
    repeated review on one exact head/base snapshot is reported as a candidate
    because the snapshot did not change; everything else stays unknown. Job
    logs are not part of these objects, so active agent minutes are unknown.
    """
    merged = pr.get("merged_at")
    comments, commits, events = list(comments), list(commits), list(events)
    facts = pr_facts(comments, pr.get("labels") or [])
    snapshots = review_snapshots(comments)
    messages = [((c.get("commit") or {}).get("message") or "").split("\n", 1)[0]
                for c in commits]
    dates = sorted(date for date in
                   (((c.get("commit") or {}).get("author") or {}).get("date") for c in commits)
                   if date)
    ready = [e.get("created_at") for e in events
             if e.get("event") == "ready_for_review" and e.get("created_at")]
    drafts = [e.get("created_at") for e in events
              if e.get("event") == "convert_to_draft" and e.get("created_at")]
    labels = sorted((e.get("created_at"), e.get("event"), (e.get("label") or {}).get("name"))
                    for e in events
                    if e.get("event") in ("labeled", "unlabeled") and e.get("created_at"))
    merged_by = (pr.get("merged_by") or {}).get("login")
    holds, start = [], None
    for at, action, name in labels:
        if name != "ai-no-merge":
            continue
        if action == "labeled" and start is None:
            start = at
        elif action == "unlabeled" and start is not None:
            holds.append({"start": start, "end": at, "hours": hours(start, at),
                          "release": "label removed"})
            start = None
    if start is not None:
        holds.append({"start": start, "end": merged, "hours": hours(start, merged),
                      "release": "merged while labelled" if merged else "still held"})
    owner_hold_declines = [r for r in facts["merge_declined"] if r["reason"] == "owner-hold"]
    base_syncs = sum(bool(BASE_SYNC.match(message)) for message in messages)
    escalations = sum(bool(RECOVERY.match((c.get("body") or "").split("\n", 1)[0]))
                      for c in comments if trusted_bot_comment(c))
    recoveries = sum(
        (c.get("body") or "").startswith("<!-- central-ai-chain-recovery run=")
        for c in comments if trusted_bot_comment(c))
    repeated = sum(snapshots["repeated_snapshots"].values())
    if holds:
        hold_values = [period["hours"] for period in holds]
        hold_hours = None if any(value is None for value in hold_values) else round(
            sum(hold_values), 3)
    else:
        hold_hours = 0.0
    return {
        "schema": 1, "tool": "reliability-baseline/reconstruction",
        "pr": pr.get("number"), "url": pr.get("html_url"),
        "window": {"created_at": pr.get("created_at"), "merged_at": merged,
                   "hours": hours(pr.get("created_at"), merged),
                   "state": pr.get("state"), "draft": pr.get("draft")},
        "merged_by": merged_by,
        "changes": {"additions": pr.get("additions"), "deletions": pr.get("deletions"),
                    "files": pr.get("changed_files")},
        "commits": {"total": len(commits), "base_syncs": base_syncs,
                    "other": len(commits) - base_syncs,
                    "first_at": dates[0] if dates else None,
                    "last_at": dates[-1] if dates else None},
        "readiness": {"ready_transitions": len(ready), "draft_transitions": len(drafts),
                      "first_ready_at": min(ready) if ready else None,
                      "last_ready_at": max(ready) if ready else None},
        "reviews": snapshots,
        "holds": {"owner_hold_declines": len(owner_hold_declines),
                  "periods": holds, "hold_hours": hold_hours},
        "merge": {"attempts": facts["merge_attempts"],
                  "attempt_snapshots": facts["merge_attempt_snapshots"],
                  "deferrals": facts["merge_deferred_reasons"],
                  "declines": facts["merge_declined_reasons"],
                  "first_attempt_to_merge_hours": first_attempt_to_merge_hours(facts, merged)},
        "recovery": {"escalations": escalations, "recovery_markers": recoveries,
                     "revision_attempts": facts["revision_attempts"],
                     "remediation_attempts": facts["remediation_attempts"]},
        "owner": {"comments": facts["owner_comments"], "commands": facts["owner_commands"],
                  "merged": merged_by == OWNER_LOGIN},
        "attribution": {
            "measured_productive": {"implementation_commits": len(commits) - base_syncs,
                                    "review_rounds_with_exact_snapshot": snapshots["paired"]},
            "legitimate": {"owner_hold_hours": hold_hours,
                           "base_sync_updates": base_syncs,
                           "note": "A base update and an owner hold are legitimate; their "
                                   "elapsed time is not avoidable friction."},
            "candidate_avoidable": {"reviews_on_repeated_exact_snapshot": repeated},
            "unknown": {"reviews_without_assessment": snapshots["unpaired"],
                        "avoidable_hours": None,
                        "reason": "No trusted marker records why a snapshot changed or a run "
                                  "was retried; elapsed time alone is not evidence of "
                                  "avoidability."}},
        "coverage": {"source": "GitHub REST API GET objects supplied by the caller (read-only)",
                     "logs": "Job logs and artifacts are not included; active agent minutes "
                             "are unknown here.",
                     "retention": "Only records still retained at collection time are represented.",
                     "attribution": "Observed co-occurrence is not causation."},
    }


def summarise(records, runs, ai_pattern, since, until, repo):
    terminal = [r for r in records if r["terminal_reason"] not in ("pending",)]
    merged = [r for r in records if r["terminal_reason"] == "merged"]
    time_to_merge = [r["hours_to_merge"] for r in merged if r["hours_to_merge"] is not None]
    reviews = [r["facts"]["claims"] for r in records if r["pr"]]
    revisions = [r["facts"]["revision_attempts"] for r in records if r["pr"]]
    remediations = [r["facts"]["remediation_attempts"] for r in records if r["pr"]]
    outcome_totals = collections.Counter()
    for r in records:
        outcome_totals.update({k: v for k, v in r["facts"]["review_outcomes"].items() if v})
    claims = sum(outcome_totals.values())
    incomplete = outcome_totals["incomplete"] + outcome_totals["timed out"]
    task_runs = sum(1 for r in runs if r.get("status") == "completed"
                    and re.search(r"(?i)opencode|\bai task\b", r.get("name") or ""))
    reasons = collections.Counter(r["terminal_reason"] for r in records)
    return {
        "schema": 1, "tool": "reliability-baseline",
        "repo": repo, "since": since, "until": until,
        "coverage": {
            "collection": "Every eligible ai-task issue in the window is enumerated through "
                          "read-only GitHub API pagination; no sampling is applied.",
            "permissions": "Read access to issues, pull requests, comments, workflow runs and "
                           "checks in the target repository.",
            "retention": "GitHub API history and comment markers available at collection time; "
                         "expired logs or artifacts are unavailable, not zero.",
            "limits": ["Private local agent history is not accessed.",
                       "Job logs are not read here; per-model review validity is unknown.",
                       "Runner minutes are wall-clock estimates, not billing."]},
        "cohort": {"eligible_issues": len(records),
                   "with_pr": sum(r["pr"] is not None for r in records),
                   "without_pr": sum(r["pr"] is None for r in records)},
        "outcomes": {"merged": len(merged),
                     "closed_unmerged": sum(r["terminal_reason"] == "closed-unmerged" for r in records),
                     "open_excluded_from_terminal_denominator": sum(
                         r["terminal_reason"] == "pending" for r in records),
                     "terminal_denominator": len(terminal),
                     "denominator_definition":
                         "non-pending automation outcomes; an open PR with a terminal hold or "
                         "escalation is included and counts as not delivered",
                     "merge_rate_of_terminal": round(len(merged) / len(terminal), 4) if terminal else None},
        "terminal_reasons": dict(sorted(reasons.items())),
        "cohorts": {"merged": len(merged),
                    "in_flight": sum(r["terminal_reason"] == "pending" for r in records),
                    "closed_unmerged": sum(r["terminal_reason"] == "closed-unmerged" for r in records),
                    "no_pull_request": sum(r["terminal_reason"] == "no-pr" for r in records),
                    "window": {"since": since, "until": until},
                    "note": "Cohorts are reported separately with the request window; "
                            "in-flight work is not part of the terminal denominator."},
        "time_to_merge_hours": {"count": len(time_to_merge), "missing": len(merged) - len(time_to_merge),
                                "median": percentile(time_to_merge, 0.5),
                                "p95": percentile(time_to_merge, 0.95)},
        "review": {"claims_observed": claims,
                   "outcomes": dict(outcome_totals),
                   "incomplete_or_timed_out": incomplete,
                   "incomplete_rate": round(incomplete / claims, 4) if claims else None,
                   "valid_rate_by_model": None,
                   "valid_rate_by_model_reason":
                       "Model names live in job logs (CENTRAL_REVIEW_ATTEMPT); use compare-ai-delivery.py with retained logs."},
        "cycles": {"reviews_per_pr": {"count": len(reviews), "median": percentile(reviews, 0.5),
                                      "p95": percentile(reviews, 0.95), "max": max(reviews, default=None),
                                      "prs_with_3_or_more": sum(v >= 3 for v in reviews)},
                   "revision_attempts": {"total": sum(revisions), "prs_with_2_or_more": sum(v >= 2 for v in revisions)},
                   "remediation_attempts": {"total": sum(remediations), "prs_with_2_or_more": sum(v >= 2 for v in remediations)}},
        "merge_friction": merge_friction(records, merged),
        "agent_invocations": {"task_workflow_runs": task_runs, "review_claims": claims,
                              "revision_markers": sum(revisions), "remediation_markers": sum(remediations),
                              "note": "task runs include implementation, revision and remediation; markers are durable but may be incomplete"},
        "manual_intervention": {"owner_comments": sum(r["facts"]["owner_comments"] for r in records),
                                "owner_commands": sum(r["facts"]["owner_commands"] for r in records),
                                "owner_review_commands": sum(r["facts"]["owner_review_commands"] for r in records),
                                "owner_revise_commands": sum(r["facts"]["owner_revise_commands"] for r in records),
                                "merged_with_owner_recovery_command": sum(
                                    r["facts"]["owner_recovery_command_observed"] for r in merged),
                                "merged_without_observed_owner_recovery_command": sum(
                                    not r["facts"]["owner_recovery_command_observed"] for r in merged)},
        "control_plane": workflow_minutes(runs, ai_pattern),
        "complexity": complexity_cohorts(records),
        "unknown": {"escaped_defect_rate": None, "actual_billing": None,
                    "hosted_event_delivery": None},
        "records": records,
    }


def markdown(report):
    lines = [f"# Reliability baseline: {report['repo']}",
             f"Window: {report['since']} to {report['until']} (inclusive)", ""]
    c = report["cohort"]
    lines += ["## Cohort", f"- Eligible issues: {c['eligible_issues']}",
              f"- With PR: {c['with_pr']}; without PR: {c['without_pr']}"]
    cohorts = report.get("cohorts")
    if cohorts:
        lines += [f"- Merged: {cohorts['merged']}; in flight: {cohorts['in_flight']}; "
                  f"closed unmerged: {cohorts['closed_unmerged']}; "
                  f"no pull request: {cohorts['no_pull_request']}",
                  f"- Window: {cohorts['window']['since']} to {cohorts['window']['until']}. "
                  f"{cohorts['note']}"]
    lines += [""]
    o = report["outcomes"]
    lines += ["## Outcomes", f"- Merged: {o['merged']}",
              f"- Closed unmerged: {o['closed_unmerged']}",
              f"- Still open (excluded from terminal denominator): {o['open_excluded_from_terminal_denominator']}",
              f"- Terminal denominator: {o['terminal_denominator']}",
              f"- Merge rate of terminal: {o['merge_rate_of_terminal']}", "",
              "Terminal reasons: " + ", ".join(f"{k}={v}" for k, v in report["terminal_reasons"].items()), ""]
    t = report["time_to_merge_hours"]
    lines += ["## Time to merge (hours)",
              f"- n={t['count']}, missing={t['missing']}, median={t['median']}, p95={t['p95']}",
              "- A merged change without timestamps is missing, not zero.", ""]
    r = report["review"]
    lines += ["## Review validity",
              f"- Claims observed: {r['claims_observed']}; incomplete/timed out: {r['incomplete_or_timed_out']}; rate: {r['incomplete_rate']}",
              f"- Per-model valid rate: unknown. {r['valid_rate_by_model_reason']}", ""]
    cy = report["cycles"]
    lines += ["## Repeated cycles",
              f"- Reviews/PR: median={cy['reviews_per_pr']['median']}, p95={cy['reviews_per_pr']['p95']}, max={cy['reviews_per_pr']['max']}, PRs>=3: {cy['reviews_per_pr']['prs_with_3_or_more']}",
              f"- Revision attempts: {cy['revision_attempts']['total']}; PRs>=2: {cy['revision_attempts']['prs_with_2_or_more']}",
              f"- Remediation attempts: {cy['remediation_attempts']['total']}; PRs>=2: {cy['remediation_attempts']['prs_with_2_or_more']}", ""]
    mf = report["merge_friction"]
    delay = mf["first_merge_attempt_to_merge_hours"]
    lines += ["## Merge friction",
              f"- Merge attempts: {mf['merge_attempts']} across {mf['prs_with_merge_attempt']} PRs; "
              f"multiple attempts: {mf['prs_with_multiple_merge_attempts']}; "
              f"multiple exact snapshots: {mf['prs_with_multiple_merge_snapshots']}",
              f"- First verified merge attempt to merge (hours): n={delay['count']}, "
              f"missing={delay['missing']}, median={delay['median']}, p95={delay['p95']}",
              f"- Deferral reasons: {reason_text(mf['deferred_reasons'])}",
              f"- Decline reasons: {reason_text(mf['declined_reasons'])}",
              f"- {mf['note']}", ""]
    m = report["manual_intervention"]
    lines += ["## Manual intervention",
              f"- Owner comments: {m['owner_comments']}; /ai commands: {m['owner_commands']} (review {m['owner_review_commands']}, revise {m['owner_revise_commands']})",
              f"- Merged with an owner recovery command: {m['merged_with_owner_recovery_command']}; without one observed: {m['merged_without_observed_owner_recovery_command']}.",
              "- This comment-based count cannot verify whether Actions reruns, manual dispatches or other interventions occurred.", ""]
    a = report["agent_invocations"]
    lines += ["## Agent invocations",
              f"- Task workflow runs: {a['task_workflow_runs']}; review claims: {a['review_claims']}; revision markers: {a['revision_markers']}; remediation markers: {a['remediation_markers']}",
              f"- {a['note']}", ""]
    complexity = report.get("complexity")
    if complexity:
        lines += ["## Complexity cohorts", "",
                  "| Band | Issues | Merged | Terminal | Merge rate | Median h | p95 h "
                  "| Reviews | Revisions | Merge attempts | Owner commands | Retrospective |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for band, row in complexity["bands"].items():
            t = row["time_to_merge_hours"]
            lines.append(f"| {band} | {row['issues']} | {row['merged']} | {row['terminal']} | "
                         f"{row['merge_rate_of_terminal']} | {t['median']} | {t['p95']} | "
                         f"{row['review_claims']} | {row['revision_attempts']} | "
                         f"{row['merge_attempts']} | {row['owner_commands']} | "
                         f"{row['retrospective_classifications']} |")
        lines += ["", f"- {complexity['note']}", ""]
    p = report["control_plane"]
    lines += ["## Runner time (estimate)", f"- Total: {p['total_runner_minutes']} min",
              f"- AI-system: {p['ai_system_runner_minutes']} min",
              f"- Wall clock (union of intervals): total {p['total_wall_clock_minutes']} min; "
              f"AI-system {p['ai_system_wall_clock_minutes']} min",
              f"- Control-plane share: {p['control_plane_share']}",
              f"- Runs observed: {p['runs_observed']}; counted: {p['runs_counted']}; "
              f"unknown: {p['runs_unknown']}; complete: {p['complete']}",
              f"- {p['note']}", ""]
    evidence = report.get("test_evidence")
    if evidence:
        s = evidence["summary"]
        lines += ["## Test-level evidence", "",
                  f"- Artifact inputs: {len(evidence['inputs'])}; test identities: {s['tests']}; "
                  f"failing checks: {s['failing_checks']}",
                  f"- Failure-to-pass candidates: {s['failure_to_pass']}; "
                  f"unknown inputs: {len(evidence['unknowns'])}"]
        label_rows = s.get("labels") or []
        renames = s.get("rename_candidates") or []
        if label_rows or renames:
            lines.append(f"- Observed labels: {len(label_rows)}; possible rename candidates: "
                         f"{len(renames)} (reported, never merged into one identity)")
        trend = s.get("trend") or []
        if trend:
            shown = trend[:8]
            lines.append("- Chronological trend (oldest first; unknown time last): " + ", ".join(
                f"{row['label']} {row['failed']}/{row['tests']} failed" for row in shown)
                + (f"; +{len(trend) - len(shown)} more" if len(trend) > len(shown) else ""))
        if evidence["truncated"]:
            lines.append("- Evidence was truncated at the contract bounds.")
        ranked = sorted(
            (row for row in evidence["tests"]
             if row["final"] == "failed" or row["classification"] == "failure-to-pass"),
            key=lambda row: (-row["failing_prs"], -row["affected_prs"], row["test"]))[:15]
        if ranked:
            lines += ["", "| Test | Project | PRs failing | PRs seen | Classification |",
                      "| --- | --- | ---: | ---: | --- |"]
            lines += [f"| `{row['test']}` | {row['project']} | {row['failing_prs']} | "
                      f"{row['affected_prs']} | {row['classification']} |" for row in ranked]
        else:
            lines.append("- No failing test identities in the supplied evidence.")
        attribution = evidence.get("attribution")
        if attribution:
            lines += [f"- Attributed AI runner minutes (estimate): {attribution['attributed_ai_runner_minutes']}; "
                      f"unattributed: {attribution['unattributed_ai_runner_minutes']}; "
                      f"attributed remediation attempts: {attribution['attributed_remediation_attempts']}",
                      f"- {attribution['note']}"]
        metrics = evidence.get("agent_metrics")
        if metrics:
            lines += [f"- Active agent seconds: attributed {metrics['attributed_agent_seconds']}; "
                      f"unattributed {metrics['unattributed_agent_seconds']}; "
                      f"PR metric files with errors: {len(metrics['errors'])}",
                      f"- {metrics['note']}"]
        lines += ["- A shared failure is a suspicion of a common cause, not proof; "
                  "list-reporter evidence carries no revision identity.", ""]
    lines += ["## Unknowns", *[f"- {k}: {v}" for k, v in report["unknown"].items()],
              "", "Source: GitHub REST API reads plus trusted PR comment markers. "
              "Single-commit merges are a proxy, not proof of first-pass success.",
              "The 11 December audit used a larger PR/run cohort and different definitions; "
              "recompute both before claiming any change. This report never claims a cost saving."]
    return "\n".join(lines) + "\n"


def collect(repo, since, until, ai_pattern, limit):
    owner = repo.split("/")[0]
    query = urlencode({"labels": "ai-task", "state": "all", "per_page": 100})
    issues = [i for i in compare.pages(f"repos/{repo}/issues?{query}")
              if not i.get("pull_request")
              and (i.get("user") or {}).get("login", "").lower() == "r0w4n"
              and since <= (i.get("created_at") or "")[:10] <= until]
    records = []
    for issue in issues[:limit]:
        prs = compare.pages(f"repos/{repo}/pulls?state=all&head={owner}:ai/issue-{issue['number']}")
        pr = prs[0] if prs else None
        issue_comments = compare.pages(f"repos/{repo}/issues/{issue['number']}/comments")
        claim, revision, claim_error = claimed_contract(
            issue_comments, repo, issue["number"], pr)
        comments = compare.pages(f"repos/{repo}/issues/{pr['number']}/comments") if pr else []
        # Commands after a merge cannot have intervened in its delivery.
        merged_at = (pr or {}).get("merged_at")
        delivery_comments = [c for c in comments if not merged_at or not c.get("created_at")
                             or c["created_at"] <= merged_at]
        facts = pr_facts(delivery_comments, (pr or {}).get("labels", []))
        records.append({
            "issue": issue["number"], "issue_url": issue.get("html_url"),
            "pr": pr["number"] if pr else None,
            "pr_url": pr.get("html_url") if pr else None,
            "pr_state": pr.get("state") if pr else None,
            "merged": bool(pr.get("merged_at")) if pr else False,
            "hours_to_merge": hours(issue.get("created_at"), pr.get("merged_at")) if pr else None,
            "hours_first_merge_attempt_to_merge": first_attempt_to_merge_hours(
                facts, (pr or {}).get("merged_at")),
            "terminal_reason": terminal_reason(pr, facts), "facts": facts,
            "complexity": complexity_record(
                issue.get("body"), claim, revision, claim_error)})
    runs = compare.pages(
        f"repos/{repo}/actions/runs?per_page=100&created={since}T00:00:00Z..{until}T23:59:59Z",
        "workflow_runs")
    return records, runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--since", required=True, help="YYYY-MM-DD inclusive")
    parser.add_argument("--until", required=True, help="YYYY-MM-DD inclusive")
    parser.add_argument("--limit-issues", type=int, default=100)
    parser.add_argument("--ai-workflow-regex", default=AI_WORKFLOW.pattern)
    parser.add_argument("--output", help="Write JSON here; Markdown goes to stdout")
    parser.add_argument("--test-results", action="append", default=[], metavar="DIR",
                        help="Hosted test-evidence artifact directory; repeatable, its name is the label")
    parser.add_argument("--test-results-pr", action="append", default=[], metavar="LABEL=PR",
                        help="Map an artifact label to a pull-request number for explicit attribution")
    parser.add_argument("--agent-metrics", action="append", default=[], metavar="PR=FILE",
                        help="CENTRAL_AGENT_METRICS log lines for one pull request; repeatable")
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
        parser.error("Expected owner/repository")
    for value in (args.since, args.until):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            parser.error("Dates must be YYYY-MM-DD")
    records, runs = collect(args.repo, args.since, args.until,
                            re.compile(args.ai_workflow_regex), args.limit_issues)
    report = summarise(records, runs, re.compile(args.ai_workflow_regex),
                       args.since, args.until, args.repo)
    if args.test_results:
        evidence = test_results.collect(args.test_results)
        mapping = {}
        for row in args.test_results_pr:
            label, separator, number = row.partition("=")
            if not separator or not label or not number.isdigit():
                parser.error("--test-results-pr expects LABEL=PR")
            mapping[label] = number
        evidence["attribution"] = attribute_test_evidence(
            evidence, records, runs, re.compile(args.ai_workflow_regex), mapping)
        report["test_evidence"] = evidence
    if args.agent_metrics:
        metrics = load_agent_metrics(args.agent_metrics)
        evidence = report.get("test_evidence")
        if evidence:
            attributed = {number for row in evidence["attribution"]["per_test"]
                          for number in row["prs"]}
            for row in metrics["by_pr"]:
                row["attributed"] = row["pr"] in attributed
            metrics["attributed_agent_seconds"] = round(
                sum(row["agent_seconds"] for row in metrics["by_pr"] if row["attributed"]), 1)
            metrics["unattributed_agent_seconds"] = round(
                sum(row["agent_seconds"] for row in metrics["by_pr"] if not row["attributed"]), 1)
            evidence["agent_metrics"] = metrics
        else:
            report["agent_metrics"] = metrics
    print(markdown(report))
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
