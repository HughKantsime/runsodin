"""One archive runner in the capture daemon. Never keep a transaction across archive I/O."""
from datetime import datetime, timedelta, timezone
import errno
from importlib import import_module
import json
import logging
import os
import threading
from time import monotonic
import uuid
from weakref import WeakKeyDictionary

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.controlled_history import media_visibility
from core.controlled_parts import file_visibility
from core.system_config_values import read_config_mapping, write_config_text
from . import timelapse_archive_storage as storage
from .models import Timelapse
from .timelapse_read_lease import _admitted_file, _publication_snapshot

journal = import_module('core.schema.migrations.102_timelapse_original')
copies = journal.copies
SETTING = 'timelapse_archive'
PAUSED = 'timelapse_archive_removal_paused'
LAST_RUN = 'timelapse_archive_last_run'
log = logging.getLogger('odin.timelapse_archive')


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def policy(db):
    saved = read_config_mapping(db, SETTING)
    return saved.get('enabled') is True, saved.get('days', 14), saved.get('marker')


_configuring = threading.Lock()


def configure(db, root, enabled, days, *, same_disk=False, remove_original=False):
    with _configuring:  # SQLite runs one web process; PostgreSQL also locks in the database below.
        _configure(db, root, enabled, days, same_disk, remove_original)


def _configure(db, root, enabled, days, same_disk, remove_original):
    db.rollback()
    saved = read_config_mapping(db, SETTING)
    marker = saved.get('marker')
    pending = saved.get('pending', False)
    if enabled and not (saved.get('enabled') and saved.get('remove_original') and not remove_original
                        and days == saved.get('days')):
        db.rollback()
        from .timelapse_archive_read import bounded

        def probe():
            with storage.folder(root, marker, pending=pending) as (fd, present):
                if not present or not saved.get('enabled'):  # A full archive in use still accepts a new age.
                    storage.probe(fd, root, first=not present, same_disk=same_disk)
                return present, os.fstat(fd)

        def install():
            with storage.folder(root, marker, pending=True) as (fd, exists):
                if not os.path.samestat(os.fstat(fd), checked):
                    raise storage.ArchiveError('The archive folder changed. Check the mount.')
                if not exists:
                    storage.write_marker(fd, marker)

        try:
            present, checked = bounded(probe)
            if not marker:
                # Enterprise runs several web processes. The first one to get here chooses the marker.
                if db.get_bind().dialect.name == 'postgresql':
                    db.execute(text('SELECT pg_advisory_xact_lock(1330071888, 206)'))
                marker = read_config_mapping(db, SETTING).get('marker')
                if not marker:
                    marker = uuid.uuid4().hex
                    write_config_text(db, SETTING, json.dumps(dict(
                        enabled=False, days=saved.get('days', 14), marker=marker, pending=True)))
                db.commit()
            if not present:
                bounded(install)
            pending = False
        except (OSError, RuntimeError):
            raise storage.ArchiveError('Cannot open the archive folder. Check its mount and permissions.') from None
    if read_config_mapping(db, PAUSED):
        from .timelapse_original import UNSUPPORTED
        write_config_text(db, PAUSED, '{}')
        db.execute(copies.update().where(copies.c.reason == UNSUPPORTED).values(reason=None))
    write_config_text(db, SETTING, json.dumps(dict(enabled=enabled, days=days, marker=marker, pending=pending, remove_original=remove_original)))


# No user or audience membership can exempt this background copy from controlled retention.
_jobs, _params = media_visibility(None, 'a.scheduled_job_id')
_files, _ = file_visibility(None, 'a.print_file_id')
_RECORDINGS = """
    SELECT t.id AS timelapse_id, t.ownership_operation_id AS nonce, p.name AS printer_name,
           t.created_at AS recorded, v.completed_at AS published, f.digest_sha256 AS digest, f.byte_count,
           (t.created_at IS NOT NULL AND v.completed_at IS NOT NULL AND f.digest_sha256 IS NOT NULL
            AND a.owner_state='known' AND a.capture_printer_shared IS FALSE
            AND a.education_submission_id IS NULL AND t.retirement_operation_id IS NULL
            AND NOT EXISTS (SELECT 1 FROM education_submissions s
                WHERE s.job_id=a.scheduled_job_id OR s.print_file_id=a.print_file_id)
            AND NOT EXISTS (SELECT 1 FROM timelapse_leftovers l
                WHERE (l.version_nonce=t.ownership_operation_id OR
                       (l.version_nonce IS NULL AND l.timelapse_id=t.id)) AND l.state='attention')
            AND t.ownership_operation_id NOT IN (SELECT source_nonce FROM timelapse_publications
                WHERE frame_namespace_id IS NULL AND kind IN ('trim','speed') AND state IN ('active','blocked'))
            AND """ + _jobs + " AND " + _files + """) AS allowed
    FROM timelapses t
    LEFT JOIN printers p ON p.id=t.printer_id
    LEFT JOIN timelapse_ownership_anchors a ON a.operation_id=t.ownership_operation_id
        AND a.timelapse_id=t.id AND a.printer_id=t.printer_id AND a.filename=t.filename
        AND a.scheduled_job_id=t.print_job_id
    LEFT JOIN timelapse_publications v ON v.result_nonce=t.ownership_operation_id
        AND v.result_tid=t.id AND v.destination_path=t.filename AND v.frame_namespace_id IS NULL AND v.kind<>'frame'
        AND v.state='complete' AND v.phase='complete'
    LEFT JOIN timelapse_publication_facts f ON f.operation_id=v.operation_id AND f.role='output'
        AND f.relative_path=v.private_name
    WHERE t.status='ready'
"""


def cutoff(db, days):
    stamp = now() - timedelta(days=days)
    return stamp.replace(tzinfo=timezone.utc) if db.get_bind().dialect.name == 'postgresql' else stamp


def recordings(db, row, *, check_setting=False):
    # Publication facts enforce a 64-character lowercase SHA-256 for every output.
    query = _RECORDINGS + ' AND t.id=:tid AND t.ownership_operation_id=:nonce'
    params = {**_params, 'tid': row['timelapse_id'], 'nonce': row['nonce']}
    if check_setting:
        enabled, days, _ = policy(db)
        if not enabled:
            return None
        query += ' AND v.completed_at<=:cutoff'
        params['cutoff'] = cutoff(db, days)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
    return db.execute(text(query + ' LIMIT 1'), params).mappings().first()


def current(db, row, *, check_setting=False):
    item = recordings(db, row, check_setting=check_setting)
    if not item or not item['allowed']:
        return False
    if any(item[key] != row[key] for key in ('digest', 'byte_count', 'timelapse_id')):
        raise storage.ArchiveError('The saved copy details do not match the recording.')
    return True


# A restored claim may already have a final file, even before re-verification.
_EMPTY = """c.phase IN ('claimed','failed') AND c.temporary_name IS NULL AND c.verified_at IS NULL"""


def match(snapshot, row):
    output = snapshot['output']
    if (snapshot['media'][0] != row['timelapse_id'] or snapshot['media'][4] != row['nonce']
            or output['digest_sha256'] != row['digest'] or output['byte_count'] != row['byte_count']):
        raise storage.ArchiveError('The saved copy details do not match the recording.')


def pending_check():
    # A restored receipt retains its timestamp (099). The restore scan can
    # also create a fresh claim, with a retry date if the first check failed.
    return ((copies.c.phase == 'claimed') & copies.c.reason.is_not(None)
            & ((copies.c.reason == journal.CHECKING) | copies.c.verified_at.is_not(None)
               | copies.c.next_attempt_at.is_not(None) | (copies.c.original != 'present')))


def location(db, snapshot, *, include_check=False):
    needed = copies.c.original != 'present'
    if include_check:
        needed |= pending_check()
    row = db.execute(select(copies).where(copies.c.nonce == snapshot['media'][4], needed)).mappings().first()
    if row:
        from .timelapse_retirement import _refuse
        try:
            match(snapshot, row)
        except storage.ArchiveError:
            _refuse('object_changed')
        if row['phase'] in ('deleted', 'delete_pending'):
            _refuse('writer_active')
        return dict(row)


def pause_removal(db):
    write_config_text(db, PAUSED, '{"paused":true}')


def can_remove(db, row):
    settings = read_config_mapping(db, SETTING)
    return (settings.get('enabled') is True and settings.get('remove_original') is True
            and not read_config_mapping(db, PAUSED) and current(db, row) and db.scalar(select(copies.c.nonce).where(
                copies.c.nonce == row['nonce'], copies.c.phase == 'verified',
                copies.c.verified_at <= now() - timedelta(days=1),
                copies.c.original_changed_at.is_(None) | (copies.c.original_changed_at <= now() - timedelta(days=30)))))


_ELIGIBLE = """active AND phase='verified' AND original='present' AND verified_at<=:day
    AND (original_changed_at IS NULL OR original_changed_at<=:month)"""


def unlisted(db, root):
    from .timelapse_archive_read import bounded
    marker = policy(db)[2]
    known = set()
    for name, temp in db.execute(select(copies.c.relative_name, copies.c.temporary_name).where(copies.c.phase != 'deleted')):
        known.add(name)
        if temp:
            known.add(name.partition('/')[0] + '/' + temp)
    db.rollback()
    return bounded(lambda: storage.unlisted(root, marker, known))


def status(db, root):
    saved = read_config_mapping(db, SETTING)
    enabled, days, marker = saved.get('enabled') is True, saved.get('days', 14), saved.get('marker')
    result = dict(enabled=enabled, days=days, folder='not_set', verified=0, bytes=0, waiting=0,
                  kept=0, checking=0, failed=0, reasons=[], delete_pending=0, removed=0, archive_only=0, freed_bytes=0,
                  remove_original=saved.get('remove_original') is True, eligible=0, eligible_bytes=0,
                  last_run=read_config_mapping(db, LAST_RUN).get('time'))
    if not os.getenv(storage.ENV) and not marker:
        return result
    pending = saved.get('pending', False)
    counts = """WITH recordings AS (""" + _RECORDINGS + """),
        queue AS (
            SELECT c.*, (r.allowed IS TRUE AND c.phase <> 'delete_pending') AS active,
                (c.digest=r.digest AND c.byte_count=r.byte_count) AS matching
            FROM timelapse_archive_copies c LEFT JOIN recordings r ON r.nonce=c.nonce
                AND r.timelapse_id=c.timelapse_id WHERE c.phase <> 'deleted'
        )
        SELECT
            (SELECT count(*) FROM recordings r WHERE allowed IS NOT TRUE AND NOT EXISTS
                (SELECT 1 FROM queue c WHERE c.nonce=r.nonce AND c.original<>'present')) AS kept,
            (SELECT count(*) FROM recordings r LEFT JOIN timelapse_archive_copies c ON c.nonce=r.nonce
                WHERE r.allowed AND r.published<=:cutoff AND
                (c.phase IS NULL OR c.phase IN ('deleted','claimed','copying'))) AS waiting,
            count(CASE WHEN active AND phase='verified' THEN 1 END) AS verified,
            coalesce(sum(CASE WHEN active AND phase='verified' THEN byte_count END),0) AS bytes,
            count(CASE WHEN original<>'present' AND phase<>'delete_pending' THEN 1 END) AS archive_only,
            count(CASE WHEN original='removed' AND phase<>'delete_pending' THEN 1 END) AS removed,
            coalesce(sum(CASE WHEN original='removed' AND phase<>'delete_pending' THEN byte_count END),0) AS freed_bytes,
            count(CASE WHEN matching AND """ + _ELIGIBLE + """ THEN 1 END) AS eligible,
            coalesce(sum(CASE WHEN matching AND """ + _ELIGIBLE + """ THEN byte_count END),0) AS eligible_bytes,
            count(CASE WHEN (phase='delete_pending' OR (NOT active AND original='present')) AND NOT (""" + _EMPTY + """) THEN 1 END) AS delete_pending,
            count(CASE WHEN reason=:checking THEN 1 END) AS checking,
            count(CASE WHEN reason<>:checking THEN 1 END) AS failed FROM queue c"""
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
    result.update(db.execute(text(counts), {**_params, 'checking': journal.CHECKING, 'cutoff': cutoff(db, days),
        'day': now() - timedelta(days=1), 'month': now() - timedelta(days=30)}).mappings().one())
    for key in ('bytes', 'freed_bytes', 'eligible_bytes'):
        result[key] = int(result[key])  # PostgreSQL sums a BIGINT as a decimal.
    if result['failed']:
        result['reasons'] = list(db.scalars(select(copies.c.reason).where(
            copies.c.phase != 'deleted', copies.c.reason != journal.CHECKING).distinct()))
    result['removal_paused'] = bool(read_config_mapping(db, PAUSED))
    if result['removal_paused']:
        from .timelapse_original import UNSUPPORTED
        result['reasons'] = [reason for reason in result['reasons'] if reason != UNSUPPORTED]
    db.rollback()
    if marker:
        result['folder'] = 'offline'
        if not os.getenv(storage.ENV):
            result['message'] = 'Reconnect the archive folder to play archived recordings.'
    if os.getenv(storage.ENV):
        try:
            from .timelapse_archive_read import bounded

            def check():
                with storage.folder(root, marker, pending=pending):
                    return 'ready'
            result['folder'] = bounded(check)
        except (OSError, RuntimeError, storage.ArchiveError) as error:
            result['folder'] = 'offline'
            result['message'] = str(error) if isinstance(error, storage.ArchiveError) else 'Check the mount and permissions.'
    return result


def badges(db, items):
    nonces = {item.ownership_operation_id: item.id for item in items if item.ownership_operation_id}
    if not nonces:
        return {}
    result = {}
    for row in db.execute(select(copies).where(copies.c.nonce.in_(list(nonces)),
            copies.c.phase.not_in(('delete_pending', 'deleted')))).mappings():
        if row['timelapse_id'] != nonces[row['nonce']]:
            continue
        only = row['original'] != 'present'
        stamp = row['original_changed_at'] if only and row['original_changed_at'] else row['verified_at']
        if only or (stamp and row['phase'] == 'verified'):
            result[row['nonce']] = dict(archived_at=stamp.isoformat() + 'Z' if stamp else None,
                                        original=row['original'], archive_version=row['nonce'])
            if row['original'] == 'restoring' and row['reason'] and row['reason'] != journal.CHECKING:
                result[row['nonce']]['archive_reason'] = row['reason']
    return result


def change(engine, row, phase, **values):
    values.update(phase=phase, updated_at=now())
    values.setdefault('next_attempt_at', None)
    values.setdefault('reason', None)
    with engine.begin() as connection:
        connection.execute(copies.update().where(copies.c.nonce == row['nonce']).values(**values))
    row.update(values)


_next_review = WeakKeyDictionary()


def review_receipts(db):
    """One runner per engine. Reconcile from open receipts, even while offline."""
    engine = db.get_bind()
    if monotonic() < _next_review.get(engine, 0):
        return
    if not db.scalar(select(copies.c.nonce).where(
            copies.c.phase.in_(('claimed', 'copying', 'failed', 'verified'))).limit(1)):
        return
    stale = """ NOT EXISTS (SELECT 1 FROM (""" + _RECORDINGS + """) r
        WHERE r.timelapse_id=c.timelapse_id AND r.nonce=c.nonce AND r.allowed)"""
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
    db.execute(text("""DELETE FROM timelapse_archive_copies AS c WHERE original='present'
        AND NOT (phase='claimed' AND reason IS NOT NULL) AND """ + _EMPTY + ' AND ' + stale), _params)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
    db.execute(text("""UPDATE timelapse_archive_copies AS c SET phase='delete_pending',
        attempts=0, next_attempt_at=NULL, reason=NULL, updated_at=:stamp
        WHERE original='present' AND NOT (phase='claimed' AND reason IS NOT NULL)
        AND phase IN ('claimed','copying','failed','verified') AND NOT (""" + _EMPTY + ') AND ' + stale),
        {**_params, 'stamp': now()})
    db.commit()
    _next_review[engine] = monotonic() + 60


def recovery_plan(db, due):
    checking = pending_check()
    row = db.execute(select(copies).where(due, checking | copies.c.original.in_(('removing', 'restoring')),
                     copies.c.phase.not_in(('deleted', 'delete_pending'))).limit(1)).mappings().first()
    if row:
        action = {'removing': 'remove', 'restoring': 'restore'}.get(row['original'], 'check')
        return dict(row, action=action)
    if db.scalar(select(copies.c.nonce).where(copies.c.original == 'removed', due,
                 copies.c.phase == 'verified').limit(1)):
        query = """SELECT c.* FROM timelapse_archive_copies c JOIN (""" + _RECORDINGS + """) r
            ON r.nonce=c.nonce AND r.timelapse_id=c.timelapse_id
            WHERE c.original='removed' AND c.phase='verified' AND r.allowed IS NOT TRUE
            AND (c.next_attempt_at IS NULL OR c.next_attempt_at<=:stamp) LIMIT 1"""
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
        row = db.execute(text(query), {**_params, 'stamp': now()}).mappings().first()
        if row:
            return dict(row, action='restore')
    # Only a database restore permits looking up a missing receipt by its deterministic name.
    cursor = read_config_mapping(db, journal.RESTORE)
    if 'after' in cursor:
        query = """SELECT r.* FROM (""" + _RECORDINGS + """) r
            LEFT JOIN timelapse_archive_copies c ON c.nonce=r.nonce
            WHERE c.nonce IS NULL AND r.nonce IS NOT NULL AND r.digest IS NOT NULL
              AND r.recorded IS NOT NULL AND r.timelapse_id>:after ORDER BY r.timelapse_id LIMIT 1"""
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
        item = db.execute(text(query), {**_params, **cursor}).mappings().first()
        write_config_text(db, journal.RESTORE, json.dumps({'after': item['timelapse_id']} if item else {}))
        if item:
            values = {key: item[key] for key in ('nonce', 'timelapse_id', 'digest', 'byte_count')}
            values.update(relative_name=storage.relative_name(item), temporary_name=None, phase='claimed',
                          original='present', attempts=0, reason=journal.CHECKING, verified_at=None)
            db.execute(copies.insert().values(**values))
            return dict(values, action='check')


def removal_plan(db):
    if read_config_mapping(db, SETTING).get('remove_original') is not True or read_config_mapping(db, PAUSED):
        return
    query = """SELECT * FROM (SELECT c.*, r.allowed AS active FROM timelapse_archive_copies c
        JOIN (""" + _RECORDINGS + """) r ON c.nonce=r.nonce AND c.timelapse_id=r.timelapse_id
        AND c.digest=r.digest AND c.byte_count=r.byte_count) q WHERE """ + _ELIGIBLE + """
        AND (next_attempt_at IS NULL OR next_attempt_at<=:stamp) ORDER BY verified_at LIMIT 1"""
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
    row = db.execute(text(query), {**_params, 'stamp': now(), 'day': now() - timedelta(days=1),
                                   'month': now() - timedelta(days=30)}).mappings().first()
    if row:
        return dict(row, action='remove')


def plan(db, enabled, days):
    due = (copies.c.next_attempt_at.is_(None) | (copies.c.next_attempt_at <= now()))
    row = db.execute(select(copies).where(copies.c.phase == 'delete_pending', due)
                     .order_by(copies.c.created_at).limit(1)).mappings().first()
    if row:
        return dict(row)
    recovery = recovery_plan(db, due)
    if recovery:
        return recovery
    params = {**_params, 'cutoff': cutoff(db, days), 'enabled': enabled, 'stamp': now()}
    retry = """SELECT c.*, NOT (:enabled AND r.published<=:cutoff) AS cleanup_only
        FROM timelapse_archive_copies c JOIN (""" + _RECORDINGS + """) r
        ON r.timelapse_id=c.timelapse_id AND r.nonce=c.nonce
        WHERE c.original='present' AND c.phase IN ('claimed','copying','failed') AND r.allowed
        AND (c.next_attempt_at IS NULL OR c.next_attempt_at<=:stamp)
        AND (c.temporary_name IS NOT NULL OR (:enabled AND r.published<=:cutoff))
        ORDER BY c.created_at LIMIT 1"""
    if enabled or db.scalar(select(copies.c.nonce).where(copies.c.temporary_name.is_not(None),
                            copies.c.phase.in_(('claimed','copying','failed')), due).limit(1)):
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
        row = db.execute(text(retry), params).mappings().first()
        if row:
            return dict(row)
    if not enabled:
        return
    oldest = """SELECT r.nonce, r.timelapse_id, r.digest, r.byte_count, r.recorded, r.printer_name, c.phase
        FROM (""" + _RECORDINGS + """) r
        LEFT JOIN timelapse_archive_copies c ON c.nonce=r.nonce
        WHERE (c.phase IS NULL OR c.phase='deleted') AND r.allowed AND r.published<=:cutoff
        ORDER BY r.published,r.timelapse_id LIMIT 1"""
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragments in this module; values are bound
    item = db.execute(text(oldest), params).mappings().first()
    if item:
        values = {key: item[key] for key in ('nonce', 'timelapse_id', 'digest', 'byte_count')}
        values.update(relative_name=storage.relative_name(item), temporary_name=None, phase='claimed',
                      reason=None, attempts=0, verified_at=None, next_attempt_at=None, updated_at=now())
        if item['phase']:
            db.execute(copies.update().where(copies.c.nonce == item['nonce']).values(**values))
        else:
            db.execute(copies.insert().values(**values))
        return values
    return removal_plan(db)


def admit(engine, root, row):
    def snapshot(db, *, lock=False):
        if not current(db, row):
            raise storage.ArchiveError('The recording is no longer available to copy.')
        return _publication_snapshot(db, db.get(Timelapse, row['timelapse_id']), lock=lock)
    try:
        return _admitted_file(engine, root, row['timelapse_id'], snapshot, row['nonce'])[0]
    except Exception:
        raise storage.ArchiveError('The original recording changed or could not be verified.') from None


def prove_primary(engine, root, row):
    # Policy can prohibit new copies. Check only the existing publication and its content.
    def primary(db, *, lock=False):
        snapshot = _publication_snapshot(db, db.get(Timelapse, row['timelapse_id']), lock=lock)
        match(snapshot, row)
        return snapshot
    source, _ = _admitted_file(engine, root, row['timelapse_id'], primary, row['nonce'])
    os.close(source)


def process(engine, root, archive, marker, row, enabled, stop):
    if row.get('action'):
        from .timelapse_original import MISSING, transition
        try:
            source, info = storage.open_copy(root, marker, row, stop)
        except storage.CopyChanged:
            if row['original'] not in ('removing', 'restoring') and row['phase'] != 'claimed':
                raise
            try:
                transition(engine, root, row, marker, None, None, action='check')
            except (ValueError, OSError, RuntimeError):
                raise storage.CopyChanged(MISSING) from None
            return
        try:
            if not stop.is_set():
                transition(engine, root, row, marker, source, info, action=row['action'])
        finally:
            os.close(source)
        return
    _, name = storage.names(row)
    deleting = row['phase'] == 'delete_pending'
    enabled = enabled and not row.get('cleanup_only')
    if stop.is_set():
        return
    with storage.year_folder(archive, row, create=enabled and not deleting) as fd:
        storage.remove_temp(fd, row, root, archive, marker)
        if deleting:
            with Session(engine) as db:
                media = db.get(Timelapse, row['timelapse_id'])
                live = media and media.ownership_operation_id == row['nonce']
            if live and row['original'] != 'present':
                raise storage.ArchiveError('Bring this recording back from the archive first.')
            if live and row.get('original_changed_at'):
                # Re-prove the primary after a restart between policy restoration and cleanup.
                prove_primary(engine, root, row)
            if fd is None or not storage.verified(fd, name, row, stop, delete_from=(root, archive, marker)):
                storage.recheck(root, archive, marker)
            change(engine, row, 'deleted', temporary_name=None, verified_at=None)
            return
        if not enabled:
            # A crash after publishing leaves a finished copy. Keep its record, or a later deletion would miss it.
            copied = fd is not None and storage.verified(fd, name, row, stop)
            change(engine, row, 'verified' if copied else 'claimed', temporary_name=None,
                   verified_at=now() if copied else None)
            return
        source = admit(engine, root, row)
        try:
            if not storage.verified(fd, name, row, stop):
                temp = name + '.' + uuid.uuid4().hex + '.part'
                change(engine, row, 'copying', temporary_name=temp)
                storage.recheck(root, archive, marker)

                def allowed():
                    with Session(engine) as db:
                        return current(db, row, check_setting=True)

                finished = storage.copy_video(source, fd, temp, stop, row['byte_count'], allowed)
                if finished and not storage.verified(fd, temp, row, stop):
                    raise storage.ArchiveError('The temporary archive file is missing.')
                if not finished or not allowed():
                    storage.remove_temp(fd, row, root, archive, marker)
                    change(engine, row, 'deleted', temporary_name=None)
                    return
                storage.publish(fd, row, stop, root, archive, marker)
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
        _, _, marker = policy(db)
        if not marker:
            return False
        review_receipts(db)
    opening = True
    try:
        with storage.folder(root, marker) as (archive, _):
            opening = False
            with Session(engine) as db:
                enabled, days, saved = policy(db)
                if saved != marker or stop.is_set():
                    return False
                row = plan(db, enabled, days)
                write_config_text(db, LAST_RUN, json.dumps({'time': now().isoformat() + 'Z'}))
                db.commit()
            if not row:
                return False
            try:
                process(engine, root, archive, marker, row, enabled, stop)
            except Exception as error:
                if stop.is_set():
                    return False
                reason = 'Could not access the archive file. Check the mount and permissions.'
                if row.get('action'):
                    reason = 'Could not verify the recording. Check the original and the archive folder.'
                if isinstance(error, storage.ArchiveError):
                    reason = str(error)
                elif isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
                    reason = ('There is not enough space in ODIN to bring this recording back.'
                              if row.get('action') else 'The archive is full.')
                attempts = row['attempts'] + 1
                phase = 'delete_pending' if row['phase'] == 'delete_pending' else 'failed'
                if row.get('action'):
                    # A concurrent restore or retirement owns its own state and retry policy.
                    with engine.begin() as db:
                        db.execute(copies.update().where(copies.c.nonce == row['nonce'],
                            copies.c.original == row['original'], copies.c.phase == row['phase']).values(
                            original='present' if row.get('retry_present') else row['original'],
                            reason=reason, attempts=attempts, updated_at=now(),
                            next_attempt_at=now() + timedelta(minutes=min(360, 2 ** min(9, attempts - 1)))))
                    return True
                change(engine, row, phase, attempts=attempts, reason=reason,
                       next_attempt_at=now() + timedelta(minutes=min(360, 2 ** min(9, attempts - 1))))
    except (OSError, RuntimeError, storage.ArchiveError):
        if not opening:
            return False
        from .timelapse_archive_read import OFFLINE
        try:
            with engine.begin() as db:
                db.execute(copies.update().where(
                    copies.c.original == 'restoring', copies.c.phase == 'verified',
                    copies.c.reason.is_(None)).values(reason=OFFLINE, updated_at=now()))
        except Exception:
            log.warning('Could not record that the timelapse archive is offline')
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
