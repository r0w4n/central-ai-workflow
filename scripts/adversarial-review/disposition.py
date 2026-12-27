#!/usr/bin/env python3
"""One reason-coded lifecycle disposition shared by recovery and reporting.

The delivery report, recovery driver and finalizer all describe the same
transition: active review, retry pending, terminal owner escalation or an
accepted assessment. Deferred and superseded are explicit non-failure
outcomes, so ordinary supersession is never reported as a human failure.

This module is the single implementation. The delivery report adopts it
through a separate protected proposal.
"""
TERMINAL_OWNER_ESCALATION = "terminal-owner-escalation"
SUPERSEDED = "superseded"
DEFERRED = "deferred"
REVISION_PENDING = "revision-pending"
RETRY_PENDING = "retry-pending"
ACTIVE_REVIEW = "active-review"
ACCEPTED_ASSESSMENT = "accepted-assessment"
WAITING = "waiting"

DISPOSITIONS = (TERMINAL_OWNER_ESCALATION, SUPERSEDED, DEFERRED, REVISION_PENDING,
                RETRY_PENDING, ACTIVE_REVIEW, ACCEPTED_ASSESSMENT, WAITING)


def disposition(classification):
    """Return one canonical disposition for a recovery classification."""
    kind = (classification or {}).get("class")
    reason = (classification or {}).get("reason") or ""
    if kind == "escalated":
        return TERMINAL_OWNER_ESCALATION
    if reason.endswith("superseded"):
        return SUPERSEDED
    if kind == "not-owned":
        # Central defers to whoever owns the work; it is not a wait Central
        # can resolve (#677).
        return DEFERRED
    if kind == "in-flight":
        return DEFERRED
    if kind == "revision":
        return REVISION_PENDING
    if kind == "review":
        return RETRY_PENDING if reason.startswith("review-failed") else ACTIVE_REVIEW
    if kind in ("handover", "clean-completion", "completed"):
        return ACCEPTED_ASSESSMENT
    return WAITING
