"""Minute checks for unplanned work. Only the normal scheduler may make bookings."""
import asyncio
from datetime import timedelta, timezone
import hashlib
import logging

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql, sqlite

from core import deploy_freeze
from core.display_json import display_tray_state
from core.models import SystemConfig
from modules.jobs import not_before

log = logging.getLogger("odin.scheduler")
KEY = "scheduler_auto_plan"
FEATURE = "auto_planning"


def enabled(db):
    return db.execute(select(SystemConfig.value).where(SystemConfig.key == KEY)).scalar_one_or_none() is True


def licensed():
    from license_manager import get_license
    return get_license().has_feature(FEATURE)


def settings(db):
    saved = enabled(db)
    checked = planner.last_check if saved else None
    return {KEY: saved, "scheduler_auto_plan_last_check": checked.replace(tzinfo=timezone.utc) if checked else None}


def set_enabled(db, value):
    if value and not licensed():
        if enabled(db):
            return
        raise HTTPException(403, "Automatic planning requires Pro, Education or Enterprise.",
                            headers={"X-ODIN-License-Feature": FEATURE})
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    table = SystemConfig.__table__
    insert = dialect.insert(table).values(key=KEY, value=value)
    db.execute(insert.on_conflict_do_update(index_elements=[table.c.key], set_={"value": insert.excluded.value}))


# Bound each projection independently. The periodic retry also covers changes
# outside these bounds. Exclude heartbeat timestamps and changing temperatures.
_WAITING = text("""
    SELECT id, updated_at, priority, queue_position, printer_id, target_type, target_filter,
           model_id, print_file_id, quantity, duration_hours, colors_required, filament_type,
           required_tags, not_before, charged_to_org_id, charged_to_user_id
    FROM jobs WHERE status='pending' AND hold IS FALSE AND (not_before IS NULL OR not_before<=:now)
    ORDER BY id DESC LIMIT 4096
""")
_SLOTS = text("""
    SELECT f.printer_id, f.slot_number, f.assigned_spool_id, f.spoolman_spool_id,
           f.filament_type, f.color, f.do_not_feed, f.tray_observation
    FROM filament_slots f JOIN printers p ON p.id=f.printer_id WHERE p.is_active IS TRUE
    ORDER BY f.printer_id, f.slot_number, f.id LIMIT 16384
""")
_INPUTS = (
    text("SELECT id, name, limit_watts FROM power_circuits ORDER BY id LIMIT 4096"),
    text("SELECT printer_id, circuit_id, print_watts FROM power_circuit_printers ORDER BY printer_id LIMIT 4096"),
    text("""SELECT id, org_id, shared, model, machine_type, api_type, gcode_state, tags,
                   bed_clear_minutes, slot_count, ams_reported_units, installed_nozzles, plug_type, plug_auto_on, plug_wake_failed_at
            FROM printers WHERE is_active IS TRUE ORDER BY id LIMIT 4096"""),
    text("""SELECT id, status, printer_id, scheduled_start, scheduled_end, quantity, duration_hours,
                   colors_required FROM jobs WHERE status IN ('scheduled','printing','paused')
            ORDER BY id DESC LIMIT 4096"""),
    text("""SELECT id, printer_id, scheduled_job_id FROM print_jobs
            WHERE status='running' ORDER BY id DESC LIMIT 4096"""),
    text("SELECT printer_id, job_id FROM printer_dispatch_claims ORDER BY printer_id LIMIT 4096"),
    text("""SELECT id, printer_id, org_id, reserved_for_user_id, starts_at, ends_at
            FROM printer_reservations WHERE cancelled_at IS NULL AND ends_at>:now
            ORDER BY starts_at, id LIMIT 4096"""),
    text("""SELECT printer_id, weekly, runs_past_end FROM printer_availability
            WHERE enabled IS TRUE ORDER BY printer_id LIMIT 4096"""),
    text("""SELECT key, value FROM system_config
            WHERE key IN ('scheduler_blackout','attended_hours','farm_timezone','scheduler_job_order',
                          'auto_dispatch_enabled','scheduler_material_mode','scheduler_real_print_times','scheduler_skip_offline_hours',
                          'license_active_selection')
               OR key LIKE 'printer.maintenance.%' OR key LIKE 'plate_clear:%'
            ORDER BY key LIMIT 8192"""),
)


def fingerprint(db, now):
    params = {"now": not_before.sql_cutoff(now, db.get_bind().dialect.name)}
    waiting = db.execute(_WAITING, params).all()
    if not waiting:
        # Changing a limit can displace a booking even with no pending jobs.
        from modules.jobs import power_circuits
        if not power_circuits.enabled() or not db.scalar(text(
                "SELECT 1 FROM jobs j JOIN power_circuit_printers p ON p.printer_id=j.printer_id "
                "WHERE j.status='scheduled' LIMIT 1")):
            return None
    # Hash complete values, not SQLAlchemy's abbreviated row display. Tray
    # readings and the generated ID of an empty slot can change on every poll.
    digest = hashlib.sha256()
    for row in waiting:
        digest.update(repr(tuple(row)).encode())
    for *slot, observation in db.execute(_SLOTS):
        tray = display_tray_state(observation)
        slot.extend(tray.get(key) for key in ("observed", "ams_unit", "rack_filament_sources"))
        digest.update(repr(slot).encode())
    for statement in _INPUTS:
        for row in db.execute(statement, params):
            digest.update(repr(tuple(row)).encode())
    return digest.digest()


class Planner:
    def __init__(self):
        self.last_check = self.last_attempt = self.previous = None
        # Users with only external delivery have no in-app history to check.
        self.external_skips = {}

    def tick(self, db, now=None):
        from modules.jobs import scheduler
        if not enabled(db) or not licensed():
            self.last_check = self.previous = None
            return
        if deploy_freeze.active() is not None:
            return
        now = now or not_before.now_utc()
        current = fingerprint(db, now)
        self.last_check = now
        if current is None:
            self.previous = None
            return
        if current == self.previous and self.last_attempt <= now < self.last_attempt + timedelta(minutes=15):
            return
        result = scheduler.run_scheduler(db, automatic_at=now)
        if result is not None:  # A busy scheduler gives this minute back.
            self.previous, self.last_attempt = current, now


planner = Planner()


def check_queue():
    from core.db import SessionLocal
    with SessionLocal() as db:
        planner.tick(db)


async def run():
    while True:
        # Cancellation doesn't stop a worker thread. Drain its transaction
        # before the lifespan shuts down the services the scheduler uses.
        check = asyncio.create_task(asyncio.to_thread(check_queue))
        try:
            await asyncio.shield(check)
        except asyncio.CancelledError:
            await asyncio.gather(check, return_exceptions=True)
            raise
        except Exception as exc:
            log.warning("Automatic planning failed (%s)", type(exc).__name__)
        await asyncio.sleep(60)
