#!/usr/bin/env python3
"""Deterministic completion policy and deployment correlation.

A consumer either completes at a confirmed protected merge (``merge``) or only
after a trusted deployment of the delivered commit succeeds (``deployment``).
Deployment mechanics stay in the consumer; this module owns the generic
lifecycle policy: correlate the newest deployment and its newest status with
the delivered commits, decide which merged issues may close, and plan the
incident/hold/fix-forward/recovery transition.

All functions are pure. Callers supply GitHub-shaped deployment, status and
incident rows; no API access happens here. The trusted caller (``merge.py``)
re-reads live state and performs any write.
"""
import re
from datetime import datetime, timezone

POLICIES = ("merge", "deployment")
DEFAULT_ENVIRONMENT = "production"
SHA = re.compile(r"[0-9a-f]{40}")
FAILED_STATES = frozenset(("failure", "error"))
SUPERSEDED_STATES = frozenset(("cancelled", "inactive"))
PENDING_STATES = frozenset(("queued", "pending", "in_progress", "waiting"))
SUCCESS_STATE = "success"
INCIDENT_LABEL = "ai-deployment-incident"
AWAITING_LABEL = "ai-awaiting-deployment"


def require(value, message):
    if not value:
        raise ValueError(message)


def parse_time(value):
    require(isinstance(value, str) and value, "Invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid timestamp") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_policy(value=None, environments=None):
    """Validate an explicit per-consumer completion declaration."""
    mode = (value or "merge").strip().lower()
    require(mode in POLICIES, "Unknown completion policy")
    if mode == "merge":
        return {"mode": "merge", "environments": ()}
    if environments is None:
        environments = DEFAULT_ENVIRONMENT
    if isinstance(environments, str):
        environments = [item.strip() for item in environments.split(",")]
    environments = [item for item in environments if item]
    require(bool(environments), "Deployment completion requires an environment")
    require(len(environments) == len(set(environments))
            and all(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", item) for item in environments),
            "Invalid deployment environment")
    return {"mode": "deployment", "environments": tuple(environments)}


def delivery(issue, commit, merged_at):
    """One verified merged issue and the default-branch commit that delivered it."""
    require(type(issue) is int and issue > 0, "Invalid delivered issue")
    require(isinstance(commit, str) and SHA.fullmatch(commit), "Invalid delivered commit")
    return {"issue": issue, "commit": commit, "merged_at": parse_time(merged_at)}


def _order(row):
    """Stable newest-last ordering; the id breaks equal timestamps."""
    return (parse_time(row.get("created_at") or row.get("updated_at")),
            int(row.get("id") or 0))


def _statuses(statuses, deployment_id):
    if isinstance(statuses, dict):
        rows = statuses.get(deployment_id) or statuses.get(str(deployment_id)) or []
    else:
        rows = [row for row in statuses or []
                if str(row.get("deployment_id")) == str(deployment_id)]
    deduped = {}
    for row in rows:
        require(type(row.get("id")) is int and row["id"] > 0, "Invalid deployment status")
        require(isinstance(row.get("state"), str) and row["state"], "Invalid deployment state")
        deduped[row["id"]] = row
    return sorted(deduped.values(), key=_order)


def latest_status(statuses, deployment_id):
    rows = _statuses(statuses, deployment_id)
    return rows[-1] if rows else None


def _contains(contains, delivered, deployed):
    """Whether deployed code contains the delivered commit (lineage, not equality)."""
    if delivered == deployed:
        return True
    if contains is None:
        return False
    if callable(contains):
        return bool(contains(delivered, deployed))
    return delivered in set(contains.get(deployed) or ())


def _combine(states):
    if "failed" in states:
        return "failed"
    if "awaiting" in states:
        return "awaiting"
    if "superseded" in states:
        return "superseded"
    return "satisfied"


def evaluate(deliveries, deployments, statuses, environments, contains=None):
    """Correlate the newest deployment per environment with delivered commits.

    Newest is by deployment creation (id breaks ties), never by the time a
    status finished. A late success of a superseded deployment therefore cannot
    clear a newer failure, and a cancelled deployment creates no incident.
    """
    normalised = []
    for item in deliveries:
        merged = item.get("merged_at")
        if isinstance(merged, datetime):
            require(type(item.get("issue")) is int and item["issue"] > 0
                    and isinstance(item.get("commit"), str)
                    and SHA.fullmatch(item["commit"]), "Invalid delivery")
            normalised.append({"issue": item["issue"], "commit": item["commit"],
                               "merged_at": merged})
        else:
            normalised.append(delivery(item["issue"], item["commit"],
                                       merged or "1970-01-01T00:00:00Z"))
    deliveries = normalised
    environment_state = {}
    for environment in environments:
        rows = [row for row in deployments or []
                if row.get("environment") == environment]
        if not rows:
            environment_state[environment] = {
                "state": "awaiting", "reason": "no deployment for environment",
                "deployment": None, "sha": None, "status": None}
            continue
        for row in rows:
            require(isinstance(row.get("sha"), str) and SHA.fullmatch(row["sha"]),
                    "Invalid deployment commit")
            require(type(row.get("id")) is int and row["id"] > 0,
                    "Invalid deployment id")
        latest = max(rows, key=_order)
        status = latest_status(statuses, latest["id"])
        state = (status or {}).get("state")
        if state == SUCCESS_STATE:
            decision = "satisfied"
        elif state in FAILED_STATES:
            decision = "failed"
        elif state in SUPERSEDED_STATES:
            decision = "superseded"
        else:
            decision = "awaiting"
        environment_state[environment] = {
            "state": decision,
            "reason": "newest deployment status is " + (state or "missing"),
            "deployment": latest["id"],
            "created_at": latest.get("created_at") or latest.get("updated_at"),
            "sha": latest["sha"],
            "status": (status or {}).get("id"),
            "status_state": state,
        }
    overall = _combine([row["state"] for row in environment_state.values()])
    issue_state = {}
    for item in deliveries:
        if any(row["state"] == "failed" for row in environment_state.values()):
            issue_state[item["issue"]] = "blocked"
            continue
        if any(row["state"] != "satisfied" for row in environment_state.values()):
            issue_state[item["issue"]] = "await"
            continue
        contained = True
        for row in environment_state.values():
            if not _contains(contains, item["commit"], row["sha"]):
                contained = False
            created = row.get("created_at")
            if created and parse_time(created) < item["merged_at"]:
                contained = False
        issue_state[item["issue"]] = "close" if contained else "await"
    return {
        "state": overall,
        "verified": overall == "satisfied" and all(
            state == "close" for state in issue_state.values()),
        "environments": environment_state,
        "issues": issue_state,
        "close_issues": sorted(number for number, state in issue_state.items()
                               if state == "close"),
    }


def incident_key(repository, environment, deployment):
    return f"deployment:{repository}:{environment}:{deployment}"


def _deployment_order(deployments, deployment_id):
    for row in deployments or []:
        if row.get("id") == deployment_id:
            return _order(row)
    return None


def _recovered(incident, evidence, deployments):
    """A success recovers an incident only when it is strictly newer."""
    incident_deployment = incident.get("deployment")
    for environment, row in evidence["environments"].items():
        if row["state"] != "satisfied":
            return False
        if incident.get("environment") not in (None, environment):
            continue
        failed = _deployment_order(deployments, incident_deployment)
        successful = _deployment_order(deployments, row["deployment"])
        if failed is None or successful is None:
            return False
        return successful > failed
    return False


def plan(repository, evidence, incidents, deployments):
    """Plan one idempotent incident/hold/fix-forward/recovery transition."""
    require(isinstance(repository, str) and "/" in repository, "Invalid repository")
    incidents = list(incidents or [])
    open_incidents = [row for row in incidents if row.get("state") == "open"]
    actions = []
    if evidence["state"] == "failed":
        failed = [(environment, row) for environment, row in evidence["environments"].items()
                  if row["state"] == "failed"]
        keys = []
        owner = open_incidents[0].get("key") if open_incidents else None
        for environment, row in failed:
            key = incident_key(repository, environment, row["deployment"])
            keys.append(key)
            same = [row for row in incidents if row.get("key") == key]
            if same:
                actions.append({"action": "reuse-incident", "key": key,
                                "issue": same[0].get("incident_issue"),
                                "environment": environment,
                                "deployment": row["deployment"], "sha": row["sha"]})
            elif owner:
                # One incident owns recovery, including when several required
                # environments fail in the same pass. Never start a competing fix.
                actions.append({"action": "suppress-competing", "key": key,
                                "incident": owner})
            else:
                actions.append({"action": "create-incident", "key": key,
                                "priority": "P0", "environment": environment,
                                "deployment": row["deployment"], "sha": row["sha"]})
                actions.append({"action": "prioritise-fix-forward", "key": key,
                                "priority": "P0", "environment": environment,
                                "deployment": row["deployment"]})
                owner = key
        actions.append({"action": "hold", "scope": repository, "keys": keys})
        return {"hold": True, "resume": False, "incident": keys[0] if keys else None,
                "close_issues": [], "actions": actions}
    if evidence["state"] == "satisfied":
        recovered = [row for row in open_incidents if _recovered(row, evidence, deployments)]
        for row in recovered:
            actions.append({"action": "close-incident", "key": row.get("key"),
                            "issue": row.get("incident_issue")})
        if recovered:
            actions.append({"action": "resume", "scope": repository})
        remaining = [row for row in open_incidents if row not in recovered]
        return {"hold": bool(remaining), "resume": bool(recovered),
                "incident": remaining[0].get("key") if remaining else None,
                "close_issues": evidence["close_issues"], "actions": actions}
    # Awaiting or superseded evidence neither closes issues nor creates incidents.
    return {"hold": bool(open_incidents), "resume": False,
            "incident": open_incidents[0].get("key") if open_incidents else None,
            "close_issues": [], "actions": actions}
