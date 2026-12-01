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
from core.printer_presence import heartbeat_time, is_online
from core.system_config_values import write_config_text
from modules.notifications import alert_dispatcher
from modules.notifications.alert_policy import offline_outage
from modules.notifications.pause_reminder_settings import read_json
from modules.system.services import periodic_alert_lock

log = logging.getLogger("odin.offline_alerts")
STATE_KEY = "printer_offline_alert_state"
SETTINGS_KEY = "printer_offline_alert_settings"


def settings(db):
    return {"grace_minutes": read_json(db, SETTINGS_KEY).get("grace_minutes", 5)}


def printer_facts(db):
    printers = table("printers", *(column(name) for name in ("id", "is_active", "last_seen", "gcode_state")))
    jobs = table("print_jobs", *(column(name) for name in ("printer_id", "started_at", "ended_at", "status")))
    config = table("system_config", column("key"), column("value"))
    p, j = printers.c, jobs.c
    seen, start, end = p.last_seen, j.started_at, j.ended_at
    if db.get_bind().dialect.name == "sqlite":
        # ORM and monitor timestamps may spell the same instant with or without fractions.
        seen, start, end = func.julianday(seen), func.julianday(start), func.julianday(end)
    printing = exists().where(j.printer_id == p.id, start <= seen, or_(
        end > seen, and_(j.ended_at.is_(None), j.status.in_(("running", "printing")))))
    return db.execute(select(p.id, p.is_active, p.last_seen, p.gcode_state,
                             config.c.value.label("maintenance"), printing.label("printing"))
                      .select_from(printers.outerjoin(config, config.c.key == maintenance_key("") + cast(p.id, String)))
                      .where(p.last_seen.is_not(None))).mappings()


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
                if seen is None or seen > now or is_online(row["gcode_state"], seen, now):
                    continue
                stamp = seen.isoformat()
                outage = offline_outage(previous.get(key), seen, row["gcode_state"], now)
                state[key] = outage
                since = as_utc_datetime(outage["since"])
                if not row["is_active"]:
                    continue
                maintenance = row["maintenance"] or {}
                if isinstance(maintenance, str):
                    maintenance = json.loads(maintenance)
                if (maintenance.get("state") == "hold" or outage["alerted"]
                        or uptime_seconds < grace.total_seconds() or now - since < grace):
                    continue
                running = bool(row["printing"]) or (row["gcode_state"] or "").strip().upper() in {"RUNNING", "PRINTING"}
                plan = alert_dispatcher.stage_alert(
                    db, AlertType.PRINTER_OFFLINE, AlertSeverity.CRITICAL if running else AlertSeverity.WARNING,
                    "", printer_id=row["id"], metadata={"last_seen": stamp, "running": running})
                plans.append(plan)
                outage["alerted"] = True
            if state != previous:
                write_config_text(db, STATE_KEY, json.dumps(state))
        for plan in plans:
            alert_dispatcher.deliver_staged_alert(db, plan)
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
