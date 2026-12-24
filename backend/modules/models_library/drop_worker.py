"""Poll local slicer folders. All untrusted names stay relative to open directories."""
import asyncio
import errno
import fcntl
import logging
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from sqlalchemy import text
from starlette.datastructures import UploadFile
from starlette.requests import Request

from core import drop_folders as folders
from core.audit_actor import RequestAuditScope, bind_verified_actor
from core.dependencies import api_token_expired
from core.models import AuditLog, SystemConfig
from core.slicer_tokens import SlicerRefusal, audit
from modules.models_library.upload_storage import ALLOWED_PRINT_FILE_EXTENSIONS

log = logging.getLogger("odin.drop")
RETRY = re.compile(r"^retry-[0-9a-f]{32}-")
QUIET_SECONDS = 15
PROBE_INTERVAL = 600
WRITING = "This file was still being written. Export it again."
HELD = ("This file changed after ODIN picked it up. Its job was put on hold. "
        "Check the job or export the file again.")
CHECK_JOB = "This file changed after ODIN picked it up. Check the job now."
STORED = "This file changed after ODIN picked it up, and the copy ODIN saved is still in your library."
REFUSED = "ODIN refused this file before a restart. Export it again if you still need it."
INTERRUPTED = "ODIN stopped while refusing this file. Export it again if you still need it."
LINKED = "This file has other links. Export a separate copy into the drop folder."
CRASH = "ODIN could not finish picking up this file after two attempts."


@dataclass
class Drop:
    key_id: int
    folder: str
    claim: str
    file: UploadFile
    check: Callable[[], None]
    failure: str | None = None
    file_id: int | None = None
    job_id: int | None = None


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


def prune(folder, parent, now, failures):
    folder.validate()
    for name in os.listdir(parent):
        try:
            entry = snapshot(parent, name)
        except OSError as exc:
            failures.append(("stat", exc.errno))
            continue
        if entry and entry[-1] < (now - 7 * 86400) * 1e9:
            folder.validate()
            try:
                os.unlink(name, dir_fd=parent)
            except OSError:
                failures.append(("prune", entry[0], entry[1]))


def fit(name, suffix, limit):
    ext = Path(name).suffix
    stem = os.fsencode(name[:-len(ext)])[:limit - len(ext) - len(suffix)]
    return stem.decode("utf-8", "ignore") + suffix + ext


def write_note(destination, note, reason):
    fd = os.open(note, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640, dir_fd=destination)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write(reason + "\n")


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
        if reason:
            write_note(destination, note, reason)
        os.unlink(name, dir_fd=source)
        return
    raise FileExistsError("Too many files with the same name")


def submit(factory, key, label, file, failure, check):
    from modules.models_library.routes.slicer import receive
    # Supply only the local context required for the existing license and audit checks.
    request = Request({"type": "http", "method": "POST", "path": "/slicer/api/files/local", "headers": []})
    scope = RequestAuditScope(None)
    with factory() as db:
        scope.register(db)
        try:
            drop = Drop(key.id, key.drop_folder, label, file, check, failure)
            result = asyncio.run(receive(request, db, upload=True, drop=drop))
            reason = None if result.status_code == 201 else result.body.decode("utf-8")
            return reason, drop, getattr(request.state, "slicer_actor", None)
        finally:
            scope.clear()


def changed_after_pickup(factory, drop, actor):
    from modules.jobs.services import hold_before_start
    scope = RequestAuditScope(None)
    with factory() as db:
        scope.register(db)
        try:
            bind_verified_actor(db, actor)
            reason = STORED
            if drop.job_id is not None:
                held = hold_before_start(db, drop.job_id)
                reason = HELD if held else CHECK_JOB
            audit(db, actor, "changed_after_pickup", drop.file_id,
                  reason="job_not_waiting" if reason == CHECK_JOB else None)
            db.commit()
            return reason
        finally:
            scope.clear()


def finish(factory, key, label, claim, name, expected, processed, rejected, failure=None):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=claim)
    with os.fdopen(fd, "rb") as stream:
        if identity(os.fstat(fd)) != expected or snapshot(claim, name) != expected:
            return
        original = RETRY.sub("", name)
        upload = UploadFile(stream, filename=original, size=expected[2])

        def check():
            if identity(os.fstat(fd)) != expected or snapshot(claim, name) != expected:
                raise SlicerRefusal(409, WRITING)

        reason, drop, actor = submit(factory, key, label, upload, failure, check)
        if snapshot(claim, name) != expected or identity(os.fstat(fd)) != expected:
            reason = WRITING if reason is not None else changed_after_pickup(factory, drop, actor)
            # Never change timestamps on an unrelated inode or a linked file.
            info = os.stat(name, dir_fd=claim, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                return
            if not os.path.samestat(os.fstat(fd), info) or info.st_nlink != 1:
                publish(claim, name, rejected, original, reason)
                return
        # Retention starts at disposition, even when an old export was copied in.
        os.utime(name, dir_fd=claim, follow_symlinks=False)
        publish(claim, name, rejected if reason else processed, original, reason)


def find_twin(info, name, inbox, processed, rejected):
    """Only a destination publish() could have chosen completes an interrupted move."""
    if info.st_nlink != 2:
        return None
    original = RETRY.sub("", name)
    for parent in (processed, rejected, inbox):
        for candidate in os.listdir(parent):
            if not eligible(candidate):
                continue
            try:
                other = os.stat(candidate, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not os.path.samestat(info, other):
                continue
            prefix = RETRY.match(candidate) if parent == inbox else None
            target = original
            if prefix:
                target = prefix[0] + fit(name, "", 255 - len(prefix[0]))
            limit = 255 - len(".reason.txt") if parent == rejected else 255
            suffix = re.search(r"(-[1-9][0-9]{0,3})\.[^.]+$", candidate)
            if candidate == fit(target, "", limit) or (suffix and candidate == fit(target, suffix[1], limit)):
                return parent, candidate
    return None


def last_pickup(factory, key, label):
    with factory() as db:
        return db.execute(folders.pickups(key.drop_folder).add_columns(
            AuditLog.details["arrival"].as_string().label("arrival"),
            AuditLog.details["reason"].as_string().label("reason"),
        ).where(AuditLog.details["claim"].as_string() == label).limit(1)).first()


def pickup_reason(last):
    if last and last.action == "slicer.refused":
        return REFUSED
    if last and last.action == folders.CHANGED:
        if last.reason == "job_not_waiting":
            return CHECK_JOB
        return STORED if last.arrival == "library" else HELD


def recover(factory, key, inbox, processed, rejected, claims, now, failures):
    # The exclusive inbox lock proves no other live worker owns these claims.
    for label in os.listdir(claims):
        if not re.fullmatch("[0-9a-f]{32}", label):
            continue
        try:
            with folders.directory(claims, label) as claim:
                if now - os.fstat(claim).st_mtime <= 600:
                    continue
                for name in os.listdir(claim):
                    if not eligible(name):
                        continue
                    info = os.stat(name, dir_fd=claim, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    if not active(factory, key):
                        return
                    original = RETRY.sub("", name)
                    if info.st_nlink > 1:
                        twin = find_twin(info, name, inbox, processed, rejected)
                        if not twin:
                            publish(claim, name, rejected, original, LINKED)
                            continue
                        parent, candidate = twin
                        if parent == rejected:
                            reason = pickup_reason(last_pickup(factory, key, label)) or INTERRUPTED
                            try:
                                write_note(rejected, candidate + ".reason.txt", reason)
                            except FileExistsError:
                                pass
                        os.unlink(name, dir_fd=claim)
                        continue
                    # A committed upload can outlive a crash before the archive move.
                    # Its five-minute duplicate receipt has expired by recovery time.
                    last = last_pickup(factory, key, label)
                    if last:
                        reason = pickup_reason(last)
                        os.utime(name, dir_fd=claim, follow_symlinks=False)
                        publish(claim, name, rejected if reason else processed, original, reason)
                    elif RETRY.match(name):
                        finish(factory, key, label, claim, name, identity(info), processed, rejected, CRASH)
                    else:
                        prefix = f"retry-{uuid4().hex}-"
                        publish(claim, name, inbox, prefix + fit(name, "", 255 - len(prefix)))
                if not os.listdir(claim):
                    os.rmdir(label, dir_fd=claims)
        except OSError as exc:
            failures.append(("recover", exc.errno))


def active(factory, key):
    with factory() as db:
        if not folders.enabled(db) or folders.education_plan():
            return False
        row = db.execute(text("SELECT expires_at FROM api_tokens WHERE id=:id AND drop_folder=:folder "
                              "AND drop_hold IS NOT NULL"), {"id": key.id, "folder": key.drop_folder}).first()
        return row is not None and not api_token_expired(row.expires_at)


def record_health(factory, key, failures, folder=None):
    """Keep a shared warning and reserve probes even when the inbox lock fails."""
    name = folders.HEALTH + key.drop_folder
    now = time.time()
    issues = [list(item) for item in sorted(set(failures), key=str)]

    def due(state):
        last = state.get("probed")
        return (folder is not None and (bool(issues) or state.get("unsupported", False))
                and (last is None or now - last >= PROBE_INTERVAL))

    with factory() as db:
        row = db.get(SystemConfig, name)
        if row and row.value["issues"] == issues and not due(row.value):
            return
        # Only changes need a database lock. Re-read under it, then release
        # it before touching the file system, even on a broken mount.
        if not db.execute(text("UPDATE api_tokens SET id=id WHERE id=:id AND drop_folder=:folder "
                               "AND drop_hold IS NOT NULL"), {"id": key.id, "folder": key.drop_folder}).rowcount:
            return
        row = db.get(SystemConfig, name, populate_existing=True)
        previous = row.value if row else {}
        probe = due(previous)
        state = {**previous, "issues": issues}
        if probe:
            state["probed"] = now
        db.merge(SystemConfig(key=name, value=state))
        db.commit()
        for issue in issues:
            if issue not in previous.get("issues", []):
                log.warning("Drop folder check failed for key %s (%s)", key.id, issue[0])
    if probe:
        folder.validate()
        try:
            folders.probe(folder.claims)
            unsupported = False
        except OSError:
            unsupported = True
        if unsupported != previous.get("unsupported", False):
            with factory() as db:
                row = db.get(SystemConfig, name, with_for_update=True)
                if row and row.value.get("probed") == now:
                    row.value = {**row.value, "unsupported": unsupported}
                    db.commit()


def scan(factory, key, previous, current):
    if not active(factory, key):
        return
    with folders.open_folder(key.drop_folder) as folder:
        failures = []
        try:
            fcntl.flock(folder.inbox, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return
            failures.append(("lock", exc.errno))
        else:
            try:
                scan_locked(factory, key, previous, current, folder, failures)
            except OSError as exc:
                failures.append(("scan", exc.errno))
        if failures:
            folder.validate()  # Never probe a moved or untrusted directory.
        record_health(factory, key, failures, folder)


def scan_locked(factory, key, previous, current, folder, failures):
    inbox, processed, rejected, claims = folder.inbox, folder.processed, folder.rejected, folder.claims
    now = time.time()
    prune(folder, processed, now, failures)
    prune(folder, rejected, now, failures)
    recover(factory, key, inbox, processed, rejected, claims, now, failures)
    if not active(factory, key):
        return
    for name in os.listdir(inbox):
        if not eligible(name) or not (entry := snapshot(inbox, name)):
            continue
        marker = (key.drop_folder, name)
        now = time.time()
        prior, first_seen = previous.get(marker, (None, now))
        if prior != entry:
            current[marker] = entry, now
            continue
        # A sender's clock can be ahead of ours. Keep the original observation
        # as the limit even if our clock catches up before the next scan.
        if entry[-1] > (now - QUIET_SECONDS) * 1e9 and now - first_seen < QUIET_SECONDS:
            current[marker] = entry, first_seen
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
        except OSError as exc:
            failures.append(("finish", exc.errno))


def poll(previous, factory):
    with factory() as db:
        if not folders.enabled(db) or folders.education_plan():
            return {}
        # Read first: the poll runs every few seconds and must not take the write lock for nothing.
        orphan = {"prefix": folders.HEALTH, "length": len(folders.HEALTH)}
        if db.execute(text(
            "SELECT 1 FROM system_config WHERE substr(key, 1, :length) = :prefix "
            "AND key NOT IN (SELECT :prefix || drop_folder FROM api_tokens WHERE drop_folder IS NOT NULL) LIMIT 1"
        ), orphan).first():
            db.execute(text(
                "DELETE FROM system_config WHERE substr(key, 1, :length) = :prefix "
                "AND key NOT IN (SELECT :prefix || drop_folder FROM api_tokens WHERE drop_folder IS NOT NULL)"
            ), orphan)
            db.commit()
        keys = db.execute(text("SELECT id,drop_folder FROM api_tokens WHERE drop_folder IS NOT NULL "
                               "AND drop_hold IS NOT NULL")).all()
    current = {}
    for key in keys:
        try:
            scan(factory, key, previous, current)
        except (OSError, ValueError) as exc:
            record_health(factory, key, [(type(exc).__name__, getattr(exc, "errno", None))])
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
