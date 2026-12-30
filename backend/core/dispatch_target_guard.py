"""Retained fences. Inability to inspect is always blocked."""
from contextlib import nullcontext
import logging
import os

from sqlalchemy import select, or_, text
from core.bounded_table_lock import lock_refused
from core.dispatch_claim_schema import PrinterDispatchClaim
from core.dispatch_sender_schema import DispatchSenderRegistration

_UNKNOWN = "The outcome of an earlier smart plug command is unknown. "
UNCONFIRMED_POWER = _UNKNOWN + "Print starts and manual plug control for this printer are paused until this is resolved. An administrator can clear it on the printer's page."
UNCONFIRMED_PLUG = _UNKNOWN + "Manual control of this plug is paused until this is resolved. An administrator can clear it on the printer's page."
_BUSY = 'An unresolved dispatch claim or sender blocks dispatch; reconcile before retrying'
DATABASE_BUSY = 'The database is busy. Send the job again in a moment.'


def target_blocker(engine, printer_id, physical_key, *, include_claims=False, power_owner=None,
                   connection=None, destination_key=None, admission=None):
    """Check and settle power history for both dispatch and plug admission."""
    power_pending = True
    try:
        with (nullcontext(connection) if connection is not None else engine.begin()) as conn:
            from core.power_target_operations import _check_history, _settle_rows, _StorageOwner, _SEAL
            _check_history(conn, admission)
            owner = (power_owner if type(power_owner) is _StorageOwner
                     and power_owner.seal is _SEAL and power_owner.process_id == os.getpid() else None)

            def open_rows():
                matches = conn.execute(text("""
                    SELECT * FROM power_target_operations WHERE state<>'complete'
                    AND (printer_id=:pid OR target_key=:key OR destination_key=:destination)
                """), {'pid': printer_id, 'key': physical_key, 'destination': destination_key})
                return [row for row in matches if owner is None or
                        (row.operation_nonce, row.owner_nonce) != (owner.operation_nonce, owner.owner_nonce)]

            rows = open_rows()
            # With no matches, failures in the claim and sender checks are
            # unrelated. Otherwise cleanup can still fail at commit.
            power_pending = bool(rows)
            if rows:
                # A caller-owned transaction must not retain partial cleanup
                # when an audit insert or the second transition fails.
                with conn.begin_nested():
                    _settle_rows(conn, rows)
                rows = open_rows()
                uncertain = [r for r in rows if r.state in ('command_started', 'cleanup_uncertain')
                             and r.command_started_at is not None]
                if uncertain:
                    if any(r.printer_id == printer_id or r.target_key == physical_key for r in uncertain):
                        return UNCONFIRMED_POWER
                    return UNCONFIRMED_PLUG
                if rows:
                    return _BUSY
            if include_claims:
                claims = PrinterDispatchClaim.__table__
                if conn.execute(select(claims.c.token).where(or_(claims.c.printer_id == printer_id,
                        claims.c.physical_key == physical_key)).limit(1)).first():
                    return _BUSY
            senders = DispatchSenderRegistration.__table__
            if conn.execute(select(senders.c.claim_token).where(or_(senders.c.printer_id == printer_id,
                    senders.c.physical_key == physical_key),
                    senders.c.state.in_(('active', 'cleanup_uncertain'))).limit(1)).first():
                return _BUSY
            return None
    except Exception as exc:
        if power_pending:
            logging.getLogger(__name__).warning('Smart plug history could not be checked.')
        return DATABASE_BUSY if lock_refused(exc) else _BUSY


def unresolved_target(engine, printer_id, physical_key, **kwargs):
    return target_blocker(engine, printer_id, physical_key, **kwargs) is not None
