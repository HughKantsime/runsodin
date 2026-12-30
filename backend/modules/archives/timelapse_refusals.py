"""Stable, rate-limited diagnostics for the capture daemon's capture and encode attempts."""
import logging
from collections import OrderedDict
from threading import Lock
from time import monotonic

log = logging.getLogger("odin.timelapse")
MISSING_ROW = {"jobs": "job_missing", "printers": "printer_missing", "timelapses": "timelapse_changed"}
NORMAL_REFUSAL_CUTOFF = '-72 hours'
_DAY = 24 * 60 * 60
_recent = OrderedDict()
_recent_lock = Lock()


class EncodeUnavailable(ValueError):
    def __init__(self, reason, message="Timelapse encode could not be confirmed", *, warn=True):
        super().__init__(message)
        self.reason = reason
        self.warn = warn


def warn_refusal(timelapse_id, reason, *, action="encode"):
    try:
        with _recent_lock:
            now = monotonic()
            while _recent and next(iter(_recent.values())) <= now - _DAY:
                _recent.popitem(last=False)
            key = (timelapse_id, action, reason)
            if key in _recent:
                return
            _recent[key] = now
        log.warning("Timelapse %s %s refused: %s", timelapse_id, action, reason)
    except Exception:
        # A diagnostic failure must not interrupt the operation.
        return False
