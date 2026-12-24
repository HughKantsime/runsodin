"""Local slicer folder policy and descriptor-relative directory access."""
import os
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path

from sqlalchemy import select, text

from core.api_token_policy import SLICER_SCOPE, parse_token_scopes
from core.models import AuditLog, SystemConfig
from core.slicer_tokens import SlicerRefusal

KEY = "drop_folders"
ROOT = "ODIN_DROP_ROOT"
EDUCATION = "A shared folder cannot confirm which student sent a file."


def enabled(db):
    return db.scalar(select(SystemConfig.value).where(SystemConfig.key == KEY)) is True


def pickups(folder):
    return select(AuditLog.timestamp, AuditLog.action).where(
        AuditLog.action.in_(("slicer.stored", "slicer.queued", "slicer.refused")),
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
    if (not row or parse_token_scopes(row.scopes) != [SLICER_SCOPE]
            or bool(row.drop_hold) != actor["_drop_hold"]
            or any(row._mapping[k] != v for k, v in actor["_slicer"].items())):
        raise SlicerRefusal(403, "Check your account and create a new slicer key.")
    require_available(db, row.arrival)


def root():
    return Path(os.environ.get(ROOT) or "/data/dropbox")


def display_path(folder):
    path = root() / folder
    return str(path.relative_to("/data") if path.is_relative_to("/data") else path)


@contextmanager
def directory(parent, name, create=False):
    # Every component, including archive and recovery directories, must be a
    # genuine directory. Never resolve a user-supplied link, even once.
    if not re.fullmatch(r"[a-z0-9-]+", name) and name != ".claims":
        raise ValueError("Invalid drop folder name")
    if create:
        try:
            os.mkdir(name, mode=0o750, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def open_folder(folder, *, create=False):
    path = root()
    if not path.is_absolute() or ".." in path.parts or not re.fullmatch(r"[a-z0-9-]+", folder):
        raise ValueError("Invalid drop folder path")
    with ExitStack() as stack:
        parent = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, parent)
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o750, dir_fd=parent)
                except FileExistsError:
                    pass
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        inbox = stack.enter_context(directory(parent, folder, create))
        children = [stack.enter_context(directory(inbox, name, create))
                    for name in ("processed", "rejected", ".claims")]
        for fd in (inbox, *children):
            if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
                raise PermissionError("Drop folder is not writable")
        yield inbox, *children
