"""Reported AMS units and conservative repair of extra standard slots."""
from collections.abc import Mapping
import json
import logging
import re
from threading import Lock
from typing import NamedTuple
from weakref import WeakKeyDictionary

from sqlalchemy import text

from core.audit_writer import system_details
from core.db_compat import as_utc_datetime
from core.tray_grams import receipt_time
from modules.printers.printer_models import bambu_slot_counts, is_rack_printer
from modules.printers.telemetry.bambu.ams_identity import ams_slot_number, ams_trays_by_slot, unit_and_tray


VALID_BAMBU_COUNTS = bambu_slot_counts(None, None)
_repair_warning_claims = {}
_complete_receipts = WeakKeyDictionary()
_receipt_lock = Lock()


def latest_complete(printer_id, stamp=None):
    """Manual syncs and monitors can overlap before either transaction commits."""
    from core.db import current_engine
    with _receipt_lock:
        receipts = _complete_receipts.setdefault(current_engine(), {})
        if stamp is not None:
            receipts[printer_id] = max(stamp, receipts.get(printer_id, stamp))
        return receipts.get(printer_id)


def full_ams_slots(packet):
    """Accept a complete unit roster, never a bit-only or partial tray update."""
    if packet.get('msg') not in (None, 0, '0'):
        return None
    ams = packet.get('ams')
    units = ams.get('ams') if isinstance(ams, dict) else None
    if not isinstance(units, list):
        return None
    mask = ams.get('ams_exist_bits')
    if mask is None:
        return None
    try:
        numbers = {n for n, _ in ams_trays_by_slot(units, strict=True)}
    except ValueError:
        return None
    unit_bits = 0
    expected = set()
    for unit in units:
        first = ams_slot_number(unit.get('id'), 0)
        if first is None or first in expected:
            return None
        expected.update(range(first, first + (4 if first <= 16 else 1)))
        unit_bits |= 1 << ((first - 1) // 4 if first <= 16 else first - 17 + 4)
    if not isinstance(mask, str) or not re.fullmatch('[0-9a-fA-F]{1,8}', mask) or int(mask, 16) != unit_bits:
        return None
    return numbers if numbers == expected else None


def named_units(packet):
    root = packet.get('ams') if isinstance(packet, dict) else None
    units = root.get('ams') if isinstance(root, dict) else None
    if not isinstance(units, list):
        return set()
    return {int(unit['id']) for unit in units
            if isinstance(unit, dict) and ams_slot_number(unit.get('id'), 0) is not None}


class _UnitChange(NamedTuple):
    fact: str | None
    removes: bool

    def write(self, run, printer_id):
        if self.fact is not None:
            run("UPDATE printers SET ams_reported_units=:fact WHERE id=:id", {'id': printer_id, 'fact': self.fact})


def reported_units_change(run, printer_id, units, complete, received_at, *, for_update=False,
                          include_receipt=False, retry=False):
    """Compare with the current row, including changes from a separate manual sync."""
    params = {'id': printer_id}
    query = "SELECT api_type,model,machine_type,ams_reported_units,installed_nozzles FROM printers WHERE id=:id"
    row = run(query + (" FOR UPDATE" if for_update else ""), params).fetchone()
    if not row or row[0] != 'bambu' or not units:
        return
    if is_rack_printer(dict(model=row[1], machine_type=row[2], installed_nozzles=row[4])):
        return
    stamp = receipt_time(received_at)
    removes = False
    if row[3] is None:
        if not complete:
            return
    else:
        prior = json.loads(row[3])
        previous = as_utc_datetime(prior['at'])
        stored = set(prior['units'])
        removes = complete and not stored.issubset(units)
        latest = latest_complete(printer_id) if removes else None
        if removes and (retry or stamp <= previous or (latest and stamp < latest)):
            logging.getLogger(__name__).debug("Dropped outdated AMS unit removal for printer %s", printer_id)
            return
        if stamp < previous or (retry and stamp == previous):
            return
        if not complete:
            units = units.union(stored)
        if units == stored:
            if not complete or stamp == previous:
                return
            if not include_receipt:
                return _UnitChange(None, False)
    return _UnitChange(json.dumps({'at': stamp.isoformat(timespec='microseconds'), 'units': sorted(units)}), removes)


def record_reported_units(run, printer_id, units, complete, received_at, *, postgres, retry=False):
    """Always recheck under the printer lock. SQLite callers hold the writer transaction."""
    change = reported_units_change(run, printer_id, units, complete, received_at, for_update=postgres,
                                   include_receipt=True, retry=retry)
    if change is not None:
        change.write(run, printer_id)


def unreported_slots(printer):
    """No complete report yet means no exclusions. Slot one can be the external spool."""
    get = printer.get if isinstance(printer, Mapping) else lambda key: getattr(printer, key, None)
    fact = get('ams_reported_units')
    if not fact or get('api_type') != 'bambu' or is_rack_printer(printer):
        return set()
    units = json.loads(fact)['units']
    first = 2 if get('slot_count') == 1 else 1
    return {n for n in range(first, 25) if unit_and_tray(n)[0] not in units}


def stored_unreported_slots(db, printer_id):
    row = db.execute(text("SELECT api_type,model,machine_type,installed_nozzles,slot_count,ams_reported_units "
                          "FROM printers WHERE id=:id"), {'id': printer_id}).mappings().first()
    return unreported_slots(row)


def _has_repair_history(run, printer_id, rows):
    """Older inventory repairs reference either a slot row or a physical location."""
    ids = {row[0] for row in rows}
    locations = {(printer_id, row[1]) for row in rows}
    repairs = run("SELECT action,before_json,after_json FROM inventory_repairs", {})
    for action, before, after in repairs:
        try:
            snapshot = json.loads(before)
            result = json.loads(after)
            if action == 'admin.resolve':
                for state in (snapshot, result):
                    if not isinstance(state['contradictions'], list) or not isinstance(state['duplicates'], list):
                        return True
                    if any(item['filament_slot_id'] in ids for item in state['contradictions']):
                        return True
                    if any(ids.intersection(item['filament_slot_ids']) for item in state['duplicates']):
                        return True
            elif action == 'stale-location.clear':
                if not isinstance(snapshot, list) or len(snapshot) != 2 or tuple(snapshot) in locations:
                    return True
            elif (snapshot['printer_id'], snapshot['slot']) in locations:
                return True
        except (ValueError, TypeError, KeyError, RecursionError):
            return True
    return False


def _has_tray_setting_history(run, params):
    audits = run("""SELECT details FROM audit_logs WHERE entity_type='printer'
                    AND entity_id=:printer AND action='printer.tray_set_requested'""", params)
    for (details,) in audits:
        try:
            if isinstance(details, str):
                details = json.loads(details)
            number = ams_slot_number(details['ams_id'], details['slot_id'])
        except (KeyError, TypeError, ValueError, RecursionError):
            return True
        if number is None or params['standard'] < number <= params['old']:
            return True
    return False


# Recheck all mutable slot protections on the deleting write. The legacy
# alternative is true only for a timestamp proven to predate HT numbering.
_DELETE_UNUSED_SLOT = """DELETE FROM filament_slots WHERE id=:id AND printer_id=:printer AND slot_number=:number
    AND loaded_at IS NOT DISTINCT FROM :loaded
    AND tray_observation IS NULL
    AND (:predates_ht OR (:creation_load AND filament_type='empty'
         AND color IS NULL AND color_hex IS NULL AND spool_confirmed IS NOT TRUE))
    AND assigned_spool_id IS NULL AND spoolman_spool_id IS NULL
    AND do_not_feed IS NOT TRUE AND do_not_feed_note IS NULL
    AND NOT EXISTS (SELECT 1 FROM spools WHERE location_printer_id=:printer AND location_slot=:number)
    AND NOT EXISTS (SELECT 1 FROM tray_confirmations WHERE slot_id=:id)
    AND NOT EXISTS (SELECT 1 FROM audit_logs WHERE entity_type='filament_slot' AND entity_id=:id)
    AND NOT EXISTS (SELECT 1 FROM audit_logs WHERE entity_type='spool'
        AND CAST(details->>'printer_id' AS TEXT)=CAST(:printer AS TEXT)
        AND CAST(details->>'slot' AS TEXT)=CAST(:number AS TEXT)) RETURNING slot_number,filament_type,color,color_hex"""


def _remove_unused_rows(run, params, created_at):
    if _has_tray_setting_history(run, params):
        return None
    if run("""SELECT 1 FROM ams_report_trays t
              JOIN ams_report_packets p ON p.packet_sequence=t.packet_sequence
              JOIN ams_read_generations g ON g.generation_id=p.generation_id
              WHERE g.printer_id=:printer AND t.slot_number>:standard AND t.slot_number<=:old
              LIMIT 1""", params).fetchone():
        return None
    rows = run("""SELECT id,slot_number,loaded_at FROM filament_slots WHERE printer_id=:printer
                  AND slot_number>:standard AND slot_number<=:old ORDER BY slot_number""", params).fetchall()
    if rows and _has_repair_history(run, params['printer'], rows):
        return None
    # ams_report_trays can only store 1-16. The first build with HT numbering
    # (7f2acbb9) required migration 027 before startup. Its application time
    # on this database is a conservative lower bound for the first HT report.
    cutoff = run("""SELECT applied_at FROM odin_schema_migrations
                    WHERE migration_id='python:027-power-target-operations'""", {}).fetchone()
    try:
        first_possible_ht = as_utc_datetime(cutoff[0]) if cutoff else None
    except (TypeError, ValueError, OverflowError):
        first_possible_ht = None
    removed = []
    for slot_id, number, loaded in rows:
        creation_load = loaded is None
        predates_ht = False
        if loaded is not None:
            try:
                stamp = as_utc_datetime(loaded)
                created = as_utc_datetime(created_at)
                creation_load = 0 <= (stamp - created).total_seconds() <= 5
                predates_ht = first_possible_ht is not None and created <= stamp < first_possible_ht
            except (TypeError, ValueError, OverflowError):
                return None
        row = run(_DELETE_UNUSED_SLOT, {**params, 'id': slot_id, 'number': number, 'loaded': loaded,
                                        'predates_ht': predates_ht, 'creation_load': creation_load}).fetchone()
        if not row:
            return None
        removed.append(dict(zip(('slot_number', 'material', 'color', 'color_hex'), row)))
    return removed


def repair_phantom_slots(run, printer_id, numbers):
    """Repair as one optional part of the caller's inventory transaction."""
    if not numbers:
        return
    standard = sum(n <= 16 for n in numbers)
    ht = len(numbers) - standard
    if not standard or not ht:
        return
    params = {'printer': printer_id, 'standard': standard, 'maximum': standard + ht}
    row = run("""SELECT slot_count,created_at FROM printers WHERE id=:printer AND lower(api_type)='bambu'
                 AND slot_count>:standard AND slot_count<=:maximum""", params).fetchone()
    if not row or row[0] in VALID_BAMBU_COUNTS or numbers.intersection(range(standard + 1, row[0] + 1)):
        return
    params['old'] = row[0]
    run('SAVEPOINT phantom_slot_repair', {})
    try:
        locked = run("""UPDATE printers SET slot_count=:standard WHERE id=:printer
                        AND lower(api_type)='bambu' AND slot_count=:old RETURNING id""", params).fetchone()
        removed = _remove_unused_rows(run, params, row[1]) if locked else None
        if removed is not None:
            details = {'field': 'slot_count', 'old': row[0], 'new': standard, 'removed_slots': removed}
            run("""INSERT INTO audit_logs(action,entity_type,entity_id,details)
                   VALUES('printer.observed_config_changed','printer',:printer,:details)""",
                {'printer': printer_id, 'details': json.dumps(system_details(details))})
        else:
            run('ROLLBACK TO SAVEPOINT phantom_slot_repair', {})
    except Exception:
        run('ROLLBACK TO SAVEPOINT phantom_slot_repair', {})
        claim = object()
        if _repair_warning_claims.setdefault(printer_id, claim) is claim:
            logging.getLogger(__name__).warning("Could not repair extra AMS slots on printer %s", printer_id)
    finally:
        run('RELEASE SAVEPOINT phantom_slot_repair', {})
