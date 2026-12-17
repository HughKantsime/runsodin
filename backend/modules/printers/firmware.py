"""Printer-reported versions only. Never poll for, infer or install firmware."""
import logging
from datetime import datetime, timedelta, timezone
from importlib import import_module

from sqlalchemy import select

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
    # A heartbeat already holds the printer row. Standalone identity replies
    # take the same lock before deciding whether to append a version.
    if conn.dialect.name == 'postgresql':
        parent = history.metadata.tables['printers']
        conn.execute(select(parent.c.id).where(parent.c.id == printer_id).with_for_update())
    rows = latest(printer_id)
    current = conn.execute(rows.limit(1)).first()
    if current and current.version == version:
        changes = {}
        if now - current.last_seen_at >= timedelta(days=1):
            changes['last_seen_at'] = now
        if (valid(new_version) or new_version in (None, '')) and current.new_version != offer:
            changes['new_version'] = offer
        if changes:
            conn.execute(history.update().where(history.c.printer_id == printer_id,
                         history.c.first_seen_at == current.first_seen_at).values(**changes))
        return
    if current:
        now = max(now, current.first_seen_at + timedelta(microseconds=1))
    conn.execute(history.insert().values(printer_id=printer_id, version=version,
                 first_seen_at=now, last_seen_at=now, new_version=offer))
    if current:
        oldest = conn.execute(rows.offset(19).limit(1)).first()
        if oldest:
            conn.execute(history.delete().where(history.c.printer_id == printer_id,
                                               history.c.first_seen_at < oldest.first_seen_at))


def _observation(version, new_version, now):
    if not valid(version):
        return None
    # Invalid offers are ignored by record(), unlike an explicit cleared offer.
    offer = new_version.strip() if valid(new_version) else None if new_version in (None, '') else False
    return version.strip(), offer, now.date()


def observe(connection, printer_id, version, new_version=None, *, previous=None):
    """Return the marker to keep only after the heartbeat transaction commits."""
    now = datetime.now(timezone.utc)
    key = _observation(version, new_version, now)
    if not key or key == previous:
        return previous
    try:
        with connection.begin_nested():
            record(connection, printer_id, version, new_version, now=now)
        return key
    except Exception:
        log.warning('Could not save firmware for printer %s', printer_id)
        return previous


def identity(engine, monitor, version, new_version=None):
    """One committed observation per connection. Never queue behind another writer."""
    now = datetime.now(timezone.utc)
    key = _observation(version, new_version, now)
    if not key or key == getattr(monitor, '_last_firmware', None):
        return
    try:
        with engine.begin() as connection:
            if connection.dialect.name == 'sqlite':
                previous = connection.exec_driver_sql('PRAGMA busy_timeout').scalar_one()
                try:
                    connection.exec_driver_sql('PRAGMA busy_timeout=0')
                    connection.exec_driver_sql('BEGIN IMMEDIATE')
                finally:
                    connection.exec_driver_sql(f'PRAGMA busy_timeout={int(previous)}')
            else:
                connection.exec_driver_sql("SET LOCAL lock_timeout = '1ms'")
            record(connection, monitor.printer_id, version, new_version, now=now)
        monitor._last_firmware = key
    except Exception:
        log.warning('Could not save firmware for printer %s', monitor.printer_id)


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
