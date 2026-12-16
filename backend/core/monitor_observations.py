"""Cross-process live report evidence; persisted printer rows are not authority."""
import json
import math
import os
import stat
import time

from sqlalchemy import text

MAX_REPORT_AGE = 60
REFRESH_INTERVAL = 15


def fresh_report(retained=False, report_age_seconds=None):
    return retained is not True and (report_age_seconds is None or (
        type(report_age_seconds) in (int, float)
        and math.isfinite(report_age_seconds) and 0 <= report_age_seconds <= MAX_REPORT_AGE))


def cache_key(printer_id):
    return f'printer.live_state.{printer_id}'


def _report(state, age, watch):
    value = {'state': state.upper(), 'at': time.time() - (age or 0)}
    if watch:
        value['watch'] = watch
    return json.dumps(value)


def watched_idle(conn, printer_id, target, state, confirmed, now):
    """A cached heartbeat alone survives a disconnect, a monitor exit or a failed write.

    The supervised Linux processes share /proc. The monitor holds one anonymous
    pipe descriptor per uninterrupted idle period. Closing it revokes even a
    previously committed report immediately. Never open or read another process's
    descriptor. Missing visibility, older reports and malformed data fail closed.
    """
    try:
        row = conn.execute(text('SELECT value FROM system_config WHERE key=:key'),
                           {'key': cache_key(printer_id)}).scalar_one_or_none()
        report = json.loads(row) if isinstance(row, (str, bytes)) else row
        watch = report['watch']
        pid, fd, inode = watch['owner']
        if (any(type(v) is not int or v <= 0 for v in (pid, fd, inode))
                or watch['target'] != target or report['state'] != state or state not in IDLE_STATES
                or any(type(v) not in (int, float) for v in (watch['since'], report['at']))
                or not 0 < watch['since'] <= confirmed
                or not watch['since'] <= report['at'] <= now
                or now - report['at'] > MAX_REPORT_AGE):
            return False
        info = os.fstat(fd) if pid == os.getpid() else os.stat(f'/proc/{pid}/fd/{fd}')
        return stat.S_ISFIFO(info.st_mode) and info.st_ino == inode
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return False


IDLE_STATES = frozenset(('IDLE', 'READY', 'STANDBY', 'FINISH', 'COMPLETE', 'CANCELLED'))


def persist_dbapi(conn, printer_id, state, *, retained=False, report_age_seconds=None, watch=None):
    if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
        return
    value = _report(state, report_age_seconds, watch)
    conn.execute('INSERT INTO system_config(key,value) VALUES(?,?) '
                 'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                 (cache_key(printer_id), value))


def persist(conn, printer_id, state, *, retained=False, report_age_seconds=None, watch=None):
    """Persist validated live evidence, including a connection-scoped MQTT delta."""
    if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
        return
    value = _report(state, report_age_seconds, watch)
    conn.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value) '
                      'ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
                 {'key': cache_key(printer_id), 'value': value})


class ObservationPublisher:
    """Per-monitor write throttle; only successful commits consume the interval."""

    def __init__(self):
        self._written_state = None
        self._written_at = None
        self._pipe = self._watch = self._last_report = None

    def interrupt(self):
        if self._pipe is not None:
            self._pipe.close()
            self._pipe = self._watch = self._last_report = None

    def _observe(self, state, now, target):
        if not target or state not in IDLE_STATES:
            self.interrupt()
            return
        if self._watch and (target != self._watch['target']
                            or not 0 <= now - self._last_report <= MAX_REPORT_AGE
                            or (state != self._written_state and state in ('COMPLETE', 'CANCELLED', 'FINISH'))):
            self.interrupt()
        if self._watch is None:
            try:
                fd, writer = os.pipe()
                os.close(writer)
                self._pipe = os.fdopen(fd, 'rb')
                self._watch = {'owner': [os.getpid(), fd, os.fstat(fd).st_ino],
                               'target': target, 'since': now}
                self._written_at = None
            except OSError:
                self.interrupt()
        self._last_report = now

    def publish(self, connect, printer_id, state, *, dbapi=False,
                retained=False, report_age_seconds=None, idle_target=None):
        if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
            self.interrupt()
            return
        state = state.upper()
        now = time.time()
        self._observe(state, now, idle_target)
        if (state == self._written_state and self._written_at is not None
                and 0 <= now - self._written_at < REFRESH_INTERVAL):
            return
        with connect() as conn:
            writer = persist_dbapi if dbapi else persist
            writer(conn, printer_id, state, report_age_seconds=report_age_seconds, watch=self._watch)
            if dbapi:
                conn.commit()
        self._written_state, self._written_at = state, now


def live_state(conn, printer_id, since):
    """Read the latest report again at the command boundary; fail closed on bad data."""
    value = conn.execute(text('SELECT value FROM system_config WHERE key=:key'),
                         {'key': cache_key(printer_id)}).scalar_one_or_none()
    try:
        # PostgreSQL returns the stored JSON already decoded; SQLite returns text.
        if isinstance(value, memoryview):
            value = value.tobytes()
        observation = json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value
        at, state = observation['at'], observation['state']
        if (isinstance(state, str) and isinstance(at, (int, float)) and not isinstance(at, bool)
                and at >= since and 0 <= time.time() - at <= MAX_REPORT_AGE):
            return state
    except (ValueError, TypeError, KeyError, OverflowError):
        pass
    return None
