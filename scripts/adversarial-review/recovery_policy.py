"""Pure policy for trusted bounded-review recovery; no PR code is executed."""
import re
from datetime import datetime, timezone

SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
NUM = r"[1-9][0-9]*"
MAX_ATTEMPTS = 3
GRACE_SECONDS = 900
RESERVATION = re.compile(rf"<!-- central-ai-chain-recovery run=({NUM}) attempt=([1-3]) head=({SHA}) base=({SHA}) -->")
ESCALATION = re.compile(rf"<!-- central-ai-chain-recovery-escalated head=({SHA}) base=({SHA}) -->")
HANDOFF = re.compile(rf"<!-- central-ai-chain-handoff run={NUM} attempt={NUM} round=[1-3] head={SHA} base={SHA} -->")
REQUEST = re.compile(rf"<!-- central-ai-chain-review run=({NUM}) attempt={NUM} round=[1-3] head=({SHA}) base=({SHA}) -->")
CLAIM = re.compile(rf"<!-- central-ai-advisory-review comment=({NUM}) -->")
REMEDIATION = re.compile(rf"<!-- central-ai-remediation pr=({NUM}) episode=({SHA}) attempt=({NUM}) max=({NUM}) status=([a-z_-]+) run=({NUM}|0) head=({SHA}) -->")
HANDOVER_PENDING = re.compile(rf"<!-- central-ai-handover-pending head=({SHA}) base=({SHA}) request=({NUM}) claim=({NUM}) round=([1-3]) digest=({DIGEST})(?: merge=([01]))? -->")
REVIEW_READY = re.compile(rf"<!-- central-ai-review-ready head=({SHA}) base=({SHA}) round=([1-3]) digest=({DIGEST}) merge=([01]) -->")
TITLE = re.compile(r"^AI review PR #([1-9][0-9]*)(?: |$)")


def trusted(c, p):
    return ((c.get("user") or {}).get("login") == "github-actions[bot]"
            and (c.get("user") or {}).get("type") == "Bot"
            and c.get("issue_url") == f"https://api.github.com/repos/{p['base']['repo']['full_name']}/issues/{p['number']}")


def first(c):
    return (c.get("body") or "").split("\n", 1)[0]


def eligible(p, repo, base, author):
    return (p.get("state") == "open" and not p.get("merged")
            and (p.get("user") or {}).get("login") == author
            and p["base"]["ref"] == base
            and (p["head"].get("repo") or {}).get("full_name") == repo
            and re.fullmatch(r"ai/issue-[1-9][0-9]*", p["head"]["ref"]) is not None
            and re.fullmatch(SHA, p["head"]["sha"]) is not None
            and re.fullmatch(SHA, p["base"]["sha"]) is not None
            and ("<!-- central-ai-generated-pr -->" in (p.get("body") or "")
                 or re.search(r"Created automatically by OpenCode from issue #[0-9]+", p.get("body") or "") is not None))


def checkpoint_recovered(p, comments):
    body = p.get("body") or ""
    if "<!-- central-ai-checkpoint-pending -->" not in body and "**Incomplete recovery checkpoint.**" not in body:
        return True
    # A later exact-snapshot passing claim supersedes the historical draft
    # notice even when an older remediation status was left in_progress.
    if pending_handover(p, comments) is not None:
        return True
    # The original checkpoint marker is historical. A trusted completed
    # remediation clears the initial incomplete state for this PR.
    statuses = [(c["id"], m) for c in comments
                if (m := REMEDIATION.fullmatch(first(c))) and trusted(c, p)
                and int(m[1]) == p["number"] and type(c.get("id")) is int]
    if not statuses:
        return False
    m = max(statuses, key=lambda row: row[0])[1]
    # A successful repair clears the historical checkpoint condition for this
    # PR. Later trusted branch synchronization creates a new head, which must
    # receive fresh CI and review but is not an incomplete checkpoint again.
    return m[5] == "ready-for-review"


def pending_handover(p, comments):
    """Return a trusted final status or atomic passing claim for this snapshot."""
    records = []
    for c in comments:
        if (not trusted(c, p) or type(c.get("id")) is not int or c["id"] <= 0
                or not c.get("created_at") or c.get("created_at") != c.get("updated_at")):
            continue
        lines = (c.get("body") or "").splitlines()
        if len(lines) < 2 or not re.fullmatch(rf"<!-- central-ai-chain-status run={NUM} -->", lines[0]):
            continue
        m = HANDOVER_PENDING.fullmatch(lines[1])
        if m and m[1] == p["head"]["sha"] and m[2] == p["base"]["sha"]:
            records.append((c["id"], {"head": m[1], "base": m[2], "request": m[3], "claim": m[4],
                                     "round": m[5], "digest": m[6], "merge": m[7] or "0"}))
    for c in comments:
        if not trusted(c, p):
            continue
        claim = CLAIM.fullmatch(first(c))
        lines = (c.get("body") or "").splitlines()
        if not claim or not lines or not lines[-1]:
            continue
        m = REVIEW_READY.fullmatch(lines[-1])
        if (m and type(c.get("id")) is int and c["id"] > 0
                and m[1] == p["head"]["sha"] and m[2] == p["base"]["sha"]
                and (c.get("body") or "").startswith(first(c) + "\n### Independent AI review: pass\n")
                and "\n```text\nCoverage:" in (c.get("body") or "")):
            records.append((c["id"], {"head": m[1], "base": m[2], "request": claim[1],
                                     "claim": str(c["id"]), "round": m[3],
                                     "digest": m[4], "merge": m[5]}))
    return max(records, key=lambda row: row[0])[1] if records else None


def verify_origin(p, event, env, reservation):
    """The dispatch must be issued by Actions on the trusted default branch,
    with an immutable, same-PR reservation. Later rounds can change head."""
    inputs = event.get("inputs") or {}
    sender = event.get("sender") or {}
    repo = env.get("GITHUB_REPOSITORY") or env.get("REPOSITORY")
    base = env.get("APPROVED_BASE") or env.get("APPROVED_BASE_BRANCH")
    author = env.get("AUTOMATION_PR_AUTHOR") or env.get("EXPECTED_PR_AUTHOR")
    n = str(p["number"])
    match = RESERVATION.fullmatch(first(reservation or {}))
    ok = (eligible(p, repo, base, author) and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
          and env.get("GITHUB_REF") == f"refs/heads/{base}"
          and env.get("GITHUB_RUN_ATTEMPT") == "1"
          and sender.get("login") == "github-actions[bot]" and sender.get("type") == "Bot"
          and inputs.get("pr_number") == n and match is not None
          and trusted(reservation, p)
          and bool(reservation.get("created_at"))
          and reservation.get("created_at") == reservation.get("updated_at")
          and str(reservation.get("id")) == inputs.get("reservation_id")
          and match[3] == inputs.get("expected_head") and match[4] == inputs.get("expected_base"))
    if not ok:
        raise ValueError("Invalid trusted recovery origin")


def reservation_consumed(comments, p, reservation_id):
    return any(trusted(c, p) and re.fullmatch(
        rf"<!-- central-ai-chain-recovery-start reservation={re.escape(reservation_id)} run={NUM} -->", first(c))
        for c in comments)


def terminal_evidence(comments, p):
    """Never automatically repeat a chain with a published verdict for this
    snapshot, or any revision handoff (which may already have pushed)."""
    rows = [c for c in comments if trusted(c, p)]
    head, base = p["head"]["sha"], p["base"]["sha"]
    # An unfinished handoff may have pushed, even if its original snapshot is
    # old. Reconcile it before replay. Completed handoffs only cover their own
    # snapshot; they cannot suppress review after subsequent commits.
    finished = {m[1] for c in rows if (m := re.fullmatch(
        r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->", first(c)))}
    handoffs = [c for c in rows if HANDOFF.fullmatch(first(c))]
    if any(re.search(r"run=([0-9]+)", first(c))[1] not in finished for c in handoffs):
        return "revision-handoff"
    if any(first(c).endswith(f"head={head} base={base} -->") for c in handoffs):
        return "revision-handoff"
    ids = {str(c["id"]) for c in rows
           if (m := REQUEST.fullmatch(first(c))) and m[2] == head and m[3] == base}
    for c in rows:
        m = CLAIM.fullmatch(first(c))
        if not m or m[1] not in ids:
            continue
        body = c.get("body") or ""
        # An incomplete worker result is not a code verdict. A fresh read-only
        # worker may safely retry it within the existing reservation budget.
        if re.search(r"^### Independent AI review: (?:pass|changes_required)$", body, re.M) and "\n```text\nCoverage:" in body:
            lines = body.splitlines()
            ready = REVIEW_READY.fullmatch(lines[-1]) if lines else None
            if (ready and ready[1] == head and ready[2] == base and ready[5] == "0"
                    and len(lines) >= 2 and lines[-2] == "<!-- central-ai-human-acceptance-required -->"
                    and body.startswith(first(c) + "\n### Independent AI review: pass\n")):
                return "awaiting-human-acceptance"
            return "verdict"
    return ""


def active_for(runs, p):
    for r in runs:
        if r.get("status") == "completed":
            continue
        if r.get("event") == "pull_request_target":
            if r.get("head_branch") == p["head"]["ref"]:
                return True
            continue
        m = TITLE.match(r.get("display_title") or "")
        # Pre-upgrade or unknown manual run: defer instead of guessing its PR.
        if not m or int(m[1]) == p["number"]:
            return True
    return False


def handoff_run_ids(comments, p):
    """Run IDs of trusted revision handoffs without a terminal chain record."""
    rows = [c for c in comments if trusted(c, p)]
    finished = {m[1] for c in rows if (m := re.fullmatch(
        r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->", first(c)))}
    return {re.search(r"run=([0-9]+)", first(c))[1] for c in rows
            if HANDOFF.fullmatch(first(c))} - finished


def decide(p, comments, runs, now, handoff_runs=None):
    if active_for(runs, p):
        return "active", 0
    head, base = p["head"]["sha"], p["base"]["sha"]
    rows = [c for c in comments if trusted(c, p)]
    if any((m := ESCALATION.fullmatch(first(c))) and m.groups() == (head, base) for c in rows):
        return "escalated", 0
    terminal = terminal_evidence(rows, p)
    if terminal:
        # A handoff without a final outcome is ambiguous, never replay it.
        if terminal == "revision-handoff":
            pending = handoff_run_ids(rows, p)
            if pending:
                # An absent/failed API read is ambiguous. A still-running
                # chain must never be declared abandoned.
                if handoff_runs is None or any(r not in handoff_runs for r in pending):
                    return "grace", 0
                if any(handoff_runs[r].get("status") != "completed" for r in pending):
                    return "active", 0
                handoffs = [c for c in rows if HANDOFF.fullmatch(first(c)) and
                            re.search(r"run=([0-9]+)", first(c))[1] in pending]
                latest = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for c in handoffs)
                if (now - latest).total_seconds() < GRACE_SECONDS:
                    return "grace", 0
                # A completed/interrupted chain may have pushed. A changed
                # head can receive fresh exact-head review; replaying the old
                # coding handoff would be unsafe.
                if all(not first(c).endswith(f"head={head} base={base} -->") for c in handoffs):
                    return "dispatch", 1
                return "abandoned-handoff", 0
        return terminal, 0
    attempts = [(int(m[2]), c) for c in rows
                if (m := RESERVATION.fullmatch(first(c))) and m[3] == head and m[4] == base]
    if attempts:
        latest = max(datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")) for _, c in attempts)
        if (now - latest).total_seconds() < GRACE_SECONDS:
            return "grace", 0
    used = max((n for n, _ in attempts), default=0)
    if used >= MAX_ATTEMPTS:
        return "exhausted", used
    return "dispatch", used + 1
