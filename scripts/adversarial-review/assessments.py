"""Trusted acceptance history. Records are immutable PR comments, not agent files."""
import hashlib
import json
import os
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

# An ordinary consumer delivery keeps the documented default: P0/P1 findings
# and essential unmet criteria block, while P2/P3 findings stay advisory.
# Central self-maintenance has an independently enforced, stricter release
# policy: actionable in-scope P0-P2 findings block and every P3 finding needs a
# recorded disposition. This is a policy distinction, not a second engine.
CONSUMER_POLICY = "consumer"
CENTRAL_RELEASE_POLICY = "central-release"
POLICY_SEVERITIES = {
    CONSUMER_POLICY: ("critical", "high"),
    CENTRAL_RELEASE_POLICY: ("critical", "high", "medium"),
}
POLICY_FILENAME = "release-policy.conf"
# The trusted checkout keeps the policy under config/. The isolated reviewer
# stages only the trusted scripts, so authorise copies the same file beside
# them. Resolve that staged copy first; never read a policy from candidate code.
POLICY_CONFIGS = (
    Path(__file__).resolve().parent / POLICY_FILENAME,
    Path(__file__).resolve().parents[2] / "config" / POLICY_FILENAME,
)
# The complete review-policy closure. A Central deployment that changes none of
# these inputs cannot change how a review is judged, so existing evidence may be
# rebound instead of spending a fresh review. Directories are hashed
# recursively: a new engine module is material without editing this list.
# Reviewer model selection is a review input even though it lives in the task
# scripts, and the entry workflows own the triggers, required checks and policy
# publication that decide when a review is valid.
POLICY_CLOSURE = (
    "scripts/adversarial-review",
    "scripts/opencode-ai-task/select-review-model.sh",
    ".github/actions/delivery-status",
    ".github/workflows/central-ai-review.yml",
    ".github/workflows/bounded-review.yml",
    ".github/workflows/adversarial-review.yml",
    ".github/workflows/reconcile-review.yml",
    ".github/workflows/central-ai-policy.yml",
    ".github/workflows/ai-policy.yml",
    "config/release-policy.conf",
    "config/review-models.conf",
)
IDENTITY = re.compile(r"[0-9a-f]{64}")


def policy_config():
    """The trusted policy file for this layout, preferring the staged copy."""
    for path in POLICY_CONFIGS:
        if path.is_file():
            return path
    return POLICY_CONFIGS[-1]


def review_policy_identity(root=None):
    """Content identity of the review-policy closure, or None if unprovable.

    The immutable Central SHA is provenance, not policy: an unrelated
    deployment (documentation, another subsystem) moves it without changing any
    review input. Hashing the closure lets a caller distinguish that
    non-material move from a real policy change. Any missing or unreadable
    input returns None so the caller falls back to exact-SHA comparison (fail
    closed) instead of partial evidence.
    """
    root = Path(root) if root is not None else Path(__file__).resolve().parents[2]
    digest = hashlib.sha256(b"central-review-policy-v1\0")
    for entry in POLICY_CLOSURE:
        path = root / entry
        if not path.exists():
            return None
        files = sorted((item for item in path.rglob("*") if item.is_file()
                        and "__pycache__" not in item.parts
                        and item.suffix not in (".pyc", ".pyo"))
                       if path.is_dir() else [path])
        if not files:
            return None
        for item in files:
            try:
                data = item.read_bytes()
            except OSError:
                return None
            relative = item.relative_to(root).as_posix().encode()
            digest.update(relative + b"\0" + str(len(data)).encode() + b"\0" + data + b"\0")
    return digest.hexdigest()


def central_repository(path=None):
    """The repository that owns the trusted Central workflow revision."""
    values = {}
    try:
        text = (path or policy_config()).read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values.get("central_repository", "")


def review_policy(environ=None, central=None):
    """Select the release review policy from trusted run identity only.

    The Central checkout and its configuration are trusted main, but a
    consumer run also executes them. The reviewed repository therefore decides:
    only Central reviewing itself gets the stricter release policy. Candidate
    code cannot change either side of this comparison.
    """
    environ = os.environ if environ is None else environ
    repository = environ.get("GITHUB_REPOSITORY", "")
    owner = central if central is not None else central_repository()
    return CENTRAL_RELEASE_POLICY if owner and repository.lower() == owner.lower() else CONSUMER_POLICY


def blocking_severities(mode=None):
    """Pure policy lookup. Production passes review_policy() explicitly."""
    return POLICY_SEVERITIES[mode or CONSUMER_POLICY]


def blocking_findings(findings, mode=None):
    severities = blocking_severities(mode)
    return [f for f in findings if f.get("severity") in severities]


def undisposed_findings(findings, mode=None):
    """P3 findings need an explicit disposition under the Central policy."""
    if (mode or CONSUMER_POLICY) != CENTRAL_RELEASE_POLICY:
        return []
    return [f for f in findings if f.get("severity") == "low"
            and not (f.get("correction") or "").strip()]


class AcceptancePolicyError(ValueError):
    """Static trusted acceptance-history rejection, safe for diagnostics."""


def criterion_id(row):
    source = row["source"].strip().casefold()
    requirement = " ".join(row["requirement"].split()).casefold()
    return "AC-" + hashlib.sha256((source + "\0" + requirement).encode()).hexdigest()[:12]


def finding_id(row):
    key = row["path"] + "\0" + " ".join(row["impact"].split()).casefold()
    return "F-" + hashlib.sha256(key.encode()).hexdigest()[:12]


def prior_claim(row):
    """Canonical optional prior identity claimed by a row, or None.

    Absence is exactly: the field is omitted, JSON null, or a blank string.
    Any other value (false, zero, an array or object) is returned unchanged so
    validation rejects it with a type-safe diagnostic instead of silently
    treating malformed data as no claim.
    """
    if not isinstance(row, dict) or "prior_id" not in row:
        return None
    value = row["prior_id"]
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    return value


def normalise_prior_claims(obj):
    """Drop canonical non-claims in place; never coerce another type to absence."""
    if not isinstance(obj, dict):
        return obj
    for key in ("requirements", "findings"):
        rows = obj.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict) and "prior_id" in row and prior_claim(row) is None:
                row.pop("prior_id", None)
    return obj


def requirement_identity(row):
    """Stable identity claimed by the reviewer, falling back to exact text."""
    claimed = prior_claim(row)
    return criterion_id(row) if claimed is None else claimed


def finding_identity(row):
    claimed = prior_claim(row)
    return finding_id(row) if claimed is None else claimed


def _ids(label, values, pattern, unique=True):
    if unique and len(set(values)) != len(values):
        raise AcceptancePolicyError(f"Duplicate {label} ID")
    if not all(isinstance(value, str) and pattern.fullmatch(value) for value in values):
        raise AcceptancePolicyError(f"Invalid {label} ID")


def record(obj, claim, head, base, context, policy, tree, fingerprints,
           mode="full", counts=None, chain_ready=False, impact=None):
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
                 "verdict_change_reasons": [r["evidence"][:1000] for r in rows
                                            if "Assessment changed:" in r["evidence"]],
                 "model_invocations": 0 if mode == "incremental" else None,
                 "observed_tokens": None, "reported_cost_usd": None,
                 # Policy provenance separate from the execution SHA above:
                 # the same identity means this deployment changed no review
                 # input, so a later reader may safely rebind the evidence.
                 "review_policy_identity": review_policy_identity()}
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


def policy_compatible(latest, current_policy, current_identity=None):
    """Whether recorded policy evidence covers the current review policy.

    A verified matching policy identity proves the deployment changed no
    review input, so the exact provenance SHA may differ. Anything unprovable
    (no identity on either side, a malformed value or a different identity)
    falls back to exact-SHA comparison: unknown never authorises reuse.
    """
    recorded = ((latest or {}).get("telemetry") or {}).get("review_policy_identity")
    if recorded not in (None, "") and current_identity not in (None, ""):
        if not (isinstance(recorded, str) and IDENTITY.fullmatch(recorded)
                and isinstance(current_identity, str)
                and IDENTITY.fullmatch(current_identity)):
            return False
        return recorded == current_identity
    return (latest or {}).get("policy") == current_policy


def passing_state(latest, record, current_policy, mode=None, current_identity=None):
    """Classify parsed, immutable acceptance evidence bound to a passing claim.

    A Central SHA is deliberately the conservative compatibility identity.
    Unknown or mismatched evidence never authorises delivery. The current
    release policy is also re-applied to the recorded findings so a passing
    claim from the consumer default cannot release a Central candidate with a
    blocking P2 or an undisposed P3.
    """
    if (not latest or not record
            or not isinstance(current_policy, str)
            or not re.fullmatch(r"[0-9a-f]{40}", current_policy)
            or not isinstance(latest.get("policy"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", latest["policy"])
            or latest.get("claim") != record.get("claim")
            or latest.get("head") != record.get("head")
            or latest.get("base") != record.get("base")
            or latest.get("context") not in {record.get("digest"), record.get("legacy_digest")}
            or latest.get("chain_ready") is not True
            or latest.get("verdict") != "pass"
            or blocking_findings(latest.get("findings") or [], mode)
            or undisposed_findings(latest.get("findings") or [], mode)):
        return "invalid"
    return ("current" if policy_compatible(latest, current_policy, current_identity)
            else "stale-policy")


def _changed_text(old, new):
    return (" ".join(old["requirement"].split()).casefold() != " ".join(new["requirement"].split()).casefold()
            or old["source"].strip().casefold() != new["source"].strip().casefold())


def _claim_diagnostic(value):
    """A validated ID or a bounded type name; never model-controlled prose."""
    if isinstance(value, str) and re.fullmatch(r"(?:AC|F)-[0-9a-f]{12}", value):
        return value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _reject_first_history_claims(current):
    """No accepted history means there is nothing an identity claim can continue.

    A syntactically valid invented AC-/F- value is still a claim about a past
    that does not exist. Derive first-round identities from the validated rows.
    """
    for key in ("requirements", "findings"):
        for index, row in enumerate(current.get(key) or []):
            claimed = prior_claim(row)
            if claimed is not None:
                raise AcceptancePolicyError(
                    f"{key}[{index}].prior_id has no accepted prior assessment: "
                    f"{_claim_diagnostic(claimed)}")


def transition(previous, current, context, policy, fingerprints=None, head=None):
    """Require complete, explicit reassessment while allowing faithful rewording."""
    if previous is None:
        _reject_first_history_claims(current)
        return {"retained": 0, "reassessed": len(current["requirements"]), "invalidated": 0}
    old = {r["id"]: r for r in previous["criteria"]}
    new = {}
    reclassified = set()
    for row in current["requirements"]:
        derived = criterion_id(row)
        claimed = prior_claim(row)
        identity = derived if claimed is None else claimed
        if claimed is not None and not (isinstance(claimed, str) and CRITERION_ID.fullmatch(claimed)):
            raise AcceptancePolicyError(
                f"Invalid acceptance criterion prior_id: {_claim_diagnostic(claimed)}")
        if identity in new:
            raise AcceptancePolicyError(f"Duplicate acceptance criterion identity: {identity}")
        if claimed is not None:
            if claimed not in old:
                raise AcceptancePolicyError(
                    f"prior_id does not match a prior acceptance criterion: {claimed}")
            if derived in old and derived != claimed:
                raise AcceptancePolicyError(
                    f"One criterion cannot account for two prior criteria: {claimed}, {derived}")
            if _changed_text(old[claimed], row):
                if "Criterion updated:" not in row["evidence"]:
                    raise AcceptancePolicyError(
                        f"Criterion text changed without an explicit 'Criterion updated:' reason: {claimed}; "
                        "keep the prior text or append the concrete clarification to evidence")
                reclassified.add(claimed)
        new[identity] = row
    if previous["context"] != context or previous["policy"] != policy:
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
        claimed = prior_claim(finding)
        identity = derived if claimed is None else claimed
        if claimed is not None and not (isinstance(claimed, str) and FINDING_ID.fullmatch(claimed)):
            raise AcceptancePolicyError(f"Invalid finding prior_id: {_claim_diagnostic(claimed)}")
        if claimed is not None and identity in findings:
            raise AcceptancePolicyError(f"Duplicate finding identity: {identity}")
        if claimed is not None:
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


def no_actionable_progress(previous, current, context, policy, mode=None):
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
    new_criteria = {requirement_identity(r): r for r in current["requirements"]}
    criteria_stalled = bool(old_criteria) and all(
        key in new_criteria and new_criteria[key]["status"] == row["status"]
        and new_criteria[key]["correction"] == row["correction"]
        for key, row in old_criteria.items())
    severities = blocking_severities(mode)
    old_findings = {f["id"] for f in previous["findings"] if f["severity"] in severities}
    new_findings = {finding_identity(f) for f in current["findings"] if f["severity"] in severities}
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
