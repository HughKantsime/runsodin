"""Archive I/O. All paths below the marker are single components relative to pinned folders."""
from contextlib import contextmanager, suppress
from datetime import datetime
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
from time import monotonic
import uuid

from core.storage_folders import DIRECTORY, separate_folder
from core.timelapse_rename import rename_noreplace, RenameUnavailable

ENV = 'ODIN_TIMELAPSE_ARCHIVE_DIR'
MARKER = '.odin-archive'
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


def check_marker(fd, expected, *, pending=False):
    try:
        marker = os.open(MARKER, READ, dir_fd=fd)
    except FileNotFoundError:
        if expected and not pending:
            raise ArchiveError('The archive marker is missing. Check the mount.')
        return False
    try:
        if (not expected or not stat.S_ISREG(os.fstat(marker).st_mode)
                or os.read(marker, 64) != expected.encode()):
            raise ArchiveError('This archive belongs to another installation or its marker has changed.')
    finally:
        os.close(marker)
    return True


@contextmanager
def folder(root, expected, *, pending=False):
    configured = os.getenv(ENV)
    if not configured or not os.path.isabs(configured):
        raise ArchiveError('Set an absolute path for the archive folder.')
    path = Path(configured).resolve(strict=True)
    conflict = ArchiveError('Choose an archive folder outside ODIN’s data and timelapse folders.')
    with separate_folder(path, {Path(root)}, conflict) as (fd, _):
        yield fd, check_marker(fd, expected, pending=pending)


class SameDisk(ArchiveError):
    pass


def recheck(root, archive, marker):
    with folder(root, marker) as (current, _):
        if not os.path.samestat(os.fstat(current), os.fstat(archive)):
            raise ArchiveError('The archive folder changed. Check the mount.')


def move(fd, temp, name):
    try:
        rename_noreplace(fd, temp, fd, name)
    except RenameUnavailable:
        os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(temp, dir_fd=fd)


@contextmanager
def small_file(fd, data):
    name = '.odin-' + uuid.uuid4().hex
    handle = os.open(name, CREATE, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, 'wb') as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        yield name
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=fd)


def write_marker(fd, marker):
    # A crash must never leave a partial ID at the permanent name.
    with small_file(fd, marker.encode()) as temp, suppress(FileExistsError):
        move(fd, temp, MARKER)  # Another request may have written the same marker. Checked below.
    sync_directory(fd)
    check_marker(fd, marker)


def probe(fd, root, *, first, same_disk):
    if first and not same_disk and os.fstat(fd).st_dev == os.stat(root).st_dev:
        raise SameDisk('The archive folder is on the same disk as ODIN’s recordings. '
                       'Your network drive may not be mounted.')
    try:
        with small_file(fd, b'1') as source, small_file(fd, b'2') as target:
            try:
                move(fd, source, target)
            except FileExistsError:
                os.unlink(target, dir_fd=fd)
                move(fd, source, target)
                return
    except OSError:
        pass
    raise ArchiveError('ODIN cannot save copies safely in this folder. Check its permissions or choose another folder.')


def suffix(row):
    # A reused ID, date and identical video still belong to different owners.
    identity = hashlib.sha256(row['nonce'].encode()).hexdigest()[:16]
    return f"-{row['timelapse_id']}-{identity}-{row['digest'][:12]}.mp4"


def relative_name(row):
    name = re.sub(r'[^a-zA-Z0-9 _-]', '_', row['printer_name'] or '')[:72].strip() or 'Printer'
    date = datetime.fromisoformat(str(row['recorded'])).date().isoformat()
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


def remove_temp(fd, row, root, archive, marker):
    names(row)
    if fd is not None and row['temporary_name']:
        recheck(root, archive, marker)
        try:
            os.unlink(row['temporary_name'], dir_fd=fd)
        except FileNotFoundError:
            return
        sync_directory(fd)


def verified(fd, name, row, stop, *, delete_from=None, retain=False):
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
            recheck(*delete_from)
        current = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if (digest.hexdigest() != row['digest'] or not os.path.samestat(before, current)
                or current.st_size != before.st_size or current.st_mtime_ns != before.st_mtime_ns):
            raise ArchiveError('The archive file does not match the recording.')
        if retain:
            return os.dup(source), before
        if delete_from:
            os.unlink(name, dir_fd=fd)
            sync_directory(fd)
        return True


def copy_video(source, fd, temp, stop, size, allowed):
    next_check = monotonic() + 10
    with os.fdopen(os.open(temp, CREATE, 0o600, dir_fd=fd), 'wb') as handle:
        while size:
            if stop.is_set():
                raise InterruptedError()
            if monotonic() >= next_check:
                if not allowed():
                    return False
                next_check = monotonic() + 10
            chunk = os.read(source, min(size, 1024 * 1024))
            if not chunk:
                raise ArchiveError('The original recording changed during the copy.')
            handle.write(chunk)
            size -= len(chunk)
        if os.read(source, 1):
            raise ArchiveError('The original recording changed during the copy.')
        handle.flush()
        os.fsync(handle.fileno())
    return True


def publish(fd, row, stop, root, archive, marker):
    _, name = names(row)
    recheck(root, archive, marker)
    try:
        move(fd, row['temporary_name'], name)
    except FileExistsError:
        if not verified(fd, name, row, stop):
            raise
        remove_temp(fd, row, root, archive, marker)
    sync_directory(fd)


class CopyChanged(ArchiveError):
    pass


class CopyMissing(CopyChanged):
    pass


def readable(fd, size, digest):
    """Whether an open copy still gives the recorded bytes, whatever its name now holds."""
    try:
        return os.fstat(fd).st_size == size and hash_copy(fd, size) == digest
    except (OSError, ArchiveError):
        return False


def check_copy(root, archive, marker, row, before):
    recheck(root, archive, marker)
    _, name = names(row)
    with year_folder(archive, row) as year:
        if year is None:
            raise CopyMissing('The archive copy is missing.')
        try:
            current = os.stat(name, dir_fd=year, follow_symlinks=False)
        except FileNotFoundError:
            raise CopyMissing('The archive copy is missing.') from None
        if (not os.path.samestat(current, before) or current.st_size != before.st_size
                or current.st_mtime_ns != before.st_mtime_ns or current.st_ctime_ns != before.st_ctime_ns):
            raise CopyChanged('The archive copy has changed.')


def inspect_copy(root, marker, row, verify=None):
    """Open and recheck the named copy. Only transfer a descriptor after verification."""
    if not marker:
        raise ArchiveError('The archive folder is offline.')
    with folder(root, marker) as (archive, _):
        try:
            _, name = names(row)
            with year_folder(archive, row) as year:
                if year is None:
                    raise FileNotFoundError(errno.ENOENT, 'Missing archive year')
                source = os.open(name, READ, dir_fd=year)
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT):
                recheck(root, archive, marker)
                raise CopyMissing('The archive copy is missing or has changed.') from None
            raise
        try:
            before = os.fstat(source)
            if not stat.S_ISREG(before.st_mode) or before.st_size != row['byte_count']:
                raise CopyChanged('The archive file has a different size.')
            if verify:
                verify(source, before)
            check_copy(root, archive, marker, row, before)
            if verify:
                return os.dup(source), before
        finally:
            os.close(source)


def hash_copy(fd, size, stop=None, progress=None):
    digest = hashlib.sha256()
    position = 0
    while position < size:
        if stop and stop.is_set():
            raise InterruptedError()
        chunk = os.pread(fd, min(1 << 20, size - position), position)
        if not chunk:
            raise CopyChanged('The archive copy has changed.')
        if progress:
            progress()
        digest.update(chunk)
        position += len(chunk)
    return digest.hexdigest()


def open_copy(root, marker, row, stop, verifier=None):
    def verify(fd, info):
        if verifier:
            digest = verifier(fd, info)
        else:
            digest = hash_copy(fd, info.st_size, stop)
        if digest != row['digest']:
            raise CopyChanged('The archive file does not match the recording.')
    return inspect_copy(root, marker, row, verify)


def unlisted(root, marker, known):
    if not marker:
        raise ArchiveError('The archive folder is offline.')
    with folder(root, marker) as (archive, _):
        result = []
        for name in os.listdir(archive):
            if not re.fullmatch('[0-9]{4}', name):
                if name.endswith(('.mp4', '.part')) and stat.S_ISREG(os.stat(
                        name, dir_fd=archive, follow_symlinks=False).st_mode):
                    result.append(name)
                continue
            year = os.open(name, DIRECTORY, dir_fd=archive)
            try:
                with os.scandir(year) as entries:
                    for entry in entries:
                        path = name + '/' + entry.name
                        if path not in known and entry.is_file(follow_symlinks=False):
                            result.append(path)
            finally:
                os.close(year)
        recheck(root, archive, marker)
        return sorted(result)
