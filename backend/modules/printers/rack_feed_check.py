"""After a rack send: the printer must feed from a position the job was sent to.

The start command names each mapped position: unit 32 and the tray for a position
the AMS feeds, the printer's own id and 0 for an externally fed one. While the job
runs the printer reports the source its extruder feeds from
(print.device.extruder.info[].snow = unit << 8 | tray; captured H3C, Dec 8 2026).
The first reported source outside the mapped set raises one critical alert for the
job. This check never stops a print.

The tool mounted before the start is not this job's feed: it is ignored until the
printer first changes it (including unloading), or until printing has begun.
A RUNNING report must carry print.layer_num >= 1. The printer can repeat the last
layer seen before this name became active (PREPARE, RUNNING or PAUSE), so a different
layer, even zero, must have been reported since activation, possibly in this report.
If both prints report layer 1 without a reset, the verdict waits until layer 2.
With no earlier layer, as after a monitor restart, the first positive RUNNING layer
counts immediately, even if the printer is still reporting the previous print's layer.

Only sources reported during this print count. A source seen only before the send
gives no verdict. The layer and source can arrive in separate reports, so both are
kept in the record and judged together.

The record belongs to one print. It is removed when that print ends (the first report of
FINISH, FAILED or IDLE for its name after it was active, or the monitor recording the
job's end), so a later print of the same name gets no verdict.

The send writes what it expects to system_config (the dispatcher and the status
monitor are different processes); the monitor keeps its progress in the same row,
so a restart neither repeats an alert nor forgets the tool that was mounted before.
"""
import json
import logging
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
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
QUEUE_LIMIT = 500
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


def _track_layer(monitor, raw, active_name):
    """Remember the layer before activation, even when PREPARE precedes the attempt."""
    if active_name != getattr(monitor, '_rack_feed_active', None):
        monitor._rack_feed_active = active_name
        if active_name is not None:   # the end of a print keeps its values: a late finding still logs them
            monitor._rack_feed_carried = getattr(monitor, '_rack_feed_last_layer', None)
            monitor._rack_feed_layer_changed = False
    layer = raw.get('layer_num')
    if type(layer) is int and layer >= 0:
        monitor._rack_feed_last_layer = layer
        if active_name is not None and layer != monitor._rack_feed_carried:
            monitor._rack_feed_layer_changed = True


def _printing_now(monitor, raw):
    state = getattr(monitor, '_state', None) or {}
    return ((raw.get('gcode_state') or state.get('gcode_state')) == 'RUNNING'
            and printing_layer(raw)
            and (getattr(monitor, '_rack_feed_carried', None) is None or monitor._rack_feed_layer_changed))


def attempt_trays(monitor, attempt, known, raw):
    """The rack trays (position - 1) this report shows the attempt feeding from. Called under the monitor's lock.

    The rule of ``_judge``, kept on the monitor for one attempt: the source an extruder had
    before the attempt (``known``, else the first one reported in it) is not this print's feed
    until the printer changes it or a RUNNING report confirms a layer of this print. From then on every
    source reported during the attempt counts. An external source, no source and an unknown
    unit name no AMS tray; an external source still counts as the change."""
    seen = getattr(monitor, '_attempt_feed', None)
    if seen is None or seen['attempt'] != attempt:
        seen = monitor._attempt_feed = dict(attempt=attempt, baseline={}, changed=set(), last={}, begun=False)
    # observe() has already tracked this report, including any layer reset before the attempt.
    if _printing_now(monitor, raw):
        seen['begun'] = True
    for extruder, value in feed_sources(raw).items():
        if value != seen['baseline'].setdefault(extruder, known.get(extruder, value)):
            seen['changed'].add(extruder)
        seen['last'][extruder] = value
    positions = {ams_slot_number(value >> 8, value & 0xFF, h3c=True) for extruder, value in seen['last'].items()
                 if seen['begun'] or extruder in seen['changed']}
    return {position - 1 for position in positions if position is not None}


@dataclass(frozen=True)
class Input:
    """One report, as the worker judges it. Never changed after it is queued."""
    previous: dict   # each extruder's source just before this report
    values: dict     # the sources this report carried
    subtask: str
    phase: str       # 'active' or 'ended'
    begun: bool      # this report shows the print on a layer
    # Diagnostic context only. Capture it before the monitor moves on to another print.
    carried_layer: int | None = field(default=None, compare=False)


def observe(monitor, raw, status=None):
    """Called under the monitor's lock for every report. No database work here. Never raises.

    The monitor remembers the last known source of each extruder (``_rack_feed_known``,
    updated by every report), the inputs not yet judged, in order (``_rack_feed_queue``),
    and what the last queued input covered (``_rack_feed_queued``), so that a report is
    compared with what was queued, never with what the worker has reached. The last
    layer and the comparison at activation live only on the monitor.

    After a monitor restart the source mounted before the start is unknown: the first
    source reported is taken as the one to ignore, so a wrong tool the printer itself
    replaces before layer 1 is then not reported. Without a known prior layer the first
    RUNNING report with a positive layer counts immediately."""
    try:
        if not getattr(monitor, '_identified_h3c', False) or getattr(status, 'mqtt_retained', None) is True:
            return   # a replayed report is not what the printer feeds from now
        values = feed_sources(raw)
        state = getattr(monitor, '_state', None) or {}
        subtask = raw.get('subtask_name') or state.get('subtask_name')
        gcode_state = raw.get('gcode_state') or state.get('gcode_state')
        phase = 'active' if gcode_state in ACTIVE_STATES else 'ended' if gcode_state in ENDED_STATES else None
        _track_layer(monitor, raw, (subtask or '') if phase == 'active' else None)
        begun = _printing_now(monitor, raw)
        previous = getattr(monitor, '_rack_feed_known', None) or {}
        monitor._rack_feed_known = {**previous, **values}
        queue = getattr(monitor, '_rack_feed_queue', None)
        if queue is None:
            queue = monitor._rack_feed_queue = deque()
        # What the last queued input already covered for this print in this phase is not news
        # again: its layer, and each extruder whose source was reported (a repeat of an
        # unchanged source is news once: the printer reported it during this print).
        last = getattr(monitor, '_rack_feed_queued', None)
        same = last is not None and last[:2] == (subtask, phase)
        covers = (subtask, phase, begun or (same and phase == 'active' and last[2]),
                  (last[3] if same else frozenset()) | frozenset(values))
        if covers != last or any(previous.get(extruder) != value for extruder, value in values.items()):
            if not (phase and isinstance(subtask, str) and subtask):
                monitor._rack_feed_queued = covers   # no print to judge: nothing to queue
            elif len(queue) < QUEUE_LIMIT:
                queue.append(Input(previous, values, subtask, phase, begun,
                                   getattr(monitor, '_rack_feed_carried', None)))
                monitor._rack_feed_queued = covers
                monitor._rack_feed_full = False
            else:
                # The oldest inputs carry what later ones are judged against, and their order is
                # the retry order: they stay and the newest report is dropped. The first report
                # after there is room again is queued whatever it carries.
                monitor._rack_feed_queued = None
                if not getattr(monitor, '_rack_feed_full', False):
                    monitor._rack_feed_full = True
                    log.warning('Feed check for printer %s is %s reports behind; new reports are not queued',
                                getattr(monitor, 'printer_id', None), QUEUE_LIMIT)
        if queue:
            _submit(_drain, monitor)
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


def _drain(monitor):
    """Judge the queued inputs strictly in order, each in its own check. One that fails
    stays at the head and stops the drain; the next report's drain starts with it."""
    queue = monitor._rack_feed_queue
    try:
        while queue:
            item = queue[0]
            check(monitor.printer_id, item.previous, item.values, item.subtask,
                  begun=item.begun, ended=item.phase == 'ended', carried_layer=item.carried_layer)
            queue.popleft()
    except Exception:
        log.warning('Feed check failed for printer %s; the next report retries',
                    getattr(monitor, 'printer_id', None), exc_info=True)


def _judge(record, previous, values, begun):
    """Fold one report of this print into its record. True when the record changed.

    Only a source the printer reported during this print is judged (record['last']).
    One seen only before the send is no report of what this job feeds from: no verdict."""
    before = json.dumps(record, sort_keys=True)
    record['active'] = True
    if begun:
        record['begun'] = True
    last = record.setdefault('last', {})
    for extruder, value in values.items():
        # The source this extruder had before the print's first report of it.
        record['baseline'].setdefault(str(extruder), previous.get(extruder, value))
        last[str(extruder)] = value
    expected = {entry['source'] for entry in record['expected']}
    for key, value in sorted(last.items()):
        if not record.get('begun') and key not in record['changed']:
            # The tool mounted before the start is not this job's feed. Before the
            # first layer it is ignored until the printer first changes it (unloading
            # it is a change). Once printing has begun, nothing is ignored.
            if value == record['baseline'].get(key, value):
                continue
            record['changed'].append(key)
        if type(value) is not int or value >> 8 == NO_SOURCE_UNIT:
            continue   # feeding from nothing is not a wrong source
        if value not in expected:
            record['reported'] = value
            break
    return json.dumps(record, sort_keys=True) != before


def _same(record, job, subtask):
    """Whether this is still the record of that send (a new send replaces the row)."""
    return record is not None and record.get('job') == job and record.get('subtask') == subtask


def check(printer_id, previous, values, subtask, *, begun=False, ended=False, carried_layer=None):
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
                if 'reported' in record:
                    record['carried_layer'] = carried_layer   # a retried delivery logs the same facts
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


def _alert(engine, printer_id, found, *, remove=False):
    """The alert consumes the finding in its own transaction: a failed delivery is retried
    by the next report, a delivered one is never repeated for this job. Every step holds
    the row lock and acts only on the record of the same job and print name."""
    job, subtask = found.get('job'), found['subtask']
    metadata = {'kind': 'rack_feed_mismatch', 'reported_source': found['reported'],
                'expected_sources': [entry['source'] for entry in found['expected']]}
    if dispatch_mismatch(engine, printer_id, subtask, metadata, job):
        log.warning('Rack feed mismatch printer=%s job=%s reported=%s expected=%s '
                    'baseline=%s changed=%s begun=%s carried_layer=%s',
                    printer_id, job, found['reported'], metadata['expected_sources'], found['baseline'],
                    found['changed'], found.get('begun', False), found.get('carried_layer'))
    with engine.begin() as conn:
        record = _locked(conn, printer_id)
        if not _same(record, job, subtask):
            return   # a new send took the row: nothing of it is touched
        if not record.get('alerted'):
            raise RuntimeError('The feed alert was not staged')
        if remove:
            _remove(conn, printer_id)


def dispatch_mismatch(engine, printer_id, subtask, metadata, job):
    from modules.notifications.alert_dispatch import dispatch_alert
    return dispatch_alert(AlertType.PRINTER_ERROR, AlertSeverity.CRITICAL, '', printer_id=printer_id, metadata=metadata,
                          pending_claim=partial(_take, printer_id=printer_id, subtask=subtask, job=job), dispatch_engine=engine)


def _take(conn, *, printer_id, subtask, job):
    record = _locked(conn, printer_id)
    if not _same(record, job, subtask) or record.get('alerted') or 'reported' not in record:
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
