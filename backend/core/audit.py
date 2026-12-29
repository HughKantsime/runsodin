"""Pure caller-owned audit staging. Importing this module opens no database."""
from sqlalchemy.orm import Session
from sqlalchemy import event
from core.audit_actor import stage_actor, stamp_actor
from core.audit_integrity import capture_insert_seal, finish_insert_seal
from core.audit_writer import writer_details
from core.models import AuditLog


def validate_setup_note(note):
    """Only credential-free, visible approval records may bypass audit redaction."""
    import unicodedata
    from fastapi import HTTPException
    from core.log_redaction import redact_text
    if (not isinstance(note, str) or not 1 <= len(note) <= 500 or '\x00' in note
            or not any(not c.isspace() and unicodedata.category(c)[0] not in 'CMZ' for c in note)):
        raise HTTPException(422, 'Record who approved this setup, where and when (1 to 500 characters, with visible text and no null characters)')
    if redact_text(note) != note:
        raise HTTPException(422, 'Remove anything that looks like a password, token or code from the note.')
    return note


def log_audit(
    db: Session,
    action: str,
    entity_type: str = None,
    entity_id: int = None,
    details: dict = None,
    ip: str = None,
    *,
    writer=None,
):
    """Stage an audit log entry on the session. Caller MUST commit.

    The entry is attached to ``db`` but not committed here. This is
    intentional: the audit row must be committed in the SAME transaction
    as the business mutation it describes. If callers were to commit the
    business change first and then call this, an audit insert failure
    would leave an un-audited business mutation behind — wrong error
    model, produces duplicate operations on client retry.

    Required call pattern:
        # stage business changes on db
        log_audit(db, "action", ...)
        db.commit()
    """
    from core.log_redaction import redact_structure
    if action in ('job.dispatched', 'job.dispatch_requested'):
        from core.audit_dispatch import dispatch_details
        details = dispatch_details(db, entity_id, details)
    approval_note = None
    if (action in ('square.product_mapped', 'square.stock_baseline') and isinstance(details, dict)
            and details.get('auth_kind') == 'user_api_token' and 'approval_note' in details):
        approval_note = validate_setup_note(details['approval_note'])
        details = {key: value for key, value in details.items() if key != 'approval_note'}
    details = redact_structure(details)
    if approval_note is not None:
        details['approval_note'] = approval_note
    entry = AuditLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        ip_address=ip,
    )
    stage_actor(db, entry, ip)
    # Use the exact snapshot stamp_actor will consume, including service keys.
    staged = getattr(entry, '_odin_staged_actor', None)
    if not isinstance(staged, tuple) or len(staged) != 2:
        raise RuntimeError('Invalid staged audit actor')
    entry.details = writer_details(db, staged[1], details, writer)
    db.add(entry)
    return entry


# No database work at import; the supplied flush Connection owns the stamp.
for listener in (capture_insert_seal, stamp_actor, finish_insert_seal):
    if not event.contains(AuditLog, "after_insert", listener):
        event.listen(AuditLog, "after_insert", listener)


def audit_download(db, action, entity_type=None, entity_id=None, details=None):
    """Commit an authorized download event before any response bytes are sent."""
    from fastapi import HTTPException
    try:
        log_audit(db, action, entity_type, entity_id, details)
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(503, "Download audit unavailable; try again later") from None


def export_filters(**filters):
    """Keep IDs/dates; free-text filters record presence, never their contents."""
    from datetime import date
    return {key: (value.isoformat() if isinstance(value, date) else value
                  if type(value) in (int, bool) else True)
            for key, value in filters.items() if value is not None and value != ""}
