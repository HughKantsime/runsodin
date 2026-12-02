"""Case-tolerant repeat suppression shared by API and daemons."""
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import text


def is_print_event(alert_type):
    """Print lifecycle alerts bypass per-recipient repeat suppression."""
    return getattr(alert_type, 'value', alert_type).startswith('print_')


def uses_external_send_claim(alert_type, crossing_key=None):
    """Print lifecycle events can repeat. Crossings and outages have their own identity."""
    kind = getattr(alert_type, 'value', alert_type)
    return not (is_print_event(alert_type) or kind == 'printer_offline'
                or (kind == 'spool_low' and crossing_key is not None))


def error_identity(message):
    message = message or ''
    prefix = re.match(r'^\[[^\]\s:]+:[^\]]+\]', message)
    return prefix.group(0) if prefix else message


def active_resource_duplicate(db, user_id, alert_type, printer_id, spool_id, message=''):
    """Unread/undismissed spool alerts persist; printer identities expire at 6h."""
    if is_print_event(alert_type):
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


def offline_outage(previous, seen, gcode_state, now, last_online):
    """An outage belongs to a printer and its last heartbeat, across all channels."""
    from core.printer_presence import ONLINE_SECONDS

    stamp = seen.isoformat()
    explicit_offline = (gcode_state or "").strip().lower() == "offline"
    heartbeat = {"last_seen": stamp, "last_online": last_online}
    if ("since" in previous and previous.get("last_online") == last_online
            and (previous["last_seen"] == stamp or explicit_offline)):
        return {**heartbeat, "since": previous["since"], "alerted": previous["alerted"]}
    # Explicit disconnects have no timestamp. The earlier of first observation
    # and heartbeat expiry is the first instant we can prove it was offline.
    since = seen + timedelta(seconds=ONLINE_SECONDS)
    if explicit_offline:
        since = min(now, since)
    return {**heartbeat, "since": since.isoformat(), "alerted": False}
