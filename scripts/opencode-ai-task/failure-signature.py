#!/usr/bin/env python3
"""Derive a bounded, structured failure signature from remediation context.

The context is the already-redacted excerpt written by
fetch-remediation-context.sh. This tool is deliberately conservative: it only
produces a signature from a recognised test identity plus a normalised failure
mode. A check name alone is never a defect fingerprint, and an unrecognised log
yields no signature rather than a collision-prone guess.

Output (key=value):
  signature=<64-hex or empty>
  tests=<number of distinct identities>
  coverage=complete|partial|none
  reason=<static, bounded explanation>

The signature is a digest. Raw test names and log text are never printed.
"""
import hashlib
import re
import sys

MAX_TESTS = 50
MAX_LINES = 20_000
SECTION = re.compile(r"^## Failed check: (.+?) \((failure|timed_out|startup_failure|action_required)\)$")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
DURATION = re.compile(r"\(\s*\d+(?:\.\d+)?\s*(?:ms|s|m)\s*\)\s*$")
TEST_PATH = re.compile(r"((?:[\w.@+-]+/)*[\w.@+-]+\.(?:spec|test)\.[A-Za-z0-9]+)(?::(\d+)(?::(\d+))?)?")
PYTEST = re.compile(r"^FAILED\s+([\w./@+-]+\.py)::([\w\[\].:-]+)(?:\s+-\s+(.*))?$")
UNITTEST = re.compile(r"^(?:FAIL|ERROR):\s+(.+?)\s+\(([\w.]+)\)(?:\s*$|\s+-)")
PLAYWRIGHT = re.compile(r"^\s*[✘×]\s*(?:\d+\s*)?(?:\[[^\]]+\]\s*)?(.*)$")
NUMBERED = re.compile(r"^\s*\d+\)\s+(.+)$")
ASSERTION = re.compile(
    r"(?:AssertionError|Error:|Expected|Received|expect\(|toBe|toEqual|toContain|"
    r"toBeCloseTo|Timed out|TimeoutError)", re.I)
NOISE = re.compile(r"^\s*(?:at\s+\S+|\[[^\]]+\]\s*$|$)")


def clean(value):
    return " ".join(ANSI.sub("", value or "").split())


def normalise_text(value):
    """Keep the failure mode, drop values that vary between runs."""
    text = clean(value).casefold()
    text = re.sub(r"\b[0-9a-f]{7,64}\b", "<sha>", text)
    text = re.sub(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds?|m|px|%|fps|hz)\b", "<n>", text)
    text = re.sub(r"\b\d+(?:\.\d+)?\b", "<n>", text)
    text = re.sub(r"'[^']*'|\"[^\"]*\"", "<str>", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:240]


def normalise_test(value):
    text = DURATION.sub("", clean(value))
    text = re.sub(r"\((?:retry\s*)?#?\d+\)\s*$", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" ›-")
    return text[:300]


def test_identity(line):
    """Return (path, name, mode) for a recognised test failure line."""
    text = clean(line)
    match = PYTEST.match(text)
    if match:
        return match[1], match[2], normalise_text(match[3] or "")
    match = UNITTEST.match(text)
    if match:
        return match[2].replace(".", "/") + ".py", match[1], ""
    for pattern in (PLAYWRIGHT, NUMBERED):
        match = pattern.match(text)
        if not match:
            continue
        rest = match[1]
        path = TEST_PATH.search(rest)
        if path:
            name = rest[path.end():].lstrip(" ›-")
            return path[1], normalise_test(name), ""
    path = TEST_PATH.search(text)
    if path and re.search(r"\b(?:fail(?:ed|ure)?|✘|×|error)\b", text, re.I):
        return path[1], normalise_test(text[path.end():]), ""
    return None


def entry_digest(row):
    return hashlib.sha256("\0".join(row).encode()).hexdigest()


def implicated(path, changed):
    return any(path == row or path.startswith(row.rstrip("/") + "/") for row in changed)


def extract(context, changed_paths=None):
    """Return the bounded signature description for one context document.

    ``changed_paths`` excludes failures whose test file the current PR touched:
    those may be PR-introduced regressions and must not be suppressed by a
    shared-signature match.
    """
    changed = [row.strip() for row in (changed_paths or []) if row.strip()]
    lines = ANSI.sub("", context or "").splitlines()[:MAX_LINES]
    check = ""
    checks = 0
    with_excerpt = 0
    entries = set()
    pending = None
    for line in lines:
        section = SECTION.match(line)
        if section:
            check, checks = clean(section[1]), checks + 1
            pending = None
            continue
        if line.startswith("    "):
            with_excerpt += 1 if check else 0
            row = line[4:]
            identity = test_identity(row)
            if identity:
                path, name, mode = identity
                pending = [check, path, name, mode]
                entries.add(tuple(pending))
                continue
            if pending and ASSERTION.search(row):
                mode = normalise_text(row)
                if mode:
                    entries.discard(tuple(pending))
                    pending[3] = (pending[3] + " " + mode).strip()
                    entries.add(tuple(pending))
                    pending = None
            elif pending and NOISE.match(row):
                continue
    bounded = sorted(entries)[:MAX_TESTS]
    if not bounded:
        return {"signature": "", "signatures": "", "tests": 0, "excluded": 0,
                "coverage": "partial" if checks else "none",
                "reason": "no structured test identity in the available excerpts"}
    payload = "\n".join("|".join(row) for row in bounded)
    correlated = [row for row in bounded if not implicated(row[1], changed)]
    return {"signature": hashlib.sha256(payload.encode()).hexdigest(),
            "signatures": ",".join(sorted({entry_digest(row) for row in correlated})),
            "tests": len(correlated), "excluded": len(bounded) - len(correlated),
            "coverage": "complete" if checks and with_excerpt and len(bounded) < MAX_TESTS else "partial",
            "reason": "test identities and normalised failure modes"}


def main(argv):
    path = argv[1] if len(argv) > 1 else ""
    changed = argv[2] if len(argv) > 2 else ""
    if not path:
        print("::error::remediation context file is required", file=sys.stderr)
        return 2
    try:
        with open(path, encoding="utf-8", errors="replace") as source:
            text = source.read()
        changed_paths = []
        if changed:
            with open(changed, encoding="utf-8", errors="replace") as source:
                changed_paths = source.read().splitlines()
        result = extract(text, changed_paths)
    except OSError:
        print("::error::remediation context could not be read", file=sys.stderr)
        return 1
    for key in ("signature", "signatures", "tests", "excluded", "coverage", "reason"):
        print(f"{key}={result[key]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
