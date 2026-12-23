"""Cross-worker drying reservations. Never hold a transaction during MQTT or polling."""
import logging
import secrets
import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from core.models import SystemConfig

log = logging.getLogger(__name__)
_config = SystemConfig.__table__
_state = _config.c.value['state'].as_string()
_expires = _config.c.value['expires'].as_float()


class LeaseUnavailable(Exception):
    """A lease write could not complete within the lock wait budget."""


def _write(engine, operation, deadline=None):
    if deadline is None:
        deadline = time.monotonic() + 3
    while True:
        try:
            with engine.begin() as conn:
                # Configure lock waits before the first data statement (always a write).
                # SQLite's normal five-second wait exceeds the entire retry budget.
                if conn.dialect.name == 'sqlite':
                    previous = conn.exec_driver_sql('PRAGMA busy_timeout').scalar_one()
                    conn.exec_driver_sql('PRAGMA busy_timeout=0')
                    try:
                        return operation(conn)
                    finally:
                        conn.exec_driver_sql(f'PRAGMA busy_timeout={int(previous)}')
                remaining_ms = max(1, min(50, int((deadline - time.monotonic()) * 1000)))
                conn.exec_driver_sql(f"SET LOCAL lock_timeout = '{remaining_ms}ms'")
                return operation(conn)
        except OperationalError as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LeaseUnavailable from exc
            time.sleep(min(.05, remaining))
            if time.monotonic() >= deadline:
                raise LeaseUnavailable from exc


def _replace(conn, key, value, condition):
    dialect = postgresql if conn.dialect.name == 'postgresql' else sqlite
    stmt = dialect.insert(_config).values(key=key, value=value)
    return conn.execute(stmt.on_conflict_do_update(
        index_elements=[_config.c.key], set_={'value': stmt.excluded.value}, where=condition,
    ).returning(_config.c.key)).scalar_one_or_none()


@dataclass
class StartLease:
    engine: Engine
    key: str
    token: str
    expires: float
    publish_attempted: bool = False

    def value(self, state):
        return {'token': self.token, 'expires': self.expires, 'state': state}

    def _owned(self):
        return (_config.c.key == self.key) & (_config.c.value['token'].as_string() == self.token)

    def sending(self):
        won = _write(self.engine, lambda conn: conn.execute(_config.update().where(
            self._owned(), _state == 'preparing', _expires > time.time(),
        ).values(value=self.value('sending')).returning(_config.c.key)).scalar_one_or_none())
        return won is not None and time.time() < self.expires

    def sent(self):
        self.publish_attempted = True
        try:
            _write(self.engine, lambda conn: conn.execute(_config.update().where(
                self._owned(), _state == 'sending').values(value=self.value('sent'))))
        except (LeaseUnavailable, SQLAlchemyError):
            log.warning('Could not record a published AMS drying start')

    def release_if_unsent(self):
        if not self.publish_attempted:
            try:
                _write(self.engine, lambda conn: conn.execute(_config.delete().where(self._owned())))
            except (LeaseUnavailable, SQLAlchemyError):
                log.warning('Could not release an unused AMS drying reservation')


def acquire(engine, key):
    """Return the reservation or the state that blocked it, from the same transaction."""
    def reserve(conn):
        now = time.time()
        lease = StartLease(engine, key, secrets.token_hex(16), now + 30)
        if _replace(conn, key, lease.value('preparing'), _expires <= now):
            return lease, None
        return None, conn.scalar(select(_state).where(_config.c.key == key))

    return _write(engine, reserve)


def stop(engine, key):
    """Return True only when we had to overwrite a start still being published."""
    deadline = time.monotonic() + 3

    def reserve(conn):
        now = time.time()
        value = {'token': secrets.token_hex(16), 'expires': now + 10, 'state': 'stopping'}
        if _replace(conn, key, value, _state.is_distinct_from('sending') | (_expires <= now)):
            return False
        if time.monotonic() >= deadline:
            # The failed conditional upsert holds the conflicting row until commit.
            conn.execute(_config.update().where(_config.c.key == key).values(value=value))
            return True

    while True:
        forced = _write(engine, reserve, deadline)
        if forced is not None:
            return forced
        time.sleep(max(0, min(.05, deadline - time.monotonic())))
