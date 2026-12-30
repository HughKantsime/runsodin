"""Read-only board facts. Existing system_config bridges monitor/API processes.

This bounded, expiring cache contains only observed display values, never raw
packets or dispatch authority. No schema changes or printer reads are needed.
"""
import json
import logging
import math
from datetime import datetime, timezone
from datetime import timedelta
from sqlalchemy import bindparam, text

from core.request_settings import stored_json

logger = logging.getLogger('odin.printers')

MAX_AGE_SECONDS = 300


def cache_key(printer_id):
    return f'printer.display_facts.{printer_id}'


def plate_clear_key(printer_id):
    return f'plate_clear:{printer_id}'


def stored_plate_clear_times(db, printer_ids, actor, settings=None):
    """Read printer-owned confirmations. Optional settings map keys to raw stored text."""
    from core.rbac import check_org_access
    if not printer_ids:
        return {}
    printers = db.execute(text('SELECT id,created_at FROM printers WHERE id IN :ids')
                          .bindparams(bindparam('ids', expanding=True)), {'ids': printer_ids}).all()
    mapped = settings is not None
    if not mapped:
        query = text('SELECT key,value FROM system_config WHERE key IN :keys').bindparams(bindparam('keys', expanding=True))
        keys = [plate_clear_key(p) for p in printer_ids]
        settings = dict(db.execute(query, {'keys': keys}).all())
    from modules.printers.plate_clear import as_utc
    result = {}
    for printer_id, created_at in printers:
        try:
            entry = settings.get(plate_clear_key(printer_id), {})
            if mapped:
                entry = stored_json(entry)
            entry = json.loads(entry) if isinstance(entry, str) else entry
            if str(created_at) != entry.get('printer_created_at') or 'org_id' not in entry:
                continue
            # An unowned printer's confirmation is visible to everyone who can see the
            # printer, including in multi-organization installs. Only a time is exposed.
            if check_org_access(actor, entry['org_id']) and as_utc(entry.get('at')) is not None:
                result[printer_id] = entry['at']
        except (ValueError, TypeError, AttributeError):
            continue
    return result


def may_read(actor, resource):
    from core.rbac import is_scoped_token, token_scope_granted
    return not is_scoped_token(actor) or any(token_scope_granted(actor.get('_token_scopes', []), scope)
        for scope in ('admin', 'agent:read', 'agent:write', f'read:{resource}'))


def _tray_number(tray):
    if isinstance(tray, str) and len(tray) < 5 and tray.isdecimal():
        return int(tray)
    return tray if type(tray) is int else None


def feeding_slot(tray):
    """Map Bambu tray_now to an ODIN slot, including single-tray AMS HT units. Never a rack's."""
    tray = _tray_number(tray)
    if tray is None:
        return None
    if 0 <= tray < 16:
        return tray + 1
    if 128 <= tray <= 135:
        return tray - 128 + 17
    return None


def _saved_ht(row):
    if row:
        try:
            entry = json.loads(row[1]) if isinstance(row[1], str) else row[1]
            ht = entry['facts']['ht_trays']
            if str(row[0]) == entry['printer_created_at'] and isinstance(ht['value'], dict):
                return ht
        except (ValueError, TypeError, KeyError):
            pass
    return None


def restore_ht(conn, monitor):
    """Seed only HT labels on restart, before the first delta can overwrite them."""
    row = conn.execute("SELECT p.created_at,c.value FROM printers p JOIN system_config c ON c.key=? "
                       "WHERE p.id=? AND p.api_type='bambu'", (cache_key(monitor.printer_id), monitor.printer_id)).fetchone()
    ht = _saved_ht(row)
    monitor._display_facts = {'ht_trays': ht} if ht else {}


def observe(monitor, packet, *, retained=False):
    """Merge individual observations, so partial reports cannot refresh old facts."""
    if retained:
        return
    facts = getattr(monitor, '_display_facts', {})
    now = datetime.now(timezone.utc).timestamp()
    def put(key, value):
        facts[key] = {'value': value, 'at': now}
    def put_feeding(slot, raw):
        put('feeding_slot', slot)
        facts['feeding_slot'].update(session=getattr(monitor, '_display_session', None), raw=raw)
    ams = packet.get('ams')
    rack = getattr(monitor, '_rack_layout', None) or getattr(monitor, '_identified_h3c', False)
    if rack:
        # A rack's tray_now does not name its source; the extruder's feeding source does.
        from modules.printers.monitors.mqtt_telemetry import rack_feeding_position
        feed = rack_feeding_position(packet, getattr(monitor, '_rack_layout', None))
        if feed is not None:
            put_feeding(feed.position, 255 if feed.idle else None)
    if isinstance(ams, dict):
        # The unit reading can arrive before the model. Only read_facts may
        # expose it, and only once the printer is identified as a P3C.
        from modules.printers.printer_models import RACK_LAYOUTS
        if not rack or rack == RACK_LAYOUTS['P3C']:
            from modules.printers.monitors.mqtt_telemetry import parse_ams_env
            from modules.printers.ams_humidity import reported_percent
            samples = parse_ams_env(ams, layout=RACK_LAYOUTS['P3C'])
            if len(samples) == 1:
                sample = samples[0]
                if sample['humidity'] is not None or sample['humidity_percent'] is not None:
                    put('ams_humidity', {'level': sample['humidity'], 'percent': reported_percent(sample['humidity_percent'])})
        if 'tray_now' in ams and not rack:
            tray = _tray_number(ams['tray_now'])
            put_feeding(feeding_slot(tray), tray)
        if 'ams' in ams:
            from modules.printers.telemetry.bambu.ams_evidence import parse_raw_ams_facts
            try:
                trays = parse_raw_ams_facts({'ams': ams}, h3c=rack is True, layout=getattr(monitor, '_rack_layout', None))
                ht = dict(facts.get('ht_trays', {}).get('value', {}))
                for tray in trays:
                    if tray.slot_number >= 17:
                        key = str(tray.slot_number)
                        if key not in ht or tray.material is not None or tray.material_state == 'explicit_empty':
                            ht[key] = tray.material
                if ht and ht != facts.get('ht_trays', {}).get('value'):
                    put('ht_trays', ht)
                put('slot_extruders', {str(t.slot_number): t.extruder for t in trays if t.extruder is not None})
            except (ValueError, TypeError, KeyError):
                put('slot_extruders', {})
    chamber = packet.get('chamber_temper')
    device = packet.get('device')
    ctc = device.get('ctc') if isinstance(device, dict) else None
    info = ctc.get('info') if isinstance(ctc, dict) else None
    if isinstance(info, dict) and 'temp' in info:
        packed = info['temp']
        # H2D ctc.info.temp packs current in low 16 bits, target in high 16.
        chamber = packed & 0xffff if type(packed) is int and 0 <= packed <= 0xffffffff else None
    if type(chamber) in (int, float) and 0 <= chamber <= 150 and math.isfinite(chamber):
        put('chamber_temp', chamber)
    monitor._display_facts = facts


def persist(conn, monitor):
    """Return the session to remember only after the caller commits."""
    facts = getattr(monitor, '_display_facts', None) or {}
    session = getattr(monitor, '_display_session', None)
    # An empty first report must still supersede the previous connection's slot.
    if not facts and session == getattr(monitor, '_persisted_display_session', None):
        return session
    row = conn.execute('SELECT created_at FROM printers WHERE id=?', (monitor.printer_id,)).fetchone()
    if row:
        value = json.dumps({'printer_created_at': str(row[0]), 'facts': facts,
                            'session': session,
                            'session_seen_at': datetime.now(timezone.utc).timestamp()})
        conn.execute('INSERT INTO system_config(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (cache_key(monitor.printer_id), value))
        return session


ATTENTION_PREFIX = 'printer.attention.'


def remove_attention(conn, printer_id):
    conn.execute('DELETE FROM system_config WHERE key=?', (f'{ATTENTION_PREFIX}{printer_id}',))


def attention_print_error(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    error = value.get('print_error') if isinstance(value, dict) else None
    return error if type(error) is int else None


class AttentionUpdateFailed(Exception):
    """The status transaction cannot safely commit its new heartbeat."""


def persist_attention(conn, printer_id, state, error):
    """Return the error that readers can use after the calling transaction commits."""
    from modules.printers.dispatch_readiness import state_needs_attention
    key = f'{ATTENTION_PREFIX}{printer_id}'
    conn.execute('SAVEPOINT attention')
    if state == 'FAILED' and type(error) is int:
        try:
            conn.execute('INSERT INTO system_config(key,value) SELECT ?,? FROM printers WHERE id=? '
                         'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (key, json.dumps({'print_error': error}), printer_id))
        except Exception:
            conn.execute('ROLLBACK TO SAVEPOINT attention')
        else:
            conn.execute('RELEASE SAVEPOINT attention')
            return error

    # Missing evidence, a new state, or a failed replacement invalidates the old record.
    try:
        remove_attention(conn, printer_id)
    except Exception:
        conn.execute('ROLLBACK TO SAVEPOINT attention')
        if state != 'FAILED':
            raise
        row = conn.execute('SELECT value FROM system_config WHERE key=?', (key,)).fetchone()
        if row and not state_needs_attention('FAILED', 'bambu', attention_print_error(row[0])):
            raise
    conn.execute('RELEASE SAVEPOINT attention')
    return None


def printer_status_query(db):
    """Fetch evidence with the printer row, even under READ COMMITTED isolation."""
    from modules.printers.models import Printer
    return db.query(Printer)


def visible_printer_list_query(db, actor, org_id=None):
    from core.rbac import _get_org_filter, get_org_scope, should_filter_org
    from modules.printers.models import Printer
    query = printer_status_query(db)
    org = _get_org_filter(actor, org_id) if org_id is not None else get_org_scope(actor)
    if should_filter_org(actor, org):
        query = query.filter((Printer.org_id == org) | Printer.org_id.is_(None) | Printer.shared.is_(True))
    return query


def reported_ht_slots(db, printer_id):
    """Last reported HT slots and exact material labels for planning. Starting still needs a fresh owned read."""
    row = db.execute(text("SELECT p.created_at,c.value FROM printers p JOIN system_config c ON c.key=:key "
                          "WHERE p.id=:id AND p.api_type='bambu'"),
                     {'key': cache_key(printer_id), 'id': printer_id}).first()
    ht = _saved_ht(row)
    if ht:
        from core.material_identity import canonical_reported_material
        slots = ht['value']
        return {n: canonical_reported_material(slots[str(n)]) for n in range(17, 25) if str(n) in slots}
    return {}


def _current_fact(key, fact, entry, kind, now):
    if kind == 'bambu' and key == 'feeding_slot' and ('session' in entry or 'session_seen_at' in entry):
        session = fact.get('session')
        seen = entry.get('session_seen_at')
        return (isinstance(session, str) and bool(session) and session == entry.get('session')
                and type(seen) in (int, float) and 0 <= now - seen <= MAX_AGE_SECONDS)
    return 0 <= now - fact['at'] <= MAX_AGE_SECONDS


def read_facts(db, printers, *, protocol=None, settings=None):
    """Read recent display facts. Optional settings map keys to raw stored text."""
    if not printers:
        return {}
    mapped = settings is not None
    if not mapped:
        query = text('SELECT key,value FROM system_config WHERE key IN :keys').bindparams(bindparam('keys', expanding=True))
        settings = dict(db.execute(query, {'keys': [cache_key(p.id) for p in printers]}).all())
    now = datetime.now(timezone.utc).timestamp()
    result = {}
    for printer in printers:
        try:
            entry = settings.get(cache_key(printer.id), {})
            if mapped:
                entry = stored_json(entry)
            entry = json.loads(entry) if isinstance(entry, str) else entry
            # Protect against deleted/recreated printer ids and stale/offline caches.
            kind = protocol if protocol is not None else printer.api_type
            if (kind not in ('bambu', 'elegoo_cc2', 'moonraker') or kind != entry.get('protocol', 'bambu')
                    or str(printer.created_at) != entry.get('printer_created_at') or (printer.gcode_state or '').upper() == 'OFFLINE'):
                continue
            current = {key: fact['value'] for key, fact in entry.get('facts', {}).items()
                       if (kind != 'moonraker' or key == 'feeding_slot')
                       and _current_fact(key, fact, entry, kind, now)}
            from modules.printers.printer_models import is_p3c
            if is_p3c(printer):
                current.pop('feeding_slot', None)
            else:
                current.pop('ams_humidity', None)
            if 'feeding_slot' in current:
                fact = entry['facts']['feeding_slot']
                state = 'ams_slot' if current['feeding_slot'] is not None else 'unknown'
                if kind == 'bambu' and state == 'unknown':
                    state = {254: 'external_spool', 255: 'none'}.get(fact.get('raw'), 'unknown')
                current['feeding_state'] = state
                if state != 'unknown':
                    current['feeding_observed_at'] = datetime.fromtimestamp(fact['at'], timezone.utc)
            result[printer.id] = current
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    return result


def plate_clear_times(db, printer_ids, actor, job_clauses=(), job_params=None, *, stored=None):
    """Visible job and printer-owned confirmations; no actor/job details leak.

    ``job_clauses`` are further source-owned predicates on the job (alias ``j``) with their
    bound ``job_params``: the Home Assistant status feed passes its own job visibility rule.
    """
    from core.rbac import check_org_access
    if not printer_ids or not may_read(actor, 'jobs'):
        return {}
    extra = ''.join(' AND (' + clause + ')' for clause in job_clauses)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed clauses plus the caller's source-owned job predicates; every value is bound
    rows = db.execute(text("SELECT e.printer_id,e.occurred_at,j.charged_to_org_id FROM job_timeline_events e "
        "JOIN jobs j ON j.id=e.job_id WHERE e.kind='bed_clear_confirmed' AND e.printer_id IN :ids "
        "AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=j.id AND s.archived_at IS NOT NULL)" + extra +
        " ORDER BY e.occurred_at DESC,e.id DESC").bindparams(bindparam('ids', expanding=True)),
        {**(job_params or {}), 'ids': printer_ids})
    # The newest visible confirmation per printer, by parsed instant: stored times mix naive
    # UTC and ISO forms with offsets, so the SQL order above is only a hint.
    from modules.printers.plate_clear import as_utc
    result, newest = {}, {}
    for printer_id, at, org_id in rows:
        if not check_org_access(actor, org_id):
            continue
        moment = as_utc(at)
        if printer_id not in result or (moment is not None and (newest[printer_id] is None or moment > newest[printer_id])):
            result[printer_id], newest[printer_id] = at, moment
    if stored is None:
        stored = stored_plate_clear_times(db, printer_ids, actor)
    for printer_id, at in stored.items():
        moment = as_utc(at)
        if newest.get(printer_id) is None or moment > newest[printer_id]:
            result[printer_id], newest[printer_id] = at, moment
    if not result:
        return result
    # A confirmation stands only until the next print starts: a plate cleared several prints
    # ago says nothing about the bed now.
    # Compared as parsed instants: stored times mix naive UTC and ISO forms, which do not
    # sort correctly as text. Include monitor-tracked prints without a scheduled job.
    # Offset timestamps can have a different date prefix from their UTC instant.
    # The one-day margin before the oldest confirmation keeps this text prefilter
    # inclusive; the parsed comparison below decides which starts invalidate it.
    confirmed = {printer_id: as_utc(at) for printer_id, at in result.items()}
    known = [at for at in confirmed.values() if at is not None]
    if not known:
        return result
    day = (min(known) - timedelta(days=1)).strftime('%Y-%m-%d')
    started = db.execute(text("SELECT printer_id, actual_start FROM jobs WHERE printer_id IN :ids "
        "AND actual_start IS NOT NULL AND actual_start >= :day "
        "UNION ALL SELECT printer_id, started_at FROM print_jobs WHERE printer_id IN :ids "
        "AND started_at IS NOT NULL AND started_at >= :day").bindparams(bindparam('ids', expanding=True)),
        {'ids': list(result), 'day': day})
    for printer_id, raw in started:
        begun, at = as_utc(raw), confirmed.get(printer_id)
        if printer_id in result and at is not None and begun is not None and begun > at:
            del result[printer_id]
    return result


def nozzle_side(extruder):
    if type(extruder) is int and extruder in (0, 1):
        return ('right', 'left')[extruder]
    return None


def has_slot_nozzles(printer):
    from modules.printers.printer_models import bambu_nozzle_count, is_rack_printer
    return (printer.api_type == 'bambu' and bambu_nozzle_count(printer.machine_type or printer.model) == 2
            and not is_rack_printer(printer))


def slot_nozzles(observed):
    bindings = observed.get('slot_extruders')
    if not isinstance(bindings, dict):
        return {}
    return {number: side for number in range(1, 25)
            if (side := nozzle_side(bindings.get(str(number)))) is not None}


def enrich_printer_facts(db, printers, actor, *, print_plan=None, settings=None):
    """Attach visible printer facts. Optional settings map keys to raw stored text."""
    from core.rbac import check_org_write
    from core.scheduler_settings import get_skip_offline_hours
    from modules.jobs.services import last_print_outcomes, not_before, planning_skipped_hours, recovery_printers
    from modules.printers.ams_humidity import active_drying
    ids = [p.id for p in printers]
    try:
        recovery = recovery_printers(db, ids, actor)
    except Exception:
        logger.warning(
            'Unresolved-start note could not be worked out; the printer list continues without it',
            exc_info=True,
        )
        recovery = set()
    drying = active_drying(db, printers)
    facts = read_facts(db, printers, settings=settings)
    stored = stored_plate_clear_times(db, ids, actor, settings) if settings is not None else None
    cleared = plate_clear_times(db, ids, actor, stored=stored)
    from modules.printers.plate_clear import plate_clear_states
    from core import printer_availability
    now = not_before.now_utc()
    offline_hours = get_skip_offline_hours(db, settings=settings)
    schedules = printer_availability.load(db, ids, now, now)
    outcomes = last_print_outcomes(db, printers, actor)
    plate_states = plate_clear_states(db, printers, actor, print_plan=print_plan, stored=stored, settings=settings,
                                      now=now, schedules=schedules)
    for printer in printers:
        printer.dispatch_needs_recovery = printer.id in recovery
        printer.org_write_allowed = check_org_write(actor, printer.org_id)
        printer.last_print_outcome = outcomes.get(printer.id)
        printer.plate_clear = plate_states[printer.id]
        printer.planning_skipped_hours = planning_skipped_hours(printer, now, offline_hours)
        printer.availability = printer_availability.state(schedules.get(printer.id), now)
        observed = facts.get(printer.id, {})
        printer.slot_nozzles = slot_nozzles(observed) if has_slot_nozzles(printer) else {}
        printer.feeding_slot = observed.get('feeding_slot')
        printer.feeding_state = observed.get('feeding_state', 'unknown')
        printer.feeding_observed_at = observed.get('feeding_observed_at')
        printer.ams_humidity = observed.get('ams_humidity')
        printer.ams_drying = drying.get(printer.id)
        printer.chamber_temp = observed.get('chamber_temp')
        printer.plate_clear_confirmed_at = cleared.get(printer.id)
    return printers
