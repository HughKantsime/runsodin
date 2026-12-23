"""Cross-process live report evidence; persisted printer rows are not authority."""
import json
import math
import time
from time import monotonic
from typing import NamedTuple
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


class WatchStamp(NamedTuple):
    id: str
    at: float

    def renews(self, earlier):
        return earlier is not None and self.id == earlier.id and self.at > earlier.at


def _stamp(report):
    period, at = report['watch']['id'], report['at']
    if (isinstance(period, str) and period.strip()
            and type(at) in (int, float) and math.isfinite(at)):
        return WatchStamp(period, at)


def watch_stamp(conn, printer_id):
    """Cheap polling read. Command authorization still requires watched_idle."""
    try:
        return _stamp(_read_report(conn, printer_id))
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def watched_idle(conn, printer_id, target, state, confirmed, now, *, expected_id=None):
    """Return the exact stamp from the validated row, or None without proof."""
    try:
        report = _read_report(conn, printer_id)
        stamp = _stamp(report)
        watch = report['watch']
        since = watch['since']
        if (stamp and (expected_id is None or stamp.id == expected_id)
                and isinstance(target, str) and bool(target) and watch['target'] == target
                and report['state'] == state and state in IDLE_STATES
                and all(type(v) in (int, float) and math.isfinite(v) for v in (since, confirmed, now))
                and 0 < since <= confirmed <= now and since <= stamp.at <= now
                and now - stamp.at <= MAX_IDLE_REPORT_AGE):
            return stamp
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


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
        self._watch = self._last_report = None

    def interrupt(self):
        """An interrupted period can never publish another renewal."""
        self._watch = self._last_report = None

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
                retained=False, report_age_seconds=None, idle_target=None, received_at=None):
        if not isinstance(state, str) or not state or not fresh_report(retained, report_age_seconds):
            self.interrupt()
            return
        state = state.upper()
        now = time.time()
        at = now - (report_age_seconds or 0)
        if received_at is not None:
            if type(received_at) not in (float, int) or not fresh_report(False, now - received_at):
                self.interrupt()
                return
            at = min(at, received_at)
        if now - at > MAX_IDLE_REPORT_AGE:
            idle_target = None
        self._observe(state, at, idle_target)
        if (state == self._written_state and self._written_at is not None
                and 0 <= now - self._written_at < REFRESH_INTERVAL):
            return
        watch = self._watch
        with connect() as conn:
            writer = persist_dbapi if dbapi else persist
            # Waiting for a database connection must not make an old reading fresh.
            writer(conn, printer_id, state, watch=watch, received_at=at)
            if dbapi:
                conn.commit()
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
