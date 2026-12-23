"""O.D.I.N. — Spoolman URL and usage reporting (Settings > General).

Stored in system_config (key ``spoolman_url``) so a save applies at once in
the API and in every daemon, like the scheduler blackout hours; a saved empty
value disables the integration. A non-empty SPOOLMAN_URL environment variable
is a deployment override: it wins, and the API refuses to change the saved
value while it is set (the same precedence as VAPID_PRIVATE_KEY).
"""

import json
from hashlib import sha256
from typing import Optional
from urllib.parse import urlsplit
from uuid import uuid4

from core.config import settings
from core.spoolman_client import SpoolmanURLRefused, check_spoolman_url_shape

SPOOLMAN_KEY = "spoolman_url"  # also spelled out in the raw query below
REPORTING_KEY = "spoolman_usage_reporting"
REPORTING_MODES = ("legacy", "all", "manual_only", "none")


def _decode(value) -> Optional[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    return value if isinstance(value, str) else None


def managed_by_environment() -> bool:
    """True when SPOOLMAN_URL is set in the environment (it overrides the saved value)."""
    return bool((settings.spoolman_url or "").strip())


def spoolman_server_id(base):
    """Identify the effective destination without DNS or retaining the URL."""
    try:
        url = urlsplit(check_spoolman_url_shape(base))
    except SpoolmanURLRefused:
        return None
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    return sha256(f"{url.scheme}://[{url.hostname}]:{port}{url.path}".encode()).hexdigest()


def get_spoolman_url(db=None, conn=None, *, run=None) -> str:
    """Effective Spoolman base URL ('' when the integration is disabled).

    Use the caller's ORM session, raw connection or ledger runner when supplied.
    """
    if managed_by_environment():
        return settings.spoolman_url.strip()
    if run is not None:
        row = run("SELECT value FROM system_config WHERE key=:key", {"key": SPOOLMAN_KEY}).fetchone()
        stored = _decode(row[0]) if row else None
    elif db is not None:
        from core.models import SystemConfig
        row = db.query(SystemConfig).filter(SystemConfig.key == SPOOLMAN_KEY).first()
        stored = _decode(row.value) if row else None
    elif conn is not None:
        cur = conn.cursor()
        # Constant key literal (no driver-specific placeholder needed on SQLite or PostgreSQL).
        cur.execute("SELECT value FROM system_config WHERE key = 'spoolman_url'")
        row = cur.fetchone()
        stored = _decode(row[0]) if row else None
    else:
        from core.db_live import live_get_db
        with live_get_db() as raw:
            return get_spoolman_url(conn=raw)
    return (stored or "").strip()


def set_spoolman_url(db, url: str) -> None:
    """Save the URL ('' disables the integration); the caller commits."""
    _save(db, SPOOLMAN_KEY, (url or "").strip())


def _save(db, key, value):
    from core.models import SystemConfig
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    if row:
        row.value = value
    else:
        db.add(SystemConfig(key=key, value=value))


def set_usage_reporting(db, mode):
    if mode not in REPORTING_MODES:
        raise ValueError("Invalid Spoolman reporting choice")
    _save(db, REPORTING_KEY, mode)


def get_usage_reporting(db=None, *, run=None):
    """Decide at write time. Changing the setting never reclassifies existing deliveries."""
    if run is None:
        from core.print_attempts import sqlalchemy_runner
        run = sqlalchemy_runner(db)
    row = run("SELECT value FROM system_config WHERE key=:key", {"key": REPORTING_KEY}).fetchone()
    mode = _decode(row[0]) if row else None
    return mode if mode in REPORTING_MODES else "legacy"


def usage_reporting_server(run, modes):
    """A delivery can only go to the server identified when it was queued."""
    if get_usage_reporting(run=run) not in modes:
        return None
    return spoolman_server_id(get_spoolman_url(run=run))


def queue_spoolman_usage(run, spool_id, remote, grams, usage_id, at, *, manual, print_job_id=None):
    """Called under the ledger's spool lock. An increase has no consumption record."""
    if remote is None:
        return
    server = usage_reporting_server(run, ("all", "manual_only") if manual else ("all",))
    if server is None:
        return
    run("""INSERT INTO filament_delivery_outbox
        (id, print_job_id, spool_id, spoolman_spool_id, grams_used, state, usage_id, created_at, server_id, spool_birth_nonce)
        VALUES (:id, :print, :spool, :remote, :grams, 'pending', :usage, :at, :server,
                (SELECT economic_birth_nonce FROM spools WHERE id=:spool))""",
        {"id": uuid4().hex, "print": print_job_id, "spool": spool_id, "remote": remote, "grams": grams,
         "usage": usage_id, "at": at, "server": server})
