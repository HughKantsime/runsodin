"""Disposable PostgreSQL restore artifacts: journal, targeted cleanup and a stale sweep.

Every ``odin_validate_*`` database a restore or backup validation creates is journaled
as ``<backups>/.odin-stage-journal/<name>`` before it is created (the preserved029 child
journals its own through a statement hook). Normal paths drop and forget their entries;
a killed child is cleaned up by its parent; anything a killed parent left behind is
swept at startup and before each restore once it is older than ``STALE_SECONDS``.
"""
from __future__ import annotations

import fcntl
from importlib import import_module
import json
import logging
import os
from pathlib import Path
from pkgutil import iter_modules
import re
import shutil
import stat
import tempfile
import time

JOURNAL = ".odin-stage-journal"
STALE_SECONDS = 6 * 3600
_TEMP_SUFFIX = re.compile(r"[a-z0-9_]{8}")
_POSIX_TEMP_DIRS = (Path("/tmp"), Path("/var/tmp"), Path("/usr/tmp"))
logger = logging.getLogger(__name__)
_NAME = re.compile(r"odin_validate_[0-9a-f]{20}")
# Disposable working files and the preserved029 child work directories.
_STALE_FILE = re.compile(r"\.odin-(?:canonical-schema|restore-list|trusted025|upgraded027|upgraded029)-[A-Za-z0-9_]+(?:\.dump)?")
_STALE_DIR = re.compile(r"\.odin-preserved(?:029|034|035|036|037|038|039|040|043|044|045|046|053|055|056|057|060|062|065|066|086|090|104|119)-[0-9a-f]{20}")
_QUARANTINED = re.compile(r"failed_restore_\d{8}_\d{6}_\d{6}\.(?:dump|json)")
QUARANTINE_RETENTION_DAYS = 30


def journal_dir(backups: Path) -> Path:
    path = Path(backups) / JOURNAL
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    facts = path.lstat()
    if not stat.S_ISDIR(facts.st_mode) or facts.st_uid != os.getuid() or stat.S_IMODE(facts.st_mode) & 0o077:
        from modules.system.backup_service import BackupValidationError
        raise BackupValidationError("Restore stage journal directory is unsafe")
    return path


def _journal_records(backups: Path):
    """Yield name, mtime, parent (empty for an unknown child parent), and confirmation."""
    folder = journal_dir(backups)
    for entry in folder.iterdir():
        name, separator, parent = entry.name.partition(".")
        if _NAME.fullmatch(name) and (not separator or _NAME.fullmatch(parent)) and entry.is_file():
            yield name, entry.lstat().st_mtime, parent or None, True
        elif _STALE_DIR.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
            for child in entry.iterdir():
                intent = child.name.endswith(".intent")
                name = child.name[:-7] if intent else child.name
                if _NAME.fullmatch(name) and child.is_file():
                    yield name, child.lstat().st_mtime, "", not intent


def journal_entries(backups: Path, *, confirmed_only: bool = False, children_only: bool = False) -> dict[str, float]:
    """Journaled names and their mtimes. An intent alone never confirms ownership."""
    entries = {}
    for name, mtime, parent, confirmed in _journal_records(backups):
        if (confirmed or not confirmed_only) and (parent is not None or not children_only):
            entries[name] = min(entries.get(name, mtime), mtime)
    return entries


def _sweep_child_journals(backups: Path, cutoff: float, deferred: set[str]) -> None:
    """Forget stale intent-only entries (never dropped) and remove stale empty child journals.

    A child journal is touched only when it and everything in it are older than ``cutoff``,
    so a running child's fresh (possibly still empty) directory is never removed.
    """
    folder = journal_dir(backups)
    for entry in folder.iterdir():
        if not (_STALE_DIR.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink()):
            continue
        children = list(entry.iterdir())
        if entry.lstat().st_mtime >= cutoff or any(child.lstat().st_mtime >= cutoff for child in children):
            continue
        for child in children:
            if child.name.endswith(".intent") and child.name[:-7] not in deferred and child.is_file():
                child.unlink(missing_ok=True)
        if not any(entry.iterdir()):
            entry.rmdir()


def record(backups: Path, name: str, *, parent: str | None = None) -> None:
    if not _NAME.fullmatch(name) or (parent is not None and not _NAME.fullmatch(parent)):
        raise ValueError("unsafe stage database name")
    folder = journal_dir(backups)
    # A single directory entry records both ownership and the creating stage.
    filename = name if parent is None else f"{name}.{parent}"
    descriptor = os.open(folder / filename, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    directory = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def forget(backups: Path, name: str) -> None:
    if not _NAME.fullmatch(name):
        return
    folder = journal_dir(backups)
    (folder / name).unlink(missing_ok=True)
    for child in folder.iterdir():
        prefix, _, parent = child.name.partition(".")
        if prefix == name and _NAME.fullmatch(parent) and child.is_file():
            child.unlink(missing_ok=True)
        elif _STALE_DIR.fullmatch(child.name) and child.is_dir() and not child.is_symlink():
            (child / name).unlink(missing_ok=True); (child / (name + ".intent")).unlink(missing_ok=True)
            if not any(child.iterdir()):
                child.rmdir()


_INSUFFICIENT_PRIVILEGE = "42501"
_OBJECT_IN_USE = "55006"


def drop_database(connection, name: str, *, attempts: int = 5) -> None:
    """DROP DATABASE IF EXISTS on an autocommit maintenance connection, robustly.

    WITH (FORCE) ends lingering sessions of the maintenance role. On PostgreSQL a
    non-superuser's FORCE refuses outright while an autovacuum worker (which a fresh
    bulk restore invites) is processing the database, whereas a plain DROP DATABASE
    cancels autovacuum itself; so a refusal falls back to the plain form, and a plain
    drop that finds a session still attached retries FORCE.
    """
    import time
    from sqlalchemy.exc import DBAPIError
    if not _NAME.fullmatch(name):
        raise ValueError("Unsafe restore database name")
    quoted = '"' + name + '"'
    statements = ("DROP DATABASE IF EXISTS " + quoted + " WITH (FORCE)", "DROP DATABASE IF EXISTS " + quoted)
    for attempt in range(attempts):
        for statement in statements:
            try:
                connection.exec_driver_sql(statement)
                return
            except DBAPIError as exc:
                state = getattr(exc.orig, "sqlstate", None)
                if state not in (_INSUFFICIENT_PRIVILEGE, _OBJECT_IN_USE) or attempt == attempts - 1 and statement is statements[-1]:
                    raise
        time.sleep(0.2 * (attempt + 1))


def drop_databases(maintenance_url: str, maintenance_password_file: str | None, names) -> list[str]:
    names = sorted(name for name in set(names) if _NAME.fullmatch(name))
    if not names:
        return []
    from core.database_config import create_database_engine
    engine = create_database_engine(maintenance_url, role="restore", password_file=maintenance_password_file).execution_options(isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            for name in names:
                drop_database(connection, name)
    finally:
        engine.dispose()
    return names


def existing_databases(maintenance_url: str, maintenance_password_file: str | None) -> frozenset[str]:
    """Names of the odin_validate_* databases that exist right now."""
    from sqlalchemy import text
    from core.database_config import create_database_engine
    engine = create_database_engine(maintenance_url, role="restore", password_file=maintenance_password_file)
    try:
        with engine.connect() as connection:
            rows = connection.execute(text("SELECT datname FROM pg_database WHERE datname LIKE 'odin\\_validate\\_%'")).scalars()
            return frozenset(name for name in rows if _NAME.fullmatch(name))
    finally:
        engine.dispose()


def drop_and_forget(backups: Path, maintenance_url: str, maintenance_password_file: str | None, names) -> list[str]:
    dropped = drop_databases(maintenance_url, maintenance_password_file, names)
    for name in dropped:
        forget(backups, name)
    return dropped


def _quarantined_at(record_path: Path, archive: Path) -> float | None:
    import json
    from datetime import datetime
    try:
        failed_at = json.loads(record_path.read_text(encoding="utf-8")).get("failed_at")
        return datetime.fromisoformat(failed_at).timestamp()
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        return archive.lstat().st_mtime
    except OSError:
        return None


ROLLBACK_RETENTION_DAYS = 7
_ROLLBACK = re.compile(r"rollback_\d{8}_\d{6}_\d{6}\.dump")


def _sweep_rollbacks(backups: Path, cutoff: float) -> list[str]:
    """Pre-restore rollback dumps older than ROLLBACK_RETENTION_DAYS, keeping the newest one
    and never one an in-progress restore names for its recovery."""
    import json
    protected = set()
    manifest = backups.parent / "restore-pending-postgres.json"
    try:
        named = json.loads(manifest.read_text(encoding="utf-8")).get("rollback_backup")
        if isinstance(named, str):
            protected.add(named)
    except (OSError, ValueError, AttributeError):
        if manifest.exists():
            return []  # An unreadable manifest may name any of them: keep all.
    dumps = sorted((entry for entry in backups.iterdir() if _ROLLBACK.fullmatch(entry.name) and stat.S_ISREG(entry.lstat().st_mode)),
                   key=lambda entry: entry.lstat().st_mtime)
    removed = []
    for entry in dumps[:-1]:
        if entry.name not in protected and entry.lstat().st_mtime < cutoff:
            entry.unlink(missing_ok=True); removed.append(entry.name)
    return removed


def _sweep_quarantine(backups: Path, cutoff: float) -> list[str]:
    removed = []
    stems = {entry.name.rsplit(".", 1)[0] for entry in backups.iterdir()
             if _QUARANTINED.fullmatch(entry.name) and stat.S_ISREG(entry.lstat().st_mode)}
    for stem in sorted(stems):
        record_path, archive = backups / (stem + ".json"), backups / (stem + ".dump")
        orphan = record_path.is_file() and not archive.is_file()
        when = _quarantined_at(record_path, archive)
        if orphan or (when is not None and when < cutoff):
            for path in (archive, record_path):
                if path.is_file():
                    path.unlink(missing_ok=True); removed.append(path.name)
    return removed


def _remove_stale_temp_dir(entry: Path, cutoff: float) -> bool:
    facts = entry.lstat()
    if not stat.S_ISDIR(facts.st_mode) or facts.st_uid != os.getuid() or facts.st_mtime >= cutoff:
        return False
    fd = os.open(entry, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False  # A restore parent still holds this source cache.
        current = os.fstat(fd)
        if (not os.path.samestat(facts, current) or current.st_uid != os.getuid()
                or current.st_mtime >= cutoff or not os.path.samestat(current, entry.lstat())):
            return False
        # On the supported POSIX platforms rmtree walks by fd and does not follow links.
        shutil.rmtree(entry)
        return True
    finally:
        os.close(fd)


def _preserved_temp_roots():
    try:
        yield Path(tempfile.gettempdir())
    except FileNotFoundError:
        pass  # tempfile found no root accepting new files; still sweep the child default.
    # Frozen children omit all three temp environment variables. Check directory
    # access without allocating a probe file: a full volume still needs cleanup.
    # The child's final cwd fallback is its private control folder, which the
    # supervisor removes. The server's cwd is unrelated.
    for candidate in _POSIX_TEMP_DIRS:
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK | os.X_OK):
            yield candidate
            return


def _preserved_temp_policy():
    # Discover the installed bundles lazily: frozen sources also import this module.
    from core import schema

    age = STALE_SECONDS
    prefixes = set()
    for bundle in iter_modules(schema.__path__):
        if re.fullmatch(r"preserved[0-9]{3}", bundle.name):
            try:
                # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- name comes from iter_modules over the installed core.schema package and must fullmatch preserved[0-9]{3}; no request, database or config input
                package = import_module(f"core.schema.{bundle.name}")
            except Exception as exc:
                logger.warning("Could not import restore bundle %s (%s)", bundle.name, type(exc).__name__)
                continue
            age = max(age, 2 * getattr(package, "MAX_SECONDS", 0))
            prefixes.update((f"odin-{bundle.name}-sources", f"{bundle.name}-child"))
    return age, prefixes


def _sweep_preserved_temp(now: float) -> list[str]:
    removed = []
    seen = set()
    try:
        age, prefixes = _preserved_temp_policy()
        cutoff = now - age
        for root in _preserved_temp_roots():
            try:
                facts = root.stat()
                identity = (facts.st_dev, facts.st_ino)
                if identity in seen:
                    continue
                seen.add(identity)
                entries = list(root.iterdir())
            except OSError as exc:
                logger.warning("Could not scan restore temp folder %s (%s)", root, type(exc).__name__)
                continue
            for entry in entries:
                prefix, _, suffix = entry.name.rpartition("-")
                if prefix not in prefixes or not _TEMP_SUFFIX.fullmatch(suffix):
                    continue
                try:
                    if _remove_stale_temp_dir(entry, cutoff):
                        removed.append(entry.name)
                except Exception as exc:
                    if isinstance(exc, FileNotFoundError) and not os.path.lexists(entry):
                        continue  # Its owner removed the folder itself: nothing is left to clean.
                    logger.warning("Could not remove restore temp folder %s (%s)", entry.name, type(exc).__name__)
    except Exception as exc:
        logger.warning("Could not scan the restore temp folder (%s)", type(exc).__name__)
    return removed


def _report_removed(databases, files) -> dict[str, list[str]]:
    swept = {"databases": list(databases), "files": sorted(files)}
    if databases or files:
        try:
            print(json.dumps({"stale_restore_artifacts_removed": swept}, sort_keys=True))
        except Exception as exc:
            logger.warning("Could not report restore cleanup (%s)", type(exc).__name__)
    return swept


def sweep_temp_after_restore() -> None:
    _report_removed([], _sweep_preserved_temp(time.time()))


def sweep_stale(backups: Path, maintenance_url: str, maintenance_password_file: str | None, *, older_than: float = STALE_SECONDS, now: float | None = None, drop=None) -> dict[str, list[str]]:
    """Drop journaled stage databases and remove working files older than ``older_than``."""
    backups = Path(backups)
    now = time.time() if now is None else now
    removed = _sweep_preserved_temp(now)
    if not backups.is_dir():
        return _report_removed([], removed)
    cutoff = now - older_than
    records = list(_journal_records(backups))
    parents = {name: parent for name, _, parent, _ in records if parent}
    children = {name for name, _, parent, _ in records if parent is not None}
    top_level = {name for name, _, parent, _ in records if parent is None}
    # A legacy child journal has no parent ID. Every bare top-level entry is
    # a possible stage, even if a different child's intent also names it.
    possible_stages = top_level | set(parents.values())
    stale = {name for name, mtime, _, confirmed in records if confirmed and mtime < cutoff}
    drop_batch = drop or (lambda names: drop_databases(maintenance_url, maintenance_password_file, names))
    attempted = (top_level - children) & stale
    dropped = list(drop_batch(sorted(attempted))) if attempted else []
    deferred = set()
    if children and possible_stages and (attempted or children & stale):
        # A partial drop is inconclusive. Even a reported success must be absent
        # from pg_database before its child can be dropped and forgotten.
        present = existing_databases(maintenance_url, maintenance_password_file)
        blocked = (attempted - set(dropped)) | present
        dropped = [name for name in dropped if name not in present]
        blocked_stages = possible_stages.intersection(blocked)
        for name in children:
            if name in parents:
                if parents[name] in blocked:
                    deferred.add(name)
            elif blocked_stages - {name}:
                deferred.add(name)
    pending = (children & stale) - deferred
    if pending:
        finished = drop_batch(sorted(pending))
        dropped.extend(finished)
        deferred.update(pending - set(finished))
    _sweep_child_journals(backups, cutoff, deferred)
    for name in dropped:
        forget(backups, name)
    # Quarantined restores: kept QUARANTINE_RETENTION_DAYS from the quarantine (the record's
    # failed_at, else the archive's mtime, which the quarantine resets); orphan records
    # whose archive is gone are removed at once.
    removed.extend(_sweep_quarantine(backups, now - QUARANTINE_RETENTION_DAYS * 86400))
    removed.extend(_sweep_rollbacks(backups, now - ROLLBACK_RETENTION_DAYS * 86400))
    for entry in backups.iterdir():
        facts = entry.lstat()
        if facts.st_mtime >= cutoff:
            continue
        if _STALE_FILE.fullmatch(entry.name) and stat.S_ISREG(facts.st_mode):
            entry.unlink(missing_ok=True); removed.append(entry.name)
        elif _STALE_DIR.fullmatch(entry.name) and stat.S_ISDIR(facts.st_mode):
            shutil.rmtree(entry, ignore_errors=True); removed.append(entry.name)
    return _report_removed(dropped, removed)
