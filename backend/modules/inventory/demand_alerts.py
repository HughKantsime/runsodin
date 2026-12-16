"""Notify each organization's operators when queued filament first exceeds stock."""
import json
import logging
import tempfile
from math import ceil
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, text
from sqlalchemy.exc import OperationalError

from core.db_compat import as_utc_datetime
from core.recipient_policy import DEMAND_SHORT_TITLE
from core.system_config_values import read_config_mapping, write_config_text
from modules.inventory.demand import demand_includes_orders, demand_plan
from modules.notifications.services import deliver_staged_alert, stage_demand_shortage
from modules.orders.services import IN_HAND
from modules.system.services import periodic_alert_lock, run_periodic_alert_check

log = logging.getLogger("odin.demand_alerts")
STATE_KEY = "demand_alert_state"
LOCK_PATH = Path(tempfile.gettempdir()) / "odin-demand-alerts.lock"


def _active_scopes(db):
    query = text("""SELECT charged_to_org_id AS org_id FROM jobs WHERE status IN :live
                    UNION SELECT org_id FROM spools WHERE status='active'
                    ORDER BY org_id""").bindparams(bindparam('live', expanding=True))
    return db.execute(query, {'live': IN_HAND}).scalars().all()


def _check_scope(db, org, prefix, previous):
    admin = {'role': 'admin', 'group_id': org}
    # An unassigned admin sees all tenants. Use the shared-only resource view
    # for the global pass, including for checks on linked files and models.
    actor = admin if org is not None else {'role': 'operator', 'group_id': None}
    plan = demand_plan(db, actor, org, demand_includes_orders(db, admin))
    current, deliveries = {}, []
    for row in plan['rows']:
        if not row['short']:
            continue
        key = f"{prefix}{row['material']}:{row['color']}"
        current[key] = 'short'
        if previous.get(key) == 'short':
            continue
        grams = ceil(row['shortfall_g'])
        first = row['first_short_job']
        if first:
            reason = 'queued prints'
            message = f"Short by {grams} g. First job affected: {first['name']}"
            if first['scheduled_start'] is not None:
                start = as_utc_datetime(first['scheduled_start']).astimezone(ZoneInfo(plan['farm_timezone']))
                message += f", scheduled {start:%b %d, %Y at %H:%M %Z}"
            message += '.'
        else:
            reason = 'orders owed'
            message = f"Short by {grams} g for orders owed."
        title = f"{DEMAND_SHORT_TITLE}{row['material']} {row['color_name']} for {reason}"
        metadata = dict(kind='demand_short', material=row['material'], color=row['color'], shortfall_g=grams)
        deliveries.append(stage_demand_shortage(db, org, title[:200], message, metadata))
    return current, deliveries


def _write_refused(db, exc):
    """SQLite never waits when an open reader turns writer: BUSY while another
    writer is still open, BUSY_SNAPSHOT once it has committed."""
    return (isinstance(exc, OperationalError) and db.get_bind().dialect.name == 'sqlite'
            and getattr(exc.orig, 'sqlite_errorname', None) in ('SQLITE_BUSY', 'SQLITE_BUSY_SNAPSHOT'))


def _scan(db, *, immediate=False):
    # Keep released savepoints inside the state transaction on SQLite.
    conn = db.connection()
    if conn.dialect.name == 'sqlite' and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql('BEGIN IMMEDIATE' if immediate else 'BEGIN')
    previous = read_config_mapping(db, STATE_KEY)
    current, deliveries = {}, []
    for org in _active_scopes(db):
        prefix = f"{org if org is not None else 'global'}:"
        try:
            with db.begin_nested():
                short, staged = _check_scope(db, org, prefix, previous)
        except Exception as exc:
            if _write_refused(db, exc):
                raise
            log.exception("Demand alert check failed for organization %s", org)
            current.update((k, v) for k, v in previous.items() if k.startswith(prefix))
            continue
        current.update(short)
        deliveries.extend(staged)
    write_config_text(db, STATE_KEY, json.dumps(current, sort_keys=True))
    db.commit()
    return deliveries


def check_demand(*, session_factory=None):
    if session_factory is None:
        from core.db import SessionLocal
        session_factory = SessionLocal
    with session_factory() as db:
        with periodic_alert_lock(LOCK_PATH):
            try:
                deliveries = _scan(db)
            except OperationalError as exc:
                if not _write_refused(db, exc):
                    raise
                # Start over with fresh data. Only the retry reserves the writer, and BEGIN IMMEDIATE waits for it.
                db.rollback()
                deliveries = _scan(db, immediate=True)
        for staged in deliveries:
            try:
                deliver_staged_alert(db, staged)
            except Exception:
                log.exception("Demand alert delivery failed")
    return {"raised": len(deliveries)}


async def run():
    await run_periodic_alert_check(check_demand, log)
