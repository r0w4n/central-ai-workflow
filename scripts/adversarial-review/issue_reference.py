"""Canonical issue-closing reference for trusted AI pull requests."""
import re
import sys
from pathlib import Path

# GitHub recognises these keywords in PR descriptions and commit messages,
# including an optional colon and cross-repository issue references.
CLOSING = re.compile(
    r"\b(?:close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved)"
    r"[ \t]*:?[ \t]+((?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#[1-9][0-9]*)\b",
    re.IGNORECASE,
)


def neutralize(text):
    """Keep agent prose readable without allowing it to close another issue."""
    return CLOSING.sub(lambda match: "References " + match[1], text)


def valid(body, number):
    """Require the sole closing keyword to be the trusted canonical footer."""
    if not isinstance(body, str) or type(number) is not int or number <= 0:
        return False
    footer = f"Closes #{number}"
    matches = list(CLOSING.finditer(body))
    return (body.rstrip().split("\n")[-1] == footer and len(matches) == 1
            and matches[0].group(0) == footer)


if __name__ == "__main__":
    print(neutralize(Path(sys.argv[1]).read_text()), end="")
