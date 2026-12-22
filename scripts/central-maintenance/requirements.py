#!/usr/bin/env python3
"""Reconcile superseded owner requirements before admission and claim (#556).

An issue contract is owner-authored requirements. Later, an authenticated owner
decision may explicitly supersede one of those requirements. Central must apply
that decision *once* and carry the effective view into admission, the frozen
claim, review, handover and required policy instead of spending a slot, a review
and owner time on a criterion that is already obsolete.

Authority rules
---------------
- Only an unedited comment authored by the authorised owner (a GitHub ``User``)
  can confer a decision. A bot, another user, an edited comment or a decision
  marker hidden in issue prose is untrusted evidence and fails closed.
- A decision is explicit and machine-readable::

      <!-- central-ai-owner-decision v=1 id=<id> supersedes=<target> outcome=<outcome> -->
      Replacement: <one-line requirement>   (outcome=replace only)
      Rationale: <why the earlier requirement is superseded>

  ``<target>`` is ``criterion:<sha256>`` (a criterion in the issue body) or
  ``decision:<id>`` (another decision, resolved transitively). An owner may
  instead write a plain directive, which needs no hash or marker::

      Owner decision: replace
      Supersedes: <exact criterion text>
      Replacement: <one-line requirement>
      Rationale: <why the earlier requirement is superseded>
      Authorised-by: issue:<n>          (optional provenance)

  ``Supersedes`` also accepts ``criterion:<sha256>`` and ``decision:<id>``.
  ``scripts/central-maintenance/requirements.py`` can print criterion identities
  and render a directive, so the owner never computes a digest by hand.
- Requirement lines in an authenticated owner comment are owner amendments and
  join the contract. Checkbox lines always count; other list items count only
  in an explicitly labelled requirement/acceptance section, so ``Findings:``
  bullets never become criteria. A comment on an explicitly linked issue
  (``#529`` in owner text, at most three issues) that begins
  ``Owner requirement <date>:`` is an owner decision for the mechanism it names
  (a code span or snake_case identifier). It never applies to unrelated
  requirements, and the linked issue's body is provenance, not authority. A
  linked pull request or non-owner issue is context, not a block; an unreadable
  linked issue blocks that one item instead of aborting the sweep.
- A decision can ``keep``, ``replace`` or ``withdraw``. It never invents scope:
  a replacement is exactly the owner's text and a withdrawn requirement is
  removed, not silently weakened.
- Two decisions that target the same criterion without an explicit
  supersession chain are contradictory and fail closed. A decision that names
  an unknown, reworded or ambiguous criterion also fails closed. The item stays
  unclaimed and the single actionable reason is reported; unrelated eligible
  work is unaffected.
- Re-running on unchanged input is idempotent. ``source_digest`` binds the exact
  issue snapshot, decision comments and policy revision, so a change between
  selection and claim invalidates the earlier reconciliation.

The module is pure: it performs no network access and reads no credentials.
"""
import hashlib
import json
import re
import sys

SCHEMA = 1
MARKER = re.compile(
    r"^<!-- central-ai-owner-decision v=1 "
    r"id=(?P<id>[a-z0-9][a-z0-9-]{2,63}) "
    r"supersedes=(?P<supersedes>\S+) "
    r"outcome=(?P<outcome>keep|replace|withdraw) -->$")
DIRECTIVE = re.compile(
    r"^Owner decision:\s*(?P<outcome>keep|replace|withdraw)$")
MARKER_PREFIX = "<!-- central-ai-owner-decision"
DIRECTIVE_PREFIX = "Owner decision:"
REPLACEMENT = re.compile(r"^Replacement:\s*(?P<text>\S.*)$")
RATIONALE = re.compile(r"^Rationale:\s*(?P<text>\S.*)$")
SUPERSEDES = re.compile(r"^Supersedes:\s*(?P<text>\S.*)$")
SOURCE_REF = re.compile(r"^Source:\s*(?P<text>(?:issue|comment):[1-9][0-9]*)$")
AUTHORISED_BY = re.compile(r"^Authorised-by:\s*(?P<text>(?:issue|comment):[1-9][0-9]*)$")
CRITERION = re.compile(
    r"^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(?P<text>\S.*)$")
CHECKBOX = re.compile(r"^(?:[-*+]|\d+[.)])\s+\[[ xX]\]\s*(?P<text>\S.*)$")
# An owner amendment is a requirement only in an explicitly labelled
# requirement/acceptance section (or as a checkbox). An ordinary "Findings:"
# discussion bullet is context, not a criterion.
SECTION_HEADING = re.compile(r"^#{1,6}\s+(?P<text>.+?)\s*#*$")
SECTION_LABEL = re.compile(r"^(?P<text>[A-Za-z][^:\n]{0,80}):$")
REQUIREMENT_SECTION = re.compile(
    r"\b(?:acceptance\s+criteria|requirements?|required\s+changes?|criteria)\b",
    re.IGNORECASE)
# An owner amendment is ordinary prose plus requirement lines. Only the
# authenticated owner can add one, and it is a requirement (not a decision):
# it extends the contract until an authoritative decision reconciles it.
OWNER_REQUIREMENT = re.compile(
    r"^Owner requirement(?:\s+(?P<date>\d{4}-\d{2}-\d{2}))?:\s*(?P<text>\S.*)$")
# A named mechanism (snake_case identifier or a code span) is what makes a
# linked owner decision materially relevant to one requirement. This is a
# bounded, deterministic match, not a model interpretation of prose.
MECHANISM = re.compile(r"`([^`\s]+)`|\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
ISSUE_REFERENCE = re.compile(r"(?<![\w/])#([1-9][0-9]*)")
# Citation syntax: a bare #N is a LOCAL reference. A reference to another
# repository must be qualified (owner/repo#N or its github.com URL) or clearly
# attributed ("Rudiment PR #608"). Markdown link text is bound to its target,
# code spans/fences and indented blocks are literals, and ambiguous text grants
# nothing. Foreign citations never become local authority.
GITHUB_REFERENCE = re.compile(
    r"(?:https?://)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:issues|pull)/([1-9][0-9]*)")
QUALIFIED_REFERENCE = re.compile(
    r"(?<![\w/])([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)#([1-9][0-9]*)")
NAMED_REFERENCE = re.compile(r"(?<![\w/.-])([A-Za-z0-9_.-]+)#([1-9][0-9]*)")
INLINE_LINK = re.compile(
    r"\[([^\]]*)\]\(\s*<?((?:https?://)?github\.com/[^)\s>]+|https?://[^)\s>]+)>?"
    r"(?:\s+\"[^\"]*\")?\s*\)", re.S)
REFERENCE_LINK = re.compile(r"\[([^\]]*)\]\[([^\]]*)\]")
SHORTCUT_LINK = re.compile(r"\[([^\]]+)\](?![\[(])")
REFERENCE_DEF = re.compile(
    r"^\s*\[([^\]]+)\]:\s*<?((?:https?://)?github\.com/\S+|https?://\S+)>?", re.M)
HTML_LINK = re.compile(
    r"<a\s+[^>]*href=[\"']?([^\"'\s>]+)[\"']?[^>]*>(.*?)</a>", re.I | re.S)
FENCE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[ \t]*$")
SPAN = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\1).)*?(?<!`)\1(?!`)", re.S)
INDENTED = re.compile(r"(?m)^(?: {4}|\t).*$")
ATTRIBUTION = re.compile(
    r"(?:^|[\s(\[*/])[*_\s]*([A-Za-z0-9_.-]+)(?:['\u2019]s)?[)\]*_\s]*"
    r"(?:\*{0,2}\s*)?(?:PR|pull request|issue)\s*(?:\*{0,2}\s*)?$"
    r"|(?:^|[\s(\[])(?:in|from)\s+([A-Za-z0-9_.-]+)\s*$", re.I)
_NON_REPOSITORY = frozenset({
    "the", "this", "that", "a", "an", "pr", "pull", "request", "issue", "see",
    "from", "in", "at", "and", "or", "of", "for", "by", "with", "fix", "fixes",
    "close", "closes", "resolve", "resolves", "commit", "review", "version",
    "main", "branch", "run", "attempt", "round", "comment", "note", "section",
    "step", "order", "sequence", "blocking", "related", "parent", "open",
    "merged", "failed", "green", "red", "latest", "current", "previous",
    "next", "first", "second", "third", "new", "old", "same", "other", "full",
    "final", "initial", "summary", "total", "general", "particular", "case"})


def _mask_literals(text):
    """Blank fenced blocks, backtick spans (any length) and indented blocks."""
    text = text or ""
    text = FENCE.sub(lambda match: " " * len(match.group(0)), text)
    # An unclosed fence is malformed Markdown: mask it to the end before span
    # masking can eat part of the opener and leak the body.
    unclosed = re.search(r"(?m)^[ \t]*(?:`{3,}|~{3,})", text)
    if unclosed:
        text = text[:unclosed.start()] + " " * (len(text) - unclosed.start())
    text = SPAN.sub(lambda match: " " * len(match.group(0)), text)
    lines, in_block, result = text.split("\n"), False, []
    for line in lines:
        indented = line.startswith("    ") or line.startswith("\t")
        if indented and in_block:
            result.append(" " * len(line))
            continue
        if indented and (not result or not result[-1].strip()):
            in_block = True
            result.append(" " * len(line))
            continue
        in_block = False
        result.append(line)
    text = "\n".join(result)
    return text


def _reference_targets(text):
    """Map link labels to URLs for reference-style links."""
    return {match[1].strip().lower(): match[2] for match in REFERENCE_DEF.finditer(text)}


def _bind_links(text, repository):
    """Replace markdown/HTML links by their target-aware meaning.

    A foreign target removes the whole construct (its visible text included);
    a local target keeps the visible text so its #N can be read as local.
    Unresolved bracketed references are ambiguous and grant nothing.
    """
    target = (repository or "").lower()

    def decide(url):
        match = GITHUB_REFERENCE.match(url.strip("<> ").rstrip("/"))
        if match:
            return f"{match[1]}/{match[2]}".lower() == target
        return False

    definitions = {key: url for key, url in
                   ((m[1].strip().lower(), m[2]) for m in REFERENCE_DEF.finditer(text))}
    text = REFERENCE_DEF.sub(lambda m: " " * len(m.group(0)), text)
    text = INLINE_LINK.sub(
        lambda m: m.group(1) if decide(m.group(2)) else " " * len(m.group(0)), text)

    def reference(match):
        groups = match.groups()
        label = groups[0] or ""
        explicit = groups[1] if len(groups) > 1 else ""
        url = definitions.get((explicit or label).strip().lower())
        if url is None:
            # A bracketed bare number with no definition is ambiguous and
            # grants nothing; ordinary brackets (checkboxes, prose) stay.
            if re.fullmatch(r"\s*#[1-9][0-9]*\s*", label):
                return " " * len(match.group(0))
            return match.group(0)
        return label if decide(url) else " " * len(match.group(0))

    text = REFERENCE_LINK.sub(reference, text)
    text = SHORTCUT_LINK.sub(reference, text)
    return HTML_LINK.sub(
        lambda m: m.group(2) if decide(m.group(1)) else " " * len(m.group(0)), text)


def local_references(texts, number, repository):
    """Local issue numbers an owner text legitimately links, in source order.

    One pure extractor for scheduler selection and claim/revalidation:
    foreign URLs, qualified foreign references, attributed external examples
    and code literals confer nothing, and a foreign citation can never become
    authority merely because the same number exists locally.
    """
    target = (repository or "").lower()
    name = target.split("/")[-1]
    found = []

    def add(value):
        if value != number and value not in found:
            found.append(value)

    for text in texts:
        masked = _bind_links(_mask_literals(text), repository)
        masked = re.sub(r"(#[1-9][0-9]*)/#", r"\1 #", masked)
        candidates = []
        for match in GITHUB_REFERENCE.finditer(masked):
            if f"{match[1]}/{match[2]}".lower() == target:
                candidates.append((match.start(), int(match[3])))
        masked = GITHUB_REFERENCE.sub(lambda m: " " * len(m.group(0)), masked)
        for match in QUALIFIED_REFERENCE.finditer(masked):
            if f"{match[1]}/{match[2]}".lower() == target:
                candidates.append((match.start(), int(match[3])))
        masked = QUALIFIED_REFERENCE.sub(lambda m: " " * len(m.group(0)), masked)
        for match in NAMED_REFERENCE.finditer(masked):
            token = match[1].lower()
            if token in (name, target):
                candidates.append((match.start(), int(match[2])))
            elif token not in _NON_REPOSITORY:
                continue
        masked = NAMED_REFERENCE.sub(lambda m: " " * len(m.group(0)), masked)
        for match in ISSUE_REFERENCE.finditer(masked):
            if match.start() and masked[match.start() - 1] == "\\":
                continue  # escaped hash is literal text
            prefix = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "",
                            masked[max(0, match.start() - 80):match.start()])
            attribution = ATTRIBUTION.search(prefix)
            named = (attribution[1] or attribution[2]) if attribution else None
            if (named
                    and named.lower() not in _NON_REPOSITORY
                    and named.lower() not in (name, target)):
                continue  # clearly attributed to another repository
            candidates.append((match.start(), int(match[1])))
        for _, value in sorted(candidates):
            add(value)
    return found
MAX_LINKED_ISSUES = 3
OWNER_TYPE = "User"
MAX_DECISION_BODY = 20_000
POLICY = re.compile(r"^[0-9a-f]{40}$|^unversioned$")

STATE_EFFECTIVE = "effective"
STATE_BLOCKED = "blocked"

# Reason codes are stable telemetry: a caller can count avoidable owner
# decisions without parsing prose.
REASONS = {
    "reconciled": "Explicit owner decisions reconciled.",
    "no-decision": "No superseding owner decision applies.",
    "untrusted-decision": "A supersession marker is not an authenticated unedited owner comment.",
    "edited-decision": "A superseding owner decision was edited after it was written.",
    "malformed-decision": "A superseding owner decision is malformed or unreadable.",
    "duplicate-decision": "Two owner decisions declare the same decision identity.",
    "unknown-target": "An owner decision targets a requirement or decision that does not exist.",
    "ambiguous-target": "An owner decision targets a requirement that is not uniquely identifiable.",
    "conflicting-decisions": "Two owner decisions target one requirement without an explicit supersession chain.",
    "missing-replacement": "A replacing owner decision has no replacement requirement.",
    "unexpected-replacement": "A keep or withdraw decision must not carry a replacement requirement.",
    "invalid-policy": "The trusted policy revision is missing or invalid.",
    "empty-requirements": "The issue has no readable requirement text.",
    "unknown-source": "An owner decision cites a source comment that does not exist.",
    "untrusted-source": "An owner decision cites a source comment that is not an authenticated owner comment.",
    "unreadable-linked-evidence": "A linked issue referenced by owner text could not be read.",
}


def require(value, message):
    if not value:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def normalise(text):
    return " ".join((text or "").split())


def policy_revision(value):
    """Validate the trusted Central revision whose policy applies."""
    require(isinstance(value, str) and POLICY.fullmatch(value),
            REASONS["invalid-policy"])
    return value


def criteria(issue):
    """Extract the owner-authored requirement lines from an issue.

    List and checkbox lines are individual criteria. An issue without any list
    item is treated as one requirement (its normalised body), so a prose issue
    is never silently considered empty. Identity is the normalised text digest,
    which makes rewording a different, non-matching criterion.
    """
    number = issue.get("number")
    require(type(number) is int and number > 0, "Invalid issue number")
    rows, seen = [], set()
    for line in (issue.get("body") or "").splitlines():
        match = CRITERION.match(line.strip())
        if not match:
            continue
        text = normalise(match.group("text"))
        identity = digest({"text": text})
        if text and identity not in seen:
            seen.add(identity)
            rows.append({"id": identity, "text": text,
                         "source": f"issue:{number}:body"})
    if not rows:
        text = normalise(issue.get("body") or "")
        require(text, "Issue requirements are empty")
        rows.append({"id": digest({"text": text}), "text": text,
                     "source": f"issue:{number}:body"})
    return rows


def _author(comment):
    user = comment.get("user") or {}
    return user.get("login") or "", user.get("type") or ""


def decisions(comments, issue_number):
    """Parse authenticated owner decision comments.

    Every marker or directive prefix is inspected, including an untrusted or
    malformed one: forged, edited or unreadable evidence must block rather than
    be silently ignored. Ordinary owner comments without one stay ordinary
    requirements and are untouched.
    """
    rows = []
    for comment in comments or []:
        body = comment.get("body") or ""
        lines = body.splitlines()
        first = lines[0].strip() if lines else ""
        match = MARKER.match(first)
        directive = DIRECTIVE.match(first)
        if not match and not directive:
            if (first.startswith(MARKER_PREFIX)
                    or first.startswith(DIRECTIVE_PREFIX)):
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner decision comment {comment.get('id')} "
                                         "has an unreadable decision prefix")}
            continue
        author, author_type = _author(comment)
        if author_type != OWNER_TYPE or not author:
            return None, {"reason_code": "untrusted-decision",
                          "reason": (f"comment {comment.get('id')} carries a "
                                     "supersession marker but is not an "
                                     "authenticated owner comment")}
        if (comment.get("created_at") and
                comment.get("created_at") != comment.get("updated_at")):
            return None, {"reason_code": "edited-decision",
                          "reason": f"owner decision comment {comment.get('id')} was edited"}
        if len(body) > MAX_DECISION_BODY:
            return None, {"reason_code": "malformed-decision",
                          "reason": f"owner decision comment {comment.get('id')} is too large"}
        replacement, rationale, authorised_by, source_ref, supersedes, seen = (
            None, None, None, None, None, set())
        for line in lines[1:]:
            if not line.strip():
                continue
            field = None
            for name, pattern in (("replacement", REPLACEMENT),
                                  ("rationale", RATIONALE),
                                  ("authorised_by", AUTHORISED_BY),
                                  ("source_ref", SOURCE_REF),
                                  ("supersedes", SUPERSEDES)):
                value = pattern.match(line)
                if value:
                    field = name
                    break
            if field is None:
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner decision comment {comment.get('id')} "
                                         "has an unrecognised line")}
            if field in seen:
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner decision comment {comment.get('id')} "
                                         f"repeats {field}")}
            seen.add(field)
            text = normalise(value.group("text"))
            if field == "replacement":
                replacement = text
            elif field == "rationale":
                rationale = text
            elif field == "authorised_by":
                authorised_by = value.group("text")
            elif field == "source_ref":
                source_ref = value.group("text")
            else:
                supersedes = text
        if match:
            if supersedes is not None:
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner decision comment {comment.get('id')} "
                                         "repeats Supersedes")}
            outcome = match.group("outcome")
            supersedes = match.group("supersedes")
            decision_id = match.group("id")
            form = "marker"
        else:
            outcome = directive.group("outcome")
            decision_id = f"dec-{comment.get('id')}"
            form = "directive"
            if supersedes is None:
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner decision comment {comment.get('id')} "
                                         "has no Supersedes target")}
        entry = {
            "id": decision_id,
            "form": form,
            "comment_id": comment.get("id"),
            "source": f"issue:{issue_number}:comment:{comment.get('id')}",
            "author": author,
            "author_type": author_type,
            "created_at": comment.get("created_at"),
            "supersedes": supersedes,
            "outcome": outcome,
            "replacement": replacement,
            "rationale": rationale or "",
            "source_ref": source_ref,
            "authorised_by": authorised_by,
        }
        rows.append(entry)
    rows.sort(key=lambda row: (row["created_at"] or "", row["comment_id"] or 0))
    identities = {}
    for row in rows:
        content = digest({key: row[key] for key in
                          ("form", "supersedes", "outcome", "replacement",
                           "rationale", "source_ref", "authorised_by", "author")})
        if row["id"] in identities and identities[row["id"]] != content:
            return None, {"reason_code": "duplicate-decision",
                          "reason": f"owner decision {row['id']} is declared twice with different content"}
        identities[row["id"]] = content
    if len({row["id"] for row in rows}) != len(rows):
        return None, {"reason_code": "duplicate-decision",
                      "reason": "an owner decision identity is declared by more than one comment"}
    return rows, None


def _mechanisms(text):
    """The named mechanisms in owner text (bounded, deterministic matching).

    Only identifiers with an underscore or explicit code spans qualify. Ordinary
    prose words are deliberately excluded so a reworded comment cannot appear
    to address an unrelated requirement.
    """
    found = set()
    for match in MECHANISM.finditer(text or ""):
        token = (match.group(1) or match.group(2) or "").strip().lower()
        if len(token) >= 3:
            found.add(token)
    return found


def owner_texts(issue_author, body, comments, owner):
    """Text that can carry owner authority: the owner's issue and comments.

    A reference found in bot, third-party or pull-request text is context, not
    an owner decision, so it must not trigger a linked-evidence lookup or a
    block.
    """
    expected = (owner or issue_author or "").lower()
    texts = []
    if expected and (issue_author or "").lower() == expected:
        texts.append(body or "")
    for comment in comments or []:
        author, author_type = _author(comment)
        if author and author_type == OWNER_TYPE and author.lower() == expected:
            texts.append(comment.get("body") or "")
    return texts


def _amendment_lines(body):
    """Requirement lines in one owner comment, scoped by its sections.

    Checkbox lines are explicit requirements anywhere. Other list items count
    only under a heading or label that names requirements or acceptance
    criteria, so owner findings and discussion bullets never become contract
    criteria.
    """
    section = ""
    for line in (body or "").splitlines():
        stripped = line.strip()
        heading = SECTION_HEADING.match(stripped) or SECTION_LABEL.match(stripped)
        if heading:
            section = normalise(heading.group("text"))
            continue
        match = CRITERION.match(stripped)
        if not match:
            continue
        if not CHECKBOX.match(stripped) and not REQUIREMENT_SECTION.search(section):
            continue
        text = normalise(match.group("text"))
        if text:
            yield text


def _amendments(comments, issue_number, owner, expected_owner, decision_ids):
    """Requirement lines added by authenticated owner comments.

    The incident's 18 Dec amendment added acceptance criteria in a comment, not
    in the issue body. Those lines are part of the contract, so they participate
    in reconciliation instead of being invisible to it. Only explicit
    requirement sections and checkbox lines are amendments; the same comment's
    findings bullets are discussion.
    """
    rows = []
    for comment in comments or []:
        if comment.get("id") in decision_ids:
            continue
        author, author_type = _author(comment)
        if author_type != OWNER_TYPE or not author:
            continue
        if owner is not None and author.lower() != expected_owner:
            continue
        for text in _amendment_lines(comment.get("body")):
            rows.append({
                "id": digest({"text": text}), "text": text,
                "source": f"issue:{issue_number}:comment:{comment.get('id')}",
                "comment_id": comment.get("id"),
                "created_at": comment.get("created_at"),
            })
    return rows


def _linked_decisions(linked, issue_number, owner, expected_owner):
    """Owner requirements recorded on explicitly linked issues.

    ``linked`` is bounded, already-fetched evidence (issue document plus
    comments), so this stays pure and costs no unbounded backlog scan. Only an
    unedited comment by the authorised owner that is explicitly labelled as an
    owner requirement becomes a decision. The linked issue's body is retained
    as provenance but never confers authority by itself.
    """
    rows = []
    for entry in linked or []:
        if entry.get("error"):
            return None, {"reason_code": "unreadable-linked-evidence",
                          "reason": normalise(str(entry["error"]))}
        document = entry.get("issue") or {}
        number = document.get("number")
        if type(number) is not int or number <= 0 or number == issue_number:
            return None, {"reason_code": "unreadable-linked-evidence",
                          "reason": "linked requirement evidence is malformed"}
        # A pull request is not an owner requirement record, and a linked
        # issue authored by someone else is ordinary context: inspect neither
        # as authority and do not block on them. Owner requirement comments on
        # an otherwise non-owner issue are still authenticated by their author.
        if document.get("pull_request"):
            continue
        for comment in entry.get("comments") or []:
            body = comment.get("body") or ""
            lines = body.splitlines()
            first = lines[0].strip() if lines else ""
            match = OWNER_REQUIREMENT.match(first)
            if not match:
                continue
            comment_author, comment_type = _author(comment)
            if comment_type != OWNER_TYPE or not comment_author or (
                    owner is not None and comment_author.lower() != expected_owner):
                return None, {"reason_code": "untrusted-decision",
                              "reason": (f"owner requirement comment {comment.get('id')} "
                                         f"on issue #{number} is not an authenticated "
                                         "owner comment")}
            if (comment.get("created_at") and
                    comment.get("created_at") != comment.get("updated_at")):
                return None, {"reason_code": "edited-decision",
                              "reason": (f"owner requirement comment {comment.get('id')} "
                                         f"on issue #{number} was edited")}
            text = normalise(match.group("text"))
            if not text:
                return None, {"reason_code": "malformed-decision",
                              "reason": (f"owner requirement comment {comment.get('id')} "
                                         f"on issue #{number} is empty")}
            rows.append({
                "id": f"linked-{number}-{comment.get('id')}",
                "form": "linked-owner-requirement",
                "comment_id": comment.get("id"),
                "source": f"issue:{number}:comment:{comment.get('id')}",
                "author": comment_author,
                "author_type": comment_type,
                "created_at": comment.get("created_at"),
                "supersedes": None,
                "outcome": "replace",
                "replacement": text,
                "rationale": f"Owner requirement recorded on issue #{number}",
                "source_ref": None,
                "authorised_by": f"issue:{number}",
            })
    return rows, None


def _linked_target(row, base):
    """Resolve a linked owner requirement to one requirement by mechanism."""
    tokens = _mechanisms(row["replacement"])
    matches = [entry for entry in base if tokens & _mechanisms(entry["text"])]
    if len(matches) == 1:
        return matches[0]["id"], None, None
    if not matches:
        return None, None, None
    return None, "ambiguous-target", (
        f"owner decision {row['id']} matches more than one requirement")


def _blocked(reason_code, reason, policy, source_digest, rows, requirements):
    return {
        "schema": SCHEMA, "state": STATE_BLOCKED,
        "policy_revision": policy, "source_digest": source_digest,
        "reason_code": reason_code, "reason": reason,
        "decisions": rows, "requirements": requirements,
    }


def reconcile(issue, comments, policy, owner=None, linked=None):
    """Return the effective requirement record for one issue snapshot.

    ``owner`` is the authorised owner login; when omitted, any GitHub ``User``
    comment is still rejected as untrusted only if it is not the issue author,
    which keeps the pure function usable in tests. Production always passes the
    configured owner.

    ``linked`` is bounded, already-fetched evidence for owner decisions on
    explicitly related issues. It is optional so existing callers and historical
    records stay decodable.
    """
    policy = policy_revision(policy)
    number = issue.get("number")
    require(type(number) is int and number > 0, "Invalid issue number")
    expected_owner = (owner or (issue.get("user") or {}).get("login") or "").lower()
    rows, error = decisions(comments, number)
    try:
        base = criteria(issue)
    except ValueError as exc:
        return _blocked("empty-requirements", str(exc), policy,
                        digest({"issue": number, "policy": policy}), rows or [], [])
    amendments = _amendments(
        comments, number, owner, expected_owner,
        {row.get("comment_id") for row in rows or []})
    linked_rows, linked_error = _linked_decisions(
        linked, number, owner, expected_owner)
    if linked_error is not None:
        rows = rows or []
        return _blocked(linked_error["reason_code"], linked_error["reason"], policy,
                        digest({"issue": number, "policy": policy}), rows, base)
    rows = (rows or []) + (linked_rows or [])
    seen = set()
    unique = []
    for entry in base + amendments:
        if entry["id"] in seen:
            continue
        seen.add(entry["id"])
        unique.append(entry)
    base = unique
    # Labels are deliberately excluded: the admission step may add the
    # bookkeeping ai-task marker after reconciliation, while requirements are
    # owner text and owner decisions. The admission snapshot still binds labels.
    source_digest = digest({
        "issue": {"number": number, "title": issue.get("title") or "",
                  "body": issue.get("body") or ""},
        "amendments": [{key: entry.get(key) for key in
                        ("id", "text", "source", "comment_id", "created_at")}
                       for entry in amendments],
        "decisions": [{key: row.get(key) for key in
                       ("id", "form", "comment_id", "created_at", "supersedes",
                        "outcome", "replacement", "rationale", "source_ref",
                        "authorised_by", "author")}
                      for row in rows or []],
        "policy": policy,
    })
    if error is not None:
        return _blocked(error["reason_code"], error["reason"], policy,
                        source_digest, rows or [], base)

    if rows:
        by_comment = {comment.get("id"): comment for comment in comments or []}
        for row in rows:
            if owner is not None and row["author"].lower() != expected_owner:
                return _blocked("untrusted-decision",
                                f"owner decision {row['id']} is not authored by the authorised owner",
                                policy, source_digest, rows, base)
            reference = row.get("source_ref")
            if reference and reference.startswith("comment:"):
                cited = by_comment.get(int(reference.split(":", 1)[1]))
                if cited is None:
                    return _blocked("unknown-source",
                                    f"owner decision {row['id']} cites a missing source comment",
                                    policy, source_digest, rows, base)
                author, author_type = _author(cited)
                if (author_type != OWNER_TYPE or not author
                        or (owner is not None
                            and author.lower() != expected_owner)):
                    return _blocked("untrusted-source",
                                    f"owner decision {row['id']} cites a source comment that is not an authenticated owner comment",
                                    policy, source_digest, rows, base)
    by_id = {row["id"]: row for row in rows}
    by_criterion = {row["id"]: row for row in base}
    applied = {}  # criterion id -> decision row that currently governs it

    def resolve(row, chain):
        if row["id"] in chain:
            return None, "conflicting-decisions", f"owner decision {row['id']} forms a cycle"
        target = row["supersedes"]
        if target.startswith("criterion:"):
            identity = target[len("criterion:"):]
            if identity not in by_criterion:
                return None, "unknown-target", (
                    f"owner decision {row['id']} targets an unknown or reworded requirement")
            return identity, None, None
        if target.startswith("decision:"):
            earlier = by_id.get(target[len("decision:"):])
            if earlier is None:
                return None, "unknown-target", (
                    f"owner decision {row['id']} targets an unknown decision")
            return resolve(earlier, chain | {row["id"]})
        if row["form"] == "directive":
            wanted = target[len("text:"):] if target.startswith("text:") else target
            matches = [entry for entry in base
                       if normalise(entry["text"]) == normalise(wanted)]
            if len(matches) == 1:
                return matches[0]["id"], None, None
            if not matches:
                return None, "unknown-target", (
                    f"owner decision {row['id']} targets an unknown or reworded requirement")
            return None, "ambiguous-target", (
                f"owner decision {row['id']} targets a requirement that is not unique")
        return None, "unknown-target", (
            f"owner decision {row['id']} uses an unsupported supersession target")

    for row in rows:
        if row["form"] == "linked-owner-requirement":
            # A linked owner requirement is authoritative only for the exact
            # mechanism it names. An unrelated decision is a no-op, never a
            # blanket replacement of the whole contract.
            identity, code, reason = _linked_target(row, base)
            if identity is None and code is None:
                continue
        else:
            identity, code, reason = resolve(row, frozenset())
        if code:
            return _blocked(code, reason, policy, source_digest, rows, base)
        if row["outcome"] == "replace" and not row["replacement"]:
            return _blocked("missing-replacement",
                            f"owner decision {row['id']} replaces a requirement without Replacement",
                            policy, source_digest, rows, base)
        if row["outcome"] != "replace" and row["replacement"]:
            return _blocked("unexpected-replacement",
                            f"owner decision {row['id']} has a Replacement but does not replace",
                            policy, source_digest, rows, base)
        previous = applied.get(identity)
        if previous is not None:
            # Allowed only when this decision explicitly supersedes the earlier
            # decision (directly or through a chain of decisions).
            chain, cursor = set(), row
            while cursor is not None:
                if (cursor.get("supersedes") or "") == f"decision:{previous['id']}":
                    break
                chain.add(cursor["id"])
                cursor = (by_id.get(cursor["supersedes"][len("decision:"):])
                          if (cursor.get("supersedes") or "").startswith("decision:")
                          else None)
                if cursor is not None and cursor["id"] in chain:
                    cursor = None
            else:
                return _blocked(
                    "conflicting-decisions",
                    (f"owner decisions {previous['id']} and {row['id']} both "
                     "target one requirement without an explicit supersession chain"),
                    policy, source_digest, rows, base)
        applied[identity] = row

    effective, superseded = [], []
    for entry in base:
        row = applied.get(entry["id"])
        if row is None:
            effective.append({**entry, "state": "active"})
        elif row["outcome"] == "keep":
            effective.append({**entry, "state": "active",
                              "decision": row["id"]})
        elif row["outcome"] == "replace":
            replaced = {**entry, "state": "superseded", "decision": row["id"],
                        "replacement": row["replacement"]}
            superseded.append(replaced)
            effective.append({"id": digest({"text": row["replacement"]}),
                              "text": row["replacement"],
                              "source": entry["source"],
                              "state": "replaced", "decision": row["id"],
                              "supersedes": entry["id"]})
        else:
            superseded.append({**entry, "state": "superseded",
                               "decision": row["id"], "replacement": None})
    record = {
        "schema": SCHEMA, "state": STATE_EFFECTIVE,
        "policy_revision": policy, "source_digest": source_digest,
        "reason_code": "reconciled" if rows else "no-decision",
        "reason": REASONS["reconciled" if rows else "no-decision"],
        "decisions": rows, "requirements": effective,
        "superseded": superseded,
    }
    record["digest"] = digest(record)
    return record


def identity(record):
    """The stable digest carried through admission into the frozen claim."""
    require(isinstance(record, dict) and record.get("state") == STATE_EFFECTIVE,
            (record or {}).get("reason") or "Requirements are not reconciled")
    require(isinstance(record.get("digest"), str) and
            re.fullmatch(r"[0-9a-f]{64}", record["digest"]),
            "Requirement record has no digest")
    return record["digest"]


def validate_record(record):
    """Validate one durable effective record carried by a frozen claim.

    The record is self-describing and digest-bound: a claim, review, handover
    or policy read rejects a record whose rows or digest were changed instead
    of trusting an edited copy.
    """
    require(isinstance(record, dict), "Requirement record is not an object")
    require(record.get("schema") == SCHEMA, "Requirement record schema changed")
    require(record.get("state") == STATE_EFFECTIVE,
            "Requirement record is not effective")
    policy_revision(record.get("policy_revision"))
    require(isinstance(record.get("source_digest"), str)
            and re.fullmatch(r"[0-9a-f]{64}", record["source_digest"]),
            "Requirement record source digest is invalid")
    require(isinstance(record.get("reason"), str)
            and isinstance(record.get("reason_code"), str),
            "Requirement record reason is invalid")
    rows = record.get("requirements")
    require(isinstance(rows, list), "Requirement record has no requirement list")
    for row in rows:
        require(isinstance(row, dict)
                and isinstance(row.get("id"), str)
                and re.fullmatch(r"[0-9a-f]{64}", row["id"])
                and isinstance(row.get("text"), str) and bool(row["text"].strip())
                and isinstance(row.get("source"), str) and bool(row["source"])
                and row.get("state") in ("active", "replaced"),
                "Requirement record row is invalid")
    require(isinstance(record.get("decisions"), list)
            and isinstance(record.get("superseded"), list),
            "Requirement record history is invalid")
    body = {key: value for key, value in record.items() if key != "digest"}
    require(record.get("digest") == digest(body),
            "Requirement record changed")
    return record


def require_effective(record):
    """Raise one actionable reason instead of admitting an unreconciled item."""
    if not isinstance(record, dict):
        raise ValueError("Requirements were not reconciled")
    if record.get("state") != STATE_EFFECTIVE:
        code = record.get("reason_code") or "owner-decision-required"
        raise ValueError(f"{code}: {record.get('reason') or 'owner decision required'}")
    return identity(record)


def verify(expected, issue, comments, policy, owner=None, linked=None):
    """Reconcile live evidence and require the exact record selected earlier.

    This is the admission-to-claim revalidation: changed source, a new or
    missing decision, tampered evidence or a different policy revision changes
    the digest and fails closed.
    """
    current = reconcile(issue, comments, policy, owner, linked)
    require_effective(current)
    require(current["digest"] == expected,
            "Requirements changed after selection; retry authorisation")
    return current


def criterion_identities(issue):
    """Numbered criterion identities for an owner writing a decision."""
    return [{"index": index, "id": row["id"], "text": row["text"],
             "source": row["source"]}
            for index, row in enumerate(criteria(issue), 1)]


def render_directive(issue, index, outcome, replacement=None, rationale=None,
                     authorised_by=None, source_ref=None):
    """Render the no-hash owner directive for one criterion.

    The owner still authors (and is authenticated as the author of) the comment;
    this only spares them computing ``criterion:<sha256>`` by hand.
    """
    rows = criteria(issue)
    require(type(index) is int and 1 <= index <= len(rows),
            "Criterion index is out of range")
    require(outcome in ("keep", "replace", "withdraw"), "Invalid outcome")
    text = rows[index - 1]["text"]
    target = f"text:{text}" if text.startswith(("criterion:", "decision:", "text:")) else text
    lines = [f"Owner decision: {outcome}", f"Supersedes: {target}"]
    if replacement is not None:
        lines.append(f"Replacement: {normalise(replacement)}")
    if rationale is not None:
        lines.append(f"Rationale: {normalise(rationale)}")
    if source_ref is not None:
        lines.append(f"Source: {source_ref}")
    if authorised_by is not None:
        lines.append(f"Authorised-by: {authorised_by}")
    return "\n".join(lines)


def _main(argv):
    import argparse
    import json as json_module
    parser = argparse.ArgumentParser(
        description="Inspect requirement identities and render an owner decision.")
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("criteria", help="Print numbered criterion identities")
    view.add_argument("issue", nargs="?", default="-",
                      help="Issue JSON file, or - for stdin")
    render = commands.add_parser("directive", help="Render a no-hash owner directive")
    render.add_argument("issue", nargs="?", default="-",
                        help="Issue JSON file, or - for stdin")
    render.add_argument("--criterion", type=int, required=True)
    render.add_argument("--outcome", choices=("keep", "replace", "withdraw"),
                        required=True)
    render.add_argument("--replacement")
    render.add_argument("--rationale")
    render.add_argument("--source")
    render.add_argument("--authorised-by")
    options = parser.parse_args(argv)
    if options.issue == "-":
        document = json_module.load(sys.stdin)
    else:
        with open(options.issue, encoding="utf-8") as handle:
            document = json_module.load(handle)
    if options.command == "criteria":
        for row in criterion_identities(document):
            print(f"{row['index']}\t{row['id']}\t{row['text']}")
    else:
        print(render_directive(document, options.criterion, options.outcome,
                               options.replacement, options.rationale,
                               options.authorised_by, options.source))


if __name__ == "__main__":
    _main(sys.argv[1:])
