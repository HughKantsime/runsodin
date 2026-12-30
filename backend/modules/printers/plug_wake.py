"""Dispatch wake outcomes shared by manual sends and deferred automatic starts."""
import logging
from contextlib import nullcontext

from sqlalchemy import update
from sqlalchemy.orm import Session

from core import auto_start_gap
from modules.printers.models import Printer

WAKING = "The plug was switched on and the printer is starting up; no print command was sent"
WAKE_BUDGET_SECONDS = 600
log = logging.getLogger("odin.dispatch")


class Waking(str):
    """Automatic dispatch carries only the public fields of the plug that accepted ON."""

    def __new__(cls, identity):
        message = super().__new__(cls, WAKING)
        message.plug = dict(zip(("plug_type", "plug_host", "plug_entity_id"), identity[:3]))
        return message


def record_failure(printer_id, job_id, kind, *, actor=None, plug=None):
    """Best effort, outside the dispatch claim. Keep the fact and its audit atomic."""
    from core.audit import log_audit
    from core.db import engine
    try:
        statement = update(Printer).where(Printer.id == printer_id)
        if plug:
            # A configuration edit during power preparation invalidates the old observation.
            statement = statement.where(Printer.plug_type == plug["plug_type"],
                                        Printer.plug_host == plug["plug_host"],
                                        Printer.plug_entity_id == plug["plug_entity_id"])
        with Session(engine) as db, actor(db) if actor else nullcontext():
            changed = db.execute(statement.values(plug_wake_failed_at=auto_start_gap.now_utc()))
            if changed.rowcount:
                log_audit(db, "printer.plug_wake_failed", "printer", printer_id,
                          {"class": kind, "job_id": job_id})
                db.commit()
    except Exception as exc:
        log.warning("Could not record failed wake for printer %s (%s)", printer_id, type(exc).__name__)
