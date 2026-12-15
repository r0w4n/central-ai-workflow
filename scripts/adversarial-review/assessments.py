"""Trusted acceptance history. Records are immutable PR comments, not agent files."""
import hashlib
import json
import re
from pathlib import Path

# v1 rows carried only a content-derived id. v2 keeps the content-derived id as
# `derived_id` and adds a stable `id` that survives faithful rewording or a
# criterion split. Both versions remain readable so existing PR histories keep
# working.
MARKER_V1 = re.compile(r"<!-- central-ai-assessments v=1 claim=([1-9][0-9]*) head=([0-9a-f]{40}) base=([0-9a-f]{40}) context=([0-9a-f]{64}) policy=([0-9a-f]{40}) -->")
MARKER_V2 = re.compile(r"<!-- central-ai-assessments v=2 claim=([1-9][0-9]*) head=([0-9a-f]{40}) base=([0-9a-f]{40}) context=([0-9a-f]{64}) policy=([0-9a-f]{40}) -->")
CRITERION_ID = re.compile(r"AC-[0-9a-f]{12}")
FINDING_ID = re.compile(r"F-[0-9a-f]{12}")

V1_ROW_KEYS = {"id", "requirement", "source", "status", "evidence", "correction", "files", "head_bound"}
V2_ROW_KEYS = V1_ROW_KEYS | {"derived_id"}
V1_FINDING_KEYS = {"severity", "path", "line", "evidence", "impact", "correction"}
V2_FINDING_KEYS = V1_FINDING_KEYS | {"id"}
TOP_LEVEL_KEYS = {"criteria", "tree", "verdict", "coverage", "findings", "finding_ids", "limitations",
                  "changed_files", "chain_ready", "impact", "telemetry"}
STATUSES = ("met", "unmet", "unverified", "advisory", "manual_required",
            "owner_clarification_required")

# The complete review-policy closure: the review engine, the workflow prompt and
# validation that consume it, the configuration that selects the reviewer, and
# the helpers the engine invokes. A Central revision that touches none of these
# cannot change how evidence is produced or accepted. Directories are hashed
# recursively so a new engine module cannot be omitted by forgetting to list it.
POLICY_IDENTITY_VERSION = "v1"
POLICY_DIRECTORIES = (
    "scripts/adversarial-review",
    ".github/actions/delivery-status",
)
POLICY_FILES = (
    ".github/workflows/adversarial-review.yml",
    ".github/workflows/bounded-review.yml",
    ".github/workflows/reconcile-review.yml",
    "config/review-models.conf",
    "scripts/delivery-report/delivery-status.sh",
    "scripts/delivery-report/report.py",
    "scripts/opencode-ai-task/observe-events.py",
    "scripts/opencode-ai-task/select-review-model.sh",
)
IDENTITY = re.compile(r"[0-9a-f]{64}")


def _policy_paths(root):
    paths = []
    for directory in POLICY_DIRECTORIES:
        base = root / directory
        if not base.is_dir():
            return None
        found = sorted(p for p in base.rglob("*")
                       if p.is_file() and "__pycache__" not in p.parts)
        if not found:
            return None
        paths.extend(found)
    for name in POLICY_FILES:
        path = root / name
        if not path.is_file():
            return None
        paths.append(path)
    return sorted(set(paths))


def review_policy_identity(root=None):
    """Content identity of every input that can change review acceptance.

    Returns None when the complete closure is unavailable, so callers fall
    back to the immutable Central SHA instead of accepting partial evidence.
    The identity is deliberately independent of the execution SHA: a docs,
    test or unrelated-script revision is not a new review policy.
    """
    try:
        root = Path(root) if root is not None else Path(__file__).resolve().parents[2]
        paths = _policy_paths(root)
        if not paths:
            return None
        digest = hashlib.sha256((POLICY_IDENTITY_VERSION + "\0").encode())
        for path in paths:
            relative = path.relative_to(root).as_posix()
            digest.update(relative.encode() + b"\0" +
                          hashlib.sha256(path.read_bytes()).hexdigest().encode() + b"\n")
        return digest.hexdigest()
    except (OSError, ValueError):
        return None


def stored_identity(record):
    """The policy identity recorded with immutable acceptance evidence."""
    telemetry = (record or {}).get("telemetry")
    value = telemetry.get("policy_identity") if isinstance(telemetry, dict) else None
    return value if isinstance(value, str) and IDENTITY.fullmatch(value) else None


def compatible(record, current_policy, current_identity=None):
    """Evidence is current for the exact provenance SHA or the verified policy.

    An unknown or partial identity never matches: a stale policy must fail
    closed rather than authorise delivery.
    """
    if not record:
        return False
    if record.get("policy") == current_policy:
        return True
    prior = stored_identity(record)
    return bool(prior and isinstance(current_identity, str)
                and IDENTITY.fullmatch(current_identity) and prior == current_identity)


class AcceptancePolicyError(ValueError):
    """Static trusted acceptance-history rejection, safe for diagnostics."""


def criterion_id(row):
    source = row["source"].strip().casefold()
    requirement = " ".join(row["requirement"].split()).casefold()
    return "AC-" + hashlib.sha256((source + "\0" + requirement).encode()).hexdigest()[:12]


def finding_id(row):
    key = row["path"] + "\0" + " ".join(row["impact"].split()).casefold()
    return "F-" + hashlib.sha256(key.encode()).hexdigest()[:12]


def requirement_identity(row):
    """Stable identity claimed by the reviewer, falling back to exact text."""
    return row.get("prior_id") or criterion_id(row)


def finding_identity(row):
    return row.get("prior_id") or finding_id(row)


def _ids(label, values, pattern, unique=True):
    if unique and len(set(values)) != len(values):
        raise AcceptancePolicyError(f"Duplicate {label} ID")
    if not all(isinstance(value, str) and pattern.fullmatch(value) for value in values):
        raise AcceptancePolicyError(f"Invalid {label} ID")


def record(obj, claim, head, base, context, policy, tree, fingerprints,
           mode="full", counts=None, chain_ready=False, impact=None,
           policy_identity=None):
    rows = []
    for row in obj["requirements"]:
        # Only files whose blobs were read by the trusted API may be used as
        # reusable evidence fingerprints. Everything else is head-bound.
        cited = {path: digest for path, digest in fingerprints.items()
                 if re.search(r"(?<![A-Za-z0-9_./-])" + re.escape(path) +
                              r"(?![A-Za-z0-9_./-])", row["evidence"])}
        derived = criterion_id(row)
        rows.append({"id": requirement_identity(row), "derived_id": derived,
                     "requirement": row["requirement"], "source": row["source"],
                     "status": row["status"], "evidence": row["evidence"],
                     "correction": row["correction"], "files": cited,
                     "head_bound": not bool(cited)})
    _ids("acceptance criterion", [r["id"] for r in rows], CRITERION_ID)
    findings = []
    for finding in obj["findings"]:
        stable = finding_identity(finding)
        findings.append({**{key: finding[key] for key in V1_FINDING_KEYS}, "id": stable})
    _ids("finding", [f["id"] for f in findings], FINDING_ID, unique=False)
    marker = f"<!-- central-ai-assessments v=2 claim={claim} head={head} base={base} context={context} policy={policy} -->"
    telemetry = {"review_mode": mode, "assessment_counts": counts,
                 "policy_identity": (policy_identity
                                     if isinstance(policy_identity, str)
                                     and IDENTITY.fullmatch(policy_identity) else None),
                 "verdict_change_reasons": [r["evidence"][:1000] for r in rows
                                            if "Assessment changed:" in r["evidence"]],
                 "model_invocations": 0 if mode == "incremental" else None,
                 "observed_tokens": None, "reported_cost_usd": None}
    return marker + "\n" + json.dumps({"criteria": rows, "tree": tree,
        "verdict": obj["verdict"], "coverage": obj["coverage"], "findings": findings,
        "limitations": obj["limitations"], "changed_files": fingerprints,
        "finding_ids": [f["id"] for f in findings],
        "chain_ready": chain_ready, "impact": impact, "telemetry": telemetry},
        ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")


def parse(comment, issue_url):
    if ((comment.get("user") or {}).get("login") != "github-actions[bot]"
            or (comment.get("user") or {}).get("type") != "Bot"
            or comment.get("issue_url") != issue_url
            or comment.get("created_at") != comment.get("updated_at")):
        return None
    marker, sep, payload = (comment.get("body") or "").partition("\n")
    match = MARKER_V2.fullmatch(marker)
    version = 2
    if not match:
        match = MARKER_V1.fullmatch(marker)
        version = 1
    if not match or not sep or len(payload.encode()) > 60_000:
        return None
    try:
        obj = json.loads(payload)
        rows = obj["criteria"]
        if set(obj) != TOP_LEVEL_KEYS or not isinstance(rows, list) or not rows or len(rows) > 60:
            return None
        if (not re.fullmatch(r"[0-9a-f]{40}", obj["tree"]) or
                obj["verdict"] not in ("pass", "changes_required", "incomplete") or
                not isinstance(obj["coverage"], list) or not isinstance(obj["findings"], list) or
                not isinstance(obj["limitations"], list) or not isinstance(obj["changed_files"], dict) or
                obj["finding_ids"] != [f.get("id") if version == 2 else finding_id(f) for f in obj["findings"]] or
                type(obj["chain_ready"]) is not bool or
                (obj["impact"] is not None and not isinstance(obj["impact"], dict)) or
                not isinstance(obj["telemetry"], dict) or
                obj["telemetry"].get("review_mode") not in ("full", "incremental") or
                not all(isinstance(k, str) and re.fullmatch(r"[0-9a-f]{40}", v)
                        for k, v in obj["changed_files"].items())):
            return None
        for row in rows:
            if set(row) != (V2_ROW_KEYS if version == 2 else V1_ROW_KEYS):
                return None
            if (row["status"] not in STATUSES or
                    not isinstance(row["files"], dict) or type(row["head_bound"]) is not bool or
                    not all(isinstance(k, str) and re.fullmatch(r"[0-9a-f]{40}", v)
                            for k, v in row["files"].items())):
                return None
            if version == 2:
                if (not CRITERION_ID.fullmatch(row["id"]) or
                        row["derived_id"] != criterion_id(row)):
                    return None
            elif row["id"] != criterion_id(row):
                return None
        _ids("acceptance criterion", [r["id"] for r in rows], CRITERION_ID)
        findings = obj["findings"]
        for index, finding in enumerate(findings):
            expected = V2_FINDING_KEYS if version == 2 else V1_FINDING_KEYS
            if not isinstance(finding, dict) or set(finding) != expected:
                return None
            if version == 2:
                if not FINDING_ID.fullmatch(finding["id"]):
                    return None
            else:
                # Normalise v1 history in memory; the immutable comment is unchanged.
                finding["id"] = obj["finding_ids"][index]
        _ids("finding", [f["id"] for f in findings], FINDING_ID, unique=False)
        # v1 records predate derived ids; their content id is authoritative.
        for row in rows:
            row.setdefault("derived_id", row["id"])
    except (ValueError, KeyError, TypeError):
        return None
    return {"id": comment["id"], "claim": match[1], "head": match[2],
            "base": match[3], "context": match[4], "policy": match[5], **obj}


def latest(comments, issue_url, claim=None):
    claims = {str(c.get("id")) for c in comments
              if ((c.get("user") or {}).get("login") == "github-actions[bot]"
                  and c.get("issue_url") == issue_url
                  and "\n### Independent AI review: " in (c.get("body") or "")
                  and (c.get("body") or "").startswith("<!-- central-ai-advisory-review comment="))}
    records = [r for c in comments if (r := parse(c, issue_url)) and r["claim"] in claims
               and (claim is None or r["claim"] == claim)]
    return max(records, key=lambda r: r["id"], default=None)


def passing_state(latest, record, current_policy, current_identity=None):
    """Classify parsed, immutable acceptance evidence bound to a passing claim.

    The exact Central SHA is provenance. A verified policy identity may accept
    the same evidence from a compatible revision, but unknown or mismatched
    evidence never authorises delivery.
    """
    if (not latest or not record
            or not isinstance(current_policy, str)
            or not re.fullmatch(r"[0-9a-f]{40}", current_policy)
            or not isinstance(latest.get("policy"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", latest["policy"])
            or latest.get("claim") != record.get("claim")
            or latest.get("head") != record.get("head")
            or latest.get("base") != record.get("base")
            or latest.get("context") != record.get("digest")
            or latest.get("chain_ready") is not True
            or latest.get("verdict") != "pass"):
        return "invalid"
    return "current" if compatible(latest, current_policy, current_identity) else "stale-policy"


def _changed_text(old, new):
    return (" ".join(old["requirement"].split()).casefold() != " ".join(new["requirement"].split()).casefold()
            or old["source"].strip().casefold() != new["source"].strip().casefold())


def transition(previous, current, context, policy, fingerprints=None, head=None,
               policy_identity=None):
    """Require complete, explicit reassessment while allowing faithful rewording."""
    if previous is None:
        return {"retained": 0, "reassessed": len(current["requirements"]), "invalidated": 0}
    old = {r["id"]: r for r in previous["criteria"]}
    new = {}
    reclassified = set()
    for row in current["requirements"]:
        derived = criterion_id(row)
        claimed = row.get("prior_id")
        identity = claimed or derived
        if identity in new:
            raise AcceptancePolicyError(f"Duplicate acceptance criterion identity: {identity}")
        if claimed:
            if claimed not in old:
                raise AcceptancePolicyError(
                    f"prior_id does not match a prior acceptance criterion: {claimed}")
            if derived in old and derived != claimed:
                raise AcceptancePolicyError(
                    f"One criterion cannot account for two prior criteria: {claimed}, {derived}")
            if _changed_text(old[claimed], row):
                if "Criterion updated:" not in row["evidence"]:
                    raise AcceptancePolicyError(
                        f"Criterion text changed without an explicit 'Criterion updated:' reason: {claimed}")
                reclassified.add(claimed)
        new[identity] = row
    if previous["context"] != context or not compatible(previous, policy, policy_identity):
        # A changed issue, owner feedback or policy invalidates every prior
        # assessment. The reviewer must enumerate requirements again.
        return {"retained": 0, "reassessed": len(new), "invalidated": len(old)}
    missing = sorted(old.keys() - new.keys())
    if missing:
        raise AcceptancePolicyError(
            "Previous acceptance criterion omitted or reclassified: " + ", ".join(missing[:3]))
    findings = {}
    for finding in current["findings"]:
        derived = finding_id(finding)
        claimed = finding.get("prior_id")
        identity = claimed or derived
        if claimed and identity in findings:
            raise AcceptancePolicyError(f"Duplicate finding identity: {identity}")
        if claimed:
            if claimed not in previous["finding_ids"]:
                raise AcceptancePolicyError(f"prior_id does not match a prior finding: {claimed}")
            if derived in previous["finding_ids"] and derived != claimed:
                raise AcceptancePolicyError(
                    f"One finding cannot account for two prior findings: {claimed}, {derived}")
            prior = next(f for f in previous["findings"] if f["id"] == claimed)
            if prior["severity"] != finding["severity"] and "Assessment changed:" not in finding["evidence"]:
                raise AcceptancePolicyError(
                    f"Finding severity changed without an explicit 'Assessment changed:' reason: {claimed}")
        findings[identity] = finding
    narrative = "\n".join([r["evidence"] for r in current["requirements"]] + current["limitations"])
    for ident in previous["finding_ids"]:
        if ident not in findings and f"Finding resolved: {ident}" not in narrative:
            raise AcceptancePolicyError(
                f"Prior finding omitted without explicit resolution evidence: {ident}")
    changed = [key for key in old if old[key]["status"] != new[key]["status"]]
    for key in changed:
        if "Assessment changed:" not in new[key]["evidence"]:
            raise AcceptancePolicyError(
                f"Changed acceptance status needs an explicit evidence-based reason: {key}")
    stale = set()
    if fingerprints is not None and head is not None:
        stale = {key for key, row in old.items()
                 if (row["head_bound"] and previous["head"] != head) or
                 any(fingerprints.get(path) != digest for path, digest in row["files"].items())}
    reassessed = set(changed) | stale | reclassified | (new.keys() - old.keys())
    return {"retained": len(old.keys() - reassessed), "reassessed": len(reassessed),
            "invalidated": len(stale)}


def impact(previous, context, policy, fingerprints, head, policy_identity=None):
    """Conservative evidence reuse; unknown dependencies require full review."""
    if previous is None or previous["context"] != context or not compatible(previous, policy, policy_identity):
        return "full"
    for row in previous["criteria"]:
        if row["head_bound"] and previous["head"] != head:
            return "full"
        if any(fingerprints.get(path) != digest for path, digest in row["files"].items()):
            return "full"
    return "incremental"


def exact_tree_revalidation(previous, context, policy, tree, changed_files,
                            policy_identity=None):
    """A different commit with identical full source tree needs no new AI read."""
    return bool(previous and previous["chain_ready"] and previous["verdict"] == "pass" and previous["context"] == context
                and compatible(previous, policy, policy_identity) and previous["tree"] == tree
                and previous["changed_files"] == changed_files and
                not previous["findings"] and not previous["limitations"] and
                all(r["status"] in ("met", "advisory", "manual_required")
                    for r in previous["criteria"]))


def base_only_revalidation(previous, context, policy, changed_files, base_files,
                           policy_identity=None):
    """A verified base-only merge can retain a complete prior assessment.

    The caller must separately prove that the current head descends from the
    reviewed head and contains the current base. Identical PR file blobs and a
    complete, disjoint base change list mean no reviewed file changed; fresh
    mandatory CI covers the merged snapshot. Any head-bound criterion, cited
    base-changed file, finding, limitation or non-pass state forces a full
    review. Dependency interactions remain a documented residual risk.
    """
    if (previous is None or not previous["chain_ready"] or previous["verdict"] != "pass"
            or previous["context"] != context or not compatible(previous, policy, policy_identity)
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


def no_actionable_progress(previous, current, context, policy, policy_identity=None):
    """No new information since the prior assessment.

    A source change alone is not progress: if the same blocking findings and
    the same actionable criteria persist with unchanged evidence, another
    paid revision would repeat the same work. Any resolved finding, changed
    status or changed correction is progress and keeps the bounded loop.
    """
    if previous is None or previous["context"] != context or not compatible(previous, policy, policy_identity):
        return False
    old_criteria = {r["id"]: r for r in previous["criteria"]
                    if r["status"] == "unmet" or (r["status"] == "unverified" and r["correction"].strip())}
    new_criteria = {requirement_identity(r): r for r in current["requirements"]}
    criteria_stalled = bool(old_criteria) and all(
        key in new_criteria and new_criteria[key]["status"] == row["status"]
        and new_criteria[key]["correction"] == row["correction"]
        for key, row in old_criteria.items())
    old_findings = {f["id"] for f in previous["findings"] if f["severity"] in ("critical", "high")}
    new_findings = {finding_identity(f) for f in current["findings"] if f["severity"] in ("critical", "high")}
    findings_stalled = bool(old_findings) and old_findings == new_findings
    return criteria_stalled or findings_stalled


def impact_report(previous, context, policy, head, base, tree, files, base_files=None,
                  policy_identity=None):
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
    policy_changed = not compatible(previous, policy, policy_identity)
    same_tree = previous["tree"] == tree
    same_diff = not pr_changed
    reassess, candidates = [], []
    for row in previous["criteria"]:
        affected = (context_changed or policy_changed or
                    (row["head_bound"] and previous["head"] != head) or
                    bool(set(row["files"]) & changed) or
                    any(files.get(path) != digest for path, digest in row["files"].items()))
        (reassess if affected else candidates).append(row["id"])
    safe_reuse = exact_tree_revalidation(previous, context, policy, tree, files,
                                        policy_identity=policy_identity)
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
