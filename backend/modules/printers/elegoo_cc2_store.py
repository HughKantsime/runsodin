"""Request spacing shared by saved monitors and unsaved connection tests on the same broker."""
import hashlib
import json
import time
import uuid

from sqlalchemy import text

from core.db import live_engine as engine
from core.models import SystemConfig


def get(conn, key):
    value = conn.execute(text('SELECT value FROM system_config WHERE key=:key'), {'key': key}).scalar()
    return (json.loads(value) if isinstance(value, str) else value) or {}


def put(conn, key, value):
    conn.execute(text('INSERT INTO system_config (key,value) VALUES (:key,:value) '
                      'ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
                 {'key': key, 'value': json.dumps(value)})


class RequestSlot:
    LEASE_SECONDS = 4
    KEY_PREFIX = 'cc2_wire:'

    def __init__(self, address):
        # The IP is already pinned. Aliases of the same broker share the slot.
        self.key = self.KEY_PREFIX + hashlib.sha256(address.encode()).hexdigest()
        self.owner = uuid.uuid4().hex
        self.until = 0

    def acquire(self):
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
            self.until = now + self.LEASE_SECONDS
            put(conn, self.key, {'owner': self.owner, 'until': self.until})
            return True

    def renew(self):
        now = time.time()
        if self.until - now > self.LEASE_SECONDS / 2:
            return True
        if now >= self.until:
            return False
        until = now + self.LEASE_SECONDS
        slots = SystemConfig.__table__
        with engine.begin() as conn:
            renewed = conn.execute(slots.update().where(
                slots.c.key == self.key, slots.c.value['owner'].as_string() == self.owner,
            ).values(value={'owner': self.owner, 'until': until}))
        if renewed.rowcount:
            self.until = until
            return True
        return False

    def release(self, spacing):
        self.until = 0
        with engine.begin() as conn:
            conn.execute(text('UPDATE system_config SET key=key WHERE key=:key'), {'key': self.key})
            if get(conn, self.key).get('owner') == self.owner:
                put(conn, self.key, {'until': time.time() + spacing})
