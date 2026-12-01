"""Collect ledger changes until the owning transaction has committed."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

_changes = ContextVar("spool_weight_changes", default=None)
log = logging.getLogger(__name__)


def weight_changed(spool_id, before, after):
    changes = _changes.get()
    if changes is not None and before != after:
        if spool_id in changes:
            before = changes[spool_id][0]
        changes[spool_id] = (before, after)


@contextmanager
def notify_after_spool_commit():
    """Enclose a transaction that commits on successful exit, including its commit."""
    changes = {}
    token = _changes.set(changes)
    try:
        yield
    finally:
        _changes.reset(token)
    for spool_id, (before, after) in changes.items():
        if after is None or (before is not None and after >= before):
            continue
        try:
            from modules.notifications.services import check_low_spool
            check_low_spool(spool_id, before, after)
        except Exception:
            log.exception("Low spool alert failed for committed spool %s", spool_id)
