#!/usr/bin/env python3
"""Validate GitHub's queue property missing from actionlint 1.7.12.

GitHub documents concurrency.queue as single|max, with max incompatible with
cancel-in-progress:true. All other YAML syntax is validated by actionlint.
https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency
Upstream parser gap: https://github.com/rhysd/actionlint/issues/657
"""
import re
import sys
from pathlib import Path


def validate(text):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        match = re.fullmatch(r"( *)concurrency:\s*", line)
        if not match:
            continue
        indent = len(match[1])
        block = []
        for child in lines[i + 1:]:
            if child.strip() and not child.lstrip().startswith("#") and len(child) - len(child.lstrip()) <= indent:
                break
            block.append(child.strip())
        queues = [x for x in block if x.startswith("queue:")]
        if len(queues) > 1 or any(x not in ("queue: max", "queue: single") for x in queues):
            raise ValueError("queue must occur once and be the literal single or max")
        if "queue: max" in queues and "cancel-in-progress: false" not in block:
            raise ValueError("max queues require literal cancel-in-progress: false")


if __name__ == "__main__":
    for filename in sys.argv[1:]:
        validate(Path(filename).read_text())
