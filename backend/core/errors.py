"""Structured error envelope for agent-friendly error surfacing.

v1.8.9 introduces a stable `{error: {code, detail, retriable}}` shape on
all agent-surface endpoints. The `code` field is a machine-readable
enum so that the MCP tool layer and OpenClaw skill can branch cleanly
on expected error conditions (e.g. "retry with backoff on transient",
"surface to user on validation", "prompt re-auth on scope denial").

Historically ODIN routes raised `HTTPException(status_code=404,
detail="Printer not found")`. That worked fine for human-facing JSON
but forced MCP clients to string-match on `detail` to distinguish
"printer missing" from "quota exceeded" — fragile. OdinError + the
global handler below give agents a stable contract.

Usage:
    from core.errors import OdinError, ErrorCode

    raise OdinError(
        ErrorCode.printer_not_found,
        "Printer 42 not found",
        retriable=False,
        status=404,
    )

The global exception handler in `core/app.py` translates this into:
    HTTP 404
    {"error": {"code": "printer_not_found",
               "detail": "Printer 42 not found",
               "retriable": false}}

Legacy `HTTPException` raises are handled too (for not-yet-migrated
routes): the handler wraps them with `code="http_error"` and
`retriable=False`.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict


class ErrorCode(str, Enum):
    """Stable, machine-readable error codes.

    Agents can branch on these; changing a value is a breaking change
    for the MCP tool surface, so add new codes rather than rename.
    """

    # Resource lookup / identity
    printer_not_found = "printer_not_found"
    job_not_found = "job_not_found"
    spool_not_found = "spool_not_found"
    alert_not_found = "alert_not_found"
    maintenance_task_not_found = "maintenance_task_not_found"
    model_not_found = "model_not_found"
    user_not_found = "user_not_found"
    not_found = "not_found"  # generic fallback

    # State / business rules
    invalid_state_transition = "invalid_state_transition"
    printer_fault_active = "printer_fault_active"
    detection_open = "detection_open"
    revision_conflict = "revision_conflict"
    resource_conflict = "resource_conflict"
    invalid_cursor = "invalid_cursor"
    quota_exceeded = "quota_exceeded"
    validation_failed = "validation_failed"
    feature_disabled = "feature_disabled"
    training_required = "training_required"
    timelapse_delete_continues = "timelapse_delete_continues"

    # Running-print object controls
    invalid_request = "invalid_request"
    print_changed = "print_changed"
    unknown_object = "unknown_object"
    object_not_skippable = "object_not_skippable"
    would_skip_everything = "would_skip_everything"
    not_connected = "not_connected"
    outcome_unknown = "outcome_unknown"
    not_printing = "not_printing"
    printer_type_unsupported = "printer_type_unsupported"
    started_outside_odin = "started_outside_odin"
    dispatch_not_proven = "dispatch_not_proven"
    file_unavailable = "file_unavailable"
    preparing = "preparing"
    no_object_list = "no_object_list"
    labels_off = "labels_off"
    single_object = "single_object"
    too_many_objects = "too_many_objects"
    firmware_unsupported = "firmware_unsupported"
    experimental_not_enabled = "experimental_not_enabled"

    # Auth / authorization
    not_authenticated = "not_authenticated"
    permission_denied = "permission_denied"
    scope_denied = "scope_denied"

    # Agent-surface primitives
    idempotency_conflict = "idempotency_conflict"
    dry_run_unsupported = "dry_run_unsupported"

    # Infra / platform
    itar_outbound_blocked = "itar_outbound_blocked"
    database_busy = "database_busy"
    upstream_unavailable = "upstream_unavailable"
    rate_limited = "rate_limited"
    internal_error = "internal_error"
    http_error = "http_error"  # legacy HTTPException wrapper


# Codes where a client should retry after a brief backoff.
_RETRIABLE_CODES: set[ErrorCode] = {
    ErrorCode.database_busy,
    ErrorCode.upstream_unavailable,
    ErrorCode.timelapse_delete_continues,
    ErrorCode.rate_limited,
    ErrorCode.internal_error,
}


def is_retriable(code: ErrorCode) -> bool:
    """Whether the error is worth retrying without operator input."""
    return code in _RETRIABLE_CODES


class OdinError(Exception):
    """Raise from route handlers to produce the standard error envelope.

    Parameters:
        code: stable identifier. Use `ErrorCode` enum.
        detail: human-readable message; safe to show in UI.
        status: HTTP status to emit (400–599).
        retriable: if None, derived from `code` via `is_retriable()`.
                   Override only when the context changes retriability
                   (e.g. a generally-retriable upstream failure that
                   we know won't recover this time).
        extra: optional dict merged into the `error` object. Keep
               keys snake_case.
    """

    def __init__(
        self,
        code: ErrorCode | str,
        detail: str,
        *,
        status: int = 400,
        retriable: bool | None = None,
        extra: Dict[str, Any] | None = None,
    ) -> None:
        self.code = ErrorCode(code) if not isinstance(code, ErrorCode) else code
        self.detail = detail
        self.status = int(status)
        self.retriable = is_retriable(self.code) if retriable is None else bool(retriable)
        self.extra = dict(extra) if extra else {}
        super().__init__(f"[{self.code.value}] {detail}")

    def to_envelope(self) -> Dict[str, Any]:
        """Serialize into the standard JSON body.

        Dual-shape (codex pass 3, 2026-04-14): top-level `detail`
        preserves the legacy frontend contract (client.ts /
        auth.ts read `err.detail` directly); `error.{code,detail,
        retriable}` gives agents the machine-readable branch.
        """
        error_obj: Dict[str, Any] = {
            "code": self.code.value,
            "detail": self.detail,
            "retriable": self.retriable,
        }
        error_obj.update(self.extra)
        return {"detail": self.detail, "error": error_obj}


def _json_safe(value: Any) -> Any:
    """Replace non-finite floats (JSON cannot carry them) with their string form."""
    import math
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def request_validation_response(exc):
    """422 envelope for a RequestValidationError.

    The echoed ``input`` may be Infinity/NaN (Python's JSON parser accepts them);
    those are stringified so the rejection itself can never become a 500.
    """
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    errors = _json_safe(jsonable_encoder(exc.errors()))
    fields = sorted(
        {
            ".".join(str(part) for part in item.get("loc", ()) if part != "body")
            for item in errors
            if item.get("loc")
        }
    )
    return JSONResponse(
        status_code=422,
        content={
            "detail": errors,
            "error": {
                "code": ErrorCode.validation_failed.value,
                "detail": "Request validation failed",
                "retriable": False,
                "fields": fields,
            },
        },
    )
