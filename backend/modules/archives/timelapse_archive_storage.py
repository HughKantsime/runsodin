"""Archive I/O. All paths below the marker are single components relative to pinned folders."""
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
import uuid

from core.timelapse_rename import rename_noreplace, RenameUnavailable

ENV = 'ODIN_TIMELAPSE_ARCHIVE_DIR'
MARKER = '.odin-archive'
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW


class ArchiveError(ValueError):
    pass


def sync_directory(fd):
    try:
        os.fsync(fd)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS):
            raise


def check_marker(fd, expected):
    try:
        marker = os.open(MARKER, READ, dir_fd=fd)
    except FileNotFoundError:
        if expected:
            raise ArchiveError('The archive marker is missing. Check the mount.')
        return
    try:
        if (not expected or not stat.S_ISREG(os.fstat(marker).st_mode)
                or os.read(marker, 64) != expected.encode()):
            raise ArchiveError('This archive belongs to another installation or its marker has changed.')
    finally:
        os.close(marker)


@contextmanager
def folder(root, expected, *, enable=False):
    configured = os.getenv(ENV)
    if not configured or not os.path.isabs(configured):
        raise ArchiveError('Set an absolute path for the archive folder.')
    path = Path(configured).resolve(strict=True)
    for primary in (Path('/data'), Path(os.getenv('ODIN_DATA_DIR', '/data')), Path(root)):
        primary = primary.resolve()
        if path.is_relative_to(primary) or primary.is_relative_to(path):
            raise ArchiveError('Choose an archive folder outside ODIN’s data and timelapse folders.')
    fd = os.open('/', DIRECTORY)
    try:
        for part in path.parts[1:]:
            parent, fd = fd, os.open(part, DIRECTORY, dir_fd=fd)
            os.close(parent)
        check_marker(fd, expected)
        if enable and not expected:
            expected = uuid.uuid4().hex
            with os.fdopen(os.open(MARKER, CREATE, 0o600, dir_fd=fd), 'wb') as handle:
                handle.write(expected.encode())
                handle.flush()
                os.fsync(handle.fileno())
            sync_directory(fd)
            check_marker(fd, expected)
        yield fd, expected
    finally:
        os.close(fd)


def suffix(row):
    # A reused ID, date and identical video still belong to different owners.
    identity = hashlib.sha256(row['nonce'].encode()).hexdigest()[:16]
    return f"-{row['timelapse_id']}-{identity}-{row['digest'][:12]}.mp4"


def relative_name(row):
    name = re.sub(r'[^a-zA-Z0-9 _-]', '_', row['printer_name'] or '')[:72].strip() or 'Printer'
    date = row['recorded'].date().isoformat()
    return f"{date[:4]}/Printer-{name}-{date}{suffix(row)}"


def names(row):
    path = row['relative_name']
    match = re.fullmatch(r'([0-9]{4})/(Printer-[a-zA-Z0-9 _-]{1,72}-\1-[0-9]{2}-[0-9]{2}'
                         + re.escape(suffix(row)) + ')', path)
    temp = row['temporary_name']
    if (not match or not re.fullmatch('[a-f0-9]{64}', row['digest'])
            or (temp and not re.fullmatch(re.escape(match[2]) + r'\.[0-9a-f]{32}\.part', temp))):
        raise ArchiveError('The saved archive name could not be confirmed.')
    return match[1], match[2]


@contextmanager
def year_folder(fd, row, *, create=False):
    year, _ = names(row)
    if create:
        try:
            os.mkdir(year, dir_fd=fd)
            sync_directory(fd)
        except FileExistsError:
            pass
    try:
        year_fd = os.open(year, DIRECTORY, dir_fd=fd)
    except FileNotFoundError:
        if create:
            raise
        yield None
        return
    try:
        yield year_fd
    finally:
        os.close(year_fd)


def remove_temp(fd, row):
    names(row)
    if fd is not None and row['temporary_name']:
        try:
            os.unlink(row['temporary_name'], dir_fd=fd)
        except FileNotFoundError:
            return
        sync_directory(fd)


def verified(fd, name, row, stop, *, delete_from=None):
    try:
        source = os.open(name, READ, dir_fd=fd)
    except FileNotFoundError:
        return False
    with os.fdopen(source, 'rb') as handle:
        before = os.fstat(source)
        if not stat.S_ISREG(before.st_mode) or before.st_size != row['byte_count']:
            raise ArchiveError('The archive file has a different size.')
        digest = hashlib.sha256()
        while chunk := handle.read(1024 * 1024):
            if stop.is_set():
                raise InterruptedError()
            digest.update(chunk)
        if delete_from:
            check_marker(*delete_from)
        current = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if (digest.hexdigest() != row['digest'] or not os.path.samestat(before, current)
                or current.st_size != before.st_size or current.st_mtime_ns != before.st_mtime_ns):
            raise ArchiveError('The archive file does not match the recording.')
        if delete_from:
            os.unlink(name, dir_fd=fd)
            sync_directory(fd)
        return True


def copy_video(source, fd, temp, stop, size):
    with os.fdopen(os.open(temp, CREATE, 0o600, dir_fd=fd), 'wb') as handle:
        while size:
            if stop.is_set():
                raise InterruptedError()
            chunk = os.read(source, min(size, 1024 * 1024))
            if not chunk:
                raise ArchiveError('The original recording changed during the copy.')
            handle.write(chunk)
            size -= len(chunk)
        if os.read(source, 1):
            raise ArchiveError('The original recording changed during the copy.')
        handle.flush()
        os.fsync(handle.fileno())


def publish(fd, row, stop, archive, marker):
    _, name = names(row)
    temp = row['temporary_name']
    check_marker(archive, marker)
    try:
        try:
            rename_noreplace(fd, temp, fd, name)
        except RenameUnavailable:
            # A hard link also publishes atomically without replacing another file.
            try:
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except OSError as error:
                if error.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS):
                    raise
                # Some shares support neither primitive. Create exclusively and verify
                # again. A partial final file is a conflict, never permission to replace it.
                with os.fdopen(os.open(temp, READ, dir_fd=fd), 'rb') as source:
                    copy_video(source.fileno(), fd, name, stop, row['byte_count'])
                if not verified(fd, name, row, stop):
                    raise ArchiveError('The archive copy could not be confirmed.')
            remove_temp(fd, row)
    except FileExistsError:
        if not verified(fd, name, row, stop):
            raise
        remove_temp(fd, row)
    sync_directory(fd)
