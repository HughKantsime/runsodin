"""Replay one print's observations in (occurred_at, id) order."""
from datetime import datetime, timedelta, timezone

from core.job_timeline import OFFLINE_CHECK_PROCESS, utc

END_GRACE = timedelta(seconds=120)


def _instant(value):
    if isinstance(value, datetime) and value.tzinfo is timezone.utc:
        return value
    return utc(value)


def paused_time(rows, print_job_id, started, ended, now, running):
    """Return whole closed seconds and, for a live pause, its UTC start."""
    if not started or not (now if running else ended):
        return None, None
    start = _instant(started)
    end = _instant(now if running else ended)
    if end < start:
        return None, None
    markers = [process for kind, _, _, record, process in rows
               if kind == 'started' and record == print_job_id]
    if len(markers) != 1:
        return None, None
    coverage_end = end + END_GRACE
    opened = None
    total = timedelta()
    for kind, occurred, gap, record, process in rows:
        if process == OFFLINE_CHECK_PROCESS and record != print_job_id:
            continue
        at = _instant(occurred)
        if not start <= at <= coverage_end:
            continue
        if gap or process != markers[0]:
            return None, None
        if at > end:
            continue
        if kind == 'paused':
            if opened is None:
                opened = at
        elif opened is not None:
            total += at - opened
            opened = None
    if opened is not None and not running:
        total += end - opened
        opened = None
    seconds = max(0, min(total, end - start) // timedelta(seconds=1))
    return seconds, opened.isoformat() if opened is not None else None
