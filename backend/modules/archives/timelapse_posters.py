"""Disposable pictures keyed by the current publication, outside all video inventories."""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import stat
from threading import Thread
import time
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.license_lock import authorize_user
from core.media_poster_capability import MAX_BYTES, render_poster
from core.timelapse_access import assert_timelapse_access
from .models import Timelapse
from .timelapse_action_authority import fence_authorization, fresh_action_principal
from .timelapse_read_lease import admitted_poster_source

DIRECTORY = Path('/data/timelapse_posters')
NONCE = re.compile(r'[A-Za-z0-9_-]{1,64}')
RETRY_SECONDS = 6 * 3600
log = logging.getLogger('odin.timelapse')


@contextmanager
def _directory(*, create=False):
    if create:
        try:
            DIRECTORY.mkdir(mode=0o700)
        except FileExistsError:
            pass
    fd = os.open(DIRECTORY, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if create and stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            os.fchmod(fd, 0o700)
        yield fd
    finally:
        os.close(fd)


def _files(directory):
    with os.scandir(directory) as entries:
        return {entry.name for entry in entries if entry.is_file(follow_symlinks=False)}


def poster_versions():
    try:
        with _directory() as directory:
            return {name[:-4] for name in _files(directory) if name.endswith('.jpg') and NONCE.fullmatch(name[:-4])}
    except OSError:
        return set()


def poster_fields(row, versions):
    nonce = row.ownership_operation_id
    if row.status == 'ready' and row.retirement_operation_id is None and nonce in versions:
        return {'has_poster': True, 'poster_version': nonce}
    return {'has_poster': False}


def _remove(directory, name):
    try:
        if stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            os.unlink(name, dir_fd=directory)
    except FileNotFoundError:
        pass


def remove_poster(nonce):
    if not NONCE.fullmatch(nonce):
        return
    try:
        with _directory() as directory:
            _remove(directory, nonce + '.jpg')
    except FileNotFoundError:
        pass
    except OSError:
        log.warning('Could not remove a timelapse picture')


def admitted_poster(engine, tid, evidence, expected):
    with Session(engine) as db:
        fence_authorization(db)
        principal = fresh_action_principal(db, evidence)
        row = db.get(Timelapse, tid)
        if row is None or evidence.purpose != 'read':
            raise HTTPException(404, 'Timelapse not found')
        assert_timelapse_access(db, row, principal)
        nonce = row.ownership_operation_id
        if row.status != 'ready' or row.retirement_operation_id is not None or not NONCE.fullmatch(nonce or ''):
            raise HTTPException(404, 'Timelapse not found')
        authorize_user(db, evidence.user_id)
        if expected is not None and expected != nonce:
            raise HTTPException(412, 'Recording version changed')
        try:
            with _directory() as directory:
                fd = os.open(nonce + '.jpg', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, 'rb') as stream:
                    info = os.fstat(fd)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= MAX_BYTES:
                        data = stream.read(MAX_BYTES + 1)
                        if len(data) == info.st_size:
                            return nonce, data
        except OSError:
            pass
        raise HTTPException(404, 'Timelapse not found')


_READY = select(Timelapse.id, Timelapse.ownership_operation_id).where(
    Timelapse.status == 'ready', Timelapse.retirement_operation_id.is_(None))


def make_poster(engine, root, tid, nonce):
    if not NONCE.fullmatch(nonce):
        raise ValueError('Invalid recording version')
    source = admitted_poster_source(engine, root, tid, nonce)
    try:
        data = render_poster(source)
    finally:
        os.close(source)
    with _directory(create=True) as directory:
        temp = uuid.uuid4().hex + '.part'
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
            # Serialize only the final check and rename against retirement or replacement.
            with Session(engine) as db:
                fence_authorization(db)
                if db.execute(_READY.where(Timelapse.id == tid)).first() != (tid, nonce):
                    return
                os.replace(temp, nonce + '.jpg', src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            _remove(directory, temp)


class PosterWorker(Thread):
    """One consumer for post-publish requests and periodic catch-up, independent of the finisher."""
    def __init__(self, engine, root, interval):
        super().__init__(daemon=True, name='timelapse-posters')
        self.engine, self.root, self.interval = engine, root, interval
        self.jobs = SimpleQueue()
        self.retry = {}

    def cycle(self, published=None):
        with Session(self.engine) as db:
            query = _READY if published is None else _READY.where(Timelapse.id == published)
            rows = [(tid, nonce) for tid, nonce in db.execute(query.order_by(Timelapse.id.desc()))
                    if NONCE.fullmatch(nonce or '')]
        with _directory(create=True) as directory:
            files = _files(directory)
            if published is None:
                current = {nonce + '.jpg' for _, nonce in rows}
                for name in files - current:
                    _remove(directory, name)
                self.retry = {n: t for n, t in self.retry.items() if t > time.monotonic() and n + '.jpg' in current}
        for tid, nonce in rows:
            if nonce + '.jpg' in files or self.retry.get(nonce, 0) > time.monotonic():
                continue
            try:
                make_poster(self.engine, self.root, tid, nonce)
            except Exception as error:
                self.retry[nonce] = time.monotonic() + RETRY_SECONDS
                if not (isinstance(error, HTTPException) and (error.headers or {}).get('X-Archive-Error') == 'offline'):
                    log.warning('Could not make a timelapse picture')
            break

    def run(self):
        next_sweep = time.monotonic()
        while True:
            try:
                if time.monotonic() >= next_sweep:
                    try:
                        self.cycle()
                    finally:
                        next_sweep = time.monotonic() + self.interval
                tid = self.jobs.get(timeout=max(0, next_sweep - time.monotonic()))
                if tid is None:
                    return
                self.cycle(tid)
            except Empty:
                continue
            except Exception:
                log.warning('Could not update timelapse pictures')
