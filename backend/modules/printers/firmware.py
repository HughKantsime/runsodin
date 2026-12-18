"""Printer-reported versions only. Never poll for, infer or install firmware."""
import logging
from datetime import datetime, timedelta, timezone
from importlib import import_module

from sqlalchemy import text

from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView

history = import_module('core.schema.migrations.103_printer_firmware').history
log = logging.getLogger(__name__)


def valid(value):
    return isinstance(value, str) and 0 < len(value) <= 64 and value.isprintable() and bool(value.strip())


def status_version(status):
    """Some status replies include firmware. A server/API version is unrelated."""
    raw = getattr(status, 'raw_data', None)
    if isinstance(raw, dict):
        for section in (raw.get('printer'), raw):
            if isinstance(section, dict):
                for key in ('firmware_version', 'firmware'):
                    if valid(section.get(key)):
                        return section[key]


def latest(printer_id):
    return history.select().where(history.c.printer_id == printer_id).order_by(history.c.first_seen_at.desc())


def record(conn, printer_id, version, new_version=None, *, now=None):
    if not valid(version):
        return
    version = version.strip()
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    offer = new_version.strip() if valid(new_version) else None
    if offer == version:
        offer = None
    # The heartbeat already holds the printer row. The MQTT transaction
    # returns raw SQLite timestamps, while SQLAlchemy returns datetimes.
    rows = latest(printer_id)
    current = conn.execute(rows.limit(1)).mappings().first()
    if current and current['version'] == version:
        changes = {}
        if now - as_utc_datetime(current['last_seen_at']).replace(tzinfo=None) >= timedelta(days=1):
            changes['last_seen_at'] = now
        if (valid(new_version) or new_version in (None, '')) and current['new_version'] != offer:
            changes['new_version'] = offer
        if changes:
            conn.execute(history.update().where(history.c.printer_id == printer_id,
                         history.c.first_seen_at == current['first_seen_at']).values(**changes))
        return
    if current:
        now = max(now, as_utc_datetime(current['first_seen_at']).replace(tzinfo=None) + timedelta(microseconds=1))
    conn.execute(history.insert().values(printer_id=printer_id, version=version,
                 first_seen_at=now, last_seen_at=now, new_version=offer))
    if current:
        oldest = conn.execute(rows.offset(19).limit(1)).mappings().first()
        if oldest:
            conn.execute(history.delete().where(history.c.printer_id == printer_id,
                                               history.c.first_seen_at < oldest['first_seen_at']))


def _observation(version, new_version, now):
    if not valid(version):
        return None
    # Invalid offers are ignored by record(), unlike an explicit cleared offer.
    offer = new_version.strip() if valid(new_version) else None if new_version in (None, '') else False
    return version.strip(), offer, now.date()


def observe(connection, printer_id, version, new_version=None, *, previous=None, monitor=None):
    """Return the marker to keep only after the heartbeat transaction commits."""
    now = datetime.now(timezone.utc)
    key = _observation(version, new_version, now)
    if not key or key == previous:
        return previous
    db = TransactionView(connection)
    try:
        db.execute(text('SAVEPOINT firmware_observation'))
        try:
            record(db, printer_id, version, new_version, now=now)
        except Exception:
            db.execute(text('ROLLBACK TO SAVEPOINT firmware_observation'))
            raise
        finally:
            db.execute(text('RELEASE SAVEPOINT firmware_observation'))
        return key
    except Exception:
        if monitor is None or not getattr(monitor, '_firmware_warned', False):
            log.warning('Could not save firmware for printer %s', printer_id)
            if monitor is not None:
                monitor._firmware_warned = True
        return previous


def reset(monitor):
    monitor._firmware_reading = None
    monitor._last_firmware = None
    monitor._firmware_warned = False


def identity(monitor, version, new_version=None):
    """Hold only the latest valid reading for this connection, including between heartbeats."""
    if valid(version):
        offer = new_version if valid(new_version) or new_version in (None, '') else False
        monitor._firmware_reading = (version, offer)


def heartbeat(connection, monitor):
    reading = getattr(monitor, '_firmware_reading', None)
    previous = getattr(monitor, '_last_firmware', None)
    if not reading:
        return previous
    return observe(connection, monitor.printer_id, *reading, previous=previous, monitor=monitor)


def enrich_detail(db, detail):
    rows = db.execute(latest(detail.id).limit(2)).all()
    if rows:
        detail.firmware_version = rows[0].version
        detail.firmware_update = rows[0].new_version
        if len(rows) > 1:
            detail.firmware_since = rows[0].first_seen_at.replace(tzinfo=timezone.utc)
    return detail


def recent_firmware_changes(db, printer_ids, now):
    """Return the latest transition per changed printer, excluding first sightings."""
    query = history.select().where(history.c.printer_id.in_(printer_ids)).order_by(
        history.c.printer_id, history.c.first_seen_at.desc())
    latest_rows, changes = {}, {}
    for row in db.execute(query):
        if row.printer_id not in latest_rows:
            latest_rows[row.printer_id] = row
            continue
        current = latest_rows[row.printer_id]
        age = now - current.first_seen_at.replace(tzinfo=timezone.utc)
        if timedelta(0) <= age <= timedelta(days=7):
            changes.setdefault(row.printer_id, (row.version, current.version))
    return changes
