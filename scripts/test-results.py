#!/usr/bin/env python3
"""Normalise hosted test evidence into one bounded, versioned contract.

Supported real inputs (read-only, from Actions artifacts):

  quality-results/latest.json   Consumer QA check report (schemaVersion 1)
  quality-results/logs/*.log    Playwright list-reporter output

The contract records what the evidence actually says and marks the rest
unknown. It never infers a pass from a missing artifact, never treats a check
name as a test, and never copies raw log text or ANSI output.
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
MAX_INPUTS = 200
MAX_RECORDS = 20_000
MAX_INPUT_BYTES = 20_000_000
MAX_TEXT = 300
PLAYWRIGHT = re.compile(
    r"^\s*(?P<mark>[✓✘×])\s+(?P<index>\d+)\s+\[(?P<project>[^\]]+)\]\s+›\s+"
    r"(?P<file>[^\s:]+):(?P<line>\d+):(?P<column>\d+)\s+›\s+(?P<name>.+?)"
    r"\s+\((?P<duration>[\d.]+)(?P<unit>ms|s|m)\)\s*$")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def clean(value, limit=MAX_TEXT):
    text = " ".join(ANSI.sub("", str(value or "")).split())
    return "".join(ch for ch in text if ch.isprintable())[:limit]


def duration_ms(value, unit):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    factor = {"ms": 1, "s": 1000, "m": 60_000}[unit]
    return int(number * factor)


def parse_playwright(path, text):
    """Flat records from Playwright's list reporter; attempts are per identity."""
    records = []
    attempts = Counter()
    for line in text.splitlines():
        match = PLAYWRIGHT.match(ANSI.sub("", line))
        if not match:
            continue
        test = clean(match["file"]) + "::" + clean(match["name"])
        key = (test, clean(match["project"]))
        attempts[key] += 1
        records.append({
            "kind": "test", "test": test, "project": key[1],
            "line": int(match["line"]),
            "status": "failed" if match["mark"] in "✘×" else "passed",
            "attempt": attempts[key],
            "duration_ms": duration_ms(match["duration"], match["unit"]),
            "source": str(path),
        })
    return records


def parse_qa_report(path, text):
    """Check-level records plus the report's own observation times."""
    try:
        doc = json.loads(text)
    except ValueError:
        return [], {}
    if (not isinstance(doc, dict) or doc.get("schemaVersion") != 1
            or not isinstance(doc.get("results"), list)):
        return [], {}
    records = []
    for row in doc["results"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        records.append({
            "kind": "check", "check": clean(row["name"]),
            "label": clean(row.get("label")),
            "status": clean(row.get("status")),
            "mandatory": bool(row.get("mandatory")),
            "duration_ms": row.get("durationMs") if type(row.get("durationMs")) is int else None,
            "source": str(path),
        })
    meta = {"started_at": clean(doc.get("startedAt")) or None,
            "finished_at": clean(doc.get("finishedAt")) or None}
    return records, meta


def meta_for(metadata, label):
    value = (metadata or {}).get(label)
    return value if isinstance(value, dict) else {}


def classify(rows, metadata=None):
    by_label = {}
    for row in rows:
        by_label.setdefault(row["label"], []).append(row)
    labels = sorted(by_label)
    sequences = {label: [row["status"] for row in
                         sorted(by_label[label], key=lambda row: row["attempt"])]
                 for label in labels}
    failure_to_pass = [label for label, seq in sequences.items()
                       if any(before == "failed" and after == "passed"
                              for before, after in zip(seq, seq[1:]))]
    failed_labels = [label for label, seq in sequences.items() if "failed" in seq]
    passed_labels = [label for label, seq in sequences.items()
                     if all(status == "passed" for status in seq)]
    max_attempts = max((len(seq) for seq in sequences.values()), default=0)
    if failure_to_pass:
        label = failure_to_pass[0]
        info = meta_for(metadata, label)
        if int(info.get("run_attempt") or 1) > 1:
            kind = "workflow-rerun"
        elif len(by_label[label]) > 1:
            kind = "test-retry"
        else:
            kind = "unverified-failure-to-pass"
    elif failed_labels and passed_labels:
        # A pass in another label is only same-revision evidence when the
        # caller supplied a revision for every participating label.
        revisions = {meta_for(metadata, label).get("revision")
                     for label in failed_labels + passed_labels}
        if None in revisions or "" in revisions:
            kind = "unverified-failure-to-pass"
        elif len(revisions) == 1:
            kind = "same-revision-rerun"
        else:
            kind = "different-revision-pass"
    elif len(failed_labels) >= 2:
        kind = "shared-failure"
    elif failed_labels:
        kind = "persistent-failure"
    elif max_attempts == 1:
        kind = "passed-first-attempt"
    else:
        kind = "passed-after-retry"
    category = {
        "test-retry": "harness-or-flake",
        "workflow-rerun": "harness-or-flake",
        "same-revision-rerun": "harness-or-flake",
        "unverified-failure-to-pass": "unknown",
        "different-revision-pass": "changed-revision",
        "shared-failure": "shared-test-failure",
        "persistent-failure": "test-failure",
    }.get(kind, "passed")
    return {"test": rows[0]["test"], "project": rows[0]["project"],
            "attempts": max_attempts, "occurrences": len(rows), "labels": labels,
            "first": rows[0]["status"], "final": rows[-1]["status"],
            "classification": kind, "category": category,
            "failing_prs": len(set(failed_labels) | set(failure_to_pass)),
            "affected_prs": len(labels),
            "duration_ms": sum(row["duration_ms"] or 0 for row in rows)}


def check_category(row):
    name = row["check"]
    if row["status"] == "cancelled":
        return "cancelled"
    if re.search(r"(?i)codeql|security|audit|dependency-review", name):
        return "security-advisory"
    if row["status"] == "failed":
        return "check-failure"
    return "check-passed" if row["status"] == "passed" else "check-unknown"


def aggregate(records, metadata=None):
    grouped = {}
    for row in records:
        if row.get("kind") == "test":
            grouped.setdefault((row["test"], row["project"]), []).append(row)
    tests = []
    for key in sorted(grouped):
        rows = sorted(grouped[key], key=lambda row: (row["label"], row["attempt"]))
        tests.append(classify(rows, metadata))
    checks = [{**{key: row[key] for key in ("check", "label", "status", "mandatory",
                                            "duration_ms", "source")},
               "category": check_category(row)}
              for row in records if row.get("kind") == "check"]
    counts = Counter(row["classification"] for row in tests)
    categories = Counter(row["category"] for row in tests + checks)
    # Per-label observed coverage. A label with fewer tests is not zero: it is
    # a partial history and stays visible as such.
    coverage = {}
    for row in records:
        if row.get("kind") != "test":
            continue
        entry = coverage.setdefault(row["label"], {"tests": set(), "failed": set(),
                                                   "started_at": None})
        entry["tests"].add((row["test"], row["project"]))
        if row["status"] == "failed":
            entry["failed"].add((row["test"], row["project"]))
        stamp = row.get("started_at")
        if stamp and (entry["started_at"] is None or stamp < entry["started_at"]):
            entry["started_at"] = stamp
    label_rows = [{"label": label, "tests": len(value["tests"]),
                   "failed": len(value["failed"]), "started_at": value["started_at"],
                   "failure_rate": (round(len(value["failed"]) / len(value["tests"]), 4)
                                    if value["tests"] else None)}
                  for label, value in sorted(coverage.items())]
    # Chronological where the QA report supplies a time; unknown times sort last
    # and are never assigned a fabricated timestamp.
    trend = sorted(label_rows, key=lambda row: (row["started_at"] is None,
                                                row["started_at"] or "", row["label"]))
    # Renamed tests are reported as candidates and never merged into one
    # identity: the same file/line can legitimately host a different test.
    sites = {}
    for row in records:
        if row.get("kind") != "test" or "::" not in row["test"]:
            continue
        file, name = row["test"].split("::", 1)
        sites.setdefault((row["project"], file, row["line"]), set()).add(name)
    renames = [{"project": key[0], "file": key[1], "line": key[2], "names": sorted(names)}
               for key, names in sorted(sites.items()) if len(names) > 1][:50]
    failure_kinds = {"test-retry", "workflow-rerun", "same-revision-rerun",
                     "unverified-failure-to-pass"}
    return tests, checks, {
        "tests": len(tests),
        "classification": dict(sorted(counts.items())),
        "categories": dict(sorted(categories.items())),
        "checks": len(checks),
        "failing_checks": sum(row["status"] == "failed" for row in checks),
        "failed_tests": sum(row["final"] == "failed" for row in tests),
        "failure_to_pass": sum(1 for row in tests if row["classification"] in failure_kinds),
        "labels": label_rows,
        "trend": trend,
        "rename_candidates": renames,
    }


def collect(directories, metadata=None):
    inputs, records, unknowns = [], [], []
    truncated = False
    for entry in directories:
        root = Path(entry)
        label = clean(root.name)
        if not root.is_dir():
            unknowns.append({"path": str(root), "reason": "artifact directory is missing"})
            continue
        found = False
        for path in sorted(root.rglob("*")):
            if len(inputs) >= MAX_INPUTS:
                truncated = True
                break
            if not path.is_file() or path.suffix not in (".json", ".log"):
                continue
            size = path.stat().st_size
            if size > MAX_INPUT_BYTES:
                unknowns.append({"path": str(path), "reason": "input exceeds the size bound"})
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if path.name == "latest.json" and path.parent.name == "quality-results":
                rows, meta = parse_qa_report(path, text)
                kind = "qa-report"
            elif path.suffix == ".log":
                rows = parse_playwright(path, text)
                meta = {}
                kind = "playwright-list"
            else:
                continue
            if not rows and not meta:
                continue
            found = True
            for row in rows:
                row["label"] = label
                if meta.get("started_at"):
                    row["started_at"] = meta["started_at"]
            inputs.append({"path": str(path), "kind": kind, "bytes": size,
                           "records": len(rows), **meta})
            records.extend(rows)
            if len(records) > MAX_RECORDS:
                records = records[:MAX_RECORDS]
                truncated = True
        if not found:
            unknowns.append({"path": str(root), "reason": "no supported evidence found"})
    tests, checks, summary = aggregate(records, metadata)
    return {"schema": SCHEMA, "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "inputs": inputs, "tests": tests, "checks": checks, "summary": summary,
            "unknowns": unknowns, "truncated": truncated,
            "limits": {"max_inputs": MAX_INPUTS, "max_records": MAX_RECORDS,
                       "max_input_bytes": MAX_INPUT_BYTES},
            "notes": ["Playwright list output has no per-test revision or run identity; "
                      "cross-revision comparability is unknown unless the caller labels inputs.",
                      "A repeated identical line is counted as the next attempt; the log "
                      "format does not distinguish a retry from a duplicate report."]}


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", action="append", default=[], required=True,
                        metavar="DIR", help="artifact directory; its name is the evidence label")
    parser.add_argument("--output", required=True, help="normalised contract JSON")
    parser.add_argument("--metadata", help="JSON object mapping artifact label to "
                                           "{revision, run_attempt} for comparability")
    args = parser.parse_args(argv[1:])
    metadata = None
    if args.metadata:
        metadata = json.loads(Path(args.metadata).read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            parser.error("--metadata must be a JSON object")
    report = collect(args.artifacts, metadata)
    Path(args.output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    summary = report["summary"]
    print(f"test-results: tests={summary['tests']} failed={summary['failed_tests']} "
          f"failure_to_pass={summary['failure_to_pass']} checks={summary['checks']} "
          f"unknown={len(report['unknowns'])} truncated={str(report['truncated']).lower()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
