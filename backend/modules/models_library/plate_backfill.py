"""One install-wide slice-facts pass. A process exit releases the advisory lock."""
import fcntl
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.audit import log_audit
from . import plate_cache
from .gcode_facts import build_time_hours
from .library_search import _NOT_EDUCATION
from .mesh_isolation import Busy

_IDLE = dict(state="idle", total=0, done=0, not_available=0, skipped=0, started_at=None)
_CANDIDATES = f"FROM print_files f WHERE f.blob_state='present' AND {_NOT_EDUCATION.format(a='f')}"
# nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- _CANDIDATES is a module constant; the id is bound
_FILE = text("SELECT f.id,f.file_hash,f.stored_path,f.blob_state,f.model_id,f.job_id,f.print_time_seconds "
             + _CANDIDATES + " AND f.id=:id")
_MODEL_ELIGIBLE = """
    models.id=f.model_id AND models.print_file_id=f.id AND models.build_time_hours IS NULL
    AND (f.org_id=models.org_id OR (f.org_id IS NULL AND models.org_id IS NULL))
    AND NOT EXISTS (SELECT 1 FROM education_submissions s
                    WHERE s.model_id=models.id OR s.print_file_id=models.print_file_id)
    AND NOT EXISTS (SELECT 1 FROM print_files p JOIN education_upload_operations o ON o.final_path=p.stored_path
                    WHERE p.model_id=models.id OR p.id=models.print_file_id)
"""


def _lock():
    root = plate_cache.cache_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        raise OSError("Plate cache root must be a real directory")
    handle = os.fdopen(os.open(root / "backfill.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _save(state):
    plate_cache._atomic_write(plate_cache.cache_root(), "backfill.json", json.dumps(state).encode())


def _read_state():
    path = plate_cache.cache_root() / "backfill.json"
    try:
        path.lstat()
        raw = plate_cache._read_regular(path, 1024)
        state = json.loads(raw or b"")
        if isinstance(state, dict):
            state.setdefault("skipped", 0)  # progress saved before skipped files were counted
        if (isinstance(state, dict) and state.keys() == _IDLE.keys()
                and state["state"] in ("idle", "running", "complete", "failed", "interrupted")
                and all(type(state[key]) is int and state[key] >= 0 for key in ("total", "done", "not_available", "skipped"))
                and isinstance(state["started_at"], (str, type(None)))):
            return state
    except FileNotFoundError:
        return dict(_IDLE)
    except (OSError, ValueError, RecursionError):
        pass
    return dict(_IDLE, state="interrupted")


def status():
    state = _read_state()
    if state["state"] == "running":
        # Re-read under a shared lock in case the worker finished after our first read.
        try:
            path = plate_cache.cache_root() / "backfill.lock"
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return state
                state = _read_state()
        except OSError:
            pass
        if state["state"] == "running":
            state["state"] = "interrupted"
    return state


def _needs_pass(row):
    suffix = Path(row.stored_path or "").suffix.lower()
    if suffix not in plate_cache.FACTS_EXTENSIONS:
        return False
    if suffix == ".3mf":
        return not plate_cache.has_cached_result(row.file_hash)
    # A plate viewed before the pass may already be cached without its estimates in the library.
    cached = plate_cache.read_facts(row.file_hash)
    if cached is None:
        return not plate_cache.is_unavailable(row.file_hash)
    if cached["version"] != plate_cache.GCODE_FACTS_VERSION or not cached["plates"]:
        return True
    plate = cached["plates"][0]
    return ((row.print_time_seconds is None and plate.get("print_time_seconds") is not None)
            or (row.total_weight_grams is None and plate.get("weight_grams") is not None)
            or (row.layer_height is None and plate.get("layer_height") is not None)
            or (row.model_eligible
                and (row.print_time_seconds is not None or plate.get("print_time_seconds") is not None)))


def _unfinished(db, row):
    return db.execute(text("""
        SELECT 1 FROM jobs j
        WHERE j.status IN ('pending','submitted','scheduled','printing','paused')
          AND (j.print_file_id=:id OR j.id=:job OR (j.print_file_id IS NULL AND
               EXISTS (SELECT 1 FROM models m WHERE m.id=j.model_id AND m.print_file_id=:id)))
        LIMIT 1
    """), {"id": row.id, "job": row.job_id}).first() is not None


def _fill_gcode(engine, row, plate):
    with Session(engine) as db:
        # Use the same writer lock as file scheduling. Recheck after the potentially slow disk read.
        db.execute(text("UPDATE print_files SET stored_path=stored_path WHERE id=:id"), {"id": row.id})
        current = db.execute(_FILE, {"id": row.id}).first()
        if (not current or current.file_hash != row.file_hash or current.stored_path != row.stored_path
                or _unfinished(db, current)):
            return False
        db.execute(text("""
            UPDATE print_files SET print_time_seconds=COALESCE(print_time_seconds,:seconds),
                total_weight_grams=COALESCE(total_weight_grams,:grams), layer_height=COALESCE(layer_height,:height)
            WHERE id=:id
        """), {"seconds": plate["print_time_seconds"], "grams": plate["weight_grams"],
               "height": plate["layer_height"], "id": row.id})
        seconds = current.print_time_seconds if current.print_time_seconds is not None else plate["print_time_seconds"]
        if seconds and current.model_id is not None:
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed predicate, bound values
            db.execute(text(
                "UPDATE models SET build_time_hours=:hours WHERE id=:model "
                "AND EXISTS (SELECT 1 FROM print_files f WHERE f.id=:id AND " + _MODEL_ELIGIBLE + ")"
            ), {"hours": build_time_hours(seconds), "model": current.model_id, "id": row.id})
        db.commit()
        return True


def _run(engine, ids, state, lock):
    try:
        for identifier in ids:
            while True:
                with Session(engine) as db:
                    row = db.execute(_FILE, {"id": identifier}).first()
                    if not row or not row.stored_path:
                        break
                    gcode = Path(row.stored_path).suffix.lower() in (".gcode", ".bgcode")
                    if gcode and _unfinished(db, row):
                        state["skipped"] += 1
                        break
                try:
                    if gcode:
                        facts, reason = plate_cache.facts_result(row, refresh_gcode=True)
                        if facts and not _fill_gcode(engine, row, facts["plates"][0]):
                            state["skipped"] += 1
                    else:
                        _, reason = plate_cache.facts_result(row)
                    if reason:
                        state["not_available"] += 1
                    break
                except Busy as busy:
                    time.sleep(max(1, busy.retry_after))
            state["done"] += 1
            _save(state)
        state["state"] = "complete"
    except Exception:
        state["state"] = "failed"
    finally:
        try:
            _save(state)
        finally:
            lock.close()


def start(db, user):
    lock = _lock()
    if lock is None:
        raise HTTPException(409, "A backfill is already running.")
    try:
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- _CANDIDATES is a module constant; no request value reaches the statement
        ids = [r.id for r in db.execute(text(
            "SELECT f.id,f.file_hash,f.stored_path,f.print_time_seconds,f.total_weight_grams,f.layer_height,"
            "EXISTS (SELECT 1 FROM models WHERE " + _MODEL_ELIGIBLE + ") AS model_eligible "
            + _CANDIDATES + " ORDER BY f.id")) if _needs_pass(r)]
        state = dict(_IDLE, state="running", total=len(ids), started_at=datetime.now(timezone.utc).isoformat())
        log_audit(db, "print_file.plates_backfill_started", "print_file", details={"user_id": user["id"], "count": len(ids)})
        db.commit()
        _save(state)
        Thread(target=_run, args=(db.get_bind(), ids, state.copy(), lock), daemon=True).start()
        return state
    except BaseException:
        lock.close()
        raise
