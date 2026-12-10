"""Quiet-hours digest selection and upgrade from time-based delivery (2.11.0)."""
from collections import Counter
from datetime import timedelta, timezone
import json
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import select, text, update

from core.db_compat import as_utc_datetime
from core.quiet_hours_deferral_schema import deferred_deliveries as deliveries
from core.recipient_policy import resolve_alert_scope
from modules.notifications import deferred_deliveries, quiet_hours as quiet

# Prevent a burst of stale digests, especially on upgrade with up to 30 days of pending rows.
MAX_HOLD = timedelta(hours=48)


def _org_config(db, org_id, farm):
    if org_id is not None:
        settings = quiet._org_quiet_settings(db, org_id)
        if settings.get("quiet_hours_enabled"):
            return {**quiet._org_window(db, settings),
                    "digest_enabled": settings.get("quiet_hours_digest_enabled") is not False}
    return farm


def _bridge_open_windows(db, farm, now):
    """Remove in 2.13.0. Materialize the open window once, atomically with its cutover."""
    inserted = db.execute(text(
        "INSERT INTO system_config(key,value) VALUES('quiet_hours_digest_cutover',:stamp) "
        "ON CONFLICT(key) DO NOTHING"), {"stamp": json.dumps(now.isoformat())})
    if not inserted.rowcount:
        return
    configs = {None: farm}
    for org_id, raw in db.execute(text("SELECT id, settings_json FROM groups WHERE settings_json IS NOT NULL")):
        settings = quiet._parse_org_settings(raw, org_id)
        if settings.get("quiet_hours_enabled"):
            configs[org_id] = quiet._org_window(db, settings)

    starts = {}
    for owner, config in configs.items():
        if quiet._is_quiet_time_for_config(config, now):
            zone = ZoneInfo(config.get("timezone", "UTC"))
            day = now.astimezone(zone).date()
            for date in (day, day - timedelta(days=1)):
                for start, end in quiet._windows_on(date, *quiet._window_minutes(config), zone):
                    if start <= now < end:
                        starts[owner] = start
    if not starts:
        return

    # 032 has no link to an inbox alert. Count matching copies per recipient/channel
    # within the open window: the inbox insert and the deferral can span a clock tick.
    # Consume each match once so repeated identical alerts keep their multiplicity.
    fields = ("user_id", "alert_type", "severity", "title", "message", "printer_id", "job_id", "spool_id")

    def key(row, channel):
        return (channel, *(row[name] for name in fields))

    recorded = Counter()
    conn = db.connection()
    earliest = min(starts.values())
    predicate, bounds = quiet._alert_window_filter(conn, earliest, now + timedelta(seconds=1))
    for row in db.execute(select(deliveries).where(predicate, deliveries.c.user_id.is_not(None)), bounds).mappings():
        start = starts.get(row["org_id"] if row["org_id"] in configs else None)
        if start and start <= as_utc_datetime(row["created_at"]) < now:
            recorded[key(row, row["channel"])] += 1
    columns = text(",".join((*fields, "created_at")))
    for row in quiet._digest_rows(conn, columns, earliest, now + timedelta(seconds=1), for_delivery=True):
        try:
            eligible, owner = resolve_alert_scope(db, printer_id=row["printer_id"], job_id=row["job_id"],
                                                  spool_id=row["spool_id"])
        except ValueError:
            continue
        scope = owner if owner in configs else None
        created = as_utc_datetime(row["created_at"])
        if row["user_id"] not in eligible or scope not in starts or not starts[scope] <= created < now:
            continue
        pref = db.execute(text("SELECT email,browser_push FROM alert_preferences WHERE user_id=:user_id "
                               "AND alert_type=:alert_type"), row).first()
        for channel, enabled in zip(("email", "push"), pref or ()):
            if not enabled:
                continue
            identity = key(row, channel)
            if recorded[identity]:
                recorded[identity] -= 1
                continue
            db.execute(deliveries.insert().values(**{name: row[name] for name in fields},
                id=uuid.uuid4().hex, created_at=created, org_id=owner, channel=channel,
                scope_key="system" if scope is None else f"org:{scope}"))


def utc_now():
    return quiet.datetime.now(timezone.utc)


def prepare(db):
    """Read fresh settings and the pending scopes once per poll."""
    now = utc_now()
    if not deferred_deliveries.available(db):
        return now, {}, []
    farm = quiet._load_config(db.connection())
    _bridge_open_windows(db, farm, now)
    deferred_deliveries.purge(db, now=now)
    scopes = db.scalars(select(deliveries.c.scope_key).where(deliveries.c.state == "pending")
                        .distinct().order_by(deliveries.c.scope_key)).all()
    db.commit()
    return now, farm, scopes


def ready(db, scope, farm, now):
    """Apply the current effective policy for each owner, keeping the recorded digest grouping."""
    rows = db.execute(text("SELECT d.*, g.settings_json AS recipient_settings, g.id AS recipient_org FROM quiet_hours_deferred_deliveries d "
                           "LEFT JOIN users u ON u.id=d.user_id LEFT JOIN groups g ON g.id=u.group_id "
                           "WHERE d.scope_key=:scope AND d.state='pending' ORDER BY d.created_at DESC,d.id"),
                      {"scope": scope}).mappings().all()
    decisions, result = {}, []
    for row in rows:
        if as_utc_datetime(row["created_at"]) < now - MAX_HOLD:
            deferred_deliveries.mark(db, [row["id"]], "failed", "expired")
            continue
        owner = row["org_id"]
        if owner not in decisions:
            cfg = _org_config(db, owner, farm)
            decisions[owner] = cfg["digest_enabled"], quiet._is_quiet_time_for_config(cfg, now)
        enabled, held = decisions[owner]
        recipient = quiet._parse_org_settings(row["recipient_settings"], row["recipient_org"])
        if not enabled or (recipient.get("quiet_hours_enabled") and recipient.get("quiet_hours_digest_enabled") is False):
            deferred_deliveries.mark(db, [row["id"]], "failed", "digest_disabled")
        elif not held:
            ready_row = dict(row)
            del ready_row["recipient_settings"], ready_row["recipient_org"]
            result.append(ready_row)
    db.commit()
    return result


def claim(db, rows):
    # At most once: a crash after this commit can lose the digest, but a second
    # worker or a restart cannot send any of these rows a second time.
    won_ids = {row["id"] for row in sorted(rows, key=lambda r: r["id"])
               if deferred_deliveries.mark(db, [row["id"]], "sent") == 1}
    db.commit()
    return [row for row in rows if row["id"] in won_ids]


def fail_claimed(db, rows, reason):
    if not rows:
        return
    for row in rows:
        db.execute(update(deliveries).where(deliveries.c.id == row["id"], deliveries.c.state == "sent")
                   .values(state="failed", outcome_reason=reason))
    db.commit()
