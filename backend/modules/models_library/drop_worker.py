"""Poll local slicer folders. All untrusted names stay relative to open directories."""
import asyncio
import fcntl
import logging
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from starlette.datastructures import UploadFile
from starlette.requests import Request

from core import drop_folders as folders
from core.audit_actor import RequestAuditScope
from core.dependencies import api_token_expired
from core.models import AuditLog
from modules.models_library.upload_storage import ALLOWED_PRINT_FILE_EXTENSIONS

log = logging.getLogger("odin.drop")
RETRY = re.compile(r"^retry-[0-9a-f]{32}-")
CRASH = "ODIN could not finish picking up this file after two attempts."


@dataclass
class Drop:
    key_id: int
    folder: str
    claim: str
    file: UploadFile
    failure: str | None = None


def eligible(name):
    return (not name.startswith((".", "~")) and "/" not in name and "\\" not in name
            and name.isprintable()
            and Path(name).suffix.lower() in ALLOWED_PRINT_FILE_EXTENSIONS)


def identity(info):
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def snapshot(parent, name):
    try:
        return identity(os.stat(name, dir_fd=parent, follow_symlinks=False))
    except FileNotFoundError:
        return None


def prune(parent, now):
    for name in os.listdir(parent):
        entry = snapshot(parent, name)
        if entry and entry[-1] < (now - 7 * 86400) * 1e9:
            os.unlink(name, dir_fd=parent)


def fit(name, suffix, limit):
    ext = Path(name).suffix
    stem = os.fsencode(name[:-len(ext)])[:limit - len(ext) - len(suffix)]
    return stem.decode("utf-8", "ignore") + suffix + ext


def publish(source, name, destination, target, reason=None):
    """Link without replacement, then remove the claim. Never truncate a reason file."""
    limit = 255 - (len(".reason.txt") if reason else 0)
    for number in range(10000):
        candidate = fit(target, f"-{number}" if number else "", limit)
        note = candidate + ".reason.txt"
        if reason:
            try:
                os.stat(note, dir_fd=destination, follow_symlinks=False)
                continue
            except FileNotFoundError:
                pass
        try:
            os.link(name, candidate, src_dir_fd=source, dst_dir_fd=destination, follow_symlinks=False)
        except FileExistsError:
            continue
        os.unlink(name, dir_fd=source)
        if reason:
            fd = os.open(note, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640, dir_fd=destination)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(reason + "\n")
        return
    raise FileExistsError("Too many files with the same name")


def submit(factory, key, label, file, failure):
    from modules.models_library.routes.slicer import receive
    # Supply only the local context required for the existing license and audit checks.
    request = Request({"type": "http", "method": "POST", "path": "/slicer/api/files/local", "headers": []})
    scope = RequestAuditScope(None)
    with factory() as db:
        scope.register(db)
        try:
            result = asyncio.run(receive(request, db, upload=True, drop=Drop(key.id, key.drop_folder, label, file, failure)))
            return None if result.status_code == 201 else result.body.decode("utf-8")
        finally:
            scope.clear()


def finish(factory, key, label, claim, name, expected, processed, rejected, failure=None):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=claim)
    with os.fdopen(fd, "rb") as stream:
        if identity(os.fstat(fd)) != expected or snapshot(claim, name) != expected:
            return
        original = RETRY.sub("", name)
        upload = UploadFile(stream, filename=original, size=expected[2])
        reason = submit(factory, key, label, upload, failure)
        if snapshot(claim, name) != expected:
            return
        # Retention starts at disposition, even when an old export was copied in.
        os.utime(name, dir_fd=claim, follow_symlinks=False)
        publish(claim, name, rejected if reason else processed, original, reason)


def recover(factory, key, inbox, processed, rejected, claims, now):
    # The exclusive inbox lock proves no other live worker owns these claims.
    for label in os.listdir(claims):
        if not re.fullmatch("[0-9a-f]{32}", label):
            continue
        try:
            with folders.directory(claims, label) as claim:
                if now - os.fstat(claim).st_mtime <= 600:
                    continue
                for name in os.listdir(claim):
                    if not eligible(name) or not (entry := snapshot(claim, name)):
                        continue
                    if not active(factory, key):
                        return
                    # A committed upload can outlive a crash before the archive move.
                    # Its five-minute duplicate receipt has expired by recovery time.
                    with factory() as db:
                        committed = db.execute(folders.pickups(key.drop_folder).where(
                            AuditLog.details["claim"].as_string() == label,
                            AuditLog.action.in_(("slicer.stored", "slicer.queued")),
                        ).limit(1)).first()
                    if committed:
                        os.utime(name, dir_fd=claim, follow_symlinks=False)
                        publish(claim, name, processed, RETRY.sub("", name))
                    elif RETRY.match(name):
                        finish(factory, key, label, claim, name, entry, processed, rejected, CRASH)
                    else:
                        prefix = f"retry-{uuid4().hex}-"
                        publish(claim, name, inbox, prefix + fit(name, "", 255 - len(prefix)))
                if not os.listdir(claim):
                    os.rmdir(label, dir_fd=claims)
        except OSError:
            log.warning("Could not recover a drop folder file")


def active(factory, key):
    with factory() as db:
        if not folders.enabled(db) or folders.education_plan():
            return False
        row = db.execute(text("SELECT expires_at FROM api_tokens WHERE id=:id AND drop_folder=:folder "
                              "AND drop_hold IS NOT NULL"), {"id": key.id, "folder": key.drop_folder}).first()
        return row is not None and not api_token_expired(row.expires_at)


def scan(factory, key, previous, current):
    if not active(factory, key):
        return
    with folders.open_folder(key.drop_folder) as (inbox, processed, rejected, claims):
        try:
            fcntl.flock(inbox, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        now = time.time()
        prune(processed, now)
        prune(rejected, now)
        recover(factory, key, inbox, processed, rejected, claims, now)
        if not active(factory, key):
            return
        for name in os.listdir(inbox):
            if not eligible(name) or not (entry := snapshot(inbox, name)):
                continue
            marker = (key.drop_folder, name)
            if previous.get(marker) != entry:
                current[marker] = entry
                continue
            if not active(factory, key):
                return
            label = uuid4().hex
            os.mkdir(label, mode=0o700, dir_fd=claims)
            try:
                with folders.directory(claims, label) as claim:
                    if snapshot(inbox, name) == entry:
                        os.rename(name, name, src_dir_fd=inbox, dst_dir_fd=claim)
                        if snapshot(claim, name) == entry:
                            finish(factory, key, label, claim, name, entry, processed, rejected)
                    if not os.listdir(claim):
                        os.rmdir(label, dir_fd=claims)
            except OSError:
                log.warning("Could not finish a drop folder file")


def poll(previous, factory):
    with factory() as db:
        if not folders.enabled(db) or folders.education_plan():
            return {}
        keys = db.execute(text("SELECT id,drop_folder FROM api_tokens WHERE drop_folder IS NOT NULL "
                               "AND drop_hold IS NOT NULL")).all()
    current = {}
    for key in keys:
        try:
            scan(factory, key, previous, current)
        except (OSError, ValueError):
            log.warning("Check the drop folder and its permissions for key %s", key.id)
    return current


async def run():
    from core.db import SessionLocal
    previous = {}
    while True:
        await asyncio.sleep(5)
        try:
            previous = await asyncio.to_thread(poll, previous, SessionLocal)
        except Exception as exc:
            previous = {}
            log.warning("Drop folder check failed (%s)", type(exc).__name__)
