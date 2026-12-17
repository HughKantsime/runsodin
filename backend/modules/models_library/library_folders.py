"""Read-only mounted library. All mount operations, including close, run on at most two threads of their own."""
import asyncio
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager, ExitStack
from fnmatch import fnmatchcase
import os
from pathlib import Path
from queue import SimpleQueue
import stat
from threading import BoundedSemaphore, Thread

from fastapi import HTTPException

from core.storage_folders import DIRECTORY, separate_folder
from core.storage_space import print_file_storage_root
from modules.models_library.upload_storage import ALLOWED_PRINT_FILE_EXTENSIONS

ENV = 'ODIN_LIBRARY_ROOT'
OFFLINE = 'Offline. Check the mount.'
TIMEOUT = 'The folder did not answer in time.'
CHANGED = 'This file changed while ODIN was reading it. Try again.'
LIST_TIMEOUT = 20
READ_TIMEOUT = 60
MAX_ENTRIES = 10_000
PAGE_SIZE = 200
_slots = BoundedSemaphore(2)


def configured():
    return bool(os.getenv(ENV))


def parts(path, excludes=(), *, allow_root=True):
    if path is None:
        raise HTTPException(400, 'Choose a valid relative path.')
    if path == '' and allow_root:
        return []
    segments = path.split('/')
    if (len(segments) > 32 or len(path.encode()) > 1024 or '\0' in path or '\\' in path
            or any(not part or part.startswith('.') for part in segments)):
        raise HTTPException(400, 'Choose a valid relative path.')
    for end in range(1, len(segments) + 1):
        if excluded('/'.join(segments[:end]), excludes):
            raise HTTPException(404, 'File or folder not found.')
    return segments


def excluded(path, patterns):
    return any(fnmatchcase(path.casefold(), pattern.casefold()) for pattern in patterns)


@contextmanager
def directory(source, segments):
    root = Path(os.getenv(ENV) or '')
    protected = {print_file_storage_root()}
    if archive := os.getenv('ODIN_TIMELAPSE_ARCHIVE_DIR'):
        protected.add(Path(archive))
    if not root.is_absolute() or '..' in root.parts:
        raise HTTPException(503, OFFLINE)
    with ExitStack() as stack:
        try:
            fd, check = stack.enter_context(separate_folder(root, protected, ValueError()))

            def descend(parent, steps):
                for name in steps:
                    parent = os.open(name, DIRECTORY, dir_fd=parent)
                    stack.callback(os.close, parent)
                    check(os.fstat(parent))
                return parent

            fd = descend(fd, parts(source['relpath']))
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(503, OFFLINE) from None
        try:
            fd = descend(fd, segments)
        except (OSError, ValueError):
            raise HTTPException(404, 'Folder not found.') from None
        yield fd, check


def _check_sources(sources, rows, admin):
    for source, row in zip(sources, rows):
        try:
            with directory(source, []) as (fd, _):
                if admin and os.access('.', os.W_OK, dir_fd=fd):
                    row['warning'] = 'This folder is writable. Mount it read-only.'
                row['online'] = True
        except (HTTPException, OSError):
            pass


async def statuses(sources, admin):
    """Settings must still list a folder that never answers, so that it can be removed."""
    rows = [dict(source, online=False, warning=None) if admin else
            dict(id=source['id'], name=source['name'], online=False) for source in sources]
    try:
        await listing(_check_sources, sources, rows, admin)
    except HTTPException:
        pass  # Folders that were not checked in time stay offline.
    return [dict(row) for row in rows]


def list_directory(source, path, page):
    segments = parts(path, source['excludes'])
    entries = []
    truncated = False
    with directory(source, segments) as (fd, check), os.scandir(fd) as items:
        for i, item in enumerate(items):
            if i == MAX_ENTRIES:
                truncated = True
                break
            name = item.name
            relative = f'{path}/{name}' if path else name
            try:
                if (name.startswith('.') or '\\' in name or len(segments) >= 32
                        or len(relative.encode()) > 1024 or excluded(relative, source['excludes'])):
                    continue
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                folder = stat.S_ISDIR(info.st_mode)
                if folder:
                    check(info)
                elif not stat.S_ISREG(info.st_mode) or Path(name).suffix.lower() not in ALLOWED_PRINT_FILE_EXTENSIONS:
                    continue
            except (OSError, ValueError):
                continue
            entries.append(dict(name=name, path=relative, folder=folder, size=info.st_size,
                                mtime_ns=info.st_mtime_ns, library=None))
    entries.sort(key=lambda e: (not e['folder'], e['name'].casefold(), e['name']))
    start = (page - 1) * PAGE_SIZE
    return dict(entries=entries[start:start+PAGE_SIZE], truncated=truncated, total=len(entries))


def _submit(fn, *args):
    if not _slots.acquire(blocking=False):
        raise HTTPException(504, TIMEOUT)
    task = Future()
    task.set_running_or_notify_cancel()

    def run():
        result = error = None
        try:
            result = fn(*args)
        except BaseException as exc:
            error = exc
        # A timed-out syscall still owns its slot until it actually returns.
        _slots.release()
        if error is None:
            task.set_result(result)
        else:
            task.set_exception(error)

    try:
        # Daemon: a share that never answers must not hold up ODIN's shutdown, as a thread pool would.
        Thread(target=run, name='library-folder', daemon=True).start()
    except BaseException:
        _slots.release()
        raise
    return task


async def _wait(task, timeout):
    try:
        return await asyncio.wait_for(asyncio.wrap_future(task), timeout)
    except TimeoutError:
        raise HTTPException(504, TIMEOUT) from None
    except OSError:
        raise HTTPException(503, OFFLINE) from None


async def listing(fn, *args):
    return await _wait(_submit(fn, *args), LIST_TIMEOUT)


def _matches(a, b):
    return os.path.samestat(a, b) and a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns


class FolderUpload:
    """The worker owns the fd until EOF or cancellation. Only read on upload demand."""

    def __init__(self, name):
        self.filename = name
        self.requests = SimpleQueue()

    async def read(self, size):
        answer = Future()
        self.requests.put((size, answer))
        return await _wait(answer, READ_TIMEOUT)

    def serve(self, source, parents, answer):
        try:
            with directory(source, parents) as (fd, _):
                try:
                    handle = os.open(self.filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except OSError:
                    raise HTTPException(404, 'File not found.') from None
                try:
                    before = os.fstat(handle)
                    if not stat.S_ISREG(before.st_mode):
                        raise HTTPException(404, 'File not found.')
                    self.size, self.mtime_ns = before.st_size, before.st_mtime_ns
                    answer.set_result(None)
                    total = 0
                    while request := self.requests.get():
                        size, answer = request
                        chunk = os.read(handle, size)
                        total += len(chunk)
                        if total > self.size:
                            raise HTTPException(409, CHANGED)
                        if not chunk:
                            try:
                                with directory(source, parents) as (current, _):
                                    after = os.stat(self.filename, dir_fd=current, follow_symlinks=False)
                                if (total != self.size or not _matches(before, os.fstat(handle))
                                        or not _matches(before, after)):
                                    raise HTTPException(409, CHANGED)
                            except (OSError, HTTPException):
                                raise HTTPException(409, CHANGED) from None
                            break
                        answer.set_result(chunk)
                    else:
                        return
                finally:
                    os.close(handle)
            answer.set_result(b'')
        except Exception as exc:
            if not answer.done():
                answer.set_exception(exc)


@asynccontextmanager
async def upload(source, path):
    *parents, name = parts(path, source['excludes'], allow_root=False)
    if Path(name).suffix.lower() not in ALLOWED_PRINT_FILE_EXTENSIONS:
        raise HTTPException(400, 'Choose a .3mf, .gcode or .bgcode file.')
    file = FolderUpload(name)
    ready = Future()
    _submit(file.serve, source, parents, ready)
    try:
        await _wait(ready, READ_TIMEOUT)
        yield file
    finally:
        file.requests.put(None)
