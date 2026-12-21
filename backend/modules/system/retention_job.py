"""Run the saved retention policy once per farm day, only after opt-in."""
import asyncio
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from core.audit import log_audit
from core.farm_time import farm_zone
from core.retention_cleanup import run_retention_cleanup
from core.system_config_values import read_config_mapping

log = logging.getLogger("odin.retention")


def _now():
    return datetime.now(timezone.utc)


def _claim(db, now, zone):
    policy = read_config_mapping(db, "data_retention")
    if policy.get("auto_cleanup") is not True:
        return None
    zone = zone or farm_zone(db)
    local = now.astimezone(zone)
    day = local.date().isoformat()
    if local.hour < 3:
        return None
    enabled = db.execute(text(
        "SELECT CAST(value AS TEXT) FROM system_config WHERE key='data_retention_enabled_at'"
    )).scalar_one()
    scheduled = local.replace(hour=3, minute=0, second=0, microsecond=0, fold=0)
    if datetime.fromisoformat(json.loads(enabled)) >= scheduled:
        return None

    previous = db.execute(text(
        "SELECT CAST(value AS TEXT) FROM system_config WHERE key='data_retention_last_run'"
    )).scalar_one_or_none()
    # A backwards zone change must not reopen an earlier date.
    if previous and json.loads(previous)["date"] >= day:
        return None
    running = {"date": day, "started_at": now.isoformat(), "farm_timezone": zone.key, "state": "running"}
    # Compare the exact value read above. Two first inserts or two replacements
    # can race, but only one can return a row. Also reject a new opt-in.
    claimed = db.execute(text("""
        INSERT INTO system_config (key, value)
        SELECT 'data_retention_last_run', :running FROM system_config
        WHERE key='data_retention_enabled_at' AND CAST(value AS TEXT)=:enabled
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        WHERE CAST(system_config.value AS TEXT)=:previous
        RETURNING CAST(value AS TEXT)
    """), {"running": json.dumps(running), "previous": previous, "enabled": enabled}).scalar()
    if not claimed:
        return None
    db.commit()
    return running, claimed, enabled


def _still_enabled(db, enabled):
    # The claim must survive a crash. Recheck the same opt-in under the policy
    # lock after that commit, before cleanup can read any replacement periods.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    else:
        db.execute(text("SELECT key FROM system_config WHERE key='data_retention' FOR UPDATE"))
    current = db.execute(text(
        "SELECT CAST(value AS TEXT) FROM system_config WHERE key='data_retention_enabled_at'"
    )).scalar()
    return current == enabled and read_config_mapping(db, "data_retention").get("auto_cleanup") is True


def check_daily(engine, *, clock=_now, zone=None):
    with Session(engine) as db:
        claim = _claim(db, clock(), zone)
        if not claim:
            return None
        running, claimed, enabled = claim
        outcome = {**running, "state": "failed", "deleted": {}, "refused": []}
        try:
            if not _still_enabled(db, enabled):
                outcome["state"] = "conflict"
            else:
                result = run_retention_cleanup(db)
                if isinstance(result, JSONResponse):
                    if result.status_code == 409:
                        outcome["state"] = "conflict"
                else:
                    outcome.update(state=result["status"], deleted=result["deleted"], refused=list(result["refused"]))
        except Exception:
            db.rollback()
        outcome["finished_at"] = clock().isoformat()
        # A late finish cannot overwrite the following day's claim.
        db.execute(text("""
            UPDATE system_config SET value=:result
            WHERE key='data_retention_last_run' AND CAST(value AS TEXT)=:running
        """), {"result": json.dumps(outcome), "running": claimed})
        log_audit(db, "retention_auto_cleanup", details=outcome)
        db.commit()
        return outcome


async def run():
    from core.db import current_engine
    while True:
        try:
            await asyncio.to_thread(check_daily, current_engine())
        except Exception:
            log.warning("Could not check or record the nightly retention run")
        await asyncio.sleep(60)
