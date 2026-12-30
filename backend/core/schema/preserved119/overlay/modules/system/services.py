"""System module entry points for other modules."""
from .backup_failure_alerts import is_admin_database_alert
from .update_check import run_check


def maintenance_log_export(db, user, printer_id, date_from, date_to):
    from .maintenance_status import maintenance_log_rows
    return maintenance_log_rows(db, user, printer_id, date_from, date_to)


def alert_task_stages(db, printers, now):
    from .maintenance_status import alert_task_stages as stages
    return stages(db, printers, now)


def check_disk_space(session_factory):
    from .disk_space_alerts import check_disk_space as check
    check(session_factory)


def check_for_scheduled_update(db, started):
    run_check(db, started=started)


def remove_deleted_printer_target(db, printer_id):
    """Remove the retired printer from tasks that target specific printers."""
    from .models import MaintenanceTask

    tasks = (db.query(MaintenanceTask).filter_by(applies_to="printers")
             .order_by(MaintenanceTask.id).with_for_update())
    for task in tasks:
        if printer_id in (task.applies_to_values or []):
            task.applies_to_values = [pid for pid in task.applies_to_values if pid != printer_id]


def periodic_alert_lock(path=None):
    """Serialize fleet alert scans across the API workers on this host."""
    from .backup_service import restore_lock
    from .maintenance_alerts import LOCK_PATH
    return restore_lock(path or LOCK_PATH)


async def run_periodic_alert_check(check, logger, interval=3600, startup_delay=60):
    import asyncio
    await asyncio.sleep(startup_delay)
    while True:
        try:
            await asyncio.to_thread(check)
        except Exception:
            logger.exception("Periodic alert check failed")
        await asyncio.sleep(interval)
