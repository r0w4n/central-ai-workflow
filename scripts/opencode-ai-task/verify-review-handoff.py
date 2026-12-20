#!/usr/bin/env python3
"""Validate a review-chain handoff before the existing revision pipeline may run.

Every rejection names the exact sub-check and its expected and actual values so
a failure is diagnosable from the run output without job-log archaeology.
"""
import json
import os
import re
import sys
import subprocess
import hashlib
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_MODULE_DIRS = (_HERE.parent / "adversarial-review", _HERE)
for _directory in _MODULE_DIRS:
    sys.path.insert(0, str(_directory))
try:
    from assessments import STATUSES as ASSESSMENT_STATUSES
    from recovery_policy import verify_origin
    import review
except ImportError as exc:  # fail with the missing module, never an opaque traceback
    _expected = "every module imported by verify-review-handoff.py present beside it"
    _actual = {"missing_module": exc.name or str(exc),
               "searched": [str(d) for d in _MODULE_DIRS]}
    print(
        "::error::Review handoff validator cannot import its trusted dependency "
        f"{exc.name or exc}: searched {', '.join(str(d) for d in _MODULE_DIRS)}. "
        "The trusted snapshot must contain this script and every module it imports.",
        file=sys.stderr)
    print(f"REVIEW_HANDOFF_REJECTED check=trusted_dependency_import "
          f"expected={_expected} actual={json.dumps(_actual, sort_keys=True)}", file=sys.stderr)
    raise SystemExit(2)


class HandoffError(ValueError):
    """A named handoff sub-check failed, with the values that disagreed."""

    def __init__(self, check, expected, actual):
        self.check, self.expected, self.actual = check, expected, actual
        super().__init__(
            f"review handoff rejected at {check}: "
            f"expected {brief(expected)}, actual {brief(actual)}")


def brief(value, limit=300):
    try:
        text = json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text)} chars)"


def require(ok, check, expected, actual):
    if not ok:
        raise HandoffError(check, expected, actual)


def verify(p, c, event, env, live_origin=None):
    n, round_number = env["PR_NUMBER"], env["AUTO_REVIEW_ROUND"]
    require(re.fullmatch(r"[1-9][0-9]*", n) and round_number in ("1", "2"),
            "review_round_identity",
            {"pr_number": "positive integer", "auto_review_round": ["1", "2"]},
            {"pr_number": n, "auto_review_round": round_number})
    require(str(p["number"]) == n and p["state"] == "open" and not p["merged"],
            "pull_request_identity",
            {"number": n, "state": "open", "merged": False},
            {"number": p["number"], "state": p["state"], "merged": p["merged"]})
    require(p["base"]["ref"] == env["APPROVED_BASE_BRANCH"] and
            p["head"]["repo"]["full_name"] == env["REPOSITORY"] and
            p["user"]["login"] == env["EXPECTED_PR_AUTHOR"] and
            re.fullmatch(r"ai/issue-[1-9][0-9]*", p["head"]["ref"]),
            "pull_request_provenance",
            {"base_ref": env["APPROVED_BASE_BRANCH"], "head_repository": env["REPOSITORY"],
             "author": env["EXPECTED_PR_AUTHOR"], "head_branch": "ai/issue-<number>"},
            {"base_ref": p["base"]["ref"], "head_repository": p["head"]["repo"]["full_name"],
             "author": p["user"]["login"], "head_branch": p["head"]["ref"]})
    run, attempt = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    require(re.fullmatch(r"[1-9][0-9]*", run) and attempt == "1",
            "run_identity",
            {"run_id": "positive integer", "run_attempt": "1"},
            {"run_id": run, "run_attempt": attempt})
    if env["GITHUB_EVENT_NAME"] == "pull_request_target":
        require(event["action"] == "opened" and str(event["number"]) == n and
                event["pull_request"]["user"]["login"] == env["EXPECTED_PR_AUTHOR"],
                "trusted_event",
                {"event": "pull_request_target", "action": "opened", "number": n,
                 "author": env["EXPECTED_PR_AUTHOR"]},
                {"event": env["GITHUB_EVENT_NAME"], "action": event.get("action"),
                 "number": event.get("number"),
                 "author": (event.get("pull_request") or {}).get("user", {}).get("login")})
    elif env["GITHUB_EVENT_NAME"] == "issue_comment":
        require(event["action"] == "created" and str(event["issue"]["number"]) == n and
                event["issue"].get("pull_request") and event["sender"]["login"] == env["REQUIRED_AUTHOR"] and
                event["comment"]["user"]["type"] == "User" and
                event["comment"]["user"]["login"] == env["REQUIRED_AUTHOR"] and
                event["comment"]["body"].strip() == "/ai review",
                "trusted_event",
                {"event": "issue_comment", "action": "created", "number": n,
                 "author": env["REQUIRED_AUTHOR"], "body": "/ai review"},
                {"event": env["GITHUB_EVENT_NAME"], "action": event.get("action"),
                 "number": (event.get("issue") or {}).get("number"),
                 "is_pull_request": bool((event.get("issue") or {}).get("pull_request")),
                 "sender": (event.get("sender") or {}).get("login"),
                 "comment_user": ((event.get("comment") or {}).get("user") or {}).get("login"),
                 "comment_user_type": ((event.get("comment") or {}).get("user") or {}).get("type"),
                 "body": ((event.get("comment") or {}).get("body") or "").strip()[:80]})
        require(isinstance(live_origin, dict) and live_origin["id"] == event["comment"]["id"] and
                live_origin["user"]["login"] == env["REQUIRED_AUTHOR"] and live_origin["user"]["type"] == "User" and
                live_origin["issue_url"] == f"https://api.github.com/repos/{env['REPOSITORY']}/issues/{n}" and
                live_origin["created_at"] == live_origin["updated_at"] and live_origin["body"].strip() == "/ai review",
                "live_review_command_origin",
                {"id": event["comment"]["id"], "author": env["REQUIRED_AUTHOR"],
                 "user_type": "User",
                 "issue_url": f"https://api.github.com/repos/{env['REPOSITORY']}/issues/{n}",
                 "edited": False, "body": "/ai review"},
                {"id": (live_origin or {}).get("id"),
                 "author": ((live_origin or {}).get("user") or {}).get("login"),
                 "user_type": ((live_origin or {}).get("user") or {}).get("type"),
                 "issue_url": (live_origin or {}).get("issue_url"),
                 "created_at": (live_origin or {}).get("created_at"),
                 "updated_at": (live_origin or {}).get("updated_at"),
                 "body": ((live_origin or {}).get("body") or "").strip()[:80]})
    elif env["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        try:
            verify_origin(p, event, env, live_origin)
        except ValueError as exc:
            raise HandoffError("dispatch_origin", "trusted dispatch origin", str(exc)) from exc
    else:
        require(False, "trusted_event",
                {"event": ["pull_request_target", "issue_comment", "workflow_dispatch"]},
                {"event": env["GITHUB_EVENT_NAME"]})
    require(c["user"]["login"] == "github-actions[bot]" and c["user"]["type"] == "Bot" and
            c["issue_url"] == f"https://api.github.com/repos/{env['REPOSITORY']}/issues/{n}" and
            str(c["id"]) == env["COMMENT_ID"] and c["created_at"] == c["updated_at"],
            "handoff_comment_identity",
            {"author": "github-actions[bot]", "user_type": "Bot",
             "issue_url": f"https://api.github.com/repos/{env['REPOSITORY']}/issues/{n}",
             "comment_id": env["COMMENT_ID"], "edited": False},
            {"author": (c.get("user") or {}).get("login"),
             "user_type": (c.get("user") or {}).get("type"),
             "issue_url": c.get("issue_url"), "comment_id": c.get("id"),
             "created_at": c.get("created_at"), "updated_at": c.get("updated_at")})
    head, base = p["head"]["sha"], p["base"]["sha"]
    require(re.fullmatch(r"[0-9a-f]{40}", head) and re.fullmatch(r"[0-9a-f]{40}", base),
            "pinned_shas", {"head": "40 hex characters", "base": "40 hex characters"},
            {"head": head, "base": base})
    marker, sep, payload = c["body"].partition("\n")
    record = re.fullmatch(
        r"<!-- central-ai-chain-handoff run=([1-9][0-9]*) attempt=1 round=([1-2]) "
        r"head=([0-9a-f]{40}) base=([0-9a-f]{40}) -->", marker)
    require(sep and record, "handoff_marker",
            {"first_line": "central-ai-chain-handoff marker", "payload_separator": True},
            {"first_line": brief(marker, 160), "payload_separator": bool(sep)})
    require(record[1] == run and record[2] == round_number and record[3] == head,
            "handoff_marker_binding",
            {"run": run, "round": round_number, "head": head},
            {"run": record[1], "round": record[2], "head": record[3]})
    # The handoff comment is immutable and was written against the base pinned
    # when the chain started. The live base may only have advanced since then:
    # the shared ancestry contract accepts containment, never divergence.
    marker_base = record[4]
    if marker_base == base:
        contained = True
    else:
        try:
            contained = review.base_contains(marker_base, base)
        except Exception as exc:  # diagnostics only; the check still fails closed
            raise HandoffError(
                "handoff_base_containment",
                {"reviewed_base": marker_base, "live_base": base,
                 "relation": "reviewed base is the live base or its ancestor"},
                f"could not compare bases: {type(exc).__name__}: {exc}") from exc
    require(contained, "handoff_base_containment",
            {"reviewed_base": marker_base, "live_base": base,
             "relation": "reviewed base is the live base or its ancestor"},
            {"reviewed_base": marker_base, "live_base": base, "contained": contained})
    require(len(payload.encode()) <= 40000, "handoff_payload_size",
            {"max_bytes": 40000}, {"bytes": len(payload.encode())})
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise HandoffError("handoff_payload_json", "a JSON object",
                           f"{exc}: {brief(payload, 200)}") from exc
    require(isinstance(obj, dict) and set(obj) in ({"findings", "requirements"},
            {"findings", "requirements", "prior_attempts"}),
            "handoff_payload_shape",
            {"keys": ["findings", "requirements", "prior_attempts (optional)"]},
            {"keys": sorted(obj) if isinstance(obj, dict) else type(obj).__name__})
    historical = []
    if "prior_attempts" in obj:
        require(isinstance(obj["prior_attempts"], list) and len(obj["prior_attempts"]) <= 2,
                "prior_attempts", {"type": "list", "max_length": 2},
                {"type": type(obj["prior_attempts"]).__name__,
                 "length": len(obj["prior_attempts"]) if isinstance(obj["prior_attempts"], list) else None})
        for index, attempt_record in enumerate(obj["prior_attempts"]):
            require(isinstance(attempt_record, dict) and set(attempt_record) ==
                    {"assessment_record_id", "head", "criteria"} and
                    type(attempt_record["assessment_record_id"]) is int and
                    attempt_record["assessment_record_id"] > 0 and
                    re.fullmatch(r"[0-9a-f]{40}", attempt_record["head"]) and
                    isinstance(attempt_record["criteria"], list) and len(attempt_record["criteria"]) <= 60,
                    "prior_attempt_record",
                    {"index": index, "keys": ["assessment_record_id", "head", "criteria"],
                     "assessment_record_id": "positive integer", "head": "40 hex characters",
                     "criteria": "list of at most 60"},
                    {"index": index,
                     "keys": sorted(attempt_record) if isinstance(attempt_record, dict) else type(attempt_record).__name__,
                     "assessment_record_id": attempt_record.get("assessment_record_id") if isinstance(attempt_record, dict) else None,
                     "head": attempt_record.get("head") if isinstance(attempt_record, dict) else None,
                     "criteria_length": len(attempt_record.get("criteria", [])) if isinstance(attempt_record, dict) and isinstance(attempt_record.get("criteria"), list) else None})
            for row_index, row in enumerate(attempt_record["criteria"]):
                # History is context, not an authorisation: accept every
                # canonical assessment status, then map each row to the
                # current actionable requirement that justifies this handoff.
                require(isinstance(row, dict) and set(row) == {"criterion_id", "status", "correction"} and
                        re.fullmatch(r"AC-[0-9a-f]{12}", row["criterion_id"]) and
                        row["status"] in ASSESSMENT_STATUSES and
                        isinstance(row["correction"], str) and len(row["correction"]) <= 2000,
                        "prior_attempt_criterion",
                        {"index": [index, row_index], "keys": ["criterion_id", "status", "correction"],
                         "criterion_id": "AC-<12 hex>", "status": list(ASSESSMENT_STATUSES),
                         "correction": "string of at most 2000"},
                        {"index": [index, row_index],
                         "keys": sorted(row) if isinstance(row, dict) else type(row).__name__,
                         "criterion_id": row.get("criterion_id") if isinstance(row, dict) else None,
                         "status": row.get("status") if isinstance(row, dict) else None,
                         "correction_length": len(row.get("correction", "")) if isinstance(row, dict) and isinstance(row.get("correction"), str) else None})
                historical.append(row["criterion_id"])
    findings, requirements = obj["findings"], obj["requirements"]
    require(isinstance(findings, list) and isinstance(requirements, list) and
            len(findings) <= 30 and len(requirements) <= 60 and bool(findings or requirements),
            "handoff_work_shape",
            {"findings": "list of at most 30", "requirements": "list of at most 60",
             "non_empty": True},
            {"findings_type": type(findings).__name__,
             "findings_length": len(findings) if isinstance(findings, list) else None,
             "requirements_type": type(requirements).__name__,
             "requirements_length": len(requirements) if isinstance(requirements, list) else None})
    actionable = set()
    for index, f in enumerate(findings):
        require(isinstance(f, dict) and set(f) == {"severity", "priority", "path", "line", "evidence", "impact", "correction"} and
                (f["priority"], f["severity"]) in (("P0", "critical"), ("P1", "high"),
                                                       ("P2", "medium"), ("P3", "low")) and
                type(f["line"]) is int and f["line"] > 0 and
                all(isinstance(f[k], str) and f[k].strip() for k in ("path", "evidence", "impact", "correction")),
                "finding_record",
                {"index": index, "keys": ["severity", "priority", "path", "line", "evidence", "impact", "correction"],
                 "priority_severity": [["P0", "critical"], ["P1", "high"], ["P2", "medium"], ["P3", "low"]],
                 "line": "positive integer", "text_fields_non_empty": ["path", "evidence", "impact", "correction"]},
                {"index": index, "keys": sorted(f) if isinstance(f, dict) else type(f).__name__,
                 "priority": f.get("priority") if isinstance(f, dict) else None,
                 "severity": f.get("severity") if isinstance(f, dict) else None,
                 "line": f.get("line") if isinstance(f, dict) else None,
                 "empty_text_fields": [k for k in ("path", "evidence", "impact", "correction")
                                       if isinstance(f, dict) and not (isinstance(f.get(k), str) and f.get(k).strip())] if isinstance(f, dict) else None})
    for index, row in enumerate(requirements):
        require(isinstance(row, dict) and set(row) in (
                    {"requirement", "source", "status", "evidence", "correction", "priority"},
                    {"requirement", "source", "status", "evidence", "correction", "priority", "criterion_id"},
                    {"requirement", "source", "status", "evidence", "correction", "priority", "criterion_id", "evidence_gap", "proposed_correction"}) and
                row["priority"] == "P1" and row["status"] in ("unmet", "unverified") and
                all(isinstance(row[k], str) and row[k].strip() for k in ("requirement", "source", "evidence", "correction")),
                "requirement_record",
                {"index": index, "keys": ["requirement", "source", "status", "evidence", "correction", "priority",
                                          "criterion_id (optional)", "evidence_gap+proposed_correction (unverified only)"],
                 "priority": "P1", "status": ["unmet", "unverified"],
                 "text_fields_non_empty": ["requirement", "source", "evidence", "correction"]},
                {"index": index, "keys": sorted(row) if isinstance(row, dict) else type(row).__name__,
                 "priority": row.get("priority") if isinstance(row, dict) else None,
                 "status": row.get("status") if isinstance(row, dict) else None,
                 "empty_text_fields": [k for k in ("requirement", "source", "evidence", "correction")
                                       if isinstance(row, dict) and not (isinstance(row.get(k), str) and row.get(k).strip())] if isinstance(row, dict) else None})
        if row["status"] == "unverified":
            require(row.get("evidence_gap") == row["evidence"] and
                    row.get("proposed_correction") == row["correction"],
                    "requirement_evidence_gap",
                    {"evidence_gap": row["evidence"], "proposed_correction": row["correction"]},
                    {"evidence_gap": row.get("evidence_gap"),
                     "proposed_correction": row.get("proposed_correction")})
        if "criterion_id" in row:
            stable = "AC-" + hashlib.sha256((row["source"].strip().casefold() + "\0" +
                " ".join(row["requirement"].split()).casefold()).encode()).hexdigest()[:12]
            require(row["criterion_id"] == stable,
                    "criterion_id_binding",
                    {"index": index, "criterion_id": stable},
                    {"index": index, "criterion_id": row["criterion_id"]})
            actionable.add(stable)
    require(set(historical) <= actionable, "history_maps_to_actionable",
            {"prior_attempt_criteria_subset_of": sorted(actionable)},
            {"prior_attempt_criteria": sorted(set(historical)),
             "unmapped": sorted(set(historical) - actionable)})


if __name__ == "__main__":
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        origin = None
        if os.environ["GITHUB_EVENT_NAME"] == "issue_comment":
            cid = event["comment"]["id"]
            require(type(cid) is int and cid > 0, "reservation_comment_id",
                    {"comment_id": "positive integer"}, {"comment_id": cid})
            origin = json.loads(subprocess.check_output(["gh", "api",
                f"repos/{os.environ['REPOSITORY']}/issues/comments/{cid}"], timeout=30))
        elif os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
            cid = event.get("inputs", {}).get("reservation_id", "")
            require(re.fullmatch(r"[1-9][0-9]*", cid), "reservation_comment_id",
                    {"reservation_id": "positive integer"}, {"reservation_id": cid})
            origin = json.loads(subprocess.check_output(["gh", "api",
                f"repos/{os.environ['REPOSITORY']}/issues/comments/{cid}"], timeout=30))
        verify(json.loads(os.environ["PR_DATA"]), json.loads(os.environ["COMMENT_DATA"]), event, os.environ, origin)
    except HandoffError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        print(f"REVIEW_HANDOFF_REJECTED check={exc.check} "
              f"expected={brief(exc.expected, 1000)} actual={brief(exc.actual, 1000)}", file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        actual = {"exception": type(exc).__name__, "detail": str(exc)}
        print(f"::error::Automatic review handoff refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        print("REVIEW_HANDOFF_REJECTED check=unexpected_exception "
              f"expected=a valid trusted handoff payload and environment actual={brief(actual, 1000)}",
              file=sys.stderr)
        sys.exit(1)
