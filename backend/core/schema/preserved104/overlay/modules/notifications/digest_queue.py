"""Selection and claims for held quiet-hours deliveries."""
from datetime import timedelta, timezone
import json
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text, update

from core.db_compat import as_utc_datetime
from core.recipient_policy import available_outage_ids
from modules.notifications.alert_policy import group_fields, unpack_message
from core.quiet_hours_deferral_schema import deferred_deliveries as deliveries
from modules.notifications import deferred_deliveries, quiet_hours as quiet

# Prevent a burst of stale digests, especially on upgrade with up to 30 days of pending rows.
MAX_HOLD = timedelta(hours=48)


def utc_now():
    return quiet.datetime.now(timezone.utc)


def _containing_window(config, when):
    if not quiet._is_quiet_time_for_config(config, when):
        return None
    zone = ZoneInfo(config.get("timezone", "UTC"))
    day = when.astimezone(zone).date()
    for date in (day, day - timedelta(days=1)):
        for start, end in quiet._windows_on(date, *quiet._window_minutes(config), zone):
            if start <= when < end:
                return start, end


def _observed_window(db, owner, config, now):
    """Remember the end the runner or dispatcher actually saw while this owner was quiet.

    A later edit can place an earlier end in the past. Recomputing that end
    from the edited settings alone would backdate the digest.
    """
    key = f"digest-observed:{owner if owner is not None else 'system'}"
    raw = db.scalar(text("SELECT value FROM system_config WHERE key=:key"), {"key": key})
    observed = tuple(map(as_utc_datetime, json.loads(raw) if isinstance(raw, str) else raw)) if raw else None
    current = _containing_window(config, now)
    if current and current != observed:
        db.execute(text("INSERT INTO system_config(key,value,updated_at) VALUES(:key,:bounds,:now) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at "
                        "WHERE system_config.updated_at <= excluded.updated_at"),
                   {"key": key, "bounds": json.dumps([v.isoformat() for v in current]), "now": now})
    return current, observed


def observe_suppression(db, owner, scope, now):
    if scope == "system":
        config = quiet._load_config(db)
    else:
        config = quiet._org_window(db, quiet._org_quiet_settings(db, owner))
    _observed_window(db, owner, config, now)


def prepare(db):
    now = utc_now()
    if not deferred_deliveries.available(db):
        return []
    # Even after a long shutdown, close old pending rows as expired on this pass.
    deferred_deliveries.purge(db, now=now, include_pending=False)
    db.execute(text("DELETE FROM system_config WHERE key LIKE 'digest-observed:%' AND updated_at < :cutoff"),
               {"cutoff": now - MAX_HOLD})
    scopes = db.scalars(select(deliveries.c.scope_key).where(deliveries.c.state == "pending")
                        .distinct().order_by(deliveries.c.scope_key)).all()
    db.commit()
    return scopes


def _policies(db, scope, rows):
    farm = quiet._load_config(db.connection())
    owners = {r["org_id"] for r in rows}
    recorded = None if scope == "system" else int(scope.removeprefix("org:"))
    settings = {org: quiet._org_quiet_settings(db, org) for org in owners | {recorded} if org is not None}
    enabled = farm["digest_enabled"] if recorded is None else settings[recorded].get("quiet_hours_digest_enabled") is not False
    configs = {owner: quiet._org_window(db, settings[owner]) if settings.get(owner, {}).get("quiet_hours_enabled")
               else farm for owner in owners}
    return enabled, configs


def _eligibility(db, scope, rows, now):
    enabled, configs = _policies(db, scope, rows)
    windows = {owner: _observed_window(db, owner, cfg, now) for owner, cfg in configs.items()}
    for row in rows:
        ids, message = unpack_message(row["alert_type"], row["message"])
        if ids:
            row = {**row, "message": message, **group_fields(ids)}
        created = as_utc_datetime(row["created_at"])
        owner = row["org_id"]
        current, observed = windows[owner]
        if created < now - MAX_HOLD:
            yield row, "expired"
        elif not enabled:
            yield row, "digest_disabled"
        elif current:
            yield row, "quiet"
        else:
            if row.get("printer_ids"):
                remaining = available_outage_ids(db, row["printer_ids"], owner, now=now)
                if not remaining:
                    yield row, "outage_resolved_or_unavailable"
                    continue
                row = {**row, "printer_id": remaining[0], **group_fields(remaining)}
            ended = row.get("window_ended_at", now)
            bounds = _containing_window(configs[owner], created)
            if observed and created < observed[1]:
                bounds = _containing_window(configs[owner], observed[0])
                if bounds == observed and observed[1] <= now:
                    ended = observed[1]
            elif bounds and bounds[1] <= now:
                ended = bounds[1]
            yield {**row, "window_ended_at": ended}, None


def _ready_rows(db, scope, rows, now):
    ready = []
    for row, reason in _eligibility(db, scope, rows, now):
        if reason is None:
            ready.append(row)
        elif reason != "quiet":
            deferred_deliveries.mark(db, [row["id"]], "failed", reason)
    return ready


def ready(db, scope, now):
    rows = db.execute(select(deliveries).where(deliveries.c.scope_key == scope, deliveries.c.state == "pending")
                      .order_by(deliveries.c.created_at.desc(), deliveries.c.id)).mappings().all()
    result = _ready_rows(db, scope, rows, now)
    db.commit()
    return result


def claim(db, rows):
    # Re-read time and settings immediately before the conditional updates. A
    # slow delivery to another recipient can span the start of a new window.
    rows = _ready_rows(db, rows[0]["scope_key"], rows, utc_now())
    # At most once: a crash after this commit can lose the digest, but a second
    # worker or a restart cannot send any of these rows a second time.
    won_ids = set()
    for row in sorted(rows, key=lambda r: r["id"]):
        # A runner may have read this row before another worker paused webhook
        # fan-out. Only claim the version whose destination results we read.
        result = db.execute(update(deliveries).where(
            deliveries.c.id == row["id"], deliveries.c.state == "pending",
            deliveries.c.outcome_reason.is_not_distinct_from(row.get("outcome_reason")),
        ).values(state="sent", outcome_reason=None, delivered_at=func.current_timestamp()))
        if result.rowcount:
            won_ids.add(row["id"])
    db.commit()
    return [row for row in rows if row["id"] in won_ids]


def delivery_window(db, rows, webhook_attempts=None):
    """Recheck claimed rows and return only those still eligible for this send."""
    now = utc_now()
    ready, stopped = [], set()
    for row, reason in _eligibility(db, rows[0]["scope_key"], rows, now):
        if reason is None:
            ready.append(row)
            continue
        stopped.add(row["id"])
        if reason == "quiet":
            results = webhook_attempts and webhook_attempts[row["id"]]
            _update_claimed(db, row, state="pending", delivered_at=None,
                            outcome_reason=json.dumps(results) if results else None)
        else:
            _update_claimed(db, row, state="failed", outcome_reason=reason)
    if stopped:
        db.commit()
    return now, ready, stopped


def _update_claimed(db, row, **values):
    db.execute(update(deliveries).where(deliveries.c.id == row["id"], deliveries.c.state == "sent")
               .values(**values))


def fail_claimed(db, rows, reason):
    if not rows:
        return
    for row in rows:
        _update_claimed(db, row, state="failed", outcome_reason=reason)
    db.commit()
