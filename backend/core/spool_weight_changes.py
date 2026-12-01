"""Collect ledger changes until the owning transaction has committed."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature
import logging

from sqlalchemy import event
from sqlalchemy.orm import Session

_changes = ContextVar("spool_weight_changes", default=None)
log = logging.getLogger(__name__)


def _merge(changes, spool_id, before, after):
    if spool_id in changes:
        before = changes[spool_id][0]
    changes[spool_id] = (before, after)


def weight_changed(spool_id, before, after):
    owner = _changes.get()
    if owner is None or before == after:
        return
    if isinstance(owner, Session):
        transaction = owner.get_nested_transaction() or owner.get_transaction()
        changes = transaction.__dict__.setdefault("_spool_changes", {})
    else:
        changes = owner
    _merge(changes, spool_id, before, after)


def _dispatch(changes):
    for spool_id, (before, after) in changes.items():
        if after is None or before == after:
            continue
        try:
            from modules.notifications.services import check_low_spool
            check_low_spool(spool_id, before, after)
        except Exception:
            log.exception("Low spool alert failed for committed spool %s", spool_id)


@event.listens_for(Session, "after_commit")
def _committed(session):
    transaction = session.get_nested_transaction() or session.get_transaction()
    changes = getattr(transaction, "_spool_changes", None)
    if changes:
        if transaction.parent is None:
            transaction._committed_spool_changes = changes
        else:
            parent = transaction.parent.__dict__.setdefault("_spool_changes", {})
            for spool_id, (before, after) in changes.items():
                _merge(parent, spool_id, before, after)


@event.listens_for(Session, "after_transaction_end")
def _after_end(session, transaction):
    # The root commit is durable and SQLAlchemy has returned its connection to the pool.
    changes = getattr(transaction, "_committed_spool_changes", None)
    if changes:
        _dispatch(changes)


def notify_after_spool_session_commit(route):
    """A rollback discards its transaction's collection, including a rolled-back savepoint."""
    params = signature(route)

    @wraps(route)
    def wrapped(*args, **kwargs):
        db = params.bind(*args, **kwargs).arguments["db"]
        token = _changes.set(db)
        try:
            return route(*args, **kwargs)
        finally:
            _changes.reset(token)
    return wrapped


@contextmanager
def _collect_changes():
    changes = {}
    token = _changes.set(changes)
    try:
        yield changes
    finally:
        _changes.reset(token)


@contextmanager
def notify_after_spool_commit():
    """For raw connections, enclose the caller's successful commit."""
    with _collect_changes() as changes:
        yield
    _dispatch(changes)


@contextmanager
def spool_weight_savepoint():
    """Merge buffered changes only if the ledger's raw SQL savepoint succeeds."""
    with _collect_changes() as changes:
        yield
    for spool_id, (before, after) in changes.items():
        weight_changed(spool_id, before, after)
