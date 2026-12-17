"""In-place transitions. The archive is never deleted by a transition."""
from contextlib import ExitStack
import fcntl
import hashlib
import os
import shutil
import time

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.timelapse_manifest import _root, _facts
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_request_budget import VerificationBudget
from . import timelapse_archive as worker
from . import timelapse_archive_storage as storage
from .models import Timelapse
from .timelapse_action_authority import fence_authorization
from .timelapse_facts_recheck import open_output, commit_verified, _source_references, FILE_KEYS
from .timelapse_read_lease import _publication_snapshot, _snapshot

CHANGED = 'The original recording has changed. Check the files before trying again.'
NO_SPACE = 'There is not enough space in ODIN to bring this recording back.'
UNSUPPORTED = 'This disk cannot free the space of a file in place.'
LOST = 'The archive copy changed while the original was being removed.'
MISSING = 'The archive copy is missing or has changed.'
BLOCK_WAIT = 15
BUSY = 'This recording is in use. Try again shortly.'


def contents(fd, length):
    budget = VerificationBudget()
    budget.consume(length)
    digest = hashlib.sha256()
    zero = True
    position = 0
    while position < length:
        budget.check()
        chunk = os.pread(fd, min(1 << 20, length - position), position)
        if not chunk:
            raise storage.ArchiveError(CHANGED)
        if zero and chunk.count(0) != len(chunk):
            zero = False
        digest.update(chunk)
        position += len(chunk)
    return digest.hexdigest(), zero


def write_back(source, target, size):
    if shutil.disk_usage(target).free + os.fstat(target).st_blocks * 512 < size:
        raise storage.ArchiveError(NO_SPACE)
    position = 0
    while position < size:
        block = os.pread(source, min(1 << 20, size - position), position)
        if not block:
            raise storage.CopyChanged('The archive copy has changed.')
        written = os.pwrite(target, block, position)
        if written <= 0:
            raise storage.ArchiveError('Could not save the recording in ODIN.')
        position += written
    os.fsync(target)


def freed_blocks(fd, blocks, size, *, emptied):
    # A restarted hole can still have ZFS metadata. Cap that allowance
    # at 1/16 of the file so at least 93.75% of the recording is sparse.
    limit = max(16, size // (16 * 512)) if emptied else blocks - 1
    deadline = time.monotonic() + BLOCK_WAIT
    while os.fstat(fd).st_blocks > limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(.25, remaining))
    return True


def transition(engine, root, row, marker, source, archive_stat, *, action, evidence=None):
    """Keep the inode locked through commit. No archive I/O under the root-wide guard."""
    tid, nonce = row['timelapse_id'], row['nonce']
    size = row['byte_count']
    copies = worker.copies
    state = row['original']
    # A request queues a restore without admitting a write. Only the worker
    # stamps the transition after proving the undisturbed hole under flock.
    queued = state == 'restoring' and row.get('original_changed_at') is None
    resuming = state == 'removing' or (state == 'restoring' and not queued)
    recovering = action == 'check'
    release = action == 'remove'

    def snapshot(db, lock=False):
        fence_authorization(db, preparation=lock)
        if evidence:
            snap = _snapshot(db, evidence, tid, lock=lock)
        else:
            media = db.get(Timelapse, tid)
            if not media:
                raise storage.ArchiveError(CHANGED)
            snap = _publication_snapshot(db, media, lock=lock)
        if snap['media'][4] != nonce or worker.policy(db)[2] != marker:
            raise storage.ArchiveError(CHANGED)
        worker.match(snap, row)
        live = db.execute(copies.select().where(copies.c.nonce == nonce)).mappings().one_or_none()
        if not live or any(live[key] != row[key] for key in (
                'timelapse_id', 'digest', 'byte_count', 'relative_name', 'phase', 'original')):
            raise storage.ArchiveError(BUSY)
        return snap, _source_references(db, snap, lock=lock)

    def stage(db, target, **values):
        changed = db.execute(copies.update().where(
            copies.c.nonce == nonce, copies.c.timelapse_id == tid, copies.c.digest == row['digest'],
            copies.c.byte_count == size, copies.c.relative_name == row['relative_name'],
            copies.c.phase == row['phase'], copies.c.original == row['original'],
        ).values(original=target, updated_at=worker.now(), next_attempt_at=None, **values))
        if changed.rowcount != 1:
            raise storage.ArchiveError(BUSY)

    def save(db, target, **values):
        stage(db, target, **values)
        db.commit()
        row.update(original=target, **values)

    with ExitStack() as stack:
        with acquire_media_guard(root, tid) as guard:
            root_fd, identity = stack.enter_context(_root(root))
            with Session(engine) as db:
                before, references = snapshot(db)
            try:
                fd, value, check = open_output(stack, root_fd, identity, guard, before,
                                               writable=not recovering,
                                               # A restore is settled by content, or by the hole's ctime, below.
                                               interrupted=resuming or action == 'restore')
            except FileNotFoundError:
                raise storage.ArchiveError('The original recording is missing. The archive copy was kept.') from None
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise storage.ArchiveError(BUSY) from None
        if value.link_count != 1 or value.byte_count > size:
            raise storage.ArchiveError(CHANGED)
        digest, zero = contents(fd, value.byte_count)
        intact = digest == row['digest'] and value.byte_count == size
        if source is None and not intact:
            raise storage.CopyChanged(MISSING)
        # Only a stamped, interrupted restore may contain a partial write.
        if not (intact or zero) and not (state == 'restoring' and resuming and not recovering):
            raise storage.ArchiveError(CHANGED)
        already_back = action == 'restore' and intact
        if not (resuming or recovering or already_back):
            if value.ctime_ns != before['op']['published_ctime_ns'] or (release and not intact):
                raise storage.ArchiveError(CHANGED)
        blocks = os.fstat(fd).st_blocks
        output = before['output']
        path = before['media'][3]

        def revalidate(db):
            if snapshot(db, True) != (before, references):
                raise storage.ArchiveError(CHANGED)

        # Only unwind a saved removal intent while the exact published file
        # is still intact. A resumed hole must stay journaled as removing.
        if release and intact and not recovering and value.ctime_ns == before['op']['published_ctime_ns']:
            row['retry_present'] = True
        with acquire_media_guard(root, tid) as guard:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise storage.ArchiveError(BUSY) from None
            check(value, guard)
            if not recovering and not resuming and not already_back:
                with Session(engine) as db:
                    revalidate(db)
                    if release and not worker.can_remove(db, row):
                        return
                    if release:
                        save(db, 'removing', reason=None)
                    else:
                        save(db, 'restoring', reason=None, original_changed_at=worker.now())

        def check_archive():
            with storage.folder(root, marker) as (archive, _):
                storage.check_copy(root, archive, marker, row, archive_stat)

        def pinned():
            current = _facts(path, os.fstat(fd))
            if (any(getattr(current, k) != getattr(value, k) for k in FILE_KEYS[:-2])
                    or current.kind != value.kind or current.byte_count > size):
                raise storage.ArchiveError(CHANGED)
            return current

        def sync():
            os.utime(fd, ns=(os.fstat(fd).st_atime_ns, output['mtime_ns']))
            os.fsync(fd)

        def finish(target, *, copy_verified=True, reason=None):
            actual = pinned()
            if actual.byte_count != size or actual.mtime_ns != output['mtime_ns']:
                raise storage.ArchiveError(CHANGED)
            digest, zero = contents(fd, size)
            if not (zero if target == 'removed' else digest == row['digest']):
                raise storage.ArchiveError(CHANGED)
            if copy_verified:
                check_archive()
            with acquire_media_guard(root, tid) as guard, Session(engine) as db:
                check(actual, guard)
                revalidate(db)
                phase = 'verified'
                values = {}
                if not copy_verified:
                    phase = 'failed' if reason else 'claimed'
                    values['verified_at'] = None
                elif target == 'present' and not worker.current(db, row):
                    phase = 'delete_pending'
                if recovering and copy_verified:
                    values['verified_at'] = worker.now()
                stage(db, target, phase=phase, reason=reason, attempts=0,
                      original_changed_at=worker.now(), **values)
                commit_verified(db, before, references, actual, lambda v: check(v, guard), original=target)

        def recover(reason):
            """Put the verified bytes behind the open descriptor back into the original."""
            nonlocal before, references

            def prove_source():
                if not storage.readable(source, size, row['digest']):
                    raise storage.ArchiveError(LOST)

            prove_source()
            try:
                # A failed commit reply can mean that both the receipt and
                # publication have already advanced. Re-open only that exact
                # transition before recording the compensating write.
                with Session(engine) as db:
                    recorded = db.scalar(select(copies.c.original).where(
                        copies.c.nonce == nonce))
                if recorded == 'removed':
                    row['original'] = recorded
                    with Session(engine) as db:
                        committed, dependents = snapshot(db)
                    if (committed['op']['published_ctime_ns'] != pinned().ctime_ns
                            or any(committed[k] != before[k] for k in ('media', 'life', 'version', 'facts'))):
                        raise storage.ArchiveError(CHANGED)
                    before, references = committed, dependents
                with Session(engine) as db:
                    if reason == UNSUPPORTED:
                        worker.pause_removal(db)
                    save(db, 'restoring', reason=reason, original_changed_at=worker.now())
            except Exception:
                # The database may itself be unavailable. Never discard the
                # verified bytes just because the rollback intent cannot commit.
                worker.log.warning('Could not record recovery of a timelapse original')
            delay = 1
            while True:
                pinned()
                try:
                    write_back(source, fd, size)
                    sync()
                    break
                except (storage.ArchiveError, OSError):
                    # With a verified name the journal can retry on the next
                    # pass. Without it, closing this descriptor could lose the
                    # last copy. Retain only the per-file lock between attempts.
                    # This worker is a daemon. Shutdown does not wait for space.
                    try:
                        check_archive()
                    except (OSError, ValueError, RuntimeError):
                        time.sleep(delay)
                        delay = min(30, delay * 2)
                        prove_source()
                        continue
                    raise
            finish('present', copy_verified=reason == UNSUPPORTED, reason=reason)

        if recovering:
            reason = MISSING if source is None and row['phase'] == 'verified' else None
            finish('present' if intact else 'removed', copy_verified=source is not None, reason=reason)
            return

        if not release:
            if already_back:
                if value.mtime_ns != output['mtime_ns']:
                    sync()  # Stopped after the last byte, before the original time was set.
                finish('present')
                return
            try:
                check_archive()
                with acquire_media_guard(root, tid) as guard, Session(engine) as db:
                    revalidate(db)
                    check(value, guard)
                write_back(source, fd, size)
                sync()
                finish('present', reason=UNSUPPORTED if row.get('reason') == UNSUPPORTED else None)
            except Exception:
                # The journal can retry while the copy still has its name. Without it,
                # closing this descriptor could lose the last verified bytes.
                try:
                    check_archive()
                except (OSError, ValueError, RuntimeError) as error:
                    if storage.readable(source, size, row['digest']):
                        recover(str(error) if isinstance(error, storage.ArchiveError) else LOST)
                    else:
                        raise
                else:
                    raise
            return

        # Network checks may block, so repeat immediately before taking the guard.
        touched = False
        try:
            check_archive()
            check_archive()
            with acquire_media_guard(root, tid) as guard:
                with Session(engine) as db:
                    revalidate(db)
                    if intact and not worker.can_remove(db, row):
                        save(db, 'present', reason=None)
                        return
                check(value, guard)
                touched = True
                try:
                    os.ftruncate(fd, 0)
                except OSError:
                    # A failed call may still have emptied the file.
                    touched = pinned() != value
                    raise
                os.ftruncate(fd, size)
                sync()
                check(pinned(), guard)
            if not freed_blocks(fd, blocks, size, emptied=not intact):
                raise storage.ArchiveError(UNSUPPORTED)
            finish('removed')
        except Exception as error:
            if touched:
                row.pop('retry_present', None)
            # A process crash leaves the intent. A live failure must recover from
            # the descriptor even if the mount or the last directory entry is gone.
            reason = str(error) if isinstance(error, storage.ArchiveError) else (
                'Could not finish removing the original. Check the archive folder.')
            if not touched:
                if intact:
                    if not isinstance(error, storage.CopyChanged):
                        raise
                    row.pop('retry_present', None)
                    finish('present', copy_verified=False, reason=reason)
                    return
                # A restarted release already holds an emptied original.
                try:
                    check_archive()
                except (OSError, ValueError, RuntimeError):
                    pass
                else:
                    raise

            recover(reason)


def bring_back(engine, root, tid, evidence, nonce):
    from .timelapse_archive_read import bounded, OFFLINE
    if evidence.purpose != 'edit':
        raise HTTPException(403, 'Editing permission required.')
    with Session(engine) as db:
        fence_authorization(db)
        before = _snapshot(db, evidence, tid)
        if before['media'][4] != nonce:
            raise HTTPException(412, 'Recording version changed')
        row = worker.location(db, before)
        if not row or row['original'] != 'removed' or row['phase'] != 'verified':
            raise HTTPException(409, 'This recording is not ready to bring back.')
        marker = worker.policy(db)[2]

    def preflight():
        storage.inspect_copy(root, marker, row)
        if shutil.disk_usage(root).free < row['byte_count']:
            raise HTTPException(409, NO_SPACE)

    try:
        bounded(preflight)
    except storage.CopyChanged:
        raise HTTPException(503, MISSING) from None
    except (storage.ArchiveError, OSError, RuntimeError):
        raise HTTPException(503, OFFLINE) from None
    with Session(engine) as db:
        fence_authorization(db, preparation=True)
        after = _snapshot(db, evidence, tid, lock=True)
        if after != before or worker.location(db, after) != row or worker.policy(db)[2] != marker:
            raise HTTPException(409, 'The recording changed. Try again.')
        copies = worker.copies
        changed = db.execute(copies.update().where(
            copies.c.nonce == nonce, copies.c.timelapse_id == tid, copies.c.digest == row['digest'],
            copies.c.byte_count == row['byte_count'], copies.c.relative_name == row['relative_name'],
            copies.c.phase == 'verified', copies.c.original == 'removed',
        ).values(original='restoring', original_changed_at=None, updated_at=worker.now(), attempts=0, next_attempt_at=None, reason=None))
        if changed.rowcount != 1:
            raise HTTPException(409, BUSY)
        log_audit(db, 'timelapse.archive_restoring', 'timelapse', tid,
                  {'version': nonce, 'actor_id': evidence.user_id, 'auth_kind': evidence.kind})
        db.commit()
    return {'original': 'restoring'}
