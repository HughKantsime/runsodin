"""Shared interpretation of stored AMS environment readings."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import bindparam, text

DRYING_MAX_AGE = timedelta(minutes=15)


def humidity_scale(humidity, temperature):
    """Return valid level, dry-to-wet index (1–5), grade (A–E), and sensor temperature."""
    level = int(humidity) if isinstance(humidity, (int, float)) and 1 <= humidity <= 5 else None
    # Older AMS lite rows use level 5 at exactly 0 degrees for an absent sensor.
    if level == 5 and temperature == 0:
        return None, None, None, None
    index = 6 - level if level is not None else None
    return level, index, "ABCDE"[index - 1] if index else None, temperature


def reported_percent(value):
    """Return a whole percentage when the sample has a valid measurement."""
    return round(value) if isinstance(value, (int, float)) and 0 <= value <= 100 else None


def zone_label(zone):
    from itertools import groupby
    slots = zone.get('zone_slots')
    if not isinstance(slots, list) or not slots or any(type(n) is not int or not 0 <= n < 9 for n in slots):
        return None
    ranges = []
    for _, group in groupby(enumerate(sorted({n + 1 for n in slots})), lambda pair: pair[1] - pair[0]):
        run = [n for _, n in group]
        ranges.append(str(run[0]) if len(run) == 1 else f'{run[0]}-{run[-1]}')
    return 'Slots ' + ', '.join(ranges)


def zone_labels(db, printer_ids):
    """Latest reported layout. Scope the layout to the lifetime of the printer row."""
    from core.display_json import display_object
    from modules.printers.printer_models import rack_model_identity
    rows = db.execute(text(
        "SELECT p.id,p.model,p.machine_type,c.value FROM printers p JOIN system_config c ON c.key LIKE "
        "'ams.zone.' || CAST(p.id AS TEXT) || '.' || CAST(p.created_at AS TEXT) || '.%' WHERE p.id IN :ids"
    ).bindparams(bindparam('ids', expanding=True)), {'ids': list(printer_ids)})
    result = {}
    for pid, model, machine, value in rows:
        label = display_object(value)
        if label and rack_model_identity(model, machine):
            result.setdefault(pid, {}).update(label)
    return result


def to_utc(value):
    """Database timestamps without a zone are UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def latest_readings(db, printer_ids, *, since=None):
    """Pick one whole row per unit, including when two inserts share a timestamp."""
    if not printer_ids:
        return []
    cutoff = "AND recorded_at >= :since" if since else ""
    params = {"ids": list(printer_ids)}
    if since:
        params["since"] = since.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)
    query = f"""
        SELECT * FROM (
            SELECT printer_id, ams_unit, humidity, temperature, recorded_at, humidity_percent,
                   dry_status, dry_minutes_left, dry_target_temp, dry_filament,
                   ROW_NUMBER() OVER (
                       PARTITION BY printer_id, ams_unit ORDER BY recorded_at DESC, id DESC
                   ) AS reading_rank
            FROM ams_telemetry
            WHERE printer_id IN :ids AND recorded_at IS NOT NULL {cutoff}
        ) AS latest
        WHERE reading_rank = 1
        ORDER BY printer_id, ams_unit
    """
    return db.execute(text(query).bindparams(bindparam("ids", expanding=True)), params).all()


def drying_reading(row, now):
    from modules.printers.monitors.mqtt_telemetry import DRY_STATUSES
    at = to_utc(row.recorded_at)
    if row.dry_status not in DRY_STATUSES or at is None or now - at > DRYING_MAX_AGE:
        return None
    return {"status": row.dry_status, "minutes_left": row.dry_minutes_left,
            "target_temp_c": row.dry_target_temp, "filament": row.dry_filament}


def active_drying(db, printers):
    """One batch for visible printer cards and details. Omit idle units."""
    ids = [p.id for p in printers if p.api_type == 'bambu']
    now = datetime.now(timezone.utc)
    result = {}
    for row in latest_readings(db, ids, since=now - DRYING_MAX_AGE):
        reading = drying_reading(row, now)
        if reading and reading['status'] != 'off':
            result.setdefault(row.printer_id, []).append({'unit': row.ams_unit, **reading})
    if result:
        labels = zone_labels(db, result)
        for pid, units in result.items():
            for unit in units:
                if label := labels.get(pid, {}).get(str(unit['unit'])):
                    unit['label'] = label
    return result
