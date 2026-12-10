"""Installation-only permission for local alert receivers."""
import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.system_config_values import config_bool

log = logging.getLogger("odin.notifications")

PRIVATE_SETTING = "alert_channels_allow_private"
LOCAL_KINDS = frozenset({"generic", "gotify", "ntfy"})


def private_enabled(db):
    value = db.execute(text("SELECT value FROM system_config WHERE key=:key"), {"key": PRIVATE_SETTING}).scalar()
    return config_bool(value)


def allow_private(db, kind):
    return kind in LOCAL_KINDS and private_enabled(db)


def live_allow_private(kind, bind=None):
    """Read at delivery time in the worker's own session."""
    if kind not in LOCAL_KINDS:
        return False
    if bind is None:
        from core.db_utils import engine
        bind = engine
    # A caller may hand over a request-scoped connection: read through its engine.
    try:
        with Session(getattr(bind, 'engine', bind)) as session:
            return private_enabled(session)
    except Exception as exc:
        # The alert must still go out: an unreadable setting means the default (public addresses only).
        log.warning("Alert channel network setting unreadable (%s); private addresses stay refused", type(exc).__name__)
        return False
