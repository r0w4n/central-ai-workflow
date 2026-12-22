#!/usr/bin/env python3
"""Deterministic authority classification for requirement criteria (#618).

Every frozen criterion is routed before ordinary implementation is claimed:
isolated checkout work, a protected proposal, a hosted scenario, a real
device, a release/approval, or an owner decision. The classifier is
deliberately conservative:

* explicit authority metadata is authoritative;
* a path counts as a required change only when an imperative verb governs it;
* background prose, citations and negated mentions confer no authority;
* a criterion may need several authorities (for example protected + hosted);
* contradictory ownership is ``ambiguous`` and blocks only that criterion.

It reads text only: no network, no repository state. Callers pass the trusted
repository name so the same policy paths are used for Central and consumers.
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

# The trusted protection policy: Central's validator rejects these paths for
# ordinary implementation, and a consumer's own .github is protected there.
CENTRAL_PROTECTED = (".github/", ".githooks/", "scripts/opencode-ai-task/",
                     "scripts/delivery-report/")
CONSUMER_PROTECTED = (".github/",)

_CHANGE_VERB = re.compile(
    r"\b(?:add|modify|change|update|edit|remove|delete|rename|create|extend|fix|"
    r"implement|deliver|patch|touch|write|introduce|replace|move|split|publish|"
    r"install|configure|wire|route|apply)\b", re.I)
_ACTION_VERB = re.compile(
    r"\b(?:run|execute|perform|exercise|demonstrate|verify|validate|record|attach|"
    r"commission|reproduce)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|no|without|nor)\b", re.I)
_PROSE = re.compile(
    r"\b(?:references?|mentions?|cited?|citation|background|for example|e\.g\.|"
    r"see|unchanged|read-only|evidence|context)\b", re.I)
_PATH = re.compile(
    r"(?<![\w./-])((?:.github|\.githooks|scripts/opencode-ai-task|"
    r"scripts/delivery-report)/[A-Za-z0-9_./*-]+)")
_PROTECTED_WORD = re.compile(r"\bprotected\b", re.I)
_HOSTED = re.compile(
    r"\b(?:hosted|live run|actual run|real github|commission(?:ed|ing)?|"
    r"execute the scenario|run the drill|integration drill)\b", re.I)
_DEVICE = re.compile(r"\breal (?:device|hardware|phone|browser device)\b|"
                     r"\bphysical device\b", re.I)
_RELEASE = re.compile(
    r"\b(?:release authority|release approval|publish(?:ing)? (?:a )?release|"
    r"release candidate|release credentials|cut a release|deploy(?:ment|ed)?)\b", re.I)
_DECISION = re.compile(
    r"\b(?:owner decision|product decision|approval required|owner approval|"
    r"requires? (?:the )?owner)\b", re.I)
_CLAUSE = re.compile(r"[.;\n]|,\s+but\b")


def _last(pattern, text):
    matches = list(pattern.finditer(text))
    return matches[-1].end() if matches else -1


def _first(pattern, text):
    match = pattern.search(text)
    return match.start() if match else None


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
    """Nearest governing verb: True (change), False (prohibited/described) or None."""
    matches = list(verbs.finditer(prefix))
    if not matches:
        return None
    last = matches[-1]
    before = prefix[max(0, last.start() - 20):last.start()]
    return False if _NEGATION.search(before) else True


def _governed(text, start, end, verbs=_CHANGE_VERB):
    """Whether an imperative governs this span: True, False, or None (conflict).

    Only the nearest verb in the same clause counts. A negated or purely
    descriptive mention is not a requirement, and an explicit change followed
    by an explicit prohibition is a conflict rather than an accident.
    """
    left, right = _clause_bounds(text, start, end)
    prefix, suffix = text[left:start], text[end:right]
    state = _verb_state(prefix, verbs)
    next_verb = verbs.search(suffix)
    next_negation = _NEGATION.search(suffix)
    prohibited_after = (next_negation is not None
                        and (next_verb is None or next_negation.start() < next_verb.start()))
    if state is True and prohibited_after:
        return None
    if state is None:
        if _NEGATION.search(prefix[-25:]):
            return False
        if next_verb is None:
            return False
        before = suffix[max(0, next_verb.start() - 20):next_verb.start()]
        return False if _NEGATION.search(before) else True
    return state


def _span(spans, text, start, end, kind):
    spans.append({"start": start, "end": end, "kind": kind, "text": text[start:end]})


def _protected_path(path, repository):
    if path.startswith(".github/"):
        return True
    central = (repository or "").lower() == "r0w4n/central-ai-workflow"
    return central and any(path.startswith(prefix) for prefix in CENTRAL_PROTECTED)


def classify(text, metadata=None, repository=None):
    """Classify one criterion.

    ``metadata`` may carry ``{"authority": [...], "paths": [...]}`` from a
    trusted owner declaration. ``repository`` selects the protection policy.
    Returns a record with the ordered source spans for #619.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Criterion text is empty")
    metadata = metadata or {}
    spans, reasons, found = [], [], set()
    conflicts = set()

    ownership = {}
    for match in _PATH.finditer(text):
        path = match.group(1).rstrip(".")
        governed = _governed(text, match.start(1), match.end(1))
        ownership.setdefault(path, set()).add(governed)
        if governed is None:
            conflicts.add(path)
        elif governed:
            kind = PROTECTED if _protected_path(path, repository) else CHECKOUT
            found.add(kind)
            _span(spans, text, match.start(1), match.end(1), kind)
    conflicts.update(path for path, states in ownership.items()
                     if True in states and False in states)

    for match in _PROTECTED_WORD.finditer(text):
        if _governed(text, match.start(), match.end()):
            found.add(PROTECTED)
            _span(spans, text, match.start(), match.end(), PROTECTED)

    for kind, pattern in ((HOSTED, _HOSTED), (DEVICE, _DEVICE),
                          (RELEASE, _RELEASE), (DECISION, _DECISION)):
        verbs = _ACTION_VERB
        for match in pattern.finditer(text):
            if _governed(text, match.start(), match.end(),
                         _CHANGE_VERB if False else verbs):
                found.add(kind)
                _span(spans, text, match.start(), match.end(), kind)

    declared = metadata.get("authority") or []
    for kind in declared:
        if kind not in AUTHORITIES:
            raise ValueError(f"Unknown authority {kind!r}")
        if kind != CHECKOUT:
            found.add(kind)
            reasons.append(f"explicit authority metadata: {kind}")
    for path in metadata.get("paths") or []:
        if _protected_path(str(path), repository) and PROTECTED not in found:
            # Metadata alone cannot turn a protected requirement into ordinary
            # work, but an explicit owner path declaration is authority.
            found.add(PROTECTED)
            reasons.append(f"owner-declared protected path: {path}")

    if conflicts:
        found.add(AMBIGUOUS)
        reasons.append("contradictory ownership for " + ", ".join(sorted(conflicts)))
    if declared and PROTECTED in found and PROTECTED not in declared \
            and CHECKOUT in declared:
        found.add(AMBIGUOUS)
        reasons.append("metadata says checkout but the text requires a protected change")

    if not found:
        found.add(CHECKOUT)
    return {"criterion": text, "repository": repository,
            "authorities": sorted(found), "spans": spans, "reasons": reasons}


def summarise(records):
    """Partition criteria without dropping any: one mapping per authority."""
    partition = {kind: [] for kind in AUTHORITIES}
    for record in records:
        for kind in record["authorities"]:
            partition[kind].append(record["criterion"])
    return partition
