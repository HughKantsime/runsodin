"""Recover interrupted publications one at a time under the media lock."""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import logging
import os
import re
import stat
import time
import uuid

from sqlalchemy import select, text

from core.audit import log_audit
from core.timelapse_frame_retirement import operation
from core.timelapse_manifest import _root, _names, _parent, _parts, MAX_OBJECTS, ManifestUnavailable, root_relative_facts
from core.timelapse_media_lock import (
    acquire_media_guard, acquire_work_guard, MediaGuardBusy, MediaGuardTimeout, MediaGuardUnavailable,
)
from core.timelapse_media_worker import file_facts
from core.timelapse_ownership_schema import anchors
from core.timelapse_publication_recovery import leftovers, publications
from core.timelapse_publication_schema import facts, namespaces
from core.timelapse_publication_validation import STABLE, FILE
from .timelapse_frame_publication import _directory, _file, _same

log = logging.getLogger('odin.timelapse')
LOCK_WAIT_SECONDS = 3
WARN_AFTER_SKIPS = 3
_skipped_sweeps = 0
_skipped_work_sweeps = 0


def leftover(path, size, reason):
    return dict(relative_path=path, byte_count=size, reason=reason)


def record(db, state, items, tid=None, nonce=None, actor=None):
    # SQLite's CURRENT_TIMESTAMP rounds to seconds. Retention must distinguish
    # a subsequent change from the one that prompted this attention record.
    stamp = datetime.now(timezone.utc)
    for item in items:
        db.execute(leftovers.insert().values(id=uuid.uuid4().hex, state=state, timelapse_id=tid,
                    version_nonce=nonce, actor_id=actor, created_at=stamp, **item))


def attention_changed(root, rows):
    """A scheduling hint only. Retirement always rechecks the full proofs."""
    try:
        with _root(root) as (fd, identity):
            for row in rows:
                # A sealed child excluded with an unverified folder has no
                # independent observation. Only check the folder itself.
                if row['reason'] == 'unverified' and row['byte_count'] is None:
                    continue
                try:
                    with _parent(fd, _parts(row['relative_path']), identity, {}) as (parent, name):
                        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    if row['reason'] != 'missing':
                        return True
                    continue
                stamp = row['created_at']
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                if (row['reason'] == 'missing' or info.st_size != row['byte_count']
                        or info.st_ctime_ns > int(stamp.timestamp() * 1_000_000_000)):
                    return True
    except (OSError, ManifestUnavailable):
        return False
    return False


def _orphans(db, fd):
    known = set(db.execute(select(namespaces.c.relative_path)).scalars())
    known.update(db.execute(select(leftovers.c.relative_path).where(leftovers.c.state == 'orphan')).scalars())
    with os.scandir(fd) as entries:
        for entry in entries:
            name = entry.name
            if name in known or not re.fullmatch('frames_[0-9a-f]{32}', name):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                # A rolled-back mkdir has no owner. Never adopt it or infer one
                # from a nearby recording, even if the folder is empty.
                record(db, 'orphan', [leftover(name, info.st_size, 'unbound_folder')])


def _unlink_verified(directory, name, expected, check, *, pending_rename=False):
    # Rename may change ctime before its publication receipt is committed.
    # In that gap only, prove ownership from the other stored fields and
    # digest. Always check for changes during verification, including ctime.
    fields = tuple(k for k in FILE if k != 'ctime_ns') if pending_rename else FILE
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    before = _file(info, expected['digest_sha256'])
    _same(before, expected, fields)
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        actual = file_facts(source, time.monotonic() + 60)
        _same(actual, expected, fields + ('digest_sha256',))
        _same(actual, before, FILE)
        check()
        _same(_file(os.fstat(source), actual['digest_sha256']), before, FILE)
        _same(_file(os.stat(name, dir_fd=directory, follow_symlinks=False), actual['digest_sha256']), before, FILE)
        os.unlink(name, dir_fd=directory)
        os.fsync(directory)
    finally:
        os.close(source)


def _frame_destination(fd, identity, guard, row, saved):
    path = row['destination_path']
    folder, name = path.split('/')
    child = None
    size = None
    try:
        device = saved['root']['device']
        parent = root_relative_facts(saved['output_parent'], device, identity.device)
        _same(_directory(os.fstat(fd)), root_relative_facts(saved['root'], device, identity.device), STABLE)
        child = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)

        def check():
            guard.assert_root_identity(identity)
            _same(_directory(os.fstat(child)), parent, STABLE)
            _same(_directory(os.stat(folder, dir_fd=fd, follow_symlinks=False)), parent, STABLE)

        check()
        info = os.stat(name, dir_fd=child, follow_symlinks=False)
        size = info.st_size
        if 'private_creation' not in saved or 'output' not in saved:
            return [leftover(path, size, 'unconfirmed_output')]
        expected = root_relative_facts(saved['output'], device, identity.device)
        stamp = row['published_ctime_ns']
        if stamp is None:
            if row['phase'] != 'publish_pending':
                return [leftover(path, size, 'unconfirmed_output')]
        else:
            expected['ctime_ns'] = stamp
        _unlink_verified(child, name, expected, check, pending_rename=stamp is None)
        return []
    except FileNotFoundError:
        return []
    except (OSError, ValueError, ManifestUnavailable):
        return [leftover(path, size, 'object_changed')]
    finally:
        if child is not None:
            os.close(child)


def _private(fd, identity, guard, row, saved):
    folder, name = row['private_directory'], row['private_name']
    try:
        info = os.stat(folder, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return []
    unknown = [leftover(folder, info.st_size, 'unverified_folder')]
    if 'private_root' not in saved:
        return unknown
    device = saved['root']['device']

    def live(fact):
        return root_relative_facts(fact, device, identity.device)

    child = None
    try:
        _same(_directory(os.fstat(fd)), live(saved['root']), STABLE)
        directory = live(saved['private_root'])
        _same(_directory(info), directory, STABLE)
        child = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)

        def check():
            guard.assert_root_identity(identity)
            _same(_directory(os.fstat(child)), directory, STABLE)
            _same(_directory(os.stat(folder, dir_fd=fd, follow_symlinks=False)), directory, STABLE)

        check()
        entries = _names(child, MAX_OBJECTS)
        if name in entries:
            output = os.stat(name, dir_fd=child, follow_symlinks=False)
            unknown = [leftover(folder + '/' + name, output.st_size, 'object_changed')]
            creation = saved.get('private_creation')
            if creation is None or ('output' not in saved and row['phase'] not in ('private_created', 'worker_admitted')):
                return unknown
            _unlink_verified(child, name, live(saved.get('output', creation)), check)
        check()
        unknown = [leftover(folder, info.st_size, 'unverified_folder')]
        os.rmdir(folder, dir_fd=fd)
        os.fsync(fd)
        return []
    except (OSError, ValueError, ManifestUnavailable):
        return unknown
    finally:
        if child is not None:
            os.close(child)


def _abandon(db, guard, fd, identity, identifier):
    row = db.execute(select(publications).where(publications.c.operation_id == identifier)
                     .with_for_update()).mappings().one()
    if row['state'] not in ('active', 'blocked'):
        return
    if row['kind'] in ('frame', 'encode') and db.execute(select(namespaces.c.namespace_id).where(
            namespaces.c.lifetime_nonce == row['source_lifetime'], namespaces.c.phase == 'retiring')).first():
        return
    saved = {f['role']: f for f in db.execute(select(facts).where(
        facts.c.operation_id == identifier).with_for_update()).mappings()}
    if ((row['phase'] != 'admitted' and 'private_creation' not in saved)
            or (row['phase'] in ('output_ready', 'publish_pending', 'published') and 'output' not in saved)):
        # The older operation proof requires both file facts. Use the 092
        # retained proof for this damaged journal, without granting an unlink.
        from core.schema.timelapse_publication_bootstrap_validation import validate_retained
        validate_retained(db.connection())
    else:
        operation(db, row)
    stamp = datetime.now(timezone.utc)
    changed = db.execute(publications.update().where(publications.c.operation_id == identifier,
        publications.c.state == row['state'], publications.c.revision == row['revision']).values(
        state='abandoned', abandoned_at=stamp, abandoned_reason=row['reason_code'] or 'interrupted',
        revision=row['revision'] + 1))
    if changed.rowcount != 1:
        return
    kind = row['kind']
    tid = row['result_tid']
    nonce = row['result_nonce'] if kind == 'speed' else row['source_nonce']
    remaining = _private(fd, identity, guard, row, saved)
    if kind == 'frame' and row['phase'] in ('publish_pending', 'published'):
        remaining.extend(_frame_destination(fd, identity, guard, row, saved))
    if (kind != 'frame' and row['phase'] in ('publish_pending', 'published')
            and row['destination_path'] == kind + '_' + identifier + '.mp4'):
        try:
            size = os.stat(row['destination_path'], dir_fd=fd, follow_symlinks=False).st_size
        except FileNotFoundError:
            pass
        else:
            remaining.append(leftover(row['destination_path'], size, 'unconfirmed_output'))
    record(db, 'abandoned', remaining, tid, nonce)
    # A subsequent published frame proves capture already resumed across
    # this gap. Retire the failed attempt without ending the healthy capture.
    resumed = kind == 'frame' and db.execute(select(publications.c.operation_id).where(
        publications.c.source_nonce == nonce, publications.c.kind == 'frame',
        publications.c.frame_number > row['frame_number'], publications.c.state == 'complete'
    ).limit(1)).first() is not None
    # While the print runs, capture goes on with the next frame number.
    running = kind == 'frame' and not resumed and db.execute(text(
        "SELECT 1 FROM jobs j JOIN timelapses t ON t.print_job_id=j.id AND t.printer_id=j.printer_id "
        "WHERE t.id=:id AND j.status IN ('printing','paused')"), {'id': tid}).first() is not None
    if kind != 'trim' and not resumed and not running:
        db.execute(text("UPDATE timelapses SET status='failed',completed_at=:stamp, "
                        "duration_seconds=NULL,file_size_mb=NULL WHERE id=:id AND ownership_operation_id=:nonce "
                        "AND status=:status AND retirement_operation_id IS NULL"),
                   dict(stamp=stamp, id=tid, nonce=nonce, status='capturing' if kind == 'frame' else 'encoding'))
    log_audit(db, 'timelapse_publication_abandoned', 'timelapse', tid,
              {'operation_id': identifier, 'kind': kind, 'leftovers': remaining})
    guard.assert_root_identity(identity)
    db.commit()
    if kind == 'encode':
        from .timelapse_refusals import warn_refusal
        warn_refusal(tid, row['reason_code'] or 'phase_uncertain')


def _recover_one(sessions, root, identifier):
    # The sweep's list is only a hint. Another writer may have finished this
    # operation since the previous release, even in a different process.
    with _root(root) as (fd, identity), ExitStack() as work_locks, ExitStack() as locks:
        def acquire():
            guard = locks.enter_context(acquire_media_guard(root, 1, wait_seconds=LOCK_WAIT_SECONDS))
            guard.assert_root_identity(identity)
            return guard

        guard = acquire()
        with sessions() as db:
            p = publications.c
            row = db.execute(select(p.kind, p.state, p.phase, p.source_nonce,
                p.source_timelapse_id, p.source_printer_id, anchors.c.scheduled_job_id)
                .outerjoin(anchors, anchors.c.operation_id == p.source_nonce)
                .where(p.operation_id == identifier, p.state.in_(('active', 'blocked')))).first()
        if row is None:
            return
        if row.kind in ('encode', 'trim', 'speed'):
            # Never wait for work under the folder lock. A surviving worker
            # owns this operation even if the original parent is gone.
            work = work_locks.enter_context(acquire_work_guard(root, row.source_timelapse_id))
            work.assert_root_identity(identity)
        if (row.kind == 'encode' and row.state == 'active'
                and row.phase in ('output_ready', 'publish_pending', 'published')):
            from .timelapse_encode import EncodeJournal
            journal = EncodeJournal(sessions=sessions, root_fd=fd, root_identity=identity, guard=guard, work_guard=work,
                                    nonce=row.source_nonce, timelapse_id=row.source_timelapse_id,
                                    printer_id=row.source_printer_id, job_id=row.scheduled_job_id)

            @contextmanager
            def pause():
                nonlocal guard
                guard.assert_root_identity(identity)
                work.assert_root_identity(identity)
                locks.close()
                try:
                    yield
                finally:
                    guard = journal.guard = acquire()
                    work.assert_root_identity(identity)

            try:
                journal.resume(identifier, recovery_pause=pause)
                return  # Completed or superseded during verification.
            except MediaGuardUnavailable:
                raise
            except Exception:
                journal.log_timeout(None)
                # Abandonment reloads the current phase and checks ownership afresh.
                guard.assert_root_identity(identity)
        with sessions() as db:
            _abandon(db, guard, fd, identity, identifier)


def recover_publications(sessions, root):
    skipped_work = False
    try:
        with acquire_media_guard(root, 1, wait_seconds=LOCK_WAIT_SECONDS) as guard, _root(root) as (fd, identity):
            guard.assert_root_identity(identity)
            with sessions() as db:
                pending = db.scalars(select(publications.c.operation_id).where(
                    publications.c.state.in_(('active', 'blocked')))).all()
                _orphans(db, fd)
                guard.assert_owned()
                db.commit()
        for identifier in pending:
            try:
                _recover_one(sessions, root, identifier)
            except MediaGuardTimeout:
                raise
            except MediaGuardBusy:
                skipped_work = True
            except MediaGuardUnavailable:
                raise
            except Exception:
                log.warning('Could not recover interrupted timelapse operation %s', identifier)
    except MediaGuardTimeout:
        return _skipped(False, skipped_work)
    except MediaGuardUnavailable:
        return False
    except Exception:
        log.warning('Could not check for interrupted timelapse recordings')
        return False
    # A busy work lock still allows the finalizer to try nonblocking admission.
    return _skipped(True, skipped_work)


def _skipped(swept, skipped_work):
    global _skipped_sweeps, _skipped_work_sweeps
    _skipped_sweeps = 0 if swept else _skipped_sweeps + 1
    if _skipped_sweeps == WARN_AFTER_SKIPS:
        log.warning('Timelapse recovery skipped %s checks in a row because the media lock was busy',
                    _skipped_sweeps)
    if skipped_work:
        _skipped_work_sweeps += 1
        if _skipped_work_sweeps == WARN_AFTER_SKIPS:
            log.warning('Timelapse recovery left operations alone for %s checks in a row because a recording '
                        'was still being finished or edited', _skipped_work_sweeps)
    elif swept:
        _skipped_work_sweeps = 0
    return swept


def fail_damaged_capture(journal, root):
    """Only a terminal, reauthorized capture can fail for damaged published frames."""
    from .models import Timelapse
    from .timelapse_lifetime_prepare import _inventory, _links, _capture
    from .timelapse_snapshot_graph import fence_graph_scope
    with journal.sessions() as db:
        scope = fence_graph_scope(db, journal.guard, journal.root_identity, preparation=True)
        _, owner = journal._authority(db)
        media = db.get(Timelapse, journal.tid)
        inv = _inventory(db, media, dict(owner), root_fd=journal.root_fd, graph_scope=scope)
    links, expected = _links(inv)
    issues = {}
    _capture(root, journal.root_identity, inv, links, expected, journal.deadline, issues)
    if not issues:
        return
    with journal.sessions() as db:
        row, _ = journal._authority(db)
        media = db.get(Timelapse, journal.tid)
        media.status = 'failed'
        media.completed_at = datetime.now(timezone.utc)
        record(db, 'attention', (item for item in issues.values() if item['reason'] != 'contains_unverified'),
               journal.tid, journal.nonce)
        log_audit(db, 'timelapse_encode_failed', 'timelapse', journal.tid,
                  {'reason': 'frame_mismatch', 'ownership_nonce': journal.nonce, 'frame_count': row['frame_count']})
        journal.guard.assert_root_identity(journal.root_identity)
        db.commit()
