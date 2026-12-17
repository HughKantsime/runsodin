"""Bound both waiting time and the number of threads stuck on an offline share."""
from concurrent.futures import Future
import os
import threading

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import timelapse_archive_storage as storage
from .timelapse_action_authority import fence_authorization

SLOTS = threading.BoundedSemaphore(8)
TIMEOUT = 15
OFFLINE = 'This recording is in the archive, and the archive folder is offline.'


def bounded(operation, *, discard=None):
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
        return future.result(TIMEOUT)
    except TimeoutError:
        if discard:
            future.add_done_callback(lambda f: discard(f.result()) if not f.exception() else None)
        raise


def verified_copy(root, marker, row):
    stop = threading.Event()
    try:
        return bounded(lambda: storage.open_copy(root, marker, row, stop),
                       discard=lambda result: os.close(result[0]))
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
