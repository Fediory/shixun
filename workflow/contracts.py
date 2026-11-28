"""Shared workflow contract values.

This module is deliberately small and dependency free.  It is the single
place where workflow status codes and response shapes are frozen for the
integration layer and for the UI tests.
"""

from copy import deepcopy


OK = "OK"
NEEDS_INPUT = "NEEDS_INPUT"
INVALID_INPUT = "INVALID_INPUT"
CONSTRAINT_VIOLATION = "CONSTRAINT_VIOLATION"
STALE_INVITATION = "STALE_INVITATION"
VERSION_CONFLICT = "VERSION_CONFLICT"
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
NOT_FOUND = "NOT_FOUND"
NOT_IMPLEMENTED = "NOT_IMPLEMENTED"

RESULT_CODES = (
    OK,
    NEEDS_INPUT,
    INVALID_INPUT,
    CONSTRAINT_VIOLATION,
    STALE_INVITATION,
    VERSION_CONFLICT,
    IDEMPOTENCY_CONFLICT,
    MODEL_UNAVAILABLE,
    NOT_FOUND,
    NOT_IMPLEMENTED,
)

EVENT_STATUSES = (
    "pending_parse",
    "pending_solve",
    "negotiating",
    "pending_approval",
    "pending_transfer",
    "completed",
    "unresolved",
    "withdrawn",
)

INVITATION_STATUSES = (
    "pending",
    "accepted",
    "rejected",
    "expired",
    "invalidated",
)


def empty_data():
    """Return a fresh data projection matching ``shared/CONTRACT.md``."""

    return {
        "events": [],
        "invitations": [],
        "approvals": [],
        "schedule": [],
        "gaps": [],
        "metrics": {},
        "change_orders": [],
        "logs": [],
    }


def result(ok, code, message, version=None, data=None, questions=None, **extra):
    """Build the stable response envelope used by workflow transitions."""

    if code not in RESULT_CODES:
        raise ValueError("unknown workflow result code: %s" % code)
    envelope = {
        "ok": bool(ok),
        "code": code,
        "message": message,
        "questions": list(questions or []),
        "version": version,
        "data": deepcopy(data) if data is not None else empty_data(),
    }
    envelope.update(extra)
    return envelope


def parse_result(ok, code, message, fields=None, missing=None, questions=None, **extra):
    """Build the parser-specific envelope.

    Parsing has no state version, so it intentionally exposes ``fields`` and
    ``missing`` alongside the common ``ok/code/message/questions`` fields.
    """

    if code not in RESULT_CODES:
        raise ValueError("unknown workflow result code: %s" % code)
    envelope = {
        "ok": bool(ok),
        "code": code,
        "message": message,
        "fields": deepcopy(fields or {}),
        "missing": list(missing or []),
        "questions": list(questions or []),
    }
    envelope.update(extra)
    return envelope

