"""After a rack send: the printer must feed from a position the job was sent to.

The start command names each mapped position: unit 32 and the tray for a position
the AMS feeds, the printer's own id and 0 for an externally fed one. While the job
runs the printer reports the source its extruder feeds from
(print.device.extruder.info[].snow = unit << 8 | tray; captured H3C, Dec 8 2026).
The first reported source outside the mapped set raises one critical alert for the
job. This check never stops a print.

The tool mounted before the start is not this job's feed: it is ignored until the
printer first changes it, or until printing has begun (a report of this job with
gcode_state RUNNING and print.layer_num >= 1). From then on every reported source
counts, the unchanged one included. Reports are partial: the layer and the source can
arrive in different reports, so both are kept in the record and judged together.

The record belongs to one print. It is removed when that print ends (the first report of
FINISH, FAILED or IDLE for its name after it was active, or the monitor recording the
job's end), so a later print of the same name gets no verdict.

The send writes what it expects to system_config (the dispatcher and the status
monitor are different processes); the monitor keeps its progress in the same row,
so a restart neither repeats an alert nor forgets the tool that was mounted before.
"""
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from sqlalchemy import JSON, bindparam, text

from core.base import AlertSeverity, AlertType
from core.db import current_engine
from modules.printers.monitors.mqtt_telemetry import feed_sources
from modules.printers.nozzle_capability import rack_slot_id
from modules.printers.printer_models import BAMBU_RACK_POSITIONS
from modules.printers.telemetry.bambu.ams_identity import ams_slot_number, print_mapping_fields

log = logging.getLogger('printer_events')
ACTIVE_STATES = ('PREPARE', 'RUNNING', 'PAUSE')
ENDED_STATES = ('FINISH', 'FAILED', 'IDLE')
NO_SOURCE_UNIT = 255
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='rack-feed')


def state_key(printer_id):
    return f'printer.rack_feed_check.{printer_id}'


def expected_sources(mapping, external_feed_ids=None):
    """What the start command for this mapping tells the printer to feed from."""
    fields = print_mapping_fields(mapping, h3c=True, external_feed_ids=external_feed_ids)
    external = set(external_feed_ids or {})
    return [dict(source=(pair['ams_id'] << 8) | pair['slot_id'], position=index + 1, external=index + 1 in external)
            for index, pair in zip(mapping, fields['ams_mapping2']) if index != -1]


def record_send(printer_id, job_id, remote_filename, mapping, external_feed_ids=None):
    """Called by the dispatcher immediately before the start command of a rack send."""
    record = dict(subtask=remote_filename.replace('.3mf', ''), job=job_id,
                  expected=expected_sources(mapping, external_feed_ids), baseline={}, changed=[])
    with current_engine().begin() as conn:
        _save(conn, printer_id, record)


def _save(conn, printer_id, record):
    conn.execute(text(
        'INSERT INTO system_config (key, value) VALUES (:key, :value) '
        'ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP'
    ).bindparams(bindparam('value', type_=JSON)), {'key': state_key(printer_id), 'value': record})


def _locked(conn, printer_id):
    """This printer's record, with its row locked until the transaction ends."""
    record = conn.execute(text('UPDATE system_config SET value=value WHERE key=:key RETURNING CAST(value AS TEXT)'),
                          {'key': state_key(printer_id)}).scalar_one_or_none()
    while isinstance(record, str):
        try:
            record = json.loads(record)
        except ValueError:
            return None
    if (not isinstance(record, dict) or not isinstance(record.get('expected'), list)
            or not isinstance(record.get('baseline'), dict) or not isinstance(record.get('changed'), list)):
        return None
    return record


def _remove(conn, printer_id):
    conn.execute(text('DELETE FROM system_config WHERE key=:key'), {'key': state_key(printer_id)})


def source_label(source, expected=()):
    for entry in expected:
        if entry['source'] == source:
            return f"position {entry['position']}" + (' (externally fed)' if entry['external'] else '')
    unit, tray = source >> 8, source & 0xFF
    position = ams_slot_number(unit, tray, h3c=True)
    if position is not None:
        return f'position {position}'
    if tray == 0:
        for position in BAMBU_RACK_POSITIONS['H3C']:
            if rack_slot_id(position) == unit:
                return f'position {position} (externally fed)'
    return f'source {unit}/{tray}'


def printing_layer(raw):
    """Whether this report says a layer is being printed (print.layer_num >= 1). Absent: no."""
    layer = raw.get('layer_num') if isinstance(raw, dict) else None
    return type(layer) is int and layer >= 1


def observe(monitor, raw, status=None):
    """Called under the monitor's lock for every report. No database work here. Never raises."""
    try:
        if not getattr(monitor, '_identified_h3c', False) or getattr(status, 'mqtt_retained', None) is True:
            return   # a replayed report is not what the printer feeds from now
        values = feed_sources(raw)
        state = getattr(monitor, '_state', None) or {}
        subtask = raw.get('subtask_name') or state.get('subtask_name')
        gcode_state = raw.get('gcode_state') or state.get('gcode_state')
        phase = 'active' if gcode_state in ACTIVE_STATES else 'ended' if gcode_state in ENDED_STATES else None
        # Only a layer this report itself carries: a remembered one can belong to the print before.
        begun = gcode_state == 'RUNNING' and printing_layer(raw)
        # A report is partial. It is new when it changes a source, the print or its phase,
        # or is the first of this state to show a layer being printed.
        known = {**(getattr(monitor, '_rack_feed_known', None) or {}), **values}
        monitor._rack_feed_known = known
        seen = (tuple(sorted(known.items())), subtask, phase)
        if phase != 'active':
            monitor._rack_feed_begun = None
        first_layer = begun and getattr(monitor, '_rack_feed_begun', None) != seen
        if seen == getattr(monitor, '_rack_feed_seen', None) and not first_layer:
            return
        monitor._rack_feed_seen = seen
        if begun:
            monitor._rack_feed_begun = seen
        _submit(_process, monitor, values, subtask, phase, begun)
    except Exception:
        log.warning('Feed check not run for printer %s', getattr(monitor, 'printer_id', None), exc_info=True)


def job_ended(printer_id, job_id):
    """Called when the monitor records the end of a job: its record is closed. Never raises."""
    try:
        if job_id is not None:
            _submit(_close_job, printer_id, job_id)
    except Exception:
        log.warning('Feed check not closed for printer %s', printer_id, exc_info=True)


def _close_job(printer_id, job_id):
    try:
        close(printer_id, job_id)
    except Exception:
        log.warning('Feed check not closed for printer %s', printer_id, exc_info=True)


def _submit(target, *args):
    _worker.submit(target, *args)


def _process(monitor, values, subtask, phase, begun=False):
    previous = getattr(monitor, '_rack_feed_last', None) or {}
    try:
        if phase and isinstance(subtask, str) and subtask:
            check(monitor.printer_id, previous, values, subtask, begun=begun, ended=phase == 'ended')
        monitor._rack_feed_last = {**previous, **values}
    except Exception:
        log.warning('Feed check failed for printer %s; the next report retries',
                    getattr(monitor, 'printer_id', None), exc_info=True)
        monitor._rack_feed_seen = monitor._rack_feed_begun = None


def _judge(record, previous, values, begun):
    """Fold one report of this print into its record. True when the record changed."""
    before = json.dumps(record, sort_keys=True)
    record['active'] = True
    if begun:
        record['begun'] = True
    last = record.setdefault('last', {})
    # The source each extruder had before this print's first report of it.
    for extruder, value in sorted({**values, **previous}.items()):
        record['baseline'].setdefault(str(extruder), value)
    for extruder, value in values.items():
        last[str(extruder)] = value
    expected = {entry['source'] for entry in record['expected']}
    for key, value in sorted({**record['baseline'], **last}.items()):
        if not record.get('begun') and key not in record['changed']:
            # The tool mounted before the start is not this job's feed. Before the
            # first layer it is ignored until the printer first changes it (unloading
            # it is a change). Once printing has begun, nothing is ignored.
            if value == record['baseline'][key]:
                continue
            record['changed'].append(key)
        if type(value) is not int or value >> 8 == NO_SOURCE_UNIT:
            continue   # feeding from nothing is not a wrong source
        if value not in expected:
            record['reported'] = value
            break
    return json.dumps(record, sort_keys=True) != before


def check(printer_id, previous, values, subtask, *, begun=False, ended=False):
    """Judge one report of the print named ``subtask``. ``previous`` holds each extruder's
    source before this report; ``begun`` says this report shows the job printing a layer;
    ``ended`` says it shows the print over, which closes the record."""
    engine = current_engine()
    with engine.begin() as conn:
        record = _locked(conn, printer_id)
        if record is None or record.get('subtask') != subtask:
            return False
        if ended and not record.get('active'):
            return False   # the end of the print before this send
        if not ended and not record.get('alerted') and 'reported' not in record:
            if _judge(record, previous, values, begun):
                _save(conn, printer_id, record)
        if 'reported' not in record or record.get('alerted'):
            if ended:
                _remove(conn, printer_id)
            return False
    _alert(engine, printer_id, record, remove=ended)
    return True


def close(printer_id, job_id):
    """The monitor recorded the end of ``job_id``: its record is removed, after an alert
    that was found but not yet delivered."""
    engine = current_engine()
    with engine.begin() as conn:
        record = _locked(conn, printer_id)
        if record is None or record.get('job') != job_id:
            return False
        if 'reported' not in record or record.get('alerted'):
            _remove(conn, printer_id)
            return True
    _alert(engine, printer_id, record, remove=True)
    return True


def _alert(engine, printer_id, record, *, remove=False):
    """The alert consumes the finding in its own transaction: a failed delivery is retried
    by the next report, a delivered one is never repeated for this job."""
    subtask = record['subtask']
    metadata = {'kind': 'rack_feed_mismatch', 'reported_source': record['reported'],
                'expected_sources': [entry['source'] for entry in record['expected']]}
    dispatch_mismatch(engine, printer_id, subtask, metadata)
    with engine.begin() as conn:
        record = _locked(conn, printer_id)
        if record is None or record.get('subtask') != subtask:
            return
        if not record.get('alerted'):
            raise RuntimeError('The feed alert was not staged')
        if remove:
            _remove(conn, printer_id)


def dispatch_mismatch(engine, printer_id, subtask, metadata):
    from modules.notifications.alert_dispatch import dispatch_alert
    return dispatch_alert(AlertType.PRINTER_ERROR, AlertSeverity.CRITICAL, '', printer_id=printer_id, metadata=metadata,
                          pending_claim=partial(_take, printer_id=printer_id, subtask=subtask), dispatch_engine=engine)


def _take(conn, *, printer_id, subtask):
    record = _locked(conn, printer_id)
    if record is None or record.get('subtask') != subtask or record.get('alerted') or 'reported' not in record:
        return None
    record['alerted'] = True
    _save(conn, printer_id, record)
    from core.recipient_policy import education_notification_scope
    # Same rule as the other printer alerts. A failed lookup propagates: nothing is sent or consumed.
    if education_notification_scope(conn, job_id=record.get('job'), printer_id=printer_id):
        return None
    name = conn.execute(text("SELECT COALESCE(NULLIF(nickname, ''), name) FROM printers WHERE id=:id"),
                        {'id': printer_id}).scalar() or f'Printer {printer_id}'
    expected = record['expected']
    sent_to = ', '.join(source_label(entry['source'], expected) for entry in expected)
    job = record.get('job')
    message = (f"The printer is feeding from {source_label(record['reported'])}. "
               f"{f'Job {job}' if job is not None else 'The job'} was sent to {sent_to}. The print was not stopped.")
    return f'{name}: feeding from the wrong position', message, job
