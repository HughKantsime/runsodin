"""Shared low-level private payload snapshots; no tenant or dispatch authority."""
from contextlib import contextmanager
from dataclasses import dataclass,field
from enum import StrEnum
import hashlib
import hmac
import logging
import os
import re
import stat
import tempfile

from core.print_file_limits import MAX_COMPRESSED_BYTES as MAX_PAYLOAD_BYTES

log=logging.getLogger('odin.dispatch')


class PrintFileProblem(StrEnum):
    MISSING = "The print file for this job is missing. Upload it again and add a new job."
    UNREADABLE = "ODIN could not read the print file. Check the file storage and try again."


def print_file_problem(path) -> PrintFileProblem | None:
    """Only definite absence or a non-file lets automatic dispatch move on."""
    if not path:
        return PrintFileProblem.MISSING
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return PrintFileProblem.MISSING
    except (FileNotFoundError, NotADirectoryError):
        return PrintFileProblem.MISSING
    except (OSError, TypeError, ValueError):
        return PrintFileProblem.UNREADABLE
    return None


class PayloadUnavailable(RuntimeError):
    pass


class PayloadChanged(PayloadUnavailable):
    pass


@dataclass(frozen=True)
class PayloadSnapshot:
    path: str=field(repr=False)
    sha256: str


def _signature(info):
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns


@contextmanager
def open_regular_payload(path):
    """Open a bounded regular file without translating caller inspection errors."""
    descriptor=None
    try:
        descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        info=os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_PAYLOAD_BYTES:
            raise PayloadUnavailable(f'Print payload must be a nonempty regular file ({info.st_size} bytes; limit {MAX_PAYLOAD_BYTES} bytes)')
        source=os.fdopen(descriptor,'rb')
        descriptor=None
    except PayloadUnavailable:
        raise
    except (OSError,TypeError,ValueError):
        raise PayloadUnavailable('Print payload could not be safely read; no command was sent') from None
    finally:
        if descriptor is not None:os.close(descriptor)

    with source:
        yield source,info


@contextmanager
def _regular_source(path):
    try:
        with open_regular_payload(path) as opened:
            yield opened
    except (OSError,TypeError,ValueError):
        raise PayloadUnavailable('Print payload could not be safely read; no command was sent') from None


def _copy_hash(source,initial,destination=None):
    digest=hashlib.sha256();size=0
    while True:
        chunk=source.read(min(1024*1024,MAX_PAYLOAD_BYTES-size+1))
        if not chunk:break
        size+=len(chunk)
        if size>MAX_PAYLOAD_BYTES:
            raise PayloadUnavailable(f'Print payload is too large ({size} bytes; limit {MAX_PAYLOAD_BYTES} bytes)')
        digest.update(chunk)
        if destination is not None:destination.write(chunk)
    if size!=initial.st_size or _signature(os.fstat(source.fileno()))!=_signature(initial):
        raise PayloadChanged('Print payload changed while being read; no command was sent')
    return digest.hexdigest()


def check_payload_readable(path):
    with _regular_source(path) as (source, _):
        if not source.read(1):
            raise PayloadUnavailable("Print file could not be read")


def hash_regular_payload(path):
    with _regular_source(path) as (source,info):return _copy_hash(source,info)


def validate_payload_identity(path,expected_sha256):
    if not isinstance(expected_sha256,str) or not re.fullmatch('[0-9a-f]{64}',expected_sha256):
        raise PayloadUnavailable('Print payload hash is invalid; no command was sent')
    suffix=os.path.splitext(path)[1].lower()
    if suffix not in ('.3mf','.gcode','.bgcode'):
        raise PayloadUnavailable('Print payload has an unsupported file extension; no command was sent')
    return suffix


@contextmanager
def stage_payload(path,expected_sha256):
    suffix=validate_payload_identity(path,expected_sha256)
    temporary=tempfile.TemporaryDirectory(prefix='odin-dispatch-payload-')
    try:
        descriptor,staged=tempfile.mkstemp(prefix='payload-',suffix=suffix,dir=temporary.name)
        with os.fdopen(descriptor,'wb') as destination:
            with _regular_source(path) as (source,info):digest=_copy_hash(source,info,destination)
        if not hmac.compare_digest(digest,expected_sha256):
            raise PayloadChanged('Print payload changed before staging; no command was sent')
        os.chmod(staged,0o400)
        yield PayloadSnapshot(staged,digest)
    finally:
        try:temporary.cleanup()
        except OSError:log.warning('Owned dispatch payload cleanup could not be confirmed')
