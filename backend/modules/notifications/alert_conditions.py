"""Read-only indications of whether an alert's condition still holds."""
import json
import math
from datetime import datetime, timezone

from core.base import SpoolStatus
from core.printer_presence import heartbeat_time, is_online
from core.rbac import get_org_scope, should_filter_org
from modules.printers.services import alert_printer_presence
from modules.system.services import alert_task_stages, is_admin_database_alert

DASHBOARD_TYPES = ("print_failed", "spool_low", "maintenance_overdue")


def dashboard_query(query, *, include_pauses=False):
    """Use exactly the same unread subset for both totals and links, before paging."""
    from modules.notifications.models import Alert, stored_classification_matches
    kinds = (*DASHBOARD_TYPES, "print_paused") if include_pauses else DASHBOARD_TYPES
    query = query.filter(Alert.is_read.is_(False), Alert.is_dismissed.is_not(True),
                         stored_classification_matches(Alert.alert_type, *kinds))
    # Older database and disk warnings used the maintenance type.
    maintenance = query.filter(stored_classification_matches(Alert.alert_type, "maintenance_overdue"))
    excluded = [aid for aid, meta in maintenance.with_entities(Alert.id, Alert.metadata_json)
                if is_admin_database_alert(meta)]
    return query.filter(Alert.id.not_in(excluded)) if excluded else query


def current_dashboard_alerts(rows, active):
    """Keep unknown warnings, but require a confirmed pause and take only its newest reminder."""
    seen = set()
    for row in rows:
        condition = active.get(row.id)
        if row.alert_type.lower() == "print_paused":
            if condition is not True or row.printer_id is None or row.printer_id in seen:
                continue
            seen.add(row.printer_id)
        if condition is not False:
            yield row


def conditions(db, rows, user):
    """An old notification can outlive the recipient's access to a printer or spool."""
    org = get_org_scope(user)
    scoped = should_filter_org(user, org)

    def visible(row):
        if not scoped:
            return True
        if row.spool and row.spool.org_id not in (None, org):
            return False
        return not row.printer or row.printer.shared or row.printer.org_id in (None, org)

    rows = [row for row in rows if visible(row)]
    now = datetime.now(timezone.utc)
    printers = {row.printer_id: row.printer for row in rows
                if row.alert_type.lower() == "maintenance_overdue" and row.printer and row.printer.is_active
                and isinstance(row.metadata_json, dict) and row.metadata_json.get("kind") == "maintenance_task"}
    stages = alert_task_stages(db, printers, now)
    groups = {}
    for row in rows:
        meta = row.metadata_json
        if isinstance(meta, dict) and meta.get("kind") == "group_outage":
            ids = meta.get("printer_ids")
            groups[row.id] = ids if isinstance(ids, list) and all(
                type(i) is int and 0 < i < 2**63 for i in ids) else []
    ids = {pid for members in groups.values() for pid in members}
    offline = {p.id: _offline(p, now) for p in alert_printer_presence(db, ids, org, scoped)} if ids else {}
    result = {}
    for row in rows:
        if row.id in groups:
            states = {offline.get(pid) for pid in groups[row.id]}
            result[row.id] = True if True in states else False if states == {False} else None
        else:
            result[row.id] = _condition(row, stages, now)
    return result


def _offline(printer, now):
    state = (printer.gcode_state or "").strip().upper()
    if state == "OFFLINE":
        return True
    seen = heartbeat_time(printer.last_seen)
    return not is_online(state, seen, now) if seen and seen <= now else None


def _condition(row, stages, now):
    kind = row.alert_type.lower()
    meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    if kind == "spool_low":
        if row.spool and row.spool.status in (SpoolStatus.EMPTY, SpoolStatus.ARCHIVED):
            return False
        threshold = meta.get("threshold_g")
        grams = row.spool.remaining_weight_g if row.spool else None
        if (type(threshold) in (int, float) and 0 < threshold < math.inf
                and grams is not None and 0 <= grams < math.inf):
            return row.spool.status == SpoolStatus.ACTIVE and grams < threshold
        return None

    if kind == "print_paused" and row.job and row.job.status in ("completed", "failed", "cancelled"):
        return False
    printer = row.printer
    if not printer or not printer.is_active:
        return None
    if kind == "maintenance_overdue" and meta.get("kind") == "maintenance_task":
        task = meta.get("task_id")
        if type(task) is int or (task is None and meta.get("default") is True):
            stage = stages.get((printer.id, task))
            if stage and meta.get("stage") in ("overdue", "due_soon"):
                # Service that was due soon and is now overdue still needs doing.
                return stage == "overdue" or stage == meta["stage"]
        return None

    if kind == "printer_offline":
        return _offline(printer, now)
    state = (printer.gcode_state or "").strip().upper()
    if not is_online(state, printer.last_seen, now):
        return None
    if kind == "printer_error" and meta.get("source") == "bambu_hms" and meta.get("code"):
        try:
            errors = json.loads(printer.hms_errors or "null")
        except ValueError:
            return None
        if isinstance(errors, list) and all(isinstance(e, dict) and e.get("code") for e in errors):
            return any(e["code"] == meta["code"] for e in errors)
        return None
    if kind not in ("print_paused", "printer_error"):
        return None
    from modules.printers.services import display_state
    current = display_state(state, printer.state_needs_attention, printer.api_type)
    if current == "unknown":
        return None
    if kind == "print_paused":
        return current == "paused"
    # A historical error code, control timeout or temperature warning
    # cannot be resolved from a generic printer state.
    if not meta:
        return current == "needs_attention"
    return None
