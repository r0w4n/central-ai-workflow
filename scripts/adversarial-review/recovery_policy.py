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
HANDOVER_PENDING = re.compile(rf"<!-- central-ai-handover-pending head=({SHA}) base=({SHA}) request=({NUM}) claim=({NUM}) round=([1-3]) digest=({DIGEST}) -->")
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
    # The original checkpoint marker is historical. Only a trusted, completed
    # remediation for the current head makes this PR eligible for review.
    statuses = [(c["id"], m) for c in comments
                if (m := REMEDIATION.fullmatch(first(c))) and trusted(c, p)
                and int(m[1]) == p["number"] and type(c.get("id")) is int]
    if not statuses:
        return False
    m = max(statuses, key=lambda row: row[0])[1]
    return m[5] == "ready-for-review" and m[7] == p["head"]["sha"]


def pending_handover(p, comments):
    """Return the newest durable, trusted handover record for this snapshot."""
    for c in reversed(comments):
        if not trusted(c, p) or not c.get("created_at") or c.get("created_at") != c.get("updated_at"):
            continue
        lines = (c.get("body") or "").splitlines()
        if len(lines) < 2 or not re.fullmatch(rf"<!-- central-ai-chain-status run={NUM} -->", lines[0]):
            continue
        m = HANDOVER_PENDING.fullmatch(lines[1])
        if m and m[1] == p["head"]["sha"] and m[2] == p["base"]["sha"]:
            return {"head": m[1], "base": m[2], "request": m[3], "claim": m[4],
                    "round": m[5], "digest": m[6]}
    return None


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


def decide(p, comments, runs, now):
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
            handoff_runs = {re.search(r"run=([0-9]+)", first(c))[1] for c in rows if HANDOFF.fullmatch(first(c))}
            finished = {m[1] for c in rows if (m := re.fullmatch(r"<!-- central-ai-chain-status run=([1-9][0-9]*) -->", first(c)))}
            if not handoff_runs <= finished:
                return "unsafe-handoff", 0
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
