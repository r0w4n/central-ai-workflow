"""Durable, trusted issue requirements captured before an AI task starts.

The claim is a GitHub Actions bot issue comment. Its payload is compressed only
to fit GitHub's comment limit; the digest covers the uncompressed canonical
JSON. A missing, edited, or malformed claim fails closed.

An admission-bound claim also records the trusted admission comment that
authorised it. A claim is reused while that admission is current, and a new
immutable claim may replace a retired one (released admission with no remaining
delivery, or authenticated retirement evidence bound to the preserved ref and
head) after a fresh admission. Publication refuses a released or superseded
claim. Historical claims are never edited or deleted: pull requests keep
reading the claim they recorded.
"""
import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path


MARKER = re.compile(r"<!-- central-ai-issue-claim v=1 issue=([1-9][0-9]*) sha256=([0-9a-f]{64}) -->")
PR_MARKER = re.compile(r"<!-- central-ai-issue-claim id=([1-9][0-9]*) sha256=([0-9a-f]{64}) -->")
RELEASE = re.compile(r"<!-- central-ai-admission-released claim=([1-9][0-9]*) -->")
SLOT_DISPOSITION = re.compile(
    r"<!-- central-ai-slot-disposition issue=([1-9][0-9]*) key=([0-9a-f]{64}) "
    r"head=([0-9a-f]{40}) branch=ai/issue-([1-9][0-9]*) "
    r"snapshot=([0-9a-f]{64}) blockers=([0-9a-f]{64}) -->")
SLOT_EVIDENCE = re.compile(
    r"<!-- central-ai-slot-evidence issue=([1-9][0-9]*) "
    r"head=([0-9a-f]{40}|none) branch=ai/issue-([1-9][0-9]*) "
    r"snapshot=([0-9a-f]{64}) blockers=([0-9a-f]{64}) -->")
MAX_PAYLOAD = 250_000
MAX_COMMENT = 60_000
NOTICE = ("Central AI claimed this issue. Later issue edits and comments are follow-up work; "
          "file a new issue for them. Once the resulting pull request is ready, "
          "convert it to draft to hold delivery.")
BASE_FIELDS = frozenset({"issue", "repository", "title", "body", "author",
                         "comments", "labels"})
ADMISSION_FIELDS = frozenset({"id", "sha256"})


def require(value, message):
    if not value:
        raise ValueError(message)


def admission_module():
    """Load the central admission contract without requiring it for plain reads.

    The reviewer and the trusted implement-job snapshot package only this file,
    so an unconditional import would break reads that never touch admission.
    """
    path = Path(__file__).resolve().parents[1] / "central-maintenance"
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
    import admission
    return admission


def requirements_module():
    """Load the shared effective-requirements contract on first use.

    The reviewer and trusted read jobs may stage this file alone. Look beside
    it first, then in the central-maintenance directory of a full checkout.
    """
    here = Path(__file__).resolve().parent
    for path in (here, here.parent / "central-maintenance"):
        if (path / "requirements.py").is_file():
            if str(path) not in sys.path:
                sys.path.insert(0, str(path))
            break
    import requirements
    return requirements


def scheduler_module():
    """Load the title-dependency policy shared with Central maintenance.

    The claim boundary is the last trusted check before an implementation
    starts, so it honours the same owner-authored title dependency as the
    scheduler even when ``ai-task`` was applied manually. The module is loaded
    on first use: most claims never touch a dependency.
    """
    path = Path(__file__).resolve().parents[1] / "central-maintenance"
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
    import scheduler
    return scheduler


def title_dependency_hold(issue, repo, owner):
    """Visible hold reason for an unsatisfied owner-authored title dependency.

    A dependency marker is owner-authored authority, so a public author gains
    nothing from it. The chain is resolved exactly as the scheduler resolves
    it, including cycle detection, and an invalid marker is a hold rather than
    an implicit absence.
    """
    module = scheduler_module()
    policy = module.schedule
    if not policy.marker_authorised(
            {"author": (issue.get("user") or {}).get("login")}, owner):
        return None
    marker = policy.dependency_marker(issue)
    if marker is None:
        return None
    if marker.get("error"):
        record = marker
    else:
        def runner(args, input_text=None):
            require(args[:1] == ["api"] and len(args) == 2 and input_text is None,
                    "Unexpected dependency read")
            try:
                return json.dumps(api(args[1]))
            except subprocess.CalledProcessError as exc:
                detail = exc.stderr or b""
                if isinstance(detail, bytes):
                    detail = detail.decode(errors="replace")
                raise RuntimeError(detail or str(exc)) from exc
        record = module.resolve_title_dependency(
            issue["number"], marker, repo, {}, {}, runner, owner)
    return policy.dependency_reason(record)


def api(path, *args):
    # Branch existence checks must distinguish a real HTTP 404 from other
    # failures. Without stderr=PIPE, CalledProcessError.stderr is always None.
    return json.loads(subprocess.check_output(
        ["gh", "api", path, *args], timeout=40, stderr=subprocess.PIPE))


def pages(path):
    return json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", path], timeout=40))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def issue_path(repo, number):
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo), "Invalid repository")
    require(type(number) is int and number > 0, "Invalid issue number")
    return f"repos/{repo}/issues/{number}"


def trusted(comment, repo, number):
    user = comment.get("user") or {}
    return (user.get("login") == "github-actions[bot]" and user.get("type") == "Bot"
            and comment.get("issue_url") == f"https://api.github.com/{issue_path(repo, number)}"
            and type(comment.get("id")) is int and comment["id"] > 0
            and comment.get("created_at") and comment["created_at"] == comment.get("updated_at"))


def decode(comment, repo, number, expected_digest=None):
    require(trusted(comment, repo, number), "Issue claim is not an unedited trusted comment")
    lines = (comment.get("body") or "").splitlines()
    require(len(lines) == 3, "Invalid issue claim structure")
    match = MARKER.fullmatch(lines[0])
    require(match and int(match[1]) == number, "Issue claim does not match linked issue")
    require(expected_digest is None or match[2] == expected_digest, "Issue claim digest changed")
    require(lines[1].startswith("<!-- payload=") and lines[1].endswith(" -->"),
            "Invalid issue claim payload marker")
    payload = lines[1][len("<!-- payload="):-len(" -->")]
    require(len(payload) <= MAX_COMMENT, "Issue claim exceeds size limit")
    try:
        compressed = base64.b64decode(payload, validate=True)
        body = zlib.decompressobj()
        raw = body.decompress(compressed, MAX_PAYLOAD + 1)
        require(len(raw) <= MAX_PAYLOAD and body.eof and not body.unused_data,
                "Issue claim payload is too large or incomplete")
        value = json.loads(raw)
    except (ValueError, binascii.Error, zlib.error, json.JSONDecodeError) as exc:
        raise ValueError("Invalid issue claim payload") from exc
    require(digest(value) == match[2], "Issue claim content changed")
    require(type(value) is dict and BASE_FIELDS <= frozenset(value)
            and frozenset(value) <= BASE_FIELDS | {"admission", "requirements"},
            "Invalid issue claim fields")
    require(value["issue"] == number and value["repository"] == repo
            and isinstance(value["title"], str) and bool(value["title"].strip())
            and isinstance(value["body"], str) and bool(value["body"].strip())
            and isinstance(value["author"], str) and isinstance(value["comments"], list)
            and isinstance(value["labels"], list) and all(type(x) is dict and set(x) == {"name"}
                                                          and isinstance(x["name"], str) for x in value["labels"]),
            "Invalid issue claim fields")
    if "admission" in value:
        identity = value["admission"]
        require(type(identity) is dict and set(identity) == ADMISSION_FIELDS
                and type(identity["id"]) is int and identity["id"] > 0
                and isinstance(identity["sha256"], str)
                and re.fullmatch(r"[0-9a-f]{64}", identity["sha256"]),
                "Invalid issue claim admission")
    if "requirements" in value:
        requirements_module().validate_record(value["requirements"])
    require(all(type(c) is dict and set(c) == {"id", "body", "html_url", "created_at", "author", "author_type"}
                and type(c["id"]) is int and isinstance(c["body"], str)
                and isinstance(c["author"], str) for c in value["comments"]),
            "Invalid issue claim comments")
    return value, match[2]


def load(repo, number, claim_id, expected_digest=None):
    require(type(claim_id) is int and claim_id > 0, "Invalid issue claim ID")
    comment = api(f"repos/{repo}/issues/comments/{claim_id}")
    return decode(comment, repo, number, expected_digest)


def verify_publication(repo, number, claim_id, expected_digest=None):
    """Publication boundary: a released or superseded claim cannot write."""
    require(type(claim_id) is int and claim_id > 0, "Invalid issue claim ID")
    comment = api(f"repos/{repo}/issues/comments/{claim_id}")
    value, checksum = decode(comment, repo, number, expected_digest)
    stored = value.get("admission")
    if stored is None:
        return value, checksum
    module = admission_module()
    comments = comment_pages(issue_path(repo, number) + "/comments?per_page=100")
    admissions = {row["id"]: row for row in module.claim_list(
        comments, repo, number, datetime.now(timezone.utc))}
    own = admissions.get(stored["id"])
    require(own is not None, "Admission comment was not found")
    require(not own["released"], "Admission was released")
    records = claim_records(comments, repo, number)
    mine = next((record for record in records if record["id"] == claim_id), None)
    require(mine is not None, "Issue claim was not found in live comments")
    own_key = (module.parse_time(mine["comment"]["created_at"]), mine["id"])
    for other in records:
        if other["id"] == claim_id:
            continue
        identity = other["value"].get("admission")
        if identity is None:
            continue
        row = admissions.get(identity["id"])
        if row is None or row["released"]:
            continue
        other_key = (module.parse_time(other["comment"]["created_at"]),
                     other["id"])
        if other_key > own_key:
            raise ValueError("Admission was superseded by a newer admission")
    return value, checksum


def marker_from_pr(pr_body):
    matches = PR_MARKER.findall(pr_body or "")
    require(len(matches) <= 1 and ("central-ai-issue-claim" not in (pr_body or "") or len(matches) == 1),
            "Missing or ambiguous issue claim marker")
    return (int(matches[0][0]), matches[0][1]) if matches else None


def frozen_issue(issue, value, claim_id):
    """The single requirements view: frozen contract over live administrative state.

    Review, engineering, handover, arming and required policy all derive their
    requirements context from this overlay of one verified claim. Callers keep
    reading the live issue for holds, labels and lifecycle state; only the
    owner-controlled requirements snapshot is frozen.
    """
    record = value.get("requirements")
    if record is not None:
        requirements_module().validate_record(record)
    return {**issue, "title": value["title"], "body": value["body"],
            "_claim_comments": value["comments"], "_claim_id": claim_id,
            "_requirements": record}


def owner_comments(author, comments):
    rows = []
    for comment in comments:
        user = comment.get("user") or {}
        if user.get("login", "").lower() != author.lower() or user.get("type") != "User":
            continue
        rows.append({"id": comment["id"], "body": comment.get("body") or "",
                     "html_url": comment.get("html_url"), "created_at": comment.get("created_at"),
                     "author": user["login"], "author_type": user["type"]})
    return sorted(rows, key=lambda row: row["id"])


def comment_pages(path):
    return [comment for page in pages(path) for comment in page]


def claim_records(comments, repo, number):
    records = []
    for comment in comments:
        if ((comment.get("user") or {}).get("login") != "github-actions[bot]"
                or not MARKER.match((comment.get("body") or "").split("\n", 1)[0])):
            continue
        value, checksum = decode(comment, repo, number)
        records.append({"id": comment["id"], "comment": comment,
                        "checksum": checksum, "value": value})
    require(len({record["id"] for record in records}) == len(records),
            "Duplicate issue claim comment")
    return records


def claim_snapshot(value):
    return admission_module().snapshot_sha256({
        "number": value["issue"], "title": value["title"], "body": value["body"],
        "labels": [label["name"] for label in value["labels"]]})


def lifecycle_identity(record, admissions, comments, repo, number):
    """Trusted admission for a claim, or None when a legacy claim has none.

    A bound claim names its admission directly. A legacy claim is associated by
    the issue snapshot it froze and the admission window it was created in; more
    than one match is ambiguous and fails closed.
    """
    stored = record["value"].get("admission")
    if stored is not None:
        target = stored["id"]
        matches = [comment for comment in comments if comment.get("id") == target]
        require(len(matches) == 1,
                f"Frozen contract references an unknown admission {target}")
        module = admission_module()
        payload = module.decode(matches[0], repo, number, expected_id=target)
        require(module.digest(payload) == stored["sha256"],
                "Frozen contract admission digest changed")
        rows = [row for row in admissions if row["id"] == target]
        require(len(rows) == 1, "Admission lifecycle record is missing")
        return rows[0]
    module = admission_module()
    snapshot = claim_snapshot(record["value"])
    created = module.parse_time(record["comment"]["created_at"])
    rows = [row for row in admissions
            if row["snapshot_sha256"] == snapshot
            and module.parse_time(row["created_at"]) <= created
            < module.parse_time(row["expires_at"])]
    require(len(rows) <= 1, "Legacy issue claim admission is ambiguous")
    return rows[0] if rows else None


def endpoint_exists(path):
    try:
        api(path)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr or b""
        if isinstance(detail, str):
            detail = detail.encode()
        if re.search(rb"\bHTTP 404\b", detail):
            return False
        raise
    return True


def delivery_state(repo, number, cache):
    """Live preserved delivery: task branch and open pull-request head."""
    if "state" not in cache:
        branch = f"ai/issue-{number}"
        owner = repo.split("/", 1)[0]
        try:
            info = api(f"repos/{repo}/branches/{branch}")
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr or b""
            if isinstance(detail, str):
                detail = detail.encode()
            if not re.search(rb"\bHTTP 404\b", detail):
                raise
            branch_present, branch_head = False, ""
        else:
            require(isinstance(info, dict), "Invalid branch response")
            branch_present = True
            raw = ((info.get("commit") or {}).get("sha") or "")
            branch_head = (raw if isinstance(raw, str)
                           and re.fullmatch(r"[0-9a-f]{40}", raw) else "")
        pulls = api(f"repos/{repo}/pulls?state=open&head={owner}:{branch}")
        require(isinstance(pulls, list), "Invalid pull request list")
        rows = [row for row in pulls if isinstance(row, dict)
                and ((row.get("head") or {}).get("ref") == branch)]
        pr_head = ""
        for row in rows:
            raw = ((row.get("head") or {}).get("sha") or "")
            if isinstance(raw, str) and re.fullmatch(r"[0-9a-f]{40}", raw):
                pr_head = raw
                break
        cache["state"] = {"present": branch_present or bool(rows),
                          "branch": branch_present, "pr": bool(rows),
                          "head": pr_head or branch_head}
    return cache["state"]


def delivery_present(repo, number, cache):
    """A branch or open AI pull request still owns the previous delivery."""
    return delivery_state(repo, number, cache)["present"]


def resume_witness(comments, repo, number, admission_id, delivery, before=None):
    """Authenticated retirement authorising reuse of a preserved ref and head.

    Only an unedited automation comment bound to this issue may retire the old
    delivery: a slot disposition bound to the preserved head, or a release
    receipt for this admission carrying slot evidence bound to the same head.
    The witness must predate the fresh admission that now claims the work.
    """
    head = (delivery or {}).get("head") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        return None
    branch = f"ai/issue-{number}"
    cutoff = None
    if before is not None:
        try:
            cutoff = admission_module().parse_time(before)
        except ValueError:
            return None
    for comment in comments or []:
        if not trusted(comment, repo, number):
            continue
        if cutoff is not None:
            try:
                created = admission_module().parse_time(comment.get("created_at"))
            except ValueError:
                continue
            if created > cutoff:
                continue
        body = comment.get("body") or ""
        first = body.split("\n", 1)[0]
        match = SLOT_DISPOSITION.fullmatch(first)
        if match:
            if (int(match[1]) == number and int(match[4]) == number
                    and match[3] == head):
                return {"kind": "slot-disposition", "id": comment.get("id"),
                        "branch": branch, "head": head,
                        "snapshot": match[5], "blockers": match[6]}
            continue
        release = RELEASE.fullmatch(first)
        if release and int(release[1]) == admission_id:
            evidence = SLOT_EVIDENCE.search(body)
            if (evidence and int(evidence[1]) == number
                    and int(evidence[3]) == number and evidence[2] == head):
                return {"kind": "release-evidence", "id": comment.get("id"),
                        "branch": branch, "head": head,
                        "snapshot": evidence[4], "blockers": evidence[5]}
    return None


def _linked_evidence(repo, issue, comments, owner=None):
    """Bounded evidence for owner decisions on issues referenced by owner text."""
    module = requirements_module()
    found = module.local_references(
        module.owner_texts((issue.get("user") or {}).get("login"),
                           issue.get("body"), comments, owner),
        issue.get("number"), repo)
    evidence = []
    for linked in found[:module.MAX_LINKED_ISSUES]:
        try:
            evidence.append({
                "issue": api(f"repos/{repo}/issues/{linked}"),
                "comments": comment_pages(
                    f"repos/{repo}/issues/{linked}/comments?per_page=100")})
        except (subprocess.CalledProcessError, OSError, ValueError,
                KeyError, TypeError) as exc:
            detail = getattr(exc, "stderr", None) or str(exc)
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            evidence.append({
                "issue": {"number": linked}, "comments": [],
                "error": (f"linked issue #{linked} could not be read: "
                          f"{' '.join(str(detail).split())[:300]}")})
    return evidence


def claim_policy():
    """Policy revision for a claim that has no trusted admission.

    An admission-bound claim carries the exact revision in its payload. An
    owner-label, status or recovery dispatch has no such evidence, so the
    revision is explicitly ``unversioned``; the effective decision set is still
    reconciled from the live owner comments before the claim is frozen.
    """
    value = os.environ.get("CENTRAL_SHA", "")
    return value if re.fullmatch(r"[0-9a-f]{40}", value) else "unversioned"


def current_admission(admission_id, comments, issue, repo, number, now,
                      owner=None):
    """Revalidate one admission and return its identity and effective record.

    An admission produced by the trusted scheduler binds the effective
    requirements identity and policy revision. Recomputing it from this exact
    live issue and comment set is the admission-to-claim revalidation: stale,
    missing, tampered or superseded evidence fails closed before a claim is
    frozen. A legacy admission without requirement evidence is reconciled at
    this boundary too, so it cannot freeze an already-superseded contract.
    """
    matches = [comment for comment in comments if comment.get("id") == admission_id]
    require(len(matches) == 1, "Admission comment was not found")
    module = admission_module()
    payload = module.decode(matches[0], repo, number, expected_id=admission_id)
    require(admission_id not in module.released_ids(comments, repo, number),
            "Admission was released")
    created = module.parse_time(payload["created_at"])
    expires = module.parse_time(payload["expires_at"])
    require(created <= now < expires, "Admission is not current")
    require(payload["snapshot_sha256"] == module.snapshot_sha256(issue),
            "Issue changed after admission")
    expected = payload.get("requirements_sha256")
    policy = payload.get("requirements_policy")
    module = requirements_module()
    linked = _linked_evidence(repo, issue, comments, owner)
    if expected is not None or policy is not None:
        require(isinstance(expected, str) and isinstance(policy, str),
                "Admission has incomplete requirement evidence")
        current = claim_policy()
        if current != "unversioned" and current != policy:
            raise ValueError(
                "Central policy advanced after admission; request a fresh admission")
        record = module.verify(expected, issue, comments, policy, owner,
                               linked=linked)
    else:
        record = module.reconcile(issue, comments, claim_policy(), owner,
                                  linked=linked)
        module.require_effective(record)
    return {"id": admission_id, "sha256": module.digest(payload)}, record


def route_requirements(record, repository, number=None):
    """Partition frozen criteria and block ordinary work needing protected authority.

    The classification is deterministic from the frozen record, so it is
    recomputed wherever it is needed instead of changing the claim schema.
    Returns the partition for #619; raises for protected or ambiguous parts.

    The module is imported lazily: the trusted script snapshot ships this file
    for the read/read-pr modes, which never reach this function, so the
    snapshot needs no new module.
    """
    import criterion_authority
    rows = (record or {}).get("requirements") or []
    classified = [criterion_authority.classify(row.get("text") or "",
                                               repository=repository)
                  for row in rows]
    partition = criterion_authority.summarise(classified)
    blocked = sorted(set(partition[criterion_authority.PROTECTED]
                         + partition[criterion_authority.AMBIGUOUS]))
    if blocked:
        message = (f"protected-authority: {len(blocked)} criterion(s) need a "
                   "protected proposal or owner decision before ordinary implementation")
        try:
            record_blocked(repository, number, blocked, message)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"Blocked-claim record unavailable: {type(exc).__name__}")
        raise ValueError(message)
    outstanding = {kind: rows for kind, rows in partition.items()
                   if kind in (criterion_authority.HOSTED, criterion_authority.DEVICE,
                               criterion_authority.RELEASE, criterion_authority.DECISION)
                   and rows}
    if outstanding:
        # Separable checkout work may proceed, but the unresolved hosted,
        # release, device or owner obligations stay traceable on the issue.
        try:
            record_partition(repository, number, outstanding)
        except (ValueError, OSError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError) as exc:
            print(f"Authority-partition record unavailable: {type(exc).__name__}")
    return partition


def record_partition(repo, number, outstanding):
    """One deduplicated durable partition record; never blocks the claim."""
    rows = sorted((kind, text) for kind, texts in outstanding.items() for text in texts)
    marker = ("<!-- central-ai-authority-partition "
              + " ".join(f"{kind}={len(outstanding.get(kind, []))}"
                         for kind in ("hosted", "device", "release", "decision"))
              + f" sha256={digest([f'{kind}:{text}' for kind, text in rows])} -->")
    path = issue_path(repo, number)
    comments = comment_pages(path + "/comments?per_page=100")
    # Compare with the NEWEST trusted partition record: an older identical one
    # (A -> B -> A) must not hide the current obligation set.
    prior = [comment for comment in comments
             if trusted(comment, repo, number)
             and (comment.get("body") or "").startswith(
                 "<!-- central-ai-authority-partition ")]
    newest = max(prior, key=lambda c: c.get("id") or 0, default=None)
    if newest is not None and (newest.get("body") or "").split("\n", 1)[0] == marker:
        return
    lines = [marker, "### Central AI authority partition", "",
             "These obligations are not satisfied by implementation and remain",
             "outstanding:", ""]
    for kind, text in rows:
        lines.append(f"- {kind}: {text[:200]}")
    api(path + "/comments", "-X", "POST", "-f", "body=" + "\n".join(lines))


def record_blocked(repo, number, blocked, message):
    """One deduplicated durable record that this issue needs protected authority.

    Repeated wakes must not spam the issue, and an unchanged blocked set must
    not write a second comment. Publication failure never blocks the refusal
    itself.
    """
    marker = ("<!-- central-ai-protected-authority-blocked "
              + f"count={len(blocked)} sha256={digest(sorted(blocked))} -->")
    path = issue_path(repo, number)
    comments = comment_pages(path + "/comments?per_page=100")
    if any(trusted(comment, repo, number)
           and (comment.get("body") or "").split("\n", 1)[0] == marker
           for comment in comments):
        return
    body = (marker + "\n### Central AI blocked an ordinary claim\n\n"
            + message + "\n\nBlocked criteria:\n"
            + "".join(f"- {row[:200]}\n" for row in blocked))
    api(path + "/comments", "-X", "POST", "-f", "body=" + body)


def claim(repo, number, expected_author, trigger, admission_id=None, now=None):
    require(admission_id is None or trigger == "admitted",
            "Admission identity requires an admitted trigger")
    require(trigger != "admitted"
            or (type(admission_id) is int and admission_id > 0),
            "Admitted trigger requires an admission comment ID")
    now = now or datetime.now(timezone.utc)
    path = issue_path(repo, number)
    comments = comment_pages(path + "/comments?per_page=100")
    records = claim_records(comments, repo, number)
    module = admission_module()
    admissions = module.claim_list(comments, repo, number, now)
    lifecycles, deliveries = {}, {}

    def lifecycle(record):
        if record["id"] not in lifecycles:
            lifecycles[record["id"]] = lifecycle_identity(
                record, admissions, comments, repo, number)
        return lifecycles[record["id"]]

    def retired(record, new_admission_created=None):
        row = lifecycle(record)
        if row is None:
            return False
        state = delivery_state(repo, number, deliveries)
        if not state["present"]:
            return row["released"]
        # Preserved work is retired only by authenticated evidence bound to this
        # issue and the preserved head, and only before the fresh admission.
        return resume_witness(comments, repo, number, row["id"], state,
                              new_admission_created) is not None

    def reuse(record, admitted):
        if not admitted:
            require(record["value"]["author"].lower() == expected_author.lower(),
                    "Existing claim belongs to another issue author")
        return record["id"], record["checksum"], record["value"]

    if admission_id is not None:
        bound = [record for record in records
                 if (record["value"].get("admission") or {}).get("id") == admission_id]
        require(len(bound) <= 1, "Multiple issue claims are bound to one admission")
        if not bound:
            bound = [record for record in records
                     if "admission" not in record["value"]
                     and (lifecycle(record) or {}).get("id") == admission_id]
            require(len(bound) <= 1,
                    "Multiple legacy issue claims match one admission")
        if bound:
            record = bound[0]
            row = lifecycle(record)
            require(row is None or not row["released"], "Admission was released")
            require(all(other["id"] == record["id"] or retired(other)
                        for other in records),
                    "Another active issue claim is bound to a different admission")
            return reuse(record, admitted=True)

    issue = api(path)
    require(issue.get("state") == "open" and not issue.get("pull_request")
            and (trigger == "admitted"
                 or (issue.get("user") or {}).get("login", "").lower() == expected_author.lower()),
            "Issue is not open and owner-authored")
    labels = [x if isinstance(x, str) else x["name"] for x in issue.get("labels", [])]
    require("ai-task" in labels, "Issue is no longer an AI task at claim time")
    status = (issue.get("status") or {}).get("category")
    # "admitted" is a dispatch whose trusted admission claim was verified against
    # this exact issue snapshot; the owner status gate is replaced by that claim.
    require(trigger in ("labeled", "admitted") or (trigger == "status_changed" and status == "planned")
            or (trigger == "dispatch" and status in ("planned", "started")),
            "Issue status is no longer valid for this trigger at claim time")

    identity = None
    if admission_id is not None:
        identity, _ = current_admission(admission_id, comments, issue, repo, number,
                                       now, expected_author)
        fresh_created = next((row["created_at"] for row in admissions
                              if row["id"] == admission_id), None)
        require(not any(not retired(record, fresh_created) for record in records),
                "Another active issue claim is bound to a different admission")
    elif records:
        active = [record for record in records if not retired(record)]
        require(len(active) <= 1, "Multiple issue claims need owner attention")
        chosen = (active[0] if active else
                  max(records, key=lambda record: (record["comment"]["created_at"],
                                                  record["id"])))
        return reuse(chosen, admitted=False)

    # A new claim is a new start, so the owner-authored title dependency holds
    # it here even for a manual ``ai-task`` label or a recovery dispatch. Active
    # work reuses its existing claim above and is never stranded by this check;
    # the scheduler applies the same in-progress precedence.
    hold = title_dependency_hold(issue, repo, expected_author)
    if hold:
        raise ValueError(f"Title dependency holds this issue: {hold}")

    snapshot_comments = comment_pages(path + "/comments?per_page=100")
    latest = claim_records(snapshot_comments, repo, number)
    known = {record["id"] for record in records}
    if admission_id is not None:
        # A peer may have written the same admission after our first read.
        bound = [record for record in latest
                 if (record["value"].get("admission") or {}).get("id") == admission_id]
        if bound:
            fresh = [record for record in latest if record["id"] not in known]
            require(len(bound) == 1 and len(fresh) == 1
                    and fresh[0]["id"] == bound[0]["id"],
                    "Concurrent issue claim needs owner attention")
            row = lifecycle(bound[0])
            require(row is None or not row["released"], "Admission was released")
            return reuse(bound[0], admitted=True)
    require({record["id"] for record in latest} == known,
            "Concurrent issue claim needs owner attention")
    # This matching read is the claim boundary. The comment durably records
    # that snapshot. A later issue edit is follow-up work, even if it arrives
    # while GitHub is processing the comment write.
    before = api(path)
    require((before.get("title"), before.get("body")) ==
            (issue.get("title") or "", issue.get("body") or ""),
            "Issue changed while claiming; retry authorization")
    require(before.get("state") == "open"
            and (before.get("status") or {}).get("category") == status
            and [x if isinstance(x, str) else x["name"] for x in before.get("labels", [])] == labels
            and (not issue.get("updated_at") or issue.get("updated_at") == before.get("updated_at")),
            "Issue metadata changed while claiming; retry authorization")
    if admission_id is not None:
        identity, requirement_record = current_admission(
            admission_id, snapshot_comments, issue, repo, number, now,
            expected_author)
        frozen_comments = snapshot_comments
    else:
        # Owner-label, status-change and recovery-dispatch claims have no
        # trusted admission to revalidate, so the same effective-requirements
        # contract is enforced here against a fresh read at the claim boundary.
        # A blocked, contradictory or newly superseded decision must not freeze
        # an obsolete contract merely because the trigger was not "admitted".
        frozen_comments = comment_pages(path + "/comments?per_page=100")
        require({comment.get("id") for comment in frozen_comments}
                == {comment.get("id") for comment in snapshot_comments},
                "Issue comments changed while claiming; retry authorization")
        module = requirements_module()
        requirement_record = module.reconcile(
            issue, frozen_comments, claim_policy(), expected_author,
            linked=_linked_evidence(repo, issue, frozen_comments, expected_author))
        module.require_effective(requirement_record)
        identity = None
    # Apply the same routing to admitted and direct-label claims: an ordinary
    # worker is never dispatched for a part that needs protected authority,
    # nor when nothing checkout-capable remains to dispatch.
    partition = route_requirements(requirement_record, repo, number)
    if not partition.get("checkout"):
        raise ValueError(
            "checkout-authority: no independently useful checkout criterion; "
            "the authority partition is recorded and the hosted, release, device "
            "or owner obligations need their own route")
    value = {"issue": number, "repository": repo, "title": issue.get("title") or "",
             "body": issue.get("body") or "", "author": issue["user"]["login"],
             "comments": owner_comments(expected_author, frozen_comments),
             "labels": [{"name": x} for x in labels],
             # The frozen claim carries the reconciled effective record so
             # review, handover and required policy share one contract instead
             # of re-litigating the superseded original.
             "requirements": requirement_record}
    if identity is not None:
        value["admission"] = identity
    require(value["title"].strip() and value["body"].strip(), "Issue requirements are empty")
    require(len(canonical(value)) <= MAX_PAYLOAD, "Issue contract exceeds the claim payload limit")
    checksum = digest(value)
    payload = base64.b64encode(zlib.compress(canonical(value), level=9)).decode()
    body = (f"<!-- central-ai-issue-claim v=1 issue={number} sha256={checksum} -->\n"
            f"<!-- payload={payload} -->\n{NOTICE}")
    require(len(body.encode()) <= MAX_COMMENT, "Issue contract exceeds the claim comment limit")
    result = api(path + "/comments", "-X", "POST", "-f", "body=" + body)
    decoded, recorded = decode(result, repo, number, checksum)
    require(decoded == value and recorded == checksum, "Claim write was not verified")
    after = comment_pages(path + "/comments?per_page=100")
    written = [record for record in claim_records(after, repo, number)
               if record["id"] not in known]
    require(len(written) == 1 and written[0]["id"] == result["id"],
            "Concurrent issue claim needs owner attention")
    if admission_id is not None:
        require(admission_id not in module.released_ids(after, repo, number),
                "Admission was released")
    return result["id"], checksum, value


if __name__ == "__main__":
    mode, repository, raw_number, *rest = sys.argv[1:]
    number = int(raw_number)
    if mode == "claim" and len(rest) in (2, 3):
        admission_arg = int(rest[2]) if len(rest) == 3 else None
        claim_id, checksum, _ = claim(repository, number, rest[0], rest[1], admission_arg)
        print(f"claim_id={claim_id}\nclaim_sha256={checksum}")
    elif mode == "read" and len(rest) == 2:
        value, _ = load(repository, number, int(rest[0]), rest[1])
        print(json.dumps(value))
    elif mode == "verify-publication" and len(rest) in (1, 2):
        digest_arg = rest[1] if len(rest) == 2 else None
        value, _ = verify_publication(repository, number, int(rest[0]), digest_arg)
        print(json.dumps(value))
    elif mode == "read-pr" and len(rest) == 1:
        pr = api(f"repos/{repository}/pulls/{int(rest[0])}")
        marker = marker_from_pr(pr.get("body"))
        if marker is None:
            raise SystemExit(3)
        value, _ = load(repository, number, *marker)
        print(json.dumps(value))
    else:
        raise SystemExit("usage: issue_contract.py claim REPO ISSUE AUTHOR TRIGGER [ADMISSION_ID] | read REPO ISSUE CLAIM_ID SHA256 | read-pr REPO ISSUE PR")
