"""Cross-process live report evidence; persisted printer rows are not authority."""
import json
import math
import time
from time import monotonic
from uuid import uuid4

from sqlalchemy import text

MAX_REPORT_AGE = 60
MAX_IDLE_REPORT_AGE = 30
REFRESH_INTERVAL = 15


def fresh_report(retained=False, report_age_seconds=None):
    return retained is not True and (report_age_seconds is None or (
        type(report_age_seconds) in (int, float)
        and math.isfinite(report_age_seconds) and 0 <= report_age_seconds <= MAX_REPORT_AGE))


def cache_key(printer_id):
    return f'printer.live_state.{printer_id}'


def _report(state, age, watch, received_at):
    now = time.time() if received_at is None else received_at
    value = {'state': state.upper(), 'at': now - (age or 0)}
    if watch:
        value['watch'] = watch
    return json.dumps(value)


def _read_report(conn, printer_id):
    # PostgreSQL returns decoded JSON. SQLite returns text.
    row = conn.execute(text('SELECT value FROM system_config WHERE key=:key'),
                       {'key': cache_key(printer_id)}).scalar_one_or_none()
    if isinstance(row, memoryview):
        row = row.tobytes()
    return json.loads(row) if isinstance(row, (str, bytes, bytearray)) else row


def watch_id(conn, printer_id):
    """Pin the period at confirmation, even if a later clock rollback reuses its time."""
    try:
        return _read_report(conn, printer_id)['watch']['id']
    except (ValueError, TypeError, KeyError):
        return None


def watched_idle(conn, printer_id, target, state, confirmed, now, *, expected_id=None):
    """Only a committed, recent report from the same uninterrupted idle period qualifies."""
    try:
        report = _read_report(conn, printer_id)
        watch = report['watch']
        since, at = watch['since'], report['at']
        return (isinstance(watch['id'], str) and bool(watch['id'].strip())
                and (expected_id is None or watch['id'] == expected_id)
                and isinstance(target, str) and bool(target) and watch['target'] == target
                and report['state'] == state and state in IDLE_STATES
                and all(type(v) in (int, float) and math.isfinite(v) for v in (since, at, confirmed, now))
                and 0 < since <= confirmed <= now and since <= at <= now
                and now - at <= MAX_IDLE_REPORT_AGE)
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


IDLE_STATES = frozenset(('IDLE', 'READY', 'STANDBY', 'FINISH', 'COMPLETE', 'CANCELLED'))


def persist_dbapi(conn, printer_id, state, *, retained=False, report_age_seconds=None, watch=None, received_at=None):
    if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
        return
    value = _report(state, report_age_seconds, watch, received_at)
    conn.execute('INSERT INTO system_config(key,value) VALUES(?,?) '
                 'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                 (cache_key(printer_id), value))
    return value


def persist(conn, printer_id, state, *, retained=False, report_age_seconds=None, watch=None, received_at=None):
    """Persist validated live evidence, including a connection-scoped MQTT delta."""
    if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
        return
    value = _report(state, report_age_seconds, watch, received_at)
    conn.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value) '
                      'ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
                 {'key': cache_key(printer_id), 'value': value})
    return value


class ObservationPublisher:
    """Per-monitor write throttle; only successful commits consume the interval."""

    def __init__(self):
        self._written_state = None
        self._written_at = None
        self._saved = self._watch = self._last_report = None

    def interrupt(self, *, revoke=True):
        """Drop continuity first. Only strip our own last commit, preserving state and age.

        Socket disconnect callbacks skip this extra database operation. If no
        replacement is committed or the write fails, the row expires in 30 s.
        """
        saved = self._saved
        self._saved = self._watch = self._last_report = None
        if not revoke or not saved:
            return
        connect, dbapi, key, value = saved
        try:
            report = json.loads(value)
            del report['watch']
            bare = json.dumps(report)
            with connect() as conn:
                if dbapi:
                    conn.execute('UPDATE system_config SET value=? WHERE key=? AND CAST(value AS TEXT)=?',
                                 (bare, key, value))
                    conn.commit()
                else:
                    conn.execute(text('UPDATE system_config SET value=:bare WHERE key=:key AND CAST(value AS TEXT)=:old'),
                                 {'bare': bare, 'key': key, 'old': value})
        except Exception:
            pass  # Best effort only. Never delay a new watch behind a retry.

    def _observe(self, state, now, target):
        if not target or state not in IDLE_STATES:
            self.interrupt()
            return
        tick = monotonic()
        if self._watch and (target != self._watch['target']
                            or not 0 <= tick - self._last_report[0] <= MAX_IDLE_REPORT_AGE
                            or not 0 <= now - self._last_report[1] <= MAX_IDLE_REPORT_AGE
                            or (state != self._written_state and state in ('COMPLETE', 'CANCELLED', 'FINISH'))):
            self.interrupt()
        if self._watch is None:
            self._watch = {'target': target, 'since': now, 'id': uuid4().hex}
            self._written_at = None
        self._last_report = tick, now

    def publish(self, connect, printer_id, state, *, dbapi=False,
                retained=False, report_age_seconds=None, idle_target=None):
        if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
            self.interrupt()
            return
        state = state.upper()
        now = time.time()
        if report_age_seconds is not None and report_age_seconds > MAX_IDLE_REPORT_AGE:
            idle_target = None
        self._observe(state, now, idle_target)
        if (state == self._written_state and self._written_at is not None
                and 0 <= now - self._written_at < REFRESH_INTERVAL):
            return
        watch = self._watch
        with connect() as conn:
            writer = persist_dbapi if dbapi else persist
            # Waiting for a database connection must not make an old reading fresh.
            value = writer(conn, printer_id, state, report_age_seconds=report_age_seconds, watch=watch, received_at=now)
            if dbapi:
                conn.commit()
        if watch is not None and watch is self._watch:
            self._saved = connect, dbapi, cache_key(printer_id), value
        self._written_state, self._written_at = state, now


def live_state(conn, printer_id, since):
    """Read the latest report again at the command boundary; fail closed on bad data."""
    try:
        observation = _read_report(conn, printer_id)
        at, state = observation['at'], observation['state']
        if (isinstance(state, str) and isinstance(at, (int, float)) and not isinstance(at, bool)
                and at >= since and 0 <= time.time() - at <= MAX_REPORT_AGE):
            return state
    except (ValueError, TypeError, KeyError, OverflowError):
        pass
    return None
