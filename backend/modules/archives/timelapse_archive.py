"""One archive runner in the capture daemon. Never keep a transaction across archive I/O."""
from datetime import datetime, timedelta, timezone
import errno
from importlib import import_module
import json
import logging
import os
import re
import threading
import uuid

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.controlled_history import media_visibility
from core.controlled_parts import file_visibility
from core.system_config_values import read_config_mapping, write_config_text
from . import timelapse_archive_storage as storage
from .models import Timelapse
from .timelapse_read_lease import _admitted_file, _publication_snapshot

copies = import_module('core.schema.migrations.099_timelapse_archive').copies
SETTING = 'timelapse_archive'
LAST_RUN = 'timelapse_archive_last_run'
log = logging.getLogger('odin.timelapse_archive')


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def policy(db):
    saved = read_config_mapping(db, SETTING)
    return saved.get('enabled') is True, saved.get('days', 14), saved.get('marker')


def configure(db, root, enabled, days):
    _, _, marker = policy(db)
    if enabled:
        try:
            with storage.folder(root, marker, enable=True) as (_, marker):
                pass
        except (OSError, RuntimeError):
            raise storage.ArchiveError('Cannot open the archive folder. Check its mount and permissions.') from None
    write_config_text(db, SETTING, json.dumps(dict(enabled=enabled, days=days, marker=marker)))


# No user or audience membership can exempt this background copy from controlled retention.
_jobs, _params = media_visibility(None, 'a.scheduled_job_id')
_files, _ = file_visibility(None, 'a.print_file_id')
_RECORDINGS = """
    SELECT t.id AS timelapse_id, t.ownership_operation_id AS nonce, p.name AS printer_name,
           t.created_at AS recorded, v.completed_at AS published, f.digest_sha256 AS digest, f.byte_count,
           (a.owner_state='known' AND a.capture_printer_shared IS FALSE
            AND a.education_submission_id IS NULL AND t.retirement_operation_id IS NULL
            AND NOT EXISTS (SELECT 1 FROM education_submissions s
                WHERE s.job_id=a.scheduled_job_id OR s.print_file_id=a.print_file_id
                   OR s.job_id IN (SELECT scheduled_job_id FROM print_jobs WHERE id=t.print_job_id))
            AND NOT EXISTS (SELECT 1 FROM timelapse_leftovers l
                WHERE (l.version_nonce=t.ownership_operation_id OR
                       (l.version_nonce IS NULL AND l.timelapse_id=t.id)) AND l.state='attention')
            AND t.ownership_operation_id NOT IN (SELECT source_nonce FROM timelapse_publications
                WHERE kind IN ('trim','speed') AND state IN ('active','blocked'))
            AND """ + _jobs + " AND " + _files + """) AS allowed
    FROM timelapses t
    LEFT JOIN printers p ON p.id=t.printer_id
    LEFT JOIN timelapse_ownership_anchors a ON a.operation_id=t.ownership_operation_id
        AND a.timelapse_id=t.id AND a.printer_id=t.printer_id AND a.filename=t.filename
        AND a.scheduled_job_id=t.print_job_id
    LEFT JOIN timelapse_publications v ON v.result_nonce=t.ownership_operation_id
        AND v.result_tid=t.id AND v.destination_path=t.filename AND v.kind<>'frame'
        AND v.state='complete' AND v.phase='complete'
    LEFT JOIN timelapse_publication_facts f ON f.operation_id=v.operation_id AND f.role='output'
        AND f.relative_path=v.private_name
    WHERE t.status='ready'
"""


def recordings(db, nonce=None):
    query = _RECORDINGS
    if nonce is not None:
        query += ' AND t.ownership_operation_id=:nonce'
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed controlled visibility fragments, bound nonce
    rows = db.execute(text(query + ' ORDER BY v.completed_at,t.id'), {**_params, 'nonce': nonce})
    for row in rows.mappings():
        item = dict(row)
        for field in ('recorded', 'published'):
            if item[field]:
                stamp = datetime.fromisoformat(str(item[field]))
                item[field] = stamp.astimezone(timezone.utc).replace(tzinfo=None) if stamp.tzinfo else stamp
        item['allowed'] = bool(item['allowed'] and item['recorded'] and item['published']
                               and re.fullmatch('[a-f0-9]{64}', item['digest'] or ''))
        yield item


def current(db, row):
    item = next(recordings(db, row['nonce']), None)
    if not item or not item['allowed']:
        return False
    if any(item[key] != row[key] for key in ('digest', 'byte_count', 'timelapse_id')):
        raise storage.ArchiveError('The saved copy details do not match the recording.')
    return True


def status(db, root):
    enabled, days, marker = policy(db)
    result = dict(enabled=enabled, days=days, folder='not_set', verified=0, bytes=0, waiting=0,
                  kept=0, failed=0, reasons=[], delete_pending=0,
                  last_run=read_config_mapping(db, LAST_RUN).get('time'))
    if not os.getenv(storage.ENV) and not marker:
        return result
    if os.getenv(storage.ENV):
        try:
            with storage.folder(root, marker):
                result['folder'] = 'ready'
        except (OSError, RuntimeError, storage.ArchiveError) as error:
            result['folder'] = 'offline'
            result['message'] = str(error) if isinstance(error, storage.ArchiveError) else 'Check the mount and permissions.'
    items = list(recordings(db))
    eligible = {r['nonce']: r for r in items if r['allowed']}
    result['kept'] = sum(not r['allowed'] for r in items)
    cutoff = now() - timedelta(days=days)
    pending = {r['nonce'] for r in eligible.values() if r['published'] <= cutoff}
    for row in db.execute(select(copies).where(copies.c.phase != 'deleted')).mappings():
        phase = row['phase']
        if phase == 'delete_pending' or row['nonce'] not in eligible:
            result['delete_pending'] += 1
        elif phase == 'verified':
            result['verified'] += 1
            result['bytes'] += row['byte_count']
        if row['reason']:
            result['failed'] += 1
            if row['reason'] not in result['reasons']:
                result['reasons'].append(row['reason'])
        if phase not in ('claimed', 'copying'):
            pending.discard(row['nonce'])
    result['waiting'] = len(pending)
    return result


def badges(db, items):
    nonces = [item.ownership_operation_id for item in items if item.ownership_operation_id]
    if not nonces:
        return {}
    return {nonce: {'archived_at': stamp.isoformat() + 'Z'}
            for nonce, stamp in db.execute(select(copies.c.nonce, copies.c.verified_at).where(
                copies.c.nonce.in_(nonces), copies.c.phase == 'verified', copies.c.verified_at.is_not(None)))}


def change(engine, row, phase, **values):
    values.update(phase=phase, updated_at=now())
    values.setdefault('next_attempt_at', None)
    values.setdefault('reason', None)
    with engine.begin() as connection:
        connection.execute(copies.update().where(copies.c.nonce == row['nonce']).values(**values))
    row.update(values)


def plan(db, enabled, days):
    """Record pending removals even when the mount is offline or new copies are paused."""
    items = [item for item in recordings(db) if item['allowed']]
    eligible = {item['nonce'] for item in items}
    rows = {r['nonce']: dict(r) for r in db.execute(select(copies).order_by(copies.c.created_at)).mappings()}
    due = None
    for nonce, row in rows.items():
        if row['phase'] == 'deleted':
            continue
        if nonce not in eligible and row['phase'] != 'delete_pending':
            row.update(phase='delete_pending', attempts=0, next_attempt_at=None, reason=None)
            db.execute(copies.update().where(copies.c.nonce == nonce).values(
                phase='delete_pending', attempts=0, next_attempt_at=None, reason=None, updated_at=now()))
        if row['phase'] == 'delete_pending' and not due and ready(row):
            due = row
    if due:
        return due
    cutoff = now() - timedelta(days=days)
    for item in items:
        prior = rows.get(item['nonce'])
        old_enough = item['published'] <= cutoff
        if prior and prior['phase'] not in ('deleted', 'verified'):
            if ready(prior) and ((enabled and old_enough) or prior['temporary_name']):
                return {**prior, 'cleanup_only': not enabled or not old_enough}
        elif enabled and old_enough and (not prior or prior['phase'] == 'deleted'):
            values = {key: item[key] for key in ('nonce', 'timelapse_id', 'digest', 'byte_count')}
            values.update(relative_name=storage.relative_name(item), temporary_name=None, phase='claimed',
                          reason=None, attempts=0, verified_at=None, next_attempt_at=None, updated_at=now())
            if prior:
                db.execute(copies.update().where(copies.c.nonce == item['nonce']).values(**values))
            else:
                db.execute(copies.insert().values(**values))
            return values


def ready(row):
    return not row['next_attempt_at'] or row['next_attempt_at'] <= now()


def admit(engine, root, row):
    def snapshot(db, *, lock=False):
        if not current(db, row):
            raise storage.ArchiveError('The recording is no longer available to copy.')
        return _publication_snapshot(db, db.get(Timelapse, row['timelapse_id']), lock=lock)
    try:
        return _admitted_file(engine, root, row['timelapse_id'], snapshot, row['nonce'])[0]
    except Exception:
        raise storage.ArchiveError('The original recording changed or could not be verified.') from None


def process(engine, root, archive, marker, row, enabled, stop):
    _, name = storage.names(row)
    deleting = row['phase'] == 'delete_pending'
    enabled = enabled and not row.get('cleanup_only')
    if stop.is_set():
        return
    with storage.year_folder(archive, row, create=enabled and not deleting) as fd:
        storage.remove_temp(fd, row)
        if deleting:
            if fd is not None:
                storage.verified(fd, name, row, stop, delete_from=(archive, marker))
            change(engine, row, 'deleted', temporary_name=None, verified_at=None)
            return
        if not enabled:
            change(engine, row, 'claimed', temporary_name=None)
            return
        source = admit(engine, root, row)
        try:
            if not storage.verified(fd, name, row, stop):
                temp = name + '.' + uuid.uuid4().hex + '.part'
                change(engine, row, 'copying', temporary_name=temp)
                storage.check_marker(archive, marker)
                storage.copy_video(source, fd, temp, stop, row['byte_count'])
                if not storage.verified(fd, temp, row, stop):
                    raise storage.ArchiveError('The temporary archive file is missing.')
                storage.check_marker(archive, marker)
                with Session(engine) as db:
                    allowed = current(db, row) and policy(db)[0]
                if not allowed:
                    storage.remove_temp(fd, row)
                    change(engine, row, 'deleted', temporary_name=None)
                    return
                storage.publish(fd, row, stop, archive, marker)
        finally:
            os.close(source)
        with Session(engine) as db:
            allowed = current(db, row)
        change(engine, row, 'verified' if allowed else 'delete_pending', attempts=0,
               verified_at=now() if allowed else None, temporary_name=None)


def run_once(engine, root, stop=None):
    stop = stop or threading.Event()
    if stop.is_set() or not os.getenv(storage.ENV):
        return False
    with Session(engine) as db:
        enabled, days, marker = policy(db)
        if not marker:
            return False
        row = plan(db, enabled, days)
        write_config_text(db, LAST_RUN, json.dumps({'time': now().isoformat() + 'Z'}))
        db.commit()
    if not row:
        return False
    try:
        with storage.folder(root, marker) as (archive, _):
            try:
                process(engine, root, archive, marker, row, enabled, stop)
            except Exception as error:
                if stop.is_set():
                    return False
                reason = 'Could not access the archive file. Check the mount and permissions.'
                if isinstance(error, storage.ArchiveError):
                    reason = str(error)
                elif isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
                    reason = 'The archive is full.'
                attempts = row['attempts'] + 1
                phase = 'delete_pending' if row['phase'] == 'delete_pending' else 'failed'
                change(engine, row, phase, attempts=attempts, reason=reason,
                       next_attempt_at=now() + timedelta(minutes=min(360, 2 ** min(9, attempts - 1))))
    except (OSError, RuntimeError, storage.ArchiveError):
        return False
    return True


def start_worker(engine, root):
    if not os.getenv(storage.ENV):
        return
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                busy = run_once(engine, root, stop)
            except Exception:
                log.warning('Timelapse archive pass failed')
                busy = False
            stop.wait(1 if busy else 60)

    threading.Thread(target=loop, daemon=True, name='timelapse-archive').start()
    return stop
