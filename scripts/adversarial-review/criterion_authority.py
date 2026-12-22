#!/usr/bin/env python3
"""Deterministic authority classification for requirement criteria (#618).

Every frozen criterion is routed before ordinary implementation is claimed:
isolated checkout work, a protected proposal, a hosted scenario, a real
device, a release/approval, or an owner decision. The classifier is
deliberately conservative and fails closed:

* explicit authority metadata is authoritative, except that it can never
  downgrade a protected requirement;
* a protected path is a required change when an imperative governs it, and
  unclear ownership is ``ambiguous`` rather than ordinary checkout;
* background prose, citations and negated mentions confer no authority;
* a criterion may need several authorities (for example protected + hosted);
* contradictory ownership is ``ambiguous`` and blocks only that criterion.

It reads text only: no network, no repository state.
"""
import re

CHECKOUT = "checkout"
PROTECTED = "protected"
HOSTED = "hosted"
DEVICE = "device"
RELEASE = "release"
DECISION = "decision"
AMBIGUOUS = "ambiguous"
AUTHORITIES = (CHECKOUT, PROTECTED, HOSTED, DEVICE, RELEASE, DECISION, AMBIGUOUS)

# The trusted protection policy, as enforced by
# scripts/opencode-ai-task/validate-changes.sh for every checkout.
PROTECTED_PREFIXES = (".github/", ".githooks/", "scripts/opencode-ai-task/",
                      "scripts/delivery-report/")

_CHANGE_VERB = re.compile(
    r"\b(?:add|adjust|alter|amend|apply|build|change|clean|configure|convert|"
    r"correct|create|cut|delete|deliver|deprecate|drop|edit|enable|enforce|"
    r"ensure|extend|fix|generate|harden|implement|improve|install|introduce|"
    r"keep|make|migrate|modify|move|normalise|normalize|patch|pin|publish|"
    r"refactor|relocate|remove|rename|repair|replace|require|restrict|retire|"
    r"rework|rewrite|route|secure|set|simplify|split|tighten|touch|trim|"
    r"update|upgrade|validate|wire|write|need|needs|needed|harden(?:ing|ed)?)\b", re.I)
_ACTION_VERB = re.compile(
    r"\b(?:run|execute|perform|exercise|demonstrate|verify|validate|record|"
    r"attach|commission|reproduce|test|deploy|merge|ship)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|no|without|nor)\b", re.I)
_PROSE = re.compile(
    r"\b(?:references?|referenced?|mentions?|cited?|citation|background|for example|e\.g\.|"
    r"see|unchanged|read-only|evidence|context|documented?)\b", re.I)
_PATH_BOUNDARY = r"(?:^|(?<=[\s`'\"(]))"
_ANY_PATH = re.compile(
    _PATH_BOUNDARY +
    r"((?:\./|/)?(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_-][A-Za-z0-9_.-]*"
    r"|[A-Za-z0-9_-]+\.(?:py|sh|md|ya?ml|json|toml|cfg|ini|txt|js|ts|tsx|jsx|go|rs|java|rb|php|sql|xml))")
_PROTECTED_PROPOSAL = re.compile(
    r"\bprotected[- ](?:proposal|change|workflow|route|boundary|release)s?\b", re.I)
_HOSTED = re.compile(
    r"\b(?:hosted\b(?![- ](?:runners?|documentation))|live run|actual run|"
    r"real github|commission(?:ed|ing)?|integration drill)\b", re.I)
_DEVICE = re.compile(r"\breal (?:device|hardware|phone|browser device)\b|"
                     r"\bphysical device\b", re.I)
_RELEASE = re.compile(
    r"\b(?:release authority|release approval|publish(?:ing)? (?:a )?release|"
    r"release candidate|release credentials|cut a release|deploy(?:ment)? to production|"
    r"production (?:deploy|release)|deploy to production|rollout to production|production rollout)\b", re.I)
_DECISION = re.compile(
    r"\b(?:owner decision|product decision|approval required|"
    r"owner approval(?!\s+(?:flow|process|docs?|documentation|endpoint|api|test))|"
    r"requires? (?:the )?owner|owner (?:must|has to) (?:decide|approve))\b", re.I)
_NEGATED_AFTER = re.compile(
    r"^\s*(?:[\w-]+\s+){0,4}?"
    r"(?:(?:is|are|was|were)\s+"
    r"(?:not(?!\s+optional)|never|unnecessary|unneeded)\b"
    r"|(?:isn't|aren't|wasn't|weren't)\b"
    r"|(?:will|may|might|must|should|can|could)\s+not\s+(?:be\s+)?"
    r"(?:required|needed|necessary)\b)", re.I)
_CLAUSE = re.compile(r"[.;\n]|,\s+but\b")


def _last(pattern, text):
    matches = list(pattern.finditer(text))
    return matches[-1].end() if matches else -1


def _clause_bounds(text, start, end):
    left = 0
    for match in _CLAUSE.finditer(text, 0, start):
        left = match.end()
    right = len(text)
    match = _CLAUSE.search(text, end)
    if match:
        right = match.start()
    return left, right


def _verb_state(prefix, verbs):
    """Nearest governing verb: True (change), False (prohibited) or None."""
    matches = list(verbs.finditer(prefix))
    if not matches:
        return None
    last = matches[-1]
    before = prefix[max(0, last.start() - 20):last.start()]
    return False if _NEGATION.search(before) else True


def _governed(text, start, end, verbs=_CHANGE_VERB):
    """Whether an imperative governs this span: True, False or None (unclear).

    Only the nearest verb in the same clause counts. A negated or purely
    descriptive mention is not a requirement; an unclear mention is None so
    the caller can fail closed instead of assuming ordinary work.
    """
    left, right = _clause_bounds(text, start, end)
    prefix, suffix = text[left:start], text[end:right]
    state = _verb_state(prefix, verbs)
    prose = _last(_PROSE, prefix)
    if prose > max(_last(verbs, prefix), _last(_NEGATION, prefix)):
        next_verb = verbs.search(suffix)
        if next_verb is None:
            return False
        before = suffix[max(0, next_verb.start() - 20):next_verb.start()]
        return False if _NEGATION.search(before) else True
    if state is True and _NEGATION.search(suffix[:25]):
        return None
    if state is not None:
        return state
    if _NEGATION.search(prefix[-25:]):
        return False
    next_verb = verbs.search(suffix)
    if next_verb is None:
        return None
    before = suffix[max(0, next_verb.start() - 20):next_verb.start()]
    return False if _NEGATION.search(before) else True


def _normalise_path(raw):
    """Apply the trusted policy to ./relative and absolute path spellings."""
    path = raw.rstrip(".")
    while path.startswith("./"):
        path = path[2:]
    # A checkout-relative, absolute or repository-qualified spelling still
    # names the same protected path; the policy applies to the suffix.
    for prefix in PROTECTED_PREFIXES:
        index = path.find("/" + prefix)
        if index < 0:
            continue
        head = path[:index].lower().split("/")
        if any(part in {"example", "examples", "fixture", "fixtures", "sample",
                        "samples", "vendor", "docs", "docs-src"} for part in head):
            continue
        return path[index + 1:]
    return path


def _protected(path):
    return any(path.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def _span(spans, text, start, end, kind):
    spans.append({"start": start, "end": end, "kind": kind, "text": text[start:end]})


def _clean_spans(spans):
    """Deduplicate and order spans, dropping one that contains another."""
    unique = {(s["start"], s["end"], s["kind"]): s for s in spans}
    rows = sorted(unique.values(), key=lambda s: (s["start"], -s["end"], s["kind"]))
    kept = []
    for span in rows:
        if any(other["start"] <= span["start"] and span["end"] <= other["end"]
               and other is not span for other in kept):
            continue
        kept = [other for other in kept
                if not (span["start"] <= other["start"] and other["end"] <= span["end"])]
        kept.append(span)
    return kept


def classify(text, metadata=None, repository=None):
    """Classify one criterion.

    ``metadata`` may carry ``{"authority": [...], "paths": [...]}`` from a
    trusted owner declaration. ``repository`` is recorded for traceability;
    the trusted protection policy is the same in every checkout.
    Returns a record with source spans for #619.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Criterion text is empty")
    metadata = metadata or {}
    spans, reasons, found = [], [], set()
    conflicts = set()
    ownership = {}
    for match in _ANY_PATH.finditer(text):
        raw = match.group(1)
        if ("." not in raw and len(raw.split("/")[-1].rstrip(".")) <= 2
                and not _protected(_normalise_path(raw))):
            # Ordinary slash prose such as "read/write" is not a path.
            continue
        path = _normalise_path(raw)
        governed = _governed(text, match.start(1), match.end(1))
        ownership.setdefault(path, set()).add(governed)
        if governed is True:
            kind = PROTECTED if _protected(path) else CHECKOUT
            found.add(kind)
            _span(spans, text, match.start(1), match.start(1) + len(raw.rstrip(".")), kind)
    for path, states in ownership.items():
        if True in states and False in states:
            conflicts.add(path)
        elif None in states and _protected(path):
            # Fail closed for protected paths; ordinary prose is not a conflict.
            conflicts.add(path)

    for match in _PROTECTED_PROPOSAL.finditer(text):
        if _governed(text, match.start(), match.end()) is not False:
            found.add(PROTECTED)
            _span(spans, text, match.start(), match.end(), PROTECTED)

    for kind, pattern in ((HOSTED, _HOSTED), (DEVICE, _DEVICE),
                          (RELEASE, _RELEASE), (DECISION, _DECISION)):
        for match in pattern.finditer(text):
            if _NEGATION.search(text[max(0, match.start() - 25):match.start()]):
                continue
            clause_end = _CLAUSE.search(text, match.end())
            tail = text[match.end():clause_end.start() if clause_end else len(text)]
            if _NEGATED_AFTER.search(tail):
                continue
            found.add(kind)
            _span(spans, text, match.start(), match.end(), kind)

    declared = metadata.get("authority") or []
    for kind in declared:
        if kind not in AUTHORITIES:
            raise ValueError(f"Unknown authority {kind!r}")
    if declared:
        if PROTECTED in found and PROTECTED not in declared:
            found.add(AMBIGUOUS)
            reasons.append("metadata cannot downgrade a protected requirement")
        else:
            found = set(declared) | ({PROTECTED} if PROTECTED in found else set())
            reasons.append("explicit authority metadata: " + ", ".join(sorted(declared)))
    for path in metadata.get("paths") or []:
        path = str(path)
        if any(path.startswith(prefix) for prefix in PROTECTED_PREFIXES):
            if PROTECTED not in found:
                found.add(PROTECTED)
                reasons.append(f"owner-declared protected path: {path}")
        elif _governed(str(path), 0, len(path)) is not False:
            found.add(CHECKOUT)

    if conflicts:
        found.add(AMBIGUOUS)
        reasons.append("contradictory or unclear ownership for "
                       + ", ".join(sorted(conflicts)))
    if not found:
        found.add(CHECKOUT)
    ordered_spans = [span for span in _clean_spans(spans) if span["kind"] in found]
    return {"criterion": text, "repository": repository,
            "authorities": sorted(found), "spans": ordered_spans,
            "reasons": reasons}


def summarise(records):
    """Partition criteria without dropping any: one mapping per authority."""
    partition = {kind: [] for kind in AUTHORITIES}
    for record in records:
        for kind in record["authorities"]:
            partition[kind].append(record["criterion"])
    return partition
