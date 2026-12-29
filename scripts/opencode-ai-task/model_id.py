#!/usr/bin/env python3
"""One shared alphabet for model identifiers in trusted telemetry."""

import re

MODEL_PATTERN = r"[A-Za-z0-9_.@:/#,-]{1,128}"
MODEL_RE = re.compile(MODEL_PATTERN)


def model_name(value, default=None):
    """Return the exact model identifier when safe, otherwise the default."""
    if isinstance(value, str) and MODEL_RE.fullmatch(value):
        return value
    return default
