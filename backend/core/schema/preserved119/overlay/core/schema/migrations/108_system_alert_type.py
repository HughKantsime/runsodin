"""Separate administrator system alerts while preserving existing delivery choices."""
import json
from importlib import import_module

from sqlalchemy import JSON, bindparam, text

from core.schema.migrator import MigrationError, _recorded

MIGRATION_ID = 'python:108-system-alert-type'
started = import_module('core.schema.migrations.093_print_started_alert')
offline = started.offline
PRIOR = started.CURRENT
CURRENT = PRIOR + ('system',)


def prepare_enum(connection):
    """Run under the preceding PostgreSQL writer lock, before the data transaction."""
    if not _recorded(connection, MIGRATION_ID) and offline.shape(connection) == PRIOR:
        connection.exec_driver_sql("ALTER TYPE public.alerttype ADD VALUE 'system'")


def validate(connection):
    expected = offline.CURRENT if connection.dialect.name == 'sqlite' else CURRENT
    if offline.shape(connection) != expected:
        raise MigrationError('Alert enum labels differ')


def _extend_selections(connection, *, automation):
    # Webhooks store JSON text and match legacy spellings. Automation hooks
    # store JSON arrays and dispatch by exact event id, without wildcards.
    if automation:
        rows = connection.exec_driver_sql("SELECT id, CAST(events AS TEXT) FROM automation_hooks")
        update = text("UPDATE automation_hooks SET events=:events WHERE id=:id").bindparams(
            bindparam('events', type_=JSON))
    else:
        rows = connection.exec_driver_sql("SELECT id, alert_types FROM webhooks")
        update = text("UPDATE webhooks SET alert_types=:events WHERE id=:id")
    for row_id, raw in rows.all():
        if not raw:
            continue
        try:
            events = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if not isinstance(events, list) or any(not isinstance(item, str) or not item.strip() for item in events):
            continue
        selected = events if automation else [item.strip().lower() for item in events]
        if 'maintenance_overdue' not in selected or 'system' in selected or (not automation and 'all' in selected):
            continue
        events.append('system')
        connection.execute(update, {'id': row_id, 'events': events if automation else json.dumps(events)})


def apply(connection):
    validate(connection)
    # Match preferences_for: canonical spelling first, then the most recent row.
    connection.exec_driver_sql("""
        INSERT INTO alert_preferences(user_id, alert_type, in_app, browser_push, email, threshold_value)
        SELECT user_id, 'system', in_app, browser_push, email, threshold_value
        FROM (
            SELECT user_id, in_app, browser_push, email, threshold_value,
                   ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY
                       CASE WHEN CAST(alert_type AS TEXT) = 'maintenance_overdue' THEN 0 ELSE 1 END, id DESC) AS priority
            FROM alert_preferences WHERE LOWER(CAST(alert_type AS TEXT)) = 'maintenance_overdue'
        ) AS previous
        WHERE priority = 1 AND NOT EXISTS (
            SELECT 1 FROM alert_preferences p WHERE p.user_id = previous.user_id
            AND LOWER(CAST(p.alert_type AS TEXT)) = 'system'
        )
    """)
    _extend_selections(connection, automation=False)
    _extend_selections(connection, automation=True)
