"""Measurements share the caller's spool lock, transaction and retention limit."""
import json

from core.print_attempts import qmark_runner


def _prune(run, spool_id):
    run("""DELETE FROM spool_weight_readings WHERE spool_id=:spool AND id < (
        SELECT id FROM spool_weight_readings WHERE spool_id=:spool ORDER BY id DESC LIMIT 1 OFFSET 499)""",
        {'spool': spool_id})


def record_ams_reading(run, spool_id, printer_id, grams, at):
    inserted = run("""INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at)
        SELECT :spool,'ams',:printer,:grams,:at WHERE CAST(:grams AS DOUBLE PRECISION) IS DISTINCT FROM (
            SELECT grams FROM spool_weight_readings WHERE spool_id=:spool AND kind='ams'
            AND printer_id IS NOT DISTINCT FROM :printer ORDER BY id DESC LIMIT 1)""",
        dict(spool=spool_id, printer=printer_id, grams=grams, at=at))
    if inserted.rowcount:
        _prune(run, spool_id)


def record_bound_runout(conn, printer_id, slot):
    """Resolve the slot and serialize with the inventory writer before appending."""
    postgres = getattr(conn, '_postgres', False)
    if not postgres:
        conn.execute('BEGIN IMMEDIATE')
    query = """SELECT s.id,f.tray_observation FROM filament_slots f
        JOIN spools s ON s.id=f.assigned_spool_id JOIN printers p ON p.id=f.printer_id
        WHERE f.printer_id=? AND f.slot_number=? AND (s.org_id IS NULL OR s.org_id=p.org_id)
        AND (s.location_printer_id IS NULL OR s.location_printer_id=f.printer_id)
        AND (s.location_slot IS NULL OR s.location_slot=f.slot_number)
        AND NOT EXISTS (SELECT 1 FROM filament_slots other WHERE other.id<>f.id
            AND ((other.printer_id=f.printer_id AND other.slot_number=f.slot_number)
                OR other.assigned_spool_id=s.id))"""
    if postgres:
        query += ' FOR UPDATE OF f,s NOWAIT'
    row = conn.execute(query, (printer_id, slot)).fetchone()
    if row is None or (row[1] and json.loads(row[1]).get('pending')):
        return
    inserted = conn.execute("""INSERT INTO spool_weight_readings(spool_id,kind,printer_id,grams,recorded_at)
        SELECT ?,'runout',?,NULL,CURRENT_TIMESTAMP WHERE (
            SELECT kind FROM spool_weight_readings WHERE spool_id=? ORDER BY id DESC LIMIT 1
        ) IS DISTINCT FROM 'runout'""", (row[0], printer_id, row[0]))
    if inserted.rowcount:
        _prune(qmark_runner(conn), row[0])


def ams_balance_at_start(run, spool_id, printer_id, started_at):
    """Use the last reading through the UTC start, or the first later one if history is short."""
    from core.db_compat import as_utc_datetime

    rows = run("""SELECT recorded_at,grams FROM spool_weight_readings
        WHERE spool_id=:spool AND printer_id=:printer AND kind='ams' ORDER BY id""",
        dict(spool=spool_id, printer=printer_id)).fetchall()
    before = after = None
    for recorded_at, grams in rows:
        try:
            at = as_utc_datetime(recorded_at)
        except (TypeError, ValueError, OverflowError):
            return None
        if at <= started_at:
            if before is None or at >= before[0]:
                before = (at, grams)
        elif after is None or at < after[0]:
            after = (at, grams)
    reading = before or after
    return reading[1] if reading else None
