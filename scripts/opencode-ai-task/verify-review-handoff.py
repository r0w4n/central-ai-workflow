#!/usr/bin/env python3
"""Validate a review-chain handoff before the existing revision pipeline may run."""
import json
import os
import re
import sys
import subprocess
import hashlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adversarial-review"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from assessments import STATUSES as ASSESSMENT_STATUSES
from recovery_policy import verify_origin
import review

def require(ok):
    if not ok:
        raise ValueError("Invalid automatic review handoff")

def verify(p, c, event, env, live_origin=None):
    n, round_number = env["PR_NUMBER"], env["AUTO_REVIEW_ROUND"]
    require(re.fullmatch(r"[1-9][0-9]*", n) and round_number in ("1", "2"))
    require(str(p["number"]) == n and p["state"] == "open" and not p["merged"])
    require(p["base"]["ref"] == env["APPROVED_BASE_BRANCH"] and
            p["head"]["repo"]["full_name"] == env["REPOSITORY"] and
            p["user"]["login"] == env["EXPECTED_PR_AUTHOR"] and
            re.fullmatch(r"ai/issue-[1-9][0-9]*", p["head"]["ref"]))
    run, attempt = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    require(re.fullmatch(r"[1-9][0-9]*", run) and attempt == "1")
    if env["GITHUB_EVENT_NAME"] == "pull_request_target":
        require(event["action"] == "opened" and str(event["number"]) == n and
                event["pull_request"]["user"]["login"] == env["EXPECTED_PR_AUTHOR"])
    elif env["GITHUB_EVENT_NAME"] == "issue_comment":
        require(event["action"] == "created" and str(event["issue"]["number"]) == n and
                event["issue"].get("pull_request") and event["sender"]["login"] == env["REQUIRED_AUTHOR"] and
                event["comment"]["user"]["type"] == "User" and
                event["comment"]["user"]["login"] == env["REQUIRED_AUTHOR"] and
                event["comment"]["body"].strip() == "/ai review")
        require(isinstance(live_origin, dict) and live_origin["id"] == event["comment"]["id"] and
                live_origin["user"]["login"] == env["REQUIRED_AUTHOR"] and live_origin["user"]["type"] == "User" and
                live_origin["issue_url"] == f"https://api.github.com/repos/{env['REPOSITORY']}/issues/{n}" and
                live_origin["created_at"] == live_origin["updated_at"] and live_origin["body"].strip() == "/ai review")
    elif env["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        verify_origin(p, event, env, live_origin)
    else:
        require(False)
    require(c["user"]["login"] == "github-actions[bot]" and c["user"]["type"] == "Bot" and
            c["issue_url"] == f"https://api.github.com/repos/{env['REPOSITORY']}/issues/{n}" and
            str(c["id"]) == env["COMMENT_ID"] and c["created_at"] == c["updated_at"])
    head, base = p["head"]["sha"], p["base"]["sha"]
    require(re.fullmatch(r"[0-9a-f]{40}", head) and re.fullmatch(r"[0-9a-f]{40}", base))
    marker, sep, payload = c["body"].partition("\n")
    record = re.fullmatch(
        r"<!-- central-ai-chain-handoff run=([1-9][0-9]*) attempt=1 round=([1-2]) "
        r"head=([0-9a-f]{40}) base=([0-9a-f]{40}) -->", marker)
    require(sep and record and record[1] == run and record[2] == round_number
            and record[3] == head)
    # The handoff comment is immutable and was written against the base pinned
    # when the chain started. The live base may only have advanced since then:
    # the shared ancestry contract accepts containment, never divergence.
    marker_base = record[4]
    require(marker_base == base or review.base_contains(marker_base, base))
    require(len(payload.encode()) <= 40000)
    obj = json.loads(payload)
    require(isinstance(obj, dict) and set(obj) in ({"findings", "requirements"},
            {"findings", "requirements", "prior_attempts"}))
    historical = []
    if "prior_attempts" in obj:
        require(isinstance(obj["prior_attempts"], list) and len(obj["prior_attempts"]) <= 2)
        for attempt_record in obj["prior_attempts"]:
            require(isinstance(attempt_record, dict) and set(attempt_record) ==
                    {"assessment_record_id", "head", "criteria"} and
                    type(attempt_record["assessment_record_id"]) is int and
                    attempt_record["assessment_record_id"] > 0 and
                    re.fullmatch(r"[0-9a-f]{40}", attempt_record["head"]) and
                    isinstance(attempt_record["criteria"], list) and len(attempt_record["criteria"]) <= 60)
            for row in attempt_record["criteria"]:
                # History is context, not an authorisation: accept every
                # canonical assessment status, then map each row to the
                # current actionable requirement that justifies this handoff.
                require(isinstance(row, dict) and set(row) == {"criterion_id", "status", "correction"} and
                        re.fullmatch(r"AC-[0-9a-f]{12}", row["criterion_id"]) and
                        row["status"] in ASSESSMENT_STATUSES and
                        isinstance(row["correction"], str) and len(row["correction"]) <= 2000)
                historical.append(row["criterion_id"])
    findings, requirements = obj["findings"], obj["requirements"]
    require(isinstance(findings, list) and isinstance(requirements, list) and
            len(findings) <= 30 and len(requirements) <= 60 and bool(findings or requirements))
    actionable = set()
    for f in findings:
        require(isinstance(f, dict) and set(f) == {"severity", "priority", "path", "line", "evidence", "impact", "correction"} and
                (f["priority"], f["severity"]) in (("P0", "critical"), ("P1", "high"),
                                                       ("P2", "medium"), ("P3", "low")) and
                type(f["line"]) is int and f["line"] > 0 and
                all(isinstance(f[k], str) and f[k].strip() for k in ("path", "evidence", "impact", "correction")))
    for c in requirements:
        require(isinstance(c, dict) and set(c) in (
                    {"requirement", "source", "status", "evidence", "correction", "priority"},
                    {"requirement", "source", "status", "evidence", "correction", "priority", "criterion_id"},
                    {"requirement", "source", "status", "evidence", "correction", "priority", "criterion_id", "evidence_gap", "proposed_correction"}) and
                c["priority"] == "P1" and c["status"] in ("unmet", "unverified") and
                all(isinstance(c[k], str) and c[k].strip() for k in ("requirement", "source", "evidence", "correction")))
        if c["status"] == "unverified":
            require(c.get("evidence_gap") == c["evidence"] and
                    c.get("proposed_correction") == c["correction"])
        if "criterion_id" in c:
            stable = "AC-" + hashlib.sha256((c["source"].strip().casefold() + "\0" +
                " ".join(c["requirement"].split()).casefold()).encode()).hexdigest()[:12]
            require(c["criterion_id"] == stable)
            actionable.add(stable)
    require(set(historical) <= actionable)

if __name__ == "__main__":
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        origin = None
        if os.environ["GITHUB_EVENT_NAME"] == "issue_comment":
            cid = event["comment"]["id"]
            require(type(cid) is int and cid > 0)
            origin = json.loads(subprocess.check_output(["gh", "api",
                f"repos/{os.environ['REPOSITORY']}/issues/comments/{cid}"], timeout=30))
        elif os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
            cid = event.get("inputs", {}).get("reservation_id", "")
            require(re.fullmatch(r"[1-9][0-9]*", cid))
            origin = json.loads(subprocess.check_output(["gh", "api",
                f"repos/{os.environ['REPOSITORY']}/issues/comments/{cid}"], timeout=30))
        verify(json.loads(os.environ["PR_DATA"]), json.loads(os.environ["COMMENT_DATA"]), event, os.environ, origin)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print("Automatic review handoff refused.", file=sys.stderr)
        sys.exit(1)
