#!/usr/bin/env python3
"""Validate and record out-of-scope findings reported by a coding agent.

The agent summary is untrusted data. Only a strict, bounded machine-readable
block is considered, and every field is validated with the same contract as the
independent review. A malformed or ineligible report is rejected with a static
warning and never blocks delivery. At most one deduplicated record is posted.
No issue is created and no label is applied by this path.
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adversarial-review"))
import review  # noqa: E402

MARKER = "<!-- central-ai-agent-out-of-scope v=1 "
BLOCK = review.re.compile(r"<!--\s*central-ai-agent-out-of-scope\s*\n(.*?)\n\s*-->", review.re.S)
MAX_BLOCK = 20_000
RECORD = review.re.compile(r"^<!-- central-ai-agent-out-of-scope v=1 fingerprints=([0-9a-f,]*) -->$")


def extract(text):
    matches = BLOCK.findall(text or "")
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("multiple out-of-scope blocks")
    payload = matches[0].strip()
    if len(payload.encode()) > MAX_BLOCK:
        raise ValueError("out-of-scope block too large")
    rows = json.loads(payload)
    if not isinstance(rows, list):
        raise ValueError("out-of-scope block must be a JSON array")
    return rows


def api(endpoint, *args):
    return subprocess.check_output(["gh", "api", *args, endpoint], text=True, timeout=40)


def record(rows, repository, pr_number, changed_paths):
    review.validate_out_of_scope(rows, changed_paths, repository)
    identities = [review.out_of_scope_fingerprint(row) for row in rows]
    raw = api(f"repos/{repository}/issues/{pr_number}/comments?per_page=100",
              "--paginate", "--slurp")
    existing = set()
    for page in json.loads(raw):
        for comment in page:
            user = comment.get("user") or {}
            if user.get("login") != "github-actions[bot]" or user.get("type") != "Bot":
                continue
            match = RECORD.match((comment.get("body") or "").split("\n", 1)[0])
            if match:
                existing.update(part for part in match[1].split(",") if part)
    fresh = [(row, ident) for row, ident in zip(rows, identities) if ident not in existing]
    if not fresh:
        return 0
    lines = [f"<!-- central-ai-agent-out-of-scope v=1 fingerprints="
             f"{','.join(sorted(ident for _, ident in fresh))} -->",
             "### Agent-reported out-of-scope findings recorded", "",
             "Validated by trusted orchestration. No code was changed and no agent "
             "created an issue or applied a label.", ""]
    for row, _ in fresh:
        lines += [f"- **{row['severity'].upper()}** {review.plain(row['title'], 120)}",
                  f"  - Repository: `{review.plain(row['repository'], 120)}`",
                  "  - Paths: " + ", ".join(f"`{review.plain(path, 200)}`"
                                           for path in row["paths"]),
                  f"  - Evidence: {review.plain(row['evidence'])}",
                  f"  - Impact: {review.plain(row['impact'])}",
                  f"  - Why out of scope: {review.plain(row['scope_rationale'])}",
                  f"  - Suggested action: {review.plain(row['suggested_action'])}", ""]
    body = "\n".join(lines)
    if len(body.encode()) > 50_000:
        raise ValueError("record too large")
    api(f"repos/{repository}/issues/{pr_number}/comments",
        "-X", "POST", "-f", "body=" + body)
    return len(fresh)


def main(argv):
    if len(argv) != 5:
        print("usage: out-of-scope-report.py SUMMARY REPOSITORY PR CHANGED_PATHS", file=sys.stderr)
        return 2
    summary, repository, pr_number, changed_file = argv[1:]
    try:
        rows = extract(Path(summary).read_text(encoding="utf-8", errors="replace"))
        if rows is None:
            print("No agent out-of-scope report.")
            return 0
        changed = [row for row in Path(changed_file).read_text(
            encoding="utf-8", errors="replace").splitlines() if row]
        count = record(rows, repository, int(pr_number), changed)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # Reporting is observational: an invalid optional report is surfaced,
        # never used to authorise anything and never allowed to fail delivery.
        print(f"::warning::Agent out-of-scope report was rejected: {review.diagnostic(exc)}")
        return 0
    print(f"Recorded {count} agent-reported out-of-scope finding(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
