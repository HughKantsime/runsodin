"""In-place transitions. The archive is never deleted by a transition."""
from contextlib import ExitStack
import fcntl
import hashlib
import os
import shutil

from fastapi import HTTPException
from sqlalchemy.orm import Session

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


def transition(engine, root, row, marker, source, archive_stat, *, action, evidence=None):
    """Keep the inode locked through commit. No archive I/O under the root-wide guard."""
    tid, nonce = row['timelapse_id'], row['nonce']
    size = row['byte_count']
    copies = worker.copies
    state = row['original']
    resuming = state in ('removing', 'restoring')
    recovering = action == 'check'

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
                                               writable=not recovering, interrupted=resuming)
            except FileNotFoundError:
                raise storage.ArchiveError('The original recording is missing. The archive copy was kept.') from None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise storage.ArchiveError(BUSY) from None
            if value.link_count != 1 or value.byte_count > size:
                raise storage.ArchiveError(CHANGED)
            digest, zero = contents(fd, value.byte_count)
            intact = digest == row['digest']
            if not resuming and not recovering and value.ctime_ns != before['op']['published_ctime_ns']:
                raise storage.ArchiveError(CHANGED)
            if state != 'restoring' and not (intact or zero):
                raise storage.ArchiveError(CHANGED)
            if not resuming and not recovering:
                if not (intact if state == 'present' else zero):
                    raise storage.ArchiveError(CHANGED)
            check(value)
            blocks = os.fstat(fd).st_blocks
            release = action == 'remove'
            if not recovering and not resuming:
                with Session(engine) as db:
                    if snapshot(db, True) != (before, references):
                        raise storage.ArchiveError(CHANGED)
                    if release and not worker.can_remove(db, row):
                        return
                    save(db, 'removing' if release else 'restoring', reason=None)
        # Pin the exact verified name again after the intent, including its year directory.
        def check_archive():
            with storage.folder(root, marker) as (archive, _):
                storage.check_copy(root, archive, marker, row, archive_stat)

        check_archive()
        reason = UNSUPPORTED if row.get('reason') == UNSUPPORTED else None
        output = before['output']
        path = before['media'][3]

        def verify(guard):
            guard.assert_root_identity(identity)
            current = _facts(path, os.fstat(fd))
            if (any(getattr(current, k) != getattr(value, k) for k in FILE_KEYS[:-2])
                    or current.byte_count != size or current.mtime_ns != output['mtime_ns']):
                raise storage.ArchiveError(CHANGED)
            return current

        if recovering:
            target = 'present' if intact else 'removed'
        elif release:
            with acquire_media_guard(root, tid) as guard:
                guard.assert_root_identity(identity)
                with Session(engine) as db:
                    if snapshot(db, True) != (before, references):
                        raise storage.ArchiveError(CHANGED)
                    if intact and not worker.can_remove(db, row):
                        save(db, 'present', reason=None)
                        return
                check(value, guard)
                os.ftruncate(fd, 0)
                os.ftruncate(fd, size)
                os.utime(fd, ns=(os.fstat(fd).st_atime_ns, output['mtime_ns']))
                os.fsync(fd)
                value = verify(guard)
                check(value, guard)
                target = 'removed'
                if os.fstat(fd).st_blocks >= blocks and (intact or blocks):
                    reason = UNSUPPORTED
                    with Session(engine) as db:
                        save(db, 'restoring', reason=reason)
                    target = 'present'
        else:
            target = 'present'
        if target == 'present' and not recovering:
            with acquire_media_guard(root, tid) as guard, Session(engine) as db:
                if snapshot(db, True) != (before, references):
                    raise storage.ArchiveError(CHANGED)
                check(value, guard)
            write_back(source, fd, size)
            if contents(fd, size)[0] != row['digest']:
                raise storage.ArchiveError('The restored recording could not be verified.')
            os.utime(fd, ns=(os.fstat(fd).st_atime_ns, output['mtime_ns']))
            os.fsync(fd)
        check_archive()
        with acquire_media_guard(root, tid) as guard:
            actual = verify(guard)
            check(actual, guard)
            digest, zero = contents(fd, size)
            if not (zero if target == 'removed' else digest == row['digest']):
                raise storage.ArchiveError(CHANGED)
            with Session(engine) as db:
                if snapshot(db, True) != (before, references):
                    raise storage.ArchiveError(CHANGED)
                phase = 'verified'
                if target == 'present' and not worker.current(db, row):
                    phase = 'delete_pending'
                stage(db, target, phase=phase, reason=reason, attempts=0,
                      original_changed_at=worker.now(), **({'verified_at': worker.now()} if recovering else {}))
                commit_verified(db, before, references, actual, lambda value: check(value, guard), original=target)


def bring_back(engine, root, tid, evidence, nonce):
    from .timelapse_archive_read import verified_copy
    if evidence.purpose != 'edit':
        raise HTTPException(403, 'Editing permission required.')
    with Session(engine) as db:
        fence_authorization(db)
        before = _snapshot(db, evidence, tid)
        if before['media'][4] != nonce:
            raise HTTPException(412, 'Recording version changed')
        row = worker.location(db, before)
        if not row or row['original'] != 'removed':
            raise HTTPException(409, 'This recording is not ready to bring back.')
        marker = worker.policy(db)[2]
    source, info = verified_copy(root, marker, row)
    try:
        transition(engine, root, row, marker, source, info, action='restore', evidence=evidence)
    except storage.ArchiveError as error:
        raise HTTPException(409, str(error)) from None
    except (OSError, ValueError, RuntimeError):
        raise HTTPException(503, 'Could not bring this recording back. Check the archive and try again.') from None
    finally:
        os.close(source)
    return {'original': 'present'}
