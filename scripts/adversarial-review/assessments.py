"""Trusted acceptance history. Records are immutable PR comments, not agent files."""
import hashlib
import json
import re

MARKER = re.compile(r"<!-- central-ai-assessments v=1 claim=([1-9][0-9]*) head=([0-9a-f]{40}) base=([0-9a-f]{40}) context=([0-9a-f]{64}) policy=([0-9a-f]{40}) -->")


class AcceptancePolicyError(ValueError):
    """Static trusted acceptance-history rejection, safe for diagnostics."""


def criterion_id(row):
    source = row["source"].strip().casefold()
    requirement = " ".join(row["requirement"].split()).casefold()
    return "AC-" + hashlib.sha256((source + "\0" + requirement).encode()).hexdigest()[:12]


def finding_id(row):
    key = row["path"] + "\0" + " ".join(row["impact"].split()).casefold()
    return "F-" + hashlib.sha256(key.encode()).hexdigest()[:12]


def record(obj, claim, head, base, context, policy, tree, fingerprints,
           mode="full", counts=None, chain_ready=False, impact=None):
    rows = []
    for row in obj["requirements"]:
        # Only files whose blobs were read by the trusted API may be used as
        # reusable evidence fingerprints. Everything else is head-bound.
        cited = {path: digest for path, digest in fingerprints.items()
                 if re.search(r"(?<![A-Za-z0-9_./-])" + re.escape(path) +
                              r"(?![A-Za-z0-9_./-])", row["evidence"])}
        rows.append({"id": criterion_id(row), "requirement": row["requirement"],
                     "source": row["source"], "status": row["status"],
                     "evidence": row["evidence"], "correction": row["correction"],
                     "files": cited, "head_bound": not bool(cited)})
    if len({r["id"] for r in rows}) != len(rows):
        raise AcceptancePolicyError("Duplicate acceptance criterion ID")
    marker = f"<!-- central-ai-assessments v=1 claim={claim} head={head} base={base} context={context} policy={policy} -->"
    telemetry = {"review_mode": mode, "assessment_counts": counts,
                 "verdict_change_reasons": [r["evidence"][:1000] for r in rows
                                            if "Assessment changed:" in r["evidence"]],
                 "model_invocations": 0 if mode == "incremental" else None,
                 "observed_tokens": None, "reported_cost_usd": None}
    return marker + "\n" + json.dumps({"criteria": rows, "tree": tree,
        "verdict": obj["verdict"], "coverage": obj["coverage"], "findings": obj["findings"],
        "limitations": obj["limitations"], "changed_files": fingerprints,
        "finding_ids": [finding_id(f) for f in obj["findings"]],
        "chain_ready": chain_ready, "impact": impact, "telemetry": telemetry},
        ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")


def parse(comment, issue_url):
    if ((comment.get("user") or {}).get("login") != "github-actions[bot]"
            or (comment.get("user") or {}).get("type") != "Bot"
            or comment.get("issue_url") != issue_url
            or comment.get("created_at") != comment.get("updated_at")):
        return None
    marker, sep, payload = (comment.get("body") or "").partition("\n")
    match = MARKER.fullmatch(marker)
    if not match or not sep or len(payload.encode()) > 60_000:
        return None
    try:
        obj = json.loads(payload)
        rows = obj["criteria"]
        if set(obj) != {"criteria", "tree", "verdict", "coverage", "findings", "finding_ids", "limitations", "changed_files", "chain_ready", "impact", "telemetry"} or not isinstance(rows, list) or not rows or len(rows) > 60:
            return None
        if (not re.fullmatch(r"[0-9a-f]{40}", obj["tree"]) or
                obj["verdict"] not in ("pass", "changes_required", "incomplete") or
                not isinstance(obj["coverage"], list) or not isinstance(obj["findings"], list) or
                not isinstance(obj["limitations"], list) or not isinstance(obj["changed_files"], dict) or
                not isinstance(obj["findings"], list) or
                obj["finding_ids"] != [finding_id(f) for f in obj["findings"]] or
                type(obj["chain_ready"]) is not bool or
                (obj["impact"] is not None and not isinstance(obj["impact"], dict)) or
                not isinstance(obj["telemetry"], dict) or
                obj["telemetry"].get("review_mode") not in ("full", "incremental") or
                not all(isinstance(k, str) and re.fullmatch(r"[0-9a-f]{40}", v)
                        for k, v in obj["changed_files"].items())):
            return None
        for row in rows:
            if set(row) != {"id", "requirement", "source", "status", "evidence", "correction", "files", "head_bound"}:
                return None
            if (row["id"] != criterion_id(row) or row["status"] not in
                    ("met", "unmet", "unverified", "advisory", "manual_required",
                     "owner_clarification_required") or
                    not isinstance(row["files"], dict) or type(row["head_bound"]) is not bool or
                    not all(isinstance(k, str) and re.fullmatch(r"[0-9a-f]{40}", v)
                            for k, v in row["files"].items())):
                return None
        if len({row["id"] for row in rows}) != len(rows):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    return {"id": comment["id"], "claim": match[1], "head": match[2],
            "base": match[3], "context": match[4], "policy": match[5], **obj}


def latest(comments, issue_url):
    claims = {str(c.get("id")) for c in comments
              if ((c.get("user") or {}).get("login") == "github-actions[bot]"
                  and c.get("issue_url") == issue_url
                  and "\n### Independent AI review: " in (c.get("body") or "")
                  and (c.get("body") or "").startswith("<!-- central-ai-advisory-review comment="))}
    records = [r for c in comments if (r := parse(c, issue_url)) and r["claim"] in claims]
    return max(records, key=lambda r: r["id"], default=None)


def transition(previous, current, context, policy, fingerprints=None, head=None):
    """Require complete, reasoned reassessment while allowing prior corrections."""
    if previous is None:
        return {"retained": 0, "reassessed": len(current["requirements"]), "invalidated": 0}
    old = {r["id"]: r for r in previous["criteria"]}
    new = {criterion_id(r): r for r in current["requirements"]}
    if len(new) != len(current["requirements"]):
        raise AcceptancePolicyError("Duplicate acceptance criterion ID")
    if previous["context"] != context or previous["policy"] != policy:
        # A changed issue, owner feedback or policy invalidates every prior
        # assessment. The reviewer must enumerate requirements again.
        return {"retained": 0, "reassessed": len(new), "invalidated": len(old)}
    if not old.keys() <= new.keys():
        raise AcceptancePolicyError("Previous acceptance criterion omitted or reclassified")
    current_findings = {finding_id(f) for f in current["findings"]}
    narrative = "\n".join([r["evidence"] for r in current["requirements"]] + current["limitations"])
    for ident in previous["finding_ids"]:
        if ident not in current_findings and f"Finding resolved: {ident}" not in narrative:
            raise AcceptancePolicyError("Prior finding omitted without explicit resolution evidence")
    changed = [key for key in old if old[key]["status"] != new[key]["status"]]
    for key in changed:
        if "Assessment changed:" not in new[key]["evidence"]:
            raise AcceptancePolicyError("Changed acceptance status needs an explicit evidence-based reason")
    stale = set()
    if fingerprints is not None and head is not None:
        stale = {key for key, row in old.items()
                 if (row["head_bound"] and previous["head"] != head) or
                 any(fingerprints.get(path) != digest for path, digest in row["files"].items())}
    reassessed = set(changed) | stale | (new.keys() - old.keys())
    return {"retained": len(old.keys() - reassessed), "reassessed": len(reassessed),
            "invalidated": len(stale)}


def impact(previous, context, policy, fingerprints, head):
    """Conservative evidence reuse; unknown dependencies require full review."""
    if previous is None or previous["context"] != context or previous["policy"] != policy:
        return "full"
    for row in previous["criteria"]:
        if row["head_bound"] and previous["head"] != head:
            return "full"
        if any(fingerprints.get(path) != digest for path, digest in row["files"].items()):
            return "full"
    return "incremental"


def exact_tree_revalidation(previous, context, policy, tree, changed_files):
    """A different commit with identical full source tree needs no new AI read."""
    return bool(previous and previous["chain_ready"] and previous["verdict"] == "pass" and previous["context"] == context
                and previous["policy"] == policy and previous["tree"] == tree
                and previous["changed_files"] == changed_files and
                not previous["findings"] and not previous["limitations"] and
                all(r["status"] in ("met", "advisory", "manual_required")
                    for r in previous["criteria"]))


def base_only_revalidation(previous, context, policy, changed_files, base_files):
    """A verified base-only merge can retain a complete prior assessment.

    The caller must separately prove that the current head descends from the
    reviewed head and contains the current base. Identical PR file blobs and a
    complete, disjoint base change list mean no reviewed file changed; fresh
    mandatory CI covers the merged snapshot. Any head-bound criterion, cited
    base-changed file, finding, limitation or non-pass state forces a full
    review. Dependency interactions remain a documented residual risk.
    """
    if (previous is None or not previous["chain_ready"] or previous["verdict"] != "pass"
            or previous["context"] != context or previous["policy"] != policy
            or previous["changed_files"] != changed_files
            or not isinstance(base_files, list)
            or set(base_files) & set(changed_files)
            or previous["findings"] or previous["limitations"]):
        return False
    for row in previous["criteria"]:
        if (row["head_bound"] or set(row["files"]) & set(base_files)
                or row["status"] not in ("met", "advisory", "manual_required")):
            return False
    return True


def no_actionable_progress(previous, current, context, policy):
    """No new information since the prior assessment.

    A source change alone is not progress: if the same blocking findings and
    the same actionable criteria persist with unchanged evidence, another
    paid revision would repeat the same work. Any resolved finding, changed
    status or changed correction is progress and keeps the bounded loop.
    """
    if previous is None or previous["context"] != context or previous["policy"] != policy:
        return False
    old_criteria = {r["id"]: r for r in previous["criteria"]
                    if r["status"] == "unmet" or (r["status"] == "unverified" and r["correction"].strip())}
    new_criteria = {criterion_id(r): r for r in current["requirements"]}
    criteria_stalled = bool(old_criteria) and all(
        key in new_criteria and new_criteria[key]["status"] == row["status"]
        and new_criteria[key]["correction"] == row["correction"]
        for key, row in old_criteria.items())
    old_findings = {finding_id(f) for f in previous["findings"] if f["severity"] in ("critical", "high")}
    new_findings = {finding_id(f) for f in current["findings"] if f["severity"] in ("critical", "high")}
    findings_stalled = bool(old_findings) and old_findings == new_findings
    return criteria_stalled or findings_stalled


def impact_report(previous, context, policy, head, base, tree, files, base_files=None):
    """Bounded, advisory change inventory; never substitutes for review policy."""
    if previous is None:
        return {"mode": "full", "reason": "no_previous_assessment", "head": head,
                "base": base, "previous_head": None, "previous_base": None,
                "pr_changed": sorted(files),
                "base_changed": base_files, "reassess": [], "retained_candidates": []}
    prior_files = previous["changed_files"]
    pr_changed = sorted(path for path in prior_files.keys() | files.keys()
                        if prior_files.get(path) != files.get(path))
    changed = set(pr_changed) | set(base_files or [])
    context_changed = previous["context"] != context
    policy_changed = previous["policy"] != policy
    same_tree = previous["tree"] == tree
    same_diff = not pr_changed
    reassess, candidates = [], []
    for row in previous["criteria"]:
        affected = (context_changed or policy_changed or
                    (row["head_bound"] and previous["head"] != head) or
                    bool(set(row["files"]) & changed) or
                    any(files.get(path) != digest for path, digest in row["files"].items()))
        (reassess if affected else candidates).append(row["id"])
    safe_reuse = exact_tree_revalidation(previous, context, policy, tree, files)
    return {"mode": "incremental" if safe_reuse else "full",
            "head": head, "base": base, "previous_head": previous["head"],
            "previous_base": previous["base"],
            "reason": ("identical_source_tree_and_diff" if safe_reuse else
                       "requirements_changed" if context_changed else
                       "review_policy_changed" if policy_changed else
                       "uncertain_dependency_impact" if not same_tree else
                       "pr_diff_changed" if not same_diff else "prior_verdict_not_reusable"),
            "pr_changed": pr_changed, "base_changed": base_files,
            "reassess": reassess, "retained_candidates": candidates}
