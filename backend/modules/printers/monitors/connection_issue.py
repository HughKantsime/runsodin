"""Persist actionable connection failures without keeping transport details."""
import logging
from datetime import datetime, timezone

from core.db_live import live_get_db as get_db
from modules.printers.connection_reasons import ACTIONABLE_ISSUES

log = logging.getLogger(__name__)


def record(printer_id, reason):
    try:
        with get_db() as conn:
            if reason in ACTIONABLE_ISSUES:
                conn.execute(
                    "UPDATE printers SET connection_issue=?, connection_issue_at=? "
                    "WHERE id=? AND (connection_issue IS NULL OR connection_issue<>?)",
                    (reason, datetime.now(timezone.utc).replace(tzinfo=None), printer_id, reason))
            else:
                conn.execute(
                    "UPDATE printers SET connection_issue=NULL, connection_issue_at=NULL "
                    "WHERE id=? AND connection_issue IS NOT NULL", (printer_id,))
            conn.commit()
    except Exception:
        log.warning("Could not update the printer connection issue")


def clear(printer_id):
    record(printer_id, None)
