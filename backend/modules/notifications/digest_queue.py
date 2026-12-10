"""Quiet-hours digest selection and upgrade from time-based delivery (2.11.0)."""
from datetime import timedelta, timezone
import json
from zoneinfo import ZoneInfo

from sqlalchemy import select, text, update

from core.db_compat import as_utc_datetime, sqlite_utc_timestamp
from core.quiet_hours_deferral_schema import deferred_deliveries as deliveries
from core.system_config_values import config_text
from modules.notifications import deferred_deliveries, quiet_hours as quiet

# Prevent a burst of stale digests, especially on upgrade with up to 30 days of pending rows.
MAX_HOLD = timedelta(hours=48)


CUTOVER_KEY = "quiet_hours_digest_cutover"
LEGACY_PREFIX = "digest-window:"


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


def _cutover(db, farm, now):
    """Remove in 2.13.0. Freeze only the legacy window identities, never alert content."""
    inserted = db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:stamp) "
                               "ON CONFLICT(key) DO NOTHING"),
                          {"key": CUTOVER_KEY, "stamp": json.dumps(now.isoformat())})
    if inserted.rowcount:
        configs = {"system": farm}
        for org, raw in db.execute(text("SELECT id,settings_json FROM groups WHERE settings_json IS NOT NULL")):
            settings = quiet._parse_org_settings(raw, org)
            if settings.get("quiet_hours_enabled") and settings.get("quiet_hours_digest_enabled") is not False:
                configs[f"org:{org}"] = quiet._org_window(db, settings)
        for scope, cfg in configs.items():
            if not cfg.get("enabled") or cfg.get("digest_enabled") is False:
                continue
            bounds = _containing_window(cfg, now)
            if not bounds:
                end = quiet.compute_last_window_end(cfg, now)
                if end is None:
                    continue
                bounds = quiet.compute_window_bounds(cfg, end)
            db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:bounds)"),
                       {"key": LEGACY_PREFIX + scope, "bounds": json.dumps([v.isoformat() for v in bounds])})
    stamp = db.scalar(text("SELECT value FROM system_config WHERE key=:key"), {"key": CUTOVER_KEY})
    return as_utc_datetime(config_text(stamp))


def legacy_config(db, org):
    if org is None:
        config = quiet._load_config(db.connection())
        return config if config["enabled"] and config["digest_enabled"] else None
    settings = quiet._org_quiet_settings(db, org)
    if settings.get("quiet_hours_enabled") and settings.get("quiet_hours_digest_enabled") is not False:
        return quiet._org_window(db, settings)


def is_quiet(config):
    return quiet._is_quiet_time_for_config(config, utc_now())


def legacy_windows(db, windows, cutover):
    for key, raw in windows:
        scope = key.removeprefix(LEGACY_PREFIX)
        org = None if scope == "system" else int(scope.removeprefix("org:"))
        start, end = map(as_utc_datetime, json.loads(raw) if isinstance(raw, str) else raw)
        config = legacy_config(db, org)
        now = utc_now()
        if config and quiet._is_quiet_time_for_config(config, now):
            continue
        last_end = quiet.compute_last_window_end(config, now) if config else None
        if last_end:
            last_start, _ = quiet.compute_window_bounds(config, last_end)
            if last_end == end or (start <= cutover < end and last_start <= cutover < last_end):
                yield key, org, max(start, last_start), last_end
                continue
        finish_legacy_window(db, key)


def finish_legacy_window(db, key):
    db.execute(text("DELETE FROM system_config WHERE key=:key"), {"key": key})
    db.commit()


def _new_rows(db, cutover):
    if db.get_bind().dialect.name == "sqlite":
        # Released SQLite databases have both offset ISO and space-separated timestamps.
        return text(sqlite_utc_timestamp("created_at") + " >= :cutover").bindparams(
            cutover=cutover.strftime("%Y-%m-%d %H:%M:%S.%f"))
    return deliveries.c.created_at >= cutover


def prepare(db):
    now = utc_now()
    if not deferred_deliveries.available(db):
        return None, [], []
    farm = quiet._load_config(db.connection())
    cutover = _cutover(db, farm, now)
    deferred_deliveries.purge(db, now=now)
    db.execute(text("DELETE FROM system_config WHERE key LIKE 'digest-observed:%' AND updated_at < :cutoff"),
               {"cutoff": now - MAX_HOLD})
    scopes = db.scalars(select(deliveries.c.scope_key).where(deliveries.c.state == "pending", _new_rows(db, cutover))
                        .distinct().order_by(deliveries.c.scope_key)).all()
    windows = db.execute(text("SELECT key,value FROM system_config WHERE key LIKE 'digest-window:%'")).all()
    db.commit()
    return cutover, scopes, windows


def _policies(db, scope, rows):
    farm = quiet._load_config(db.connection())
    owners = {r["org_id"] for r in rows}
    recorded = None if scope == "system" else int(scope.removeprefix("org:"))
    settings = {org: quiet._org_quiet_settings(db, org) for org in owners | {recorded} if org is not None}
    enabled = farm["digest_enabled"] if recorded is None else settings[recorded].get("quiet_hours_digest_enabled") is not False
    configs = {owner: quiet._org_window(db, settings[owner]) if settings.get(owner, {}).get("quiet_hours_enabled")
               else farm for owner in owners}
    return enabled, configs


def _ready_rows(db, scope, rows, now):
    enabled, configs = _policies(db, scope, rows)
    windows = {owner: _observed_window(db, owner, cfg, now) for owner, cfg in configs.items()}
    ready = []
    for row in rows:
        created = as_utc_datetime(row["created_at"])
        owner = row["org_id"]
        current, observed = windows[owner]
        if created < now - MAX_HOLD:
            deferred_deliveries.mark(db, [row["id"]], "failed", "expired")
        elif not enabled:
            deferred_deliveries.mark(db, [row["id"]], "failed", "digest_disabled")
        elif not current:
            ended = row.get("window_ended_at", now)
            bounds = _containing_window(configs[owner], created)
            if observed and created < observed[1]:
                bounds = _containing_window(configs[owner], observed[0])
                if bounds == observed and observed[1] <= now:
                    ended = observed[1]
            elif bounds and bounds[1] <= now:
                ended = bounds[1]
            ready.append({**row, "window_ended_at": ended})
    return ready


def ready(db, scope, cutover, now):
    rows = db.execute(select(deliveries).where(deliveries.c.scope_key == scope, deliveries.c.state == "pending",
                                               _new_rows(db, cutover)).order_by(deliveries.c.created_at.desc(),
                                                                               deliveries.c.id)).mappings().all()
    result = _ready_rows(db, scope, rows, now)
    db.commit()
    return result


def claim(db, rows):
    # Re-read time and settings immediately before the conditional updates. A
    # slow delivery to another recipient can span the start of a new window.
    rows = _ready_rows(db, rows[0]["scope_key"], rows, utc_now())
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
