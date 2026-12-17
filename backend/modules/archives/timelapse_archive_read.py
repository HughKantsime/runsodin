"""Bound both waiting time and the number of threads stuck on an offline share."""
from collections import OrderedDict
from time import monotonic, time_ns
from concurrent.futures import Future
import os
import threading

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.timelapse_request_budget import VerificationBudget
from . import timelapse_archive_storage as storage
from .timelapse_action_authority import fence_authorization

SLOTS = threading.BoundedSemaphore(8)
TIMEOUT = 15
OFFLINE = 'This recording is in the archive, and the archive folder is offline.'


class SlowCheck(TimeoutError):
    pass


class Progress:
    def __init__(self):
        self.touch()

    def touch(self):
        self.last = monotonic()


def _start(operation):
    if not SLOTS.acquire(blocking=False):
        raise TimeoutError
    future = Future()

    def run():
        try:
            future.set_result(operation())
        except BaseException as error:
            future.set_exception(error)
        finally:
            SLOTS.release()

    try:
        threading.Thread(target=run, daemon=True, name='archive-read').start()
    except BaseException:
        SLOTS.release()
        raise
    return future


def _wait(future, *, discard=None, progress=None, deadline=None):
    try:
        if progress is None:
            return future.result(TIMEOUT)
        while True:
            now = monotonic()
            if now >= deadline:
                raise SlowCheck
            remaining = min(progress.last + TIMEOUT, deadline) - now
            if remaining <= 0:
                raise TimeoutError
            try:
                return future.result(remaining)
            except TimeoutError:
                if future.done():
                    return future.result()
    except TimeoutError:
        if discard:
            future.add_done_callback(lambda f: discard(f.result()) if not f.exception() else None)
        raise


def bounded(operation, **kwargs):
    return _wait(_start(operation), **kwargs)


_cache = OrderedDict()
_running = {}
_lock = threading.Lock()


def verified_copy(root, marker, row):
    deadline = VerificationBudget().deadline
    progress = Progress()
    stop = threading.Event()

    recording = (root, marker, row['nonce'], row['relative_name'], row['digest'], row['byte_count'])

    def identity(info):
        return row['nonce'], info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def stable(info, opened):
        return max(info.st_mtime_ns, info.st_ctime_ns) <= opened - 2_000_000_000

    def open_verified():
        # A read-only POSIX mount exposes file times but no server clock.
        # Sample before open, never after a potentially long hash.
        opened = time_ns()

        def verify(fd, info):
            key = identity(info)
            settled = stable(info, opened)
            if settled:
                with _lock:
                    cached = _cache.get(key)
                    if cached and cached[0] > monotonic():
                        _cache.move_to_end(key)
                        return cached[1]
            digest = storage.hash_copy(fd, info.st_size, stop, progress.touch)
            if settled and digest == row['digest']:
                with _lock:
                    _cache[key] = monotonic() + 600, digest
                    _cache.move_to_end(key)
                    if len(_cache) > 256:
                        _cache.popitem(last=False)
            return digest

        return storage.open_copy(root, marker, row, stop, verify)

    def finished(future):
        with _lock:
            del _running[recording]

    def close(result):
        os.close(result[0])

    try:
        with _lock:
            pending = _running.get(recording)
            if not pending:
                future = _start(open_verified)
                _running[recording] = future, progress
        if not pending:
            future.add_done_callback(finished)
            return _wait(future, discard=close, progress=progress, deadline=deadline)

        # Wait in the request, without a share thread or a slot. Only the
        # first request owns its descriptor. Reopen and pin the same file.
        future, shared = pending
        _, checked = _wait(future, progress=shared, deadline=deadline)

        def reuse(fd, info):
            if identity(info) != identity(checked):
                raise storage.CopyChanged('The archive copy has changed.')
            if not stable(info, opened):
                return storage.hash_copy(fd, info.st_size, stop, progress.touch)
            return row['digest']

        progress.touch()
        opened = time_ns()
        return bounded(lambda: storage.open_copy(root, marker, row, stop, reuse),
                       discard=close, progress=progress, deadline=deadline)
    except SlowCheck:
        raise HTTPException(503, {'code': 'timelapse_archive_slow',
                                  'message': 'This recording is taking too long to check. Try again shortly.'},
                            headers={'X-Archive-Error': 'slow'}) from None
    except storage.CopyChanged:
        raise HTTPException(503, {'code': 'timelapse_archive_changed',
                                  'message': 'The archive copy is missing or has changed.'},
                            headers={'X-Archive-Error': 'changed'}) from None
    except (storage.ArchiveError, OSError, RuntimeError):
        stop.set()
        raise HTTPException(503, {'code': 'timelapse_archive_offline', 'message': OFFLINE},
                            headers={'X-Archive-Error': 'offline'}) from None


def admit(engine, root, snapshot, before, row, marker):
    from .timelapse_archive import location, policy
    fd, stat = verified_copy(root, marker, row)
    try:
        with Session(engine) as db:
            fence_authorization(db)
            after = snapshot(db, lock=True)
            if (after != before or location(db, after, include_check=True) != row or policy(db)[2] != marker):
                raise HTTPException(409, 'The recording changed. Try again.')
        return fd, stat
    except BaseException:
        os.close(fd)
        raise
