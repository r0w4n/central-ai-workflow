#!/usr/bin/env python3
"""Deployment-aware completion boundary and fix-forward incidents (#240).

Central owns the generic lifecycle policy; each consumer owns how it builds,
tests and deploys. A consumer therefore declares one completion policy:

- ``merge-only`` (default): the issue is complete after a confirmed protected
  merge. This preserves the behaviour of consumers without a deployment gate.
- ``deployment-required``: the issue stays open after merge until a trusted
  production deployment that contains the delivered commit succeeds.

This module is pure. The caller fetches GitHub deployments and commit
comparisons and passes ordinary documents in, so every decision is
deterministic and reproducible from evidence. It never infers lineage from a
branch name, a workflow conclusion or an environment label alone:

- a deployment only counts for an environment when its own ``environment``
  matches the configured production environment;
- it only counts as delivery when the deployed commit contains every pending
  delivered commit (the caller supplies an ancestry predicate);
- the newest deployment attempt for the environment is authoritative. A newer
  failure is never cleared by an older success, and a newer success recovers an
  older failure;
- cancelled, inactive or superseded attempts never create a false incident;
- incidents are deduplicated by repository, environment and deployed commit, so
  duplicate webhooks or repeated reconciliation cannot open a second one.
"""
import re

MODES = ("merge-only", "deployment-required")
DEFAULT_ENVIRONMENT = "production"
SUCCESS = "success"
FAILED = ("failure", "error")
SUPERSEDED = ("inactive",)
PENDING = ("pending", "queued", "in_progress", "waiting")
ENVIRONMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,99}$")
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
INCIDENT_MARKER = re.compile(
    r"<!-- central-ai-deployment-incident v=1 repo=([\w.-]+/[\w.-]+) "
    r"env=(\S+) sha=([0-9a-f]{40}) -->")
RECOVERY_MARKER = re.compile(
    r"<!-- central-ai-deployment-recovered v=1 repo=([\w.-]+/[\w.-]+) "
    r"env=(\S+) sha=([0-9a-f]{40}) -->")


def require(value, message):
    if not value:
        raise ValueError(message)


def parse_time(value):
    """Return a sortable timestamp tuple; malformed evidence fails closed."""
    require(isinstance(value, str) and value, "Deployment evidence has no timestamp")
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z", value)
    require(match, f"Invalid deployment timestamp: {value}")
    return tuple(int(part) for part in match.groups())


def parse_policy(value):
    """Normalise an explicit per-consumer completion policy.

    ``value`` is a decoded JSON object (or ``None`` for the default). Unknown
    modes and malformed environments fail closed instead of silently degrading
    a deployment-required consumer to merge-only.
    """
    if value is None:
        value = {}
    require(isinstance(value, dict), "Completion policy must be an object")
    unknown = set(value) - {"mode", "environment"}
    require(not unknown, "Unknown completion policy fields: " + ", ".join(sorted(unknown)))
    mode = value.get("mode", "merge-only")
    require(mode in MODES, "Unsupported completion policy mode")
    environment = value.get("environment", DEFAULT_ENVIRONMENT)
    require(isinstance(environment, str) and ENVIRONMENT.fullmatch(environment),
            "Invalid production environment name")
    return {"mode": mode, "environment": environment}


def sha(value, name="commit"):
    require(isinstance(value, str) and FULL_SHA.fullmatch(value),
            f"{name} must be a full lowercase 40-character SHA")
    return value


def deployment(row):
    """Normalise one GitHub deployment document."""
    require(isinstance(row, dict), "Invalid deployment")
    require(type(row.get("id")) is int and row["id"] > 0, "Invalid deployment id")
    require(isinstance(row.get("environment"), str) and row["environment"],
            "Deployment has no environment")
    return {"id": row["id"], "sha": sha(row.get("sha")),
            "environment": row["environment"],
            "ref": row.get("ref") if isinstance(row.get("ref"), str) else "",
            "created_at": row.get("created_at")}


def status(row):
    """Normalise one deployment status document."""
    require(isinstance(row, dict), "Invalid deployment status")
    require(type(row.get("id")) is int and row["id"] > 0, "Invalid deployment status id")
    state = row.get("state")
    require(isinstance(state, str) and state, "Deployment status has no state")
    return {"id": row["id"], "state": state, "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "environment_url": row.get("environment_url") or "",
            "description": row.get("description") or ""}


def attempts(deployments, statuses):
    """Correlate deployments with their newest status, deduplicated by id.

    ``statuses`` maps a deployment id to a list of status documents. Duplicate
    events (the same deployment or status id delivered twice) collapse to one
    attempt. Attempts are ordered oldest first by deployment creation time and
    then id; the last entry is the authoritative current attempt.
    """
    unique = {}
    for row in deployments or []:
        item = deployment(row)
        unique[item["id"]] = item
    result = []
    for item in unique.values():
        rows = {}
        for row in statuses.get(item["id"], []) or []:
            entry = status(row)
            rows[entry["id"]] = entry
        latest = max(rows.values(), key=lambda s: (parse_time(s["created_at"]), s["id"]),
                     default=None)
        result.append({**item, "status": latest})
    return sorted(result, key=lambda a: (parse_time(a["created_at"]), a["id"]))


def current(records, environment):
    """The newest deployment attempt for one environment, or None."""
    matching = [r for r in records if r["environment"] == environment]
    return matching[-1] if matching else None


def contains(ancestry, descendant, ancestor):
    """Fail-closed ancestry: only an explicit True proves lineage."""
    if descendant == ancestor:
        return True
    if ancestry is None:
        return False
    try:
        return ancestry(descendant, ancestor) is True
    except (KeyError, ValueError, TypeError):
        return False


def evaluate(policy, pending, records, ancestry=None):
    """Decide the completion state of pending delivered commits.

    ``pending`` is a list of ``{"commit": sha, "issue": number}`` that are
    merged but not yet confirmed delivered. ``ancestry(descendant, ancestor)``
    answers whether the deployed commit contains the delivered commit.
    """
    require(isinstance(pending, list) and pending, "No delivered commits to evaluate")
    for item in pending:
        require(isinstance(item, dict), "Invalid delivery record")
        sha(item.get("commit"))
        require(type(item.get("issue")) is int and item["issue"] > 0,
                "Invalid delivered issue number")
    environment = policy["environment"]
    matching = [r for r in records if r["environment"] == environment]
    if not matching:
        return {"state": "awaiting", "status": "merged/awaiting-deployment",
                "attempt": None, "incident": None,
                "reason": f"No production deployment for {environment} yet"}
    # The newest *relevant* attempt is authoritative, not the newest overall
    # attempt: an unrelated, cancelled or superseded deployment must not erase
    # a proven delivery. A relevant in-progress attempt still waits, and a
    # relevant failure still wins over an older success.
    fallback = None
    for attempt in reversed(matching):
        state = (attempt.get("status") or {}).get("state")
        delivered = [item for item in pending
                     if contains(ancestry, attempt["sha"], item["commit"])]
        if not delivered:
            continue
        remaining = [item for item in pending if item not in delivered]
        if state in PENDING or state is None:
            return {"state": "awaiting", "status": "merged/awaiting-deployment",
                    "attempt": attempt, "incident": None,
                    "reason": f"Production deployment {attempt['id']} is {state or 'unreported'}"}
        if state in SUPERSEDED:
            if fallback is None:
                fallback = {"state": "awaiting", "status": "merged/awaiting-deployment",
                            "attempt": attempt, "incident": None,
                            "reason": f"Production deployment {attempt['id']} was superseded"}
            continue
        if state == SUCCESS:
            if remaining:
                return {"state": "awaiting", "status": "merged/awaiting-deployment",
                        "attempt": attempt, "incident": None, "delivered": delivered,
                        "reason": ("Production deployment does not contain "
                                   + ", ".join(f"#{item['issue']}" for item in remaining))}
            return {"state": "complete", "status": "complete", "attempt": attempt,
                    "incident": None, "delivered": delivered,
                    "reason": f"Production deployment {attempt['id']} succeeded for the delivered commit"}
        if state in FAILED:
            incident = {"repository": None, "environment": environment,
                        "sha": attempt["sha"], "deployment": attempt["id"],
                        "status_id": (attempt.get("status") or {}).get("id"),
                        "priority": "P0", "issues": sorted(item["issue"] for item in delivered)}
            return {"state": "failed", "status": "blocked", "attempt": attempt,
                    "incident": incident, "delivered": delivered,
                    "reason": f"Production deployment {attempt['id']} failed for the delivered commit"}
        if fallback is None:
            fallback = {"state": "awaiting", "status": "merged/awaiting-deployment",
                        "attempt": attempt, "incident": None,
                        "reason": f"Production deployment state {state} is not a success"}
    if fallback is not None:
        return fallback
    return {"state": "awaiting", "status": "merged/awaiting-deployment",
            "attempt": None, "incident": None,
            "reason": "No production deployment contains the delivered commit yet"}


def delivered_issues(attempt, pending, ancestry=None):
    """Every delivered issue a single deployment attempt contains.

    A production deployment delivers all merged issues whose commits it
    contains, so one failure must open one incident naming them all instead of
    one incident per issue. An unknown attempt or unproven lineage yields no
    extra issues: the caller always keeps the issue it evaluated.
    """
    commit = (attempt or {}).get("sha")
    if not commit:
        return []
    return sorted({item["issue"] for item in pending
                   if contains(ancestry, commit, item["commit"])})


def incident_key(incident):
    require(isinstance(incident.get("repository"), str), "Incident has no repository")
    return (incident["repository"], incident["environment"], incident["sha"])


def incident_marker(incident):
    """Stable deduplication marker for one production failure."""
    repository, environment, commit = incident_key(incident)
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repository), "Invalid incident repository")
    require(ENVIRONMENT.fullmatch(environment), "Invalid incident environment")
    sha(commit)
    return (f"<!-- central-ai-deployment-incident v=1 repo={repository} "
            f"env={environment} sha={commit} -->")


def existing_incidents(comments):
    """Decode trusted incident markers from comment bodies (id -> marker)."""
    found = []
    for comment in comments or []:
        body = comment.get("body") if isinstance(comment, dict) else None
        match = INCIDENT_MARKER.search(body or "")
        if match:
            found.append({"comment": comment.get("id"),
                          "repository": match[1], "environment": match[2],
                          "sha": match[3]})
    return found


def recovery_marker(incident):
    """Stable marker that resolves one incident after verified recovery."""
    repository, environment, commit = incident_key(incident)
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repository), "Invalid incident repository")
    require(ENVIRONMENT.fullmatch(environment), "Invalid incident environment")
    sha(commit)
    return (f"<!-- central-ai-deployment-recovered v=1 repo={repository} "
            f"env={environment} sha={commit} -->")


def unresolved_incidents(comments):
    """Incidents without a later trusted recovery marker."""
    recovered = set()
    for comment in comments or []:
        body = comment.get("body") if isinstance(comment, dict) else None
        for match in RECOVERY_MARKER.finditer(body or ""):
            recovered.add((match[1], match[2], match[3]))
    return [incident for incident in existing_incidents(comments)
            if (incident["repository"], incident["environment"],
                incident["sha"]) not in recovered]


def incident_action(decision, incidents, repository):
    """Create one incident per failure, never a duplicate, and close on recovery.

    Returns ``{"action": "none"|"create"|"close", "incident": ...,
    "close": [markers]}``. An incident is only closed by a successful
    deployment that is newer than the failure, which ``evaluate`` has already
    established by selecting the newest attempt.
    """
    if decision["state"] == "failed":
        incident = {**decision["incident"], "repository": repository}
        key = incident_key(incident)
        if any((i["repository"], i["environment"], i["sha"]) == key for i in incidents):
            return {"action": "none", "incident": incident, "close": []}
        return {"action": "create", "incident": incident, "close": []}
    if decision["state"] == "complete":
        attempt = decision.get("attempt") or {}
        close = [i for i in incidents
                 if i["repository"] == repository
                 and i["environment"] == attempt.get("environment")]
        return {"action": "close" if close else "none", "incident": None,
                "close": close}
    return {"action": "none", "incident": None, "close": []}


def affected_scope(incidents, dependency_scope=()):
    """Repositories held by open incidents plus their declared dependencies."""
    scope = set()
    for incident in incidents:
        scope.add(incident["repository"])
    scope.update(dependency_scope)
    return sorted(scope)


def hold(incidents, requested_repository, dependency_scope=(), remediation=False):
    """Pause ordinary work in an affected scope, never elsewhere.

    Essential incident remediation is exempt so the fix-forward task can run.
    Unrelated repositories are always released.
    """
    scope = affected_scope(incidents, dependency_scope)
    if requested_repository not in scope:
        return {"held": False, "scope": scope, "reason": "repository is not affected"}
    if remediation:
        return {"held": False, "scope": scope,
                "reason": "essential incident remediation is exempt"}
    return {"held": True, "scope": scope,
            "reason": "open production deployment incident in the affected scope"}


def prioritise(items, incidents):
    """Order work with the fix-forward task first and suppress competing fixes.

    Each item is a dict with at least ``issue``. Items may name an
    ``incident`` SHA. The incident's delivered issues are the fix-forward
    candidates; other items in the affected scope are held, while unrelated
    repositories keep their normal order.
    """
    open_shas = {i["sha"] for i in incidents}
    fix_forward = set()
    for incident in incidents:
        fix_forward.update(incident.get("issues") or [])
    ordered = []
    for index, item in enumerate(items):
        row = dict(item)
        held = hold(incidents, item.get("repository"),
                    item.get("dependency_scope") or (),
                    remediation=bool(item.get("remediation")) or
                    item.get("issue") in fix_forward)
        row["held"] = held["held"]
        row["hold_reason"] = held["reason"]
        if item.get("issue") in fix_forward or item.get("incident") in open_shas:
            row["priority"] = 0
        ordered.append((row["held"], row.get("priority", 2), index, row))
    return [row for _, _, _, row in sorted(ordered, key=lambda entry: entry[:3])]


def issue_state(policy, decision):
    """Explicit lifecycle status; only verified delivery is complete."""
    if policy["mode"] == "merge-only":
        return "complete"
    return decision["status"]


def closure_action(policy, decision, issue_state_value, closed=False):
    """Close exactly once, and only with verified completion evidence."""
    if closed:
        return {"close": False, "reason": "issue is already closed"}
    if issue_state_value != "complete":
        return {"close": False, "reason": "delivery is not verified"}
    if policy["mode"] == "deployment-required" and decision.get("state") != "complete":
        return {"close": False, "reason": "deployment evidence is not a verified success"}
    return {"close": True, "reason": "verified delivery"}
