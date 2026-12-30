"""One admitted read-only video descriptor in, a bounded JPEG pipe out."""
from contextlib import ExitStack
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import select
import stat
import sys
import time
from types import MappingProxyType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.media_process_capability import identity, MediaCopyCleanupError
from core.sender_process_group import OwnedSenderGroup

MARKERS = ('{ODIN_MEDIA_POSTER_SOURCE}',)
MAX_BYTES = 4 * 1024**2
TIMEOUT = 30


def worker_command():
    return [sys.executable, str(Path(__file__).with_name('timelapse_poster_worker.py')),
            '{ODIN_INPUT_FD}', '{ODIN_RESULT_FD}', *MARKERS]


def validate(fd, expected):
    if type(fd) is not int or fd < 0 or type(expected) is not dict or any(type(v) is not int for v in expected.values()):
        raise ValueError('Invalid poster descriptor')
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if (flags & (os.O_ACCMODE | os.O_APPEND | getattr(os, 'O_PATH', 0)) or identity(fd) != expected
            or not stat.S_ISREG(expected['mode']) or not 0 < expected['byte_count'] <= 32 * 1024**3):
        raise ValueError('Invalid poster source')


@dataclass(frozen=True)
class ReadLease:
    # The admitted FD pins the source, including copies on other devices.
    # No publication lock or write authority is passed to this worker.
    fd: int
    facts: MappingProxyType

    def assert_owned(self):
        validate(self.fd, dict(self.facts))


@dataclass(frozen=True)
class MediaPosterCapability:
    guard: ReadLease


def prepare(capability, argv):
    if (type(capability) is not MediaPosterCapability or type(capability.guard) is not ReadLease
            or list(argv) != worker_command()):
        raise ValueError('Fixed poster worker required')
    lease = capability.guard
    lease.assert_owned()
    copy = os.dup(lease.fd)
    try:
        facts = dict(lease.facts)
        validate(copy, facts)
        return {MARKERS[0]: str(copy)}, (copy,), {
            'version': 1, 'roles': ['poster_source'], 'facts': [facts], 'fds': [copy]}
    except Exception:
        try:
            os.close(copy)
        except OSError:
            raise MediaCopyCleanupError([copy]) from None
        raise


def validate_envelope(record):
    if (type(record) is not dict or set(record) != {'version', 'roles', 'facts', 'fds'}
            or type(record['version']) is not int or record['version'] != 1 or record['roles'] != ['poster_source']
            or any(type(record[key]) is not list or len(record[key]) != 1 for key in ('facts', 'fds'))):
        raise ValueError('Invalid poster envelope')
    validate(record['fds'][0], record['facts'][0])
    return tuple(record['fds'])


def _retire(group):
    retired = group.retire()
    if not (retired.group_empty and retired.channels_closed and retired.media_copies_closed):
        raise ValueError('Poster cleanup unconfirmed')


def render_poster(source):
    deadline = time.monotonic() + TIMEOUT
    cap = MediaPosterCapability(ReadLease(source, MappingProxyType(identity(source))))
    data = bytearray()
    with ExitStack() as stack:
        reader, writer = os.pipe()
        stack.callback(os.close, writer)
        with os.fdopen(reader, 'rb') as request:
            reader, output = os.pipe()
            stack.callback(os.close, reader)
            with os.fdopen(output, 'wb') as result:
                group = OwnedSenderGroup(worker_command(), defer_start=True, media=cap,
                                         channels={'input': request.fileno(), 'result': result.fileno()})
                stack.callback(_retire, group)
        os.write(writer, f'{deadline}\n'.encode())
        if not group.arm().worker_started:
            raise ValueError('Poster worker unavailable')
        while len(data) <= MAX_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([reader], [], [], remaining)[0]:
                raise TimeoutError
            block = os.read(reader, 65536)
            if not block:
                break
            data.extend(block)
        if len(data) > MAX_BYTES or not group.wait_worker(deadline).worker_exited_normally:
            raise ValueError('Poster generation failed')
    cap.guard.assert_owned()
    if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
        raise ValueError('Incomplete picture')
    return bytes(data)
