"""System module entry points for other modules."""
from .backup_failure_alerts import is_admin_database_alert
from .update_check import run_check


def check_for_scheduled_update(db, started):
    run_check(db, started=started)
