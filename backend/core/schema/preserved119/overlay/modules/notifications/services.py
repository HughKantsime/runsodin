"""Service-layer entry points other modules may import (the sanctioned cross-module boundary).

Thin, lazy wrappers: the logic stays in the files named in each function.
"""
from modules.notifications import digest_queue  # Public digest queue operations for the report runner.
from modules.notifications.event_selection import selects_event  # Public webhook destination filter.


def allows_webhook_scope(event, org_id):
    from modules.notifications.event_selection import allows_webhook_scope as allows
    return allows(event, org_id)


def read_temperature_alert_settings(db):
    from modules.notifications.temperature_alerts import read_settings
    return read_settings(db)


def store_temperature_alert_settings(db, *args, **kwargs):
    from modules.notifications.temperature_alerts import store_settings
    return store_settings(db, *args, **kwargs)


def validate_temperature_alert_update(*args, **kwargs):
    from modules.notifications.temperature_rules import validate_update
    return validate_update(*args, **kwargs)


def detach_group_outages(db, printer_id):
    """Keep group alerts and queued copies through the first printer's cascading delete."""
    from modules.notifications.alert_policy import _GROUP_PREFIX
    from modules.notifications.models import Alert, external_handoffs

    alerts = Alert.__table__
    db.execute(alerts.update().where(
        alerts.c.printer_id == printer_id, alerts.c.alert_type == 'printer_offline',
        alerts.c.metadata_json['kind'].as_string() == 'group_outage',
    ).values(printer_id=None))
    db.execute(external_handoffs.update().where(
        external_handoffs.c.printer_id == printer_id, external_handoffs.c.alert_type == 'printer_offline',
        external_handoffs.c.message.startswith(_GROUP_PREFIX, autoescape=True),
    ).values(printer_id=None))


def stage_restart_alerts(db, printer_id, printer_name, question):
    from modules.notifications.restart_alerts import stage
    return stage(db, printer_id, printer_name, question)


def resolve_restart_alerts(db, identifiers):
    from modules.notifications.restart_alerts import resolve
    return resolve(db, identifiers)


def read_pause_reminder_settings(db):
    from modules.notifications.pause_reminder_settings import read_settings
    return read_settings(db)


def store_pause_reminder_settings(db, settings):
    from modules.notifications.pause_reminder_settings import store_settings
    return store_settings(db, settings)


def validate_pause_reminder_update(body, current):
    from modules.notifications.pause_reminder_settings import validate_update
    return validate_update(body, current)


def stop_mqtt_client(client, *, wait_for_connack=True):
    from modules.notifications.mqtt_republish import _stop_client
    _stop_client(client, wait_for_connack=wait_for_connack)


def recovery_power_connection(connection):
    from modules.notifications.mqtt_republish import get_power_connection_snapshot
    return get_power_connection_snapshot(connection=connection)


def stage_control_timeout(db, printer_id, job_id, message):
    from core.base import AlertSeverity, AlertType
    from modules.notifications.alert_dispatcher import stage_alert
    return stage_alert(db, AlertType.PRINTER_ERROR, AlertSeverity.WARNING,
                       "Printer command not confirmed", message, printer_id=printer_id,
                       job_id=job_id, metadata={"kind": "control_timeout"})


def stage_demand_shortage(db, org_id, title, message, metadata):
    from core.base import AlertSeverity, AlertType
    from modules.notifications.alert_dispatcher import stage_alert
    return stage_alert(db, AlertType.SPOOL_LOW, AlertSeverity.WARNING, title, message,
                       metadata=metadata, operator_group=org_id)


def deliver_staged_alert(db, plan):
    from modules.notifications.alert_dispatcher import deliver_staged_alert as deliver
    return deliver(db, plan)


def resolve_queue_skips(db, job_ids):
    """A booking ends the current skip reason without changing the user's read state."""
    from sqlalchemy import func, select
    from core.base import AlertType
    from modules.notifications.models import Alert, stored_classification_matches

    latest = select(func.max(Alert.id)).where(
        Alert.job_id.in_(job_ids), stored_classification_matches(Alert.alert_type, AlertType.QUEUE_SKIPPED)
    ).group_by(Alert.job_id, Alert.user_id)
    for alert in db.scalars(select(Alert).where(Alert.id.in_(latest))):
        if isinstance(alert.metadata_json, dict):
            alert.metadata_json = {**alert.metadata_json, "planned": True}
    db.flush()


def note_skipped_pause(db, printer_id, detection_id):
    from sqlalchemy import update
    from modules.notifications.models import Alert
    note = ". Automatic pause skipped: a pause is already pending."
    db.execute(update(Alert).where(Alert.printer_id == printer_id,
                                   Alert.metadata_json["detection_id"].as_integer() == detection_id,
                                   ~Alert.message.endswith(note))
               .values(message=Alert.message + note).execution_options(synchronize_session=False))


def republish_telemetry(printer_id, name, payload):
    from modules.notifications.mqtt_republish import republish_telemetry as publish
    publish(printer_id, name, payload)


def monitor_events():
    """Shared camera registration and print observation handlers for printer monitors."""
    from modules.notifications import event_dispatcher
    return event_dispatcher


def register_start_alert(bus):
    from core.events import JOB_STARTED
    from modules.notifications.print_started import on_job_started
    bus.subscribe(JOB_STARTED, on_job_started)


def notify_start(printer_id, attempt_id):
    from modules.notifications.print_started import notify_start as notify
    notify(printer_id, attempt_id)


def start_bed_cooled_monitor(printer_id, name, print_job_id, observed_end=0):
    from modules.notifications.alert_dispatch import _start_bed_cooled_monitor
    _start_bed_cooled_monitor(printer_id, name, print_job_id, observed_end)


def cancel_bed_cooled_monitor(printer_id):
    from modules.notifications.alert_dispatch import cancel_bed_cooled_monitor as cancel
    cancel(printer_id)


def observe_first_layer(printer_id, current_layer):
    from modules.notifications.first_layer import observe
    observe(printer_id, current_layer)


def check_low_spool(spool_id, before, remaining):
    from modules.notifications.alert_dispatch import check_low_spool as check
    check(spool_id, before, remaining)


def invalidate_quiet_hours():
    from modules.notifications.quiet_hours import invalidate_cache
    invalidate_cache()


def validate_quiet_window(start, end):
    from fastapi import HTTPException
    from datetime import time
    try:
        times = [time.fromisoformat(value) for value in (start, end)]
        if times[0] == times[1] or any(t.strftime("%H:%M") != v for t, v in zip(times, (start, end))):
            raise ValueError
    except (TypeError, ValueError):
        raise HTTPException(422, "Choose different start and end times in 24-hour format.")


def allow_private_alert_channel(db, kind):
    from modules.notifications.alert_channel_network import allow_private
    return allow_private(db, kind)
