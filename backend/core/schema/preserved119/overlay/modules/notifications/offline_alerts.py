"""Commit individual and grouped outages with their durable heartbeat markers."""
import asyncio
import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, and_, bindparam, cast, column, exists, func, or_, select, table, text

from core.base import AlertSeverity, AlertType
from core.controlled_parts import any_controlled_data, policies
from core.db_compat import as_utc_datetime
from core.job_timeline import OFFLINE_CHECK_PROCESS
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
    printers = table("printers", *(column(name) for name in (
        "id", "is_active", "last_seen", "gcode_state", "api_type", "org_id", "shared", "name", "nickname")))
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
    return db.execute(select(printers,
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


WINDOW = timedelta(minutes=30)
MAKES = {"bambu": "Bambu", "moonraker": "Moonraker", "prusalink": "PrusaLink",
         "elegoo": "Elegoo", "elegoo_cc2": "Elegoo CC2", "octoprint": "OctoPrint",
         "ultimaker": "Ultimaker", "raise3d": "Raise3D", "anycubic_lan": "Anycubic"}


@dataclass
class Outage:
    id: int
    name: str
    since: datetime
    running: bool
    marker: dict


def single(db, item):
    plan = alert_dispatcher.stage_alert(
        db, AlertType.PRINTER_OFFLINE, AlertSeverity.CRITICAL if item.running else AlertSeverity.WARNING,
        "", printer_id=item.id, metadata={"last_seen": item.marker["last_seen"], "running": item.running})
    item.marker["alerted"] = True
    if item.running:
        item.marker["printing_alert"] = True
    return plan


def group_alert(db, items, total, api, others, now, org):
    from modules.printers.services import recent_firmware_changes

    ids = [item.id for item in items]
    running = any(item.running or item.marker.get("printing_alert") for item in items)
    make = MAKES[api]
    minutes = max(1, ceil((items[-1].since - items[0].since).total_seconds() / 60))
    unit = "minute" if minutes == 1 else "minutes"
    sentences = [f"{len(items)} of {total} {make} printers stopped answering within {minutes} {unit} of each other."]
    if others == "offline":
        sentences.append("Other printers stopped answering too.")
    elif others == "online":
        sentences.append("Printers of other makes still answer.")
    changes = recent_firmware_changes(db, ids, now)
    examples = [{"name": item.name, "old": changes[item.id][0], "new": changes[item.id][1]}
                for item in items if item.id in changes][:3]
    if examples:
        names = ", ".join(f"{e['name']} {e['old']} to {e['new']}" for e in examples)
        sentences.append(f"{len(changes)} of them changed firmware in the last 7 days: {names}.")
    sentences.append("Check the network first, then whether the maker released an update. "
                     "Some updates switch off local access.")
    # All members have the same unrestricted owner scope. Keep the first
    # printer for existing hooks and deep links. Delivery checks every member.
    return alert_dispatcher.stage_alert(
        db, AlertType.PRINTER_OFFLINE, AlertSeverity.CRITICAL if running else AlertSeverity.WARNING,
        f"{make} printers stopped reporting", " ".join(sentences), printer_id=ids[0],
        metadata={"kind": "group_outage", "org_id": org, "printer_ids": ids, "make": make, "total": total,
                  "minutes": minutes, "others": others, "running": running,
                  "changed": len(changes), "examples": examples})


def active_groups(previous, now):
    # Older checks only stored the window on each affected printer. Import
    # those once, before dropping markers for printers that recovered.
    groups = {}
    saved = list(previous.get("groups", []))
    saved.extend(row["group"] for row in previous.values()
                 if isinstance(row, dict) and isinstance(row.get("group"), dict))
    for group in saved:
        if now - as_utc_datetime(group["sent"]) <= WINDOW:
            groups[group["org"], group["api"]] = group
    return groups


def stage_group(db, key, fleet, now, grace, groups):
    org, api = key
    members = fleet[key]
    offline = sorted((x for x in members if x), key=lambda x: (x.since, x.id))
    due = [x for x in offline if now - x.since >= grace and not x.marker["alerted"]]
    if not due:
        return
    due_ids = {item.id for item in due}
    group = groups.get(key)
    start = as_utc_datetime(group["start"]) if group else None
    for item in due:
        if item.running:
            yield single(db, item)
        if start and start <= item.since <= start + WINDOW:
            item.marker.update(alerted=True, group=True)
    candidates = [x for x in offline if now - x.since >= grace and not x.marker.get("group")
                  and (not x.marker["alerted"] or x.marker.get("printing_alert"))]
    # Slide past isolated older outages, never join two overlapping windows.
    while len(candidates) >= 3 and len(candidates) * 2 >= len(members):
        start = candidates[0].since
        batch = [x for x in candidates if x.since - start <= WINDOW]
        if len(batch) < 3 or len(batch) * 2 < len(members) or not any(x.id in due_ids for x in batch):
            candidates.pop(0)
            continue
        other = [x for (owner, kind), printers in fleet.items() if owner == org and kind != api for x in printers]
        others = None
        if any(x and batch[-1].since - WINDOW <= x.since <= start + WINDOW for x in other):
            others = "offline"
        elif None in other:
            others = "online"
        yield group_alert(db, batch, len(members), api, others, now, org)
        groups[key] = {"org": org, "api": api, "start": start.isoformat(), "sent": now.isoformat()}
        for item in batch:
            item.marker.update(alerted=True, group=True)
        candidates = candidates[len(batch):]
    pending = [x for x in offline if not x.marker["alerted"] and now - x.since < grace]
    for item in due:
        if item.marker["alerted"]:
            continue
        if (not item.running and now - item.since < grace + timedelta(minutes=2)
                and any(x.since - item.since <= WINDOW for x in pending)):
            continue
        yield single(db, item)


def check(session_factory, *, uptime_seconds, now=None):
    plans = []
    with session_factory() as db:
        with periodic_alert_lock(), db.begin():
            now = now or datetime.now(timezone.utc)
            grace = timedelta(minutes=settings(db)["grace_minutes"])
            previous = read_json(db, STATE_KEY)
            groups = active_groups(previous, now)
            state = {}
            gap_printers = []
            eligible = []
            affected_orgs = set()
            ready = uptime_seconds >= grace.total_seconds()
            for row in printer_facts(db):
                key = str(row["id"])
                seen = heartbeat_time(row["last_seen"])
                if seen is None or seen > now:
                    continue
                prior = previous.get(key, {})
                offline = not is_online(row["gcode_state"], seen, now)
                outage = {}
                if offline:
                    outage, is_new = offline_outage(prior, seen, row["gcode_state"], now, row["last_online"])
                    if is_new or outage.get("gap_pending"):
                        gap_printers.append(row["id"])
                held = maintenance_hold(row["maintenance"]) if row["maintenance_key"] else False
                if held is None:
                    outage["invalid_maintenance"] = True
                    if not prior.get("invalid_maintenance"):
                        log.warning("Ignoring invalid maintenance setting for printer %s", key)
                if held or not row["is_active"]:
                    outage["out_of_service"] = True
                elif offline and prior.get("out_of_service"):
                    outage["since"] = now.isoformat()
                if outage.get("group"):
                    outage["group"] = True
                if outage:
                    state[key] = outage
                if not ready or outage.get("out_of_service"):
                    continue
                since = as_utc_datetime(outage["since"]) if offline else None
                running = bool(row["printing"]) or (row["gcode_state"] or "").strip().upper() in {"RUNNING", "PRINTING"}
                item = Outage(row["id"], row["nickname"] or row["name"], since, running, outage) if offline else None
                api = "bambu" if row["api_type"] is None else row["api_type"].strip().lower()
                # Shared and access-restricted printers keep the existing single
                # recipient and redaction rules. Never mention them in a group.
                recent = min(seen, since) if offline else seen
                due = item is not None and not outage["alerted"] and now - since >= grace
                if api in MAKES and not row["shared"] and now - recent <= timedelta(days=1):
                    eligible.append((row["org_id"], api, row["id"], item, due))
                    if due:
                        affected_orgs.add(row["org_id"])
                elif due:
                    plans.append(single(db, item))
            # Policy checks can inspect several jobs per printer. Skip them
            # entirely for organizations where no notification is due.
            fleet = defaultdict(list)
            controlled = affected_orgs and any_controlled_data(db)
            for org, api, pid, item, due in eligible:
                if org not in affected_orgs:
                    continue
                if controlled and policies(db, "printer_names", pid):
                    if due:
                        plans.append(single(db, item))
                else:
                    fleet[org, api].append(item)
            for key in fleet:
                plans.extend(stage_group(db, key, fleet, now, grace, groups))
            if groups:
                state["groups"] = list(groups.values())
            if gap_printers:
                conn = db.connection()
                try:
                    # Without an outer BEGIN, SQLite can commit the first savepoint on release.
                    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
                        conn.exec_driver_sql("BEGIN")
                    with db.begin_nested():
                        # The reader ignores kind for gaps. There is no neutral kind,
                        # and 'resumed' makes no claim that a pause is open.
                        db.execute(text("""
                            INSERT INTO printer_pause_log (printer_id, kind, occurred_at, gap_before, print_job_id, process)
                            SELECT printer_id, 'resumed', :at, 1, id, :process FROM print_jobs
                            WHERE printer_id IN :printers AND ended_at IS NULL
                              AND status IN ('running', 'printing', 'paused')
                        """).bindparams(bindparam("printers", expanding=True)),
                                   {"printers": gap_printers, "at": now.astimezone(timezone.utc).replace(tzinfo=None),
                                    "process": OFFLINE_CHECK_PROCESS})
                except Exception as exc:
                    # Some SQLite errors (disk full, I/O) end the whole transaction, not just
                    # the savepoint. The alerts staged above are gone then: fail the check
                    # so the next one redoes everything, instead of saving state without them.
                    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
                        raise
                    log.warning("Could not record offline print gaps: %s", type(exc).__name__)
                    for printer in gap_printers:
                        state[str(printer)]["gap_pending"] = True
                else:
                    for printer in gap_printers:
                        state[str(printer)].pop("gap_pending", None)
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
