"""Stable, rate-limited diagnostics for the capture daemon's encode attempts."""
import logging
from collections import OrderedDict
from time import monotonic

log = logging.getLogger("odin.timelapse")
MISSING_ROW = {"jobs": "job_missing", "printers": "printer_missing", "timelapses": "timelapse_changed"}
NORMAL_REFUSAL_CUTOFF = '-72 hours'
_DAY = 24 * 60 * 60
_recent = OrderedDict()


class EncodeUnavailable(ValueError):
    def __init__(self, reason, message="Timelapse encode could not be confirmed", *, warn=True):
        super().__init__(message)
        self.reason = reason
        self.warn = warn


def warn_refusal(timelapse_id, reason):
    now = monotonic()
    while _recent and next(iter(_recent.values())) <= now - _DAY:
        _recent.popitem(last=False)
    key = (timelapse_id, reason)
    if key not in _recent:
        _recent[key] = now
        log.warning("Timelapse %s encode refused: %s", timelapse_id, reason)
