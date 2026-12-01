"""System module entry points for other modules."""
from .backup_failure_alerts import is_admin_database_alert
from .update_check import run_check


def check_for_scheduled_update(db, started):
    run_check(db, started=started)


def remove_deleted_printer_target(db, printer_id):
    """A replacement printer can reuse the deleted printer's numeric ID on SQLite."""
    from .models import MaintenanceTask

    tasks = (db.query(MaintenanceTask).filter_by(applies_to="printers")
             .order_by(MaintenanceTask.id).with_for_update())
    for task in tasks:
        if printer_id in (task.applies_to_values or []):
            task.applies_to_values = [pid for pid in task.applies_to_values if pid != printer_id]


def periodic_alert_lock():
    """Serialize fleet alert scans across the API workers on this host."""
    from .backup_service import restore_lock
    from .maintenance_alerts import LOCK_PATH
    return restore_lock(LOCK_PATH)
