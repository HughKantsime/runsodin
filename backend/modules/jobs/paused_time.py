"""Replay one print's observations in (occurred_at, id) order."""
from datetime import datetime, timedelta, timezone

from core.job_timeline import utc

MARGIN = timedelta(seconds=120)


def _instant(value):
    if isinstance(value, datetime) and value.tzinfo is timezone.utc:
        return value
    return utc(value)


def paused_time(rows, started, ended, now, running):
    """Return whole closed seconds and, for a live pause, its UTC start."""
    if not started or not (now if running else ended):
        return None, None
    start = _instant(started)
    end = _instant(now if running else ended)
    if end < start:
        return None, None
    witnessed = False
    opened = None
    total = timedelta()
    for kind, occurred, gap in rows:
        at = _instant(occurred)
        if gap and start + MARGIN < at <= end + MARGIN:
            return None, None
        if kind == 'started' and start - MARGIN <= at <= start + MARGIN:
            witnessed = True
        if not start <= at <= end:
            continue
        if kind == 'paused':
            if opened is None:
                opened = at
        elif opened is not None:
            total += at - opened
            opened = None
    if not witnessed:
        return None, None
    if opened is not None and not running:
        total += end - opened
        opened = None
    seconds = max(0, min(total, end - start) // timedelta(seconds=1))
    return seconds, opened.isoformat() if opened is not None else None
