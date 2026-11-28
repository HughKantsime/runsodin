"""Request spacing shared by saved monitors and unsaved connection tests on the same broker."""
import hashlib
import json
import time
import uuid

from sqlalchemy import text

from core.db import live_engine as engine


def get(conn, key):
    value = conn.execute(text('SELECT value FROM system_config WHERE key=:key'), {'key': key}).scalar()
    return (json.loads(value) if isinstance(value, str) else value) or {}


def put(conn, key, value):
    conn.execute(text('INSERT INTO system_config (key,value) VALUES (:key,:value) '
                      'ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
                 {'key': key, 'value': json.dumps(value)})


class RequestSlot:
    def __init__(self, address):
        # The IP is already pinned. Aliases of the same broker share the slot.
        self.key = 'cc2_wire:' + hashlib.sha256(address.encode()).hexdigest()
        self.owner = uuid.uuid4().hex

    def acquire(self, timeout):
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO system_config (key,value) VALUES (:key,'{}') ON CONFLICT(key) DO NOTHING"),
                         {'key': self.key})
            # The INSERT above takes SQLite's writer lock. PostgreSQL needs a
            # row lock even when the INSERT found a pre-existing slot.
            if conn.dialect.name == 'postgresql':
                conn.execute(text('SELECT key FROM system_config WHERE key=:key FOR UPDATE'), {'key': self.key})
            now = time.time()
            previous = get(conn, self.key)
            if previous.get('until', 0) > now:
                return False
            put(conn, self.key, {'owner': self.owner, 'until': now + timeout + 5})
            return True

    def release(self, spacing):
        with engine.begin() as conn:
            conn.execute(text('UPDATE system_config SET key=key WHERE key=:key'), {'key': self.key})
            if get(conn, self.key).get('owner') == self.owner:
                put(conn, self.key, {'until': time.time() + spacing})
