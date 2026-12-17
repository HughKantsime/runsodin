"""Bound both waiting time and the number of threads stuck on an offline share."""
from collections import OrderedDict
from time import monotonic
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


def bounded(operation, *, discard=None, progress=None, deadline=None):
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
    try:
        if progress is None:
            return future.result(TIMEOUT)
        while True:
            now = monotonic()
            if now >= deadline:
                raise SlowCheck
            remaining = min(progress().last + TIMEOUT, deadline) - now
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


_cache = OrderedDict()
_running = {}
_lock = threading.Lock()


def verified_copy(root, marker, row):
    deadline = VerificationBudget().deadline
    progress = Progress()
    stop = threading.Event()

    def verify(fd, info):
        nonlocal progress
        key = (row['nonce'], info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        with _lock:
            cached = _cache.get(key)
            if cached and cached[0] > monotonic():
                _cache.move_to_end(key)
                return cached[1]
            pending = _running.get(key)
            if not pending:
                result = Future()
                _running[key] = result, progress
        if pending:
            result, progress = pending
            return result.result()
        try:
            digest = storage.hash_copy(fd, info.st_size, stop, progress.touch)
            if digest == row['digest']:
                with _lock:
                    _cache[key] = monotonic() + 600, digest
                    _cache.move_to_end(key)
                    if len(_cache) > 256:
                        _cache.popitem(last=False)
            result.set_result(digest)
            return digest
        except BaseException as error:
            result.set_exception(error)
            raise
        finally:
            with _lock:
                del _running[key]

    try:
        return bounded(lambda: storage.open_copy(root, marker, row, stop, verify),
                       discard=lambda result: os.close(result[0]), progress=lambda: progress, deadline=deadline)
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
            if (after != before or location(db, after) != row or policy(db)[2] != marker):
                raise HTTPException(409, 'The recording changed. Try again.')
        return fd, stat
    except BaseException:
        os.close(fd)
        raise
