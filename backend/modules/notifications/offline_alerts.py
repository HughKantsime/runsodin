"""One alert per printer outage, committed with its durable heartbeat marker."""
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, and_, cast, column, exists, func, or_, select, table

from core.base import AlertSeverity, AlertType
from core.db_compat import as_utc_datetime
from core.printer_maintenance import maintenance_key
from core.printer_presence import OFFLINE_STATE_KEY, heartbeat_time, is_online, last_online_key
from core.system_config_values import write_config_text
from modules.notifications import alert_dispatcher
from modules.notifications.alert_policy import offline_outage
from modules.notifications.pause_reminder_settings import read_json
from modules.system.services import periodic_alert_lock

log = logging.getLogger("odin.offline_alerts")
STATE_KEY = OFFLINE_STATE_KEY
SETTINGS_KEY = "printer_offline_alert_settings"


def settings(db):
    return {"grace_minutes": read_json(db, SETTINGS_KEY).get("grace_minutes", 5)}


def printer_facts(db):
    printers = table("printers", *(column(name) for name in ("id", "is_active", "last_seen", "gcode_state")))
    scheduled = table("jobs", *(column(name) for name in ("printer_id", "actual_start", "actual_end", "status"))).c
    jobs = table("print_jobs", *(column(name) for name in ("printer_id", "started_at", "ended_at", "status")))
    config = table("system_config", column("key"), column("value"))
    online = config.alias("online_heartbeat")
    p, j = printers.c, jobs.c

    def instant(value):
        # SQLite timestamps may spell the same instant with or without fractions.
        return func.julianday(value) if db.get_bind().dialect.name == "sqlite" else value

    seen = instant(p.last_seen)
    printing = exists().where(j.printer_id == p.id, instant(j.started_at) <= seen, or_(
        instant(j.ended_at) > seen, and_(j.ended_at.is_(None), j.status.in_(("running", "printing")))))
    manual_print = exists().where(scheduled.printer_id == p.id, instant(scheduled.actual_start) <= seen, or_(
        instant(scheduled.actual_end) > seen, and_(scheduled.actual_end.is_(None), cast(scheduled.status, String) == "printing")))
    return db.execute(select(p.id, p.is_active, p.last_seen, p.gcode_state,
                             online.c.value.label("last_online"),
                             config.c.key.label("maintenance_key"), config.c.value.label("maintenance"),
                             or_(printing, manual_print).label("printing"))
                      .select_from(printers.outerjoin(config, config.c.key == maintenance_key("") + cast(p.id, String))
                                   .outerjoin(online, online.c.key == last_online_key(cast(p.id, String))))
                      .where(p.last_seen.is_not(None))).mappings()


def maintenance_hold(value):
    """Return None for malformed settings so the caller can warn once."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict) or value.get("state") not in ("ok", "warn", "hold"):
        return None
    return value["state"] == "hold"


def check(session_factory, *, uptime_seconds, now=None):
    plans = []
    with session_factory() as db:
        with periodic_alert_lock(), db.begin():
            now = now or datetime.now(timezone.utc)
            grace = timedelta(minutes=settings(db)["grace_minutes"])
            previous = read_json(db, STATE_KEY)
            state = {}
            for row in printer_facts(db):
                key = str(row["id"])
                seen = heartbeat_time(row["last_seen"])
                if seen is None or seen > now:
                    continue
                prior = previous.get(key, {})
                offline = not is_online(row["gcode_state"], seen, now)
                outage = offline_outage(prior, seen, row["gcode_state"], now, row["last_online"]) if offline else {}
                held = maintenance_hold(row["maintenance"]) if row["maintenance_key"] else False
                if held is None:
                    outage["invalid_maintenance"] = True
                    if not prior.get("invalid_maintenance"):
                        log.warning("Ignoring invalid maintenance setting for printer %s", key)
                if held or not row["is_active"]:
                    outage["out_of_service"] = True
                elif offline and prior.get("out_of_service"):
                    outage["since"] = now.isoformat()
                if outage:
                    state[key] = outage
                if not offline or outage.get("out_of_service") or outage["alerted"]:
                    continue
                if uptime_seconds < grace.total_seconds() or now - as_utc_datetime(outage["since"]) < grace:
                    continue
                running = bool(row["printing"]) or (row["gcode_state"] or "").strip().upper() in {"RUNNING", "PRINTING"}
                plan = alert_dispatcher.stage_alert(
                    db, AlertType.PRINTER_OFFLINE, AlertSeverity.CRITICAL if running else AlertSeverity.WARNING,
                    "", printer_id=row["id"], metadata={"last_seen": seen.isoformat(), "running": running})
                plans.append(plan)
                outage["alerted"] = True
            if state != previous:
                write_config_text(db, STATE_KEY, json.dumps(state))
        for plan in plans:
            try:
                alert_dispatcher.deliver_staged_alert(db, plan)
            except Exception as exc:
                db.rollback()
                # Provider exceptions can include recipient details in their message or cause.
                safe_error = RuntimeError(type(exc).__name__)
                log.warning("Offline alert delivery failed for printer %s", plan.printer_id,
                            exc_info=(RuntimeError, safe_error, exc.__traceback__))
    return len(plans)


async def run(interval=30):
    from core.db import SessionLocal
    started = time.monotonic()
    while True:
        try:
            await asyncio.to_thread(check, SessionLocal, uptime_seconds=time.monotonic() - started)
        except Exception:
            log.warning("Printer offline check failed", exc_info=True)
        await asyncio.sleep(interval)
