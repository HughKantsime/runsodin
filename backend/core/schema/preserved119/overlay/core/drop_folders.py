"""Local slicer folder policy and descriptor-relative directory access."""
import fcntl
import logging
import os
import re
import stat
import time
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text

from core.api_token_policy import SLICER_SCOPE, parse_token_scopes
from core.models import AuditLog, SystemConfig
from core.slicer_tokens import SlicerRefusal

KEY = "drop_folders"
HEALTH = "drop_health:"
CHANGED = "slicer.changed_after_pickup"
UNSUPPORTED = ("This folder's file system cannot be used for drop folders. "
               "Use a folder on ODIN's own data volume.")
CHILDREN = ("processed", "rejected", ".claims")
PROBE_FILES = ("a", "b", "c")
ROOT = "ODIN_DROP_ROOT"
EDUCATION = "A shared folder cannot confirm which student sent a file."


def enabled(db):
    return db.scalar(select(SystemConfig.value).where(SystemConfig.key == KEY)) is True


def pickups(folder):
    return select(AuditLog.timestamp, AuditLog.action).where(
        AuditLog.action.in_(("slicer.stored", "slicer.queued", "slicer.refused", CHANGED)),
        AuditLog.details["source"].as_string() == "drop_folder",
        AuditLog.details["folder"].as_string() == folder,
    ).order_by(AuditLog.id.desc())


def education_plan():
    from license_manager import get_license
    return get_license().tier == "education"


def require_available(db, arrival):
    if not enabled(db):
        raise SlicerRefusal(403, "Ask an administrator to turn on drop folders.")
    if arrival == "education" or education_plan():
        raise SlicerRefusal(403, EDUCATION)


def recheck_binding(db, actor):
    """Check the current folder settings again under the upload lock, after parsing."""
    row = db.execute(text(
        "SELECT scopes, arrival, printer_id, cost_center_id, drop_hold FROM api_tokens "
        "WHERE id=:id AND drop_folder=:folder AND drop_hold IS NOT NULL"
    ), {"id": actor["_token_id"], "folder": actor["_drop_folder"]}).first()
    if (not row or not enabled(db) or education_plan() or parse_token_scopes(row.scopes) != [SLICER_SCOPE]
            or bool(row.drop_hold) != actor["_drop_hold"]
            or any(row._mapping[k] != v for k, v in actor["_slicer"].items())):
        raise SlicerRefusal(403, "The drop folder settings changed while ODIN was reading this file. Export it again.")


def data_dir():
    return Path(os.environ.get("ODIN_DATA_DIR") or "/data")


def root():
    return Path(os.environ.get(ROOT) or data_dir() / "dropbox")


def display_path(folder):
    path = root() / folder
    return str(path.relative_to(data_dir()) if path.is_relative_to(data_dir()) else path)


@contextmanager
def directory(parent, name, create=False, mode=0o750):
    # Every component, including archive and recovery directories, must be a
    # genuine directory. Never resolve a user-supplied link, even once.
    if not re.fullmatch(r"[a-z0-9-]+", name) and name != ".claims":
        raise ValueError("Invalid drop folder name")
    if create:
        try:
            os.mkdir(name, mode=mode, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


class UnsupportedFilesystem(OSError):
    """The folder cannot support the worker's file operations."""


@dataclass(frozen=True)
class Folder:
    parent: int
    name: str
    inbox: int
    processed: int
    rejected: int
    claims: int

    def validate(self):
        device = os.fstat(self.inbox).st_dev
        for parent, name, fd in ((self.parent, self.name, self.inbox),
                                 (self.inbox, "processed", self.processed),
                                 (self.inbox, "rejected", self.rejected),
                                 (self.inbox, ".claims", self.claims)):
            info = os.fstat(fd)
            if info.st_dev != device:
                raise UnsupportedFilesystem(UNSUPPORTED)
            if (info.st_uid != os.geteuid() or (fd == self.inbox and not info.st_mode & stat.S_ISVTX)
                    or not os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False))):
                raise PermissionError("Drop folder ownership or location changed")
            if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
                raise PermissionError("Drop folder is not writable")


def clean_probes(claims):
    cutoff = time.time() - 600
    for name in os.listdir(claims):
        if not re.fullmatch(r"probe-[0-9a-f]{32}", name):
            continue
        try:
            path = os.stat(name, dir_fd=claims, follow_symlinks=False)
            if not stat.S_ISDIR(path.st_mode) or path.st_uid != os.geteuid() or path.st_mtime >= cutoff:
                continue
            with directory(claims, name) as fd:
                info = os.fstat(fd)
                if not os.path.samestat(info, path) or info.st_uid != os.geteuid() or info.st_mtime >= cutoff:
                    continue
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                entries = os.listdir(fd)
                # Check every entry before removing any part of a probe.
                for entry in entries:
                    child = os.stat(entry, dir_fd=fd, follow_symlinks=False)
                    if entry not in PROBE_FILES or not stat.S_ISREG(child.st_mode) or child.st_uid != info.st_uid:
                        logging.getLogger("odin.drop").warning("Unexpected contents in drop folder probe %s", name)
                        break
                else:
                    for entry in entries:
                        os.unlink(entry, dir_fd=fd)
                    os.rmdir(name, dir_fd=claims)
        except (FileNotFoundError, BlockingIOError):
            continue
        except OSError as exc:
            logging.getLogger("odin.drop").warning("Could not remove drop folder probe %s (%s)", name, exc.errno)


def probe(claims):
    """Exercise the worker's operations in a private, disposable directory."""
    clean_probes(claims)
    name = "probe-" + uuid4().hex
    os.mkdir(name, mode=0o700, dir_fd=claims)
    try:
        with directory(claims, name) as fd:
            flags = fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(fd, flags)
            with directory(claims, name) as other:
                try:
                    fcntl.flock(other, flags)
                except BlockingIOError:
                    pass
                else:
                    raise OSError("Directory locks are not exclusive")
            try:
                os.close(os.open("a", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd))
                os.link("a", "b", src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                if os.stat("a", dir_fd=fd, follow_symlinks=False).st_nlink != 2:
                    raise OSError("Hard links unavailable")
                try:
                    os.link("a", "b", src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                except FileExistsError:
                    pass
                else:
                    raise OSError("Link replaced a file")
                os.rename("b", "c", src_dir_fd=fd, dst_dir_fd=fd)
                os.unlink("c", dir_fd=fd)
            finally:
                for entry in PROBE_FILES:
                    with suppress(FileNotFoundError):
                        os.unlink(entry, dir_fd=fd)
    finally:
        os.rmdir(name, dir_fd=claims)


@contextmanager
def open_folder(folder, *, create=False):
    path = root()
    if not path.is_absolute() or ".." in path.parts or not re.fullmatch(r"[a-z0-9-]+", folder):
        raise ValueError("Invalid drop folder path")
    with ExitStack() as stack:
        parent = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, parent)
        for depth, part in enumerate(path.parts[1:], 2):
            if create and path.parts[:depth] != data_dir().parts[:depth]:
                try:
                    os.mkdir(part, mode=0o750, dir_fd=parent)
                except FileExistsError:
                    pass
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        inbox = stack.enter_context(directory(parent, folder, create, mode=0o1750))
        info = os.fstat(inbox)
        if info.st_uid != os.geteuid():
            raise PermissionError("Drop folder has another owner")
        if not info.st_mode & stat.S_ISVTX:
            os.fchmod(inbox, stat.S_IMODE(info.st_mode) | stat.S_ISVTX)
        children = [stack.enter_context(directory(inbox, name, create)) for name in CHILDREN]
        opened = Folder(parent, folder, inbox, *children)
        opened.validate()
        yield opened
