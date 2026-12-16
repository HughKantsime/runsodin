"""Cross-worker start reservation. Never keep a transaction open during MQTT or polling."""
import secrets
import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine

from core.models import SystemConfig

_config = SystemConfig.__table__
_state = _config.c.value['state'].as_string()
_expires = _config.c.value['expires'].as_float()


@dataclass
class StartLease:
    engine: Engine
    key: str
    token: str
    expires: float
    published: bool = False

    def value(self, state):
        return {'token': self.token, 'expires': self.expires, 'state': state}

    def _owned(self):
        return (_config.c.key == self.key) & (_config.c.value['token'].as_string() == self.token)

    def sending(self):
        with self.engine.begin() as conn:
            won = conn.execute(_config.update().where(
                self._owned(), _state == 'preparing', _expires > time.time(),
            ).values(value=self.value('sending')).returning(_config.c.key)).scalar_one_or_none()
        return won is not None and time.time() < self.expires

    def sent(self):
        self.published = True
        with self.engine.begin() as conn:
            conn.execute(_config.update().where(self._owned(), _state == 'sending').values(value=self.value('sent')))

    def release_if_unsent(self):
        if not self.published:
            with self.engine.begin() as conn:
                conn.execute(_config.delete().where(self._owned()))


def acquire(db, key):
    engine = db.get_bind()
    dialect = postgresql if engine.dialect.name == 'postgresql' else sqlite
    now = time.time()
    lease = StartLease(engine, key, secrets.token_hex(16), now + 30)
    stmt = dialect.insert(_config).values(key=key, value=lease.value('preparing'))
    taken = db.execute(stmt.on_conflict_do_update(
        index_elements=[_config.c.key], set_={'value': stmt.excluded.value}, where=_expires <= now,
    ).returning(_config.c.key)).scalar_one_or_none()
    return lease if taken else None


def state(db, key):
    return db.scalar(select(_state).where(_config.c.key == key))


def cancel(db, key):
    deadline = time.monotonic() + 3
    while True:
        remove = _config.delete().where(_config.c.key == key)
        timed_out = time.monotonic() >= deadline
        if not timed_out:
            remove = remove.where(_state.is_distinct_from('sending'))
        removed = db.execute(remove.returning(_config.c.key)).scalar_one_or_none()
        waiting = not timed_out and not removed and state(db, key) is not None
        db.commit()
        if not waiting:
            return
        time.sleep(max(0, min(.05, deadline - time.monotonic())))
