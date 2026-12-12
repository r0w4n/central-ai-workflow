"""Tiny application used by the hosted integration consumer.

Deliberately technology-neutral and seconds-fast: it exists to exercise the
Central delivery lifecycle, not to test this repository.
"""


def add(left, right):
    return left + right


def classify(value):
    """Return 'zero', 'positive' or 'negative' for an integer."""
    if value == 0:
        return "zero"
    return "positive" if value > 0 else "negative"
