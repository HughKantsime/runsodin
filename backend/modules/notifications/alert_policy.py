"""Case-tolerant repeat suppression shared by API and daemons."""
import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from core.db_compat import sql


OPT_IN_TYPES = frozenset({"first_layer_done", "print_started"})


def is_print_event(alert_type):
    """Print lifecycle alerts bypass per-recipient repeat suppression."""
    return getattr(alert_type, 'value', alert_type).startswith('print_')


def has_own_identity(alert_type, crossing_key=None):
    """Outages and threshold crossings have producer-owned identities."""
    kind = getattr(alert_type, 'value', alert_type)
    return kind == 'printer_offline' or (kind == 'spool_low' and crossing_key is not None)


def uses_external_send_claim(alert_type, crossing_key=None):
    return not (is_print_event(alert_type) or has_own_identity(alert_type, crossing_key))


def uses_daily_destination_claim(alert_type, *, printer_id=None, job_id=None, metadata=None):
    """Queue and per-printer maintenance alerts repeat at most once per 24 h per destination."""
    kind = getattr(alert_type, 'value', alert_type).lower()
    meta = metadata if isinstance(metadata, dict) else {}
    if kind in ('queue_skipped', 'queue_failed_start') and job_id:
        return True
    return kind == 'maintenance_overdue' and bool(printer_id) and meta.get('kind') != 'maintenance_task'


def external_claim_spec(alert_type, *, org_id, printer_id, job_id, spool_id, title, message, metadata=None):
    """Return (identity, window_offset) for per-recipient external send claims."""
    kind = getattr(alert_type, 'value', alert_type).lower()
    meta = metadata if isinstance(metadata, dict) else {}
    if kind in ('queue_skipped', 'queue_failed_start') and job_id:
        return ['job_reason', kind, org_id, job_id, meta.get('reason')], '-24 hours'
    if kind == 'maintenance_overdue' and printer_id and meta.get('kind') != 'maintenance_task':
        return ['printer_maintenance', kind, org_id, printer_id], '-24 hours'
    return [kind, org_id, printer_id, job_id, spool_id, title, message], '-5 minutes'


def uses_active_resource_rule(alert_type, printer_id, spool_id):
    """Which in-app alerts use an unread resource match instead of the daemon's global window."""
    if is_print_event(alert_type) or has_own_identity(alert_type):
        return False
    kind = getattr(alert_type, 'value', alert_type).lower()
    return ((kind == 'spool_low' and spool_id is not None)
            or (kind == 'printer_error' and printer_id is not None))


def error_identity(message):
    message = message or ''
    prefix = re.match(r'^\[[^\]\s:]+:[^\]]+\]', message)
    return prefix.group(0) if prefix else message


def active_resource_duplicate(db, user_id, alert_type, printer_id, spool_id, message=''):
    """Unread/undismissed spool alerts persist; printer identities expire at 6h."""
    if not uses_active_resource_rule(alert_type, printer_id, spool_id):
        return False
    kind = getattr(alert_type, 'value', alert_type).lower()
    params = {'user': user_id, 'kind': kind}
    if kind == 'spool_low' and spool_id is not None:
        return db.execute(text(
            "SELECT 1 FROM alerts WHERE user_id=:user AND LOWER(CAST(alert_type AS TEXT))=:kind "
            "AND is_read IS FALSE AND is_dismissed IS FALSE AND spool_id=:spool LIMIT 1"),
            {**params, 'spool': spool_id}).first() is not None
    if kind == 'printer_error' and printer_id is not None:
        rows = db.execute(text(
            "SELECT message FROM alerts WHERE user_id=:user AND LOWER(CAST(alert_type AS TEXT))=:kind "
            "AND is_read IS FALSE AND is_dismissed IS FALSE "
            "AND printer_id=:printer AND created_at>:cutoff"),
            {**params, 'printer': printer_id,
             'cutoff': datetime.now(timezone.utc) - timedelta(hours=6)})
        identity = error_identity(message)
        return any(error_identity(row[0]) == identity for row in rows)
    return False


def daemon_window_duplicate(db, alert_type, printer_id, job_id, spool_id, title, message):
    """The daemon's shared five-minute window also gates in-app rows and webhooks."""
    if uses_active_resource_rule(alert_type, printer_id, spool_id):
        return False
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only the dialect clock expression is interpolated; all alert data is bound.
    return db.execute(text(f"""
        SELECT id FROM alerts
        WHERE LOWER(CAST(alert_type AS TEXT)) = :atype
          AND (printer_id = :pid OR (printer_id IS NULL AND :pid IS NULL))
          AND (job_id = :jid OR (job_id IS NULL AND :jid IS NULL))
          AND (spool_id = :sid OR (spool_id IS NULL AND :sid IS NULL))
          AND title = :title AND (message = :message OR (message IS NULL AND :message IS NULL))
          AND created_at > {sql.now_offset('-5 minutes')}
        LIMIT 1
    """), {"atype": alert_type.lower(), "pid": printer_id, "jid": job_id, "sid": spool_id,
           "title": title, "message": message}).first() is not None


def outage_ids(alert_type, metadata):
    if (alert_type == "printer_offline" and isinstance(metadata, dict)
            and metadata.get("kind") == "group_outage"):
        return tuple(metadata.get("printer_ids") or ())
    return ()


def stage_outage_ids(db, kind, metadata, printer_id, org_id):
    from core.recipient_policy import outage_available
    ids = outage_ids(kind, metadata)
    if ids and (ids[0] != printer_id or not outage_available(db, ids, org_id)):
        raise ValueError("Group alert resources changed")
    return ids


def group_fields(ids):
    return {"printer_ids": list(ids), "printer_count": len(ids)} if ids else {}


# Neither delivery queue has a metadata column. Keep the membership with
# the immutable copy, including for users who opted out of the inbox.
_GROUP_PREFIX = "odin:group_outage:1:"


def queued_message(message, ids):
    return _GROUP_PREFIX + json.dumps([ids, message]) if ids else message


def unpack_message(kind, message):
    if kind == "printer_offline" and message and message.startswith(_GROUP_PREFIX):
        ids, copy = json.loads(message[len(_GROUP_PREFIX):])
        return tuple(ids), copy
    return (), message


def offline_outage(previous, seen, gcode_state, now, last_online):
    """Return the outage marker and whether this heartbeat starts a new outage."""
    from core.printer_presence import ONLINE_SECONDS

    stamp = seen.isoformat()
    explicit_offline = (gcode_state or "").strip().lower() == "offline"
    heartbeat = {"last_seen": stamp, "last_online": last_online}
    if ("since" in previous and previous.get("last_online") == last_online
            and (previous["last_seen"] == stamp or explicit_offline)):
        return {**heartbeat, "since": previous["since"], "alerted": previous["alerted"],
                **{k: previous[k] for k in ("group", "printing_alert", "gap_pending") if k in previous}}, False
    # Explicit disconnects have no timestamp. The earlier of first observation
    # and heartbeat expiry is the first instant we can prove it was offline.
    since = seen + timedelta(seconds=ONLINE_SECONDS)
    if explicit_offline:
        since = min(now, since)
    return {**heartbeat, "since": since.isoformat(), "alerted": False}, True
