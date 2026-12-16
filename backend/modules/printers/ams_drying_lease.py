"""A short, cross-worker start reservation. Never keep a connection open during MQTT."""
import secrets
import time

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from core.models import SystemConfig

_config = SystemConfig.__table__


def acquire(db, key):
    dialect = postgresql if db.get_bind().dialect.name == 'postgresql' else sqlite
    token = secrets.token_hex(16)
    now = time.time()
    stmt = dialect.insert(_config).values(key=key, value={'token': token, 'expires': now + 30})
    taken = db.execute(stmt.on_conflict_do_update(
        index_elements=[_config.c.key], set_={'value': stmt.excluded.value},
        where=_config.c.value['expires'].as_float() <= now,
    ).returning(_config.c.key)).scalar_one_or_none()
    return token if taken else None


def held(engine, key, token):
    with engine.connect() as conn:
        return conn.execute(select(_config.c.key).where(
            _config.c.key == key, _config.c.value['token'].as_string() == token,
            _config.c.value['expires'].as_float() > time.time(),
        )).scalar_one_or_none() is not None


def release(db, key, token):
    db.execute(_config.delete().where(_config.c.key == key, _config.c.value['token'].as_string() == token))


def cancel(db, key):
    db.execute(_config.delete().where(_config.c.key == key))
