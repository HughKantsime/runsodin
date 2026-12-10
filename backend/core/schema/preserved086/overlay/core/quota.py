"""
O.D.I.N. — Quota tracking helpers.

Provides period key generation and quota usage row access used by
the jobs and organizations modules for per-user quota enforcement.

Extracted from deps.py as part of the modular architecture refactor.
"""

import json
from contextlib import nullcontext
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core.farm_time import FARM_TIMEZONE_KEY, resolve_farm_zone
from core.scheduler_settings import BLACKOUT_KEY


def _get_period_key(period: str, *, now=None, zone=timezone.utc) -> str:
    """Generate a period key like '2026-02' for monthly, '2026-W07' for weekly.

    Weekly keys are ISO 8601 weeks (%G-W%V): Monday..Sunday always share one
    key, including the week that spans 31 December / 1 January.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(zone)
    if period == "daily":
        return now.strftime("%Y-%m-%d")
    elif period == "weekly":
        return now.strftime("%G-W%V")
    elif period == "semester":
        return f"{now.year}-S{'1' if now.month <= 6 else '2'}"
    else:  # monthly
        return now.strftime("%Y-%m")


def _farm_period_key(run, period, *, now=None):
    # Monitors hold a DB-API cursor. Read both settings in their own transaction.
    rows = run("SELECT key,value FROM system_config WHERE key IN (:farm,:quiet)",
               {"farm": FARM_TIMEZONE_KEY, "quiet": BLACKOUT_KEY}).fetchall()
    saved = dict(rows)
    setting = saved.get(FARM_TIMEZONE_KEY)
    if isinstance(setting, str):
        setting = _json_value(setting) or setting
    quiet = _json_value(saved.get(BLACKOUT_KEY))
    name, _ = resolve_farm_zone(setting if isinstance(setting, str) else None,
                                quiet.get("timezone") if isinstance(quiet, dict) else None)
    if name == "UTC" and now is None:
        return _get_period_key(period)
    return _get_period_key(period, zone=ZoneInfo(name), now=now)


def _get_quota_usage(db, user_id: int, period: str, *, create: bool = True) -> dict:
    """Read usage; optionally create a missing row for legacy callers."""
    key = _farm_period_key(sqlalchemy_runner(db), period)
    row = db.execute(
        text("SELECT * FROM quota_usage WHERE user_id = :uid AND period_key = :pk"),
        {"uid": user_id, "pk": key},
    ).fetchone()
    if row:
        return dict(row._mapping)
    if not create:
        return {"user_id": user_id, "period_key": key, "grams_used": 0, "hours_used": 0, "jobs_used": 0}
    db.execute(
        text("INSERT INTO quota_usage (user_id, period_key) VALUES (:uid, :pk)"),
        {"uid": user_id, "pk": key},
    )
    db.commit()
    return {"user_id": user_id, "period_key": key, "grams_used": 0, "hours_used": 0, "jobs_used": 0}


def charge_job_quota(db, actor, count=1):
    """Check recorded exhaustion and charge job rows in the caller transaction.

    The unique usage row and conditional upsert serialize concurrent creators
    on both supported databases. Grams/hours usage is charged when a print
    completes (record_print_consumption); a limit blocks new jobs once the
    recorded usage reaches it.
    No commit or rollback occurs here; job, audit and usage share the transaction.
    """
    if not actor or count <= 0:
        return
    limits = {name: actor.get("quota_" + name) for name in ("jobs", "grams", "hours")}
    limits = {name: value for name, value in limits.items() if value is not None and value > 0}
    if not limits:
        return
    period = actor.get("quota_period") or "monthly"
    key = _farm_period_key(sqlalchemy_runner(db), period)
    params = {"uid": actor["id"], "pk": key, "count": count}
    predicates = []
    for name, limit in limits.items():
        params[name] = limit
        if name == "jobs":
            predicates.append("COALESCE(quota_usage.jobs_used, 0) + :count <= :jobs")
        else:
            predicates.append(f"COALESCE(quota_usage.{name}_used, 0) < :{name}")
    # A missing row has zero recorded usage, but a batch must still fit.
    insert_guard = ":count <= :jobs" if "jobs" in limits else "1=1"
    # A session must not flush half-built jobs before the admission check; a plain connection has nothing to flush.
    with getattr(db, 'no_autoflush', None) or nullcontext():
        result = db.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- column names iterate the literal ('jobs','grams','hours') tuple (closed set); values are bound
            f"""INSERT INTO quota_usage (user_id, period_key, jobs_used)
                SELECT :uid, :pk, :count WHERE {insert_guard}
                ON CONFLICT(user_id, period_key) DO UPDATE SET
                    jobs_used = COALESCE(quota_usage.jobs_used, 0) + :count,
                    updated_at = CURRENT_TIMESTAMP
                WHERE {' AND '.join(predicates)}"""), params)
    if result.rowcount != 1:
        from core.errors import ErrorCode, OdinError
        raise OdinError(ErrorCode.quota_exceeded,
                        f"Print quota exceeded for this {period} period",
                        status=429, retriable=False)

    return actor["id"], key


def remember_job_charge(db, charge, job_ids):
    """Bind each charged unit to the exact owner and period of admission."""
    if charge:
        statement = text("INSERT INTO system_config (key,value) VALUES (:key,:value)")
        value = json.dumps(charge)
        for job_id in job_ids:
            db.execute(statement, {"key": admission_key(job_id), "value": value})


def admission_key(job_id):
    return f"quota_attempt:admission:{int(job_id)}"


def _released_key(job_id):
    return f"quota_attempt:released:{int(job_id)}"


def release_job_quota(db, job_id):
    """Consume one refundable receipt while the caller holds the job write lock."""
    receipt = db.execute(text("DELETE FROM system_config WHERE key=:key RETURNING value"),
                         {"key": admission_key(job_id)}).first()
    if receipt is None:
        return
    owner, key = _json_value(receipt[0])
    refunded = db.execute(text("""
        UPDATE quota_usage SET jobs_used=jobs_used-1, updated_at=CURRENT_TIMESTAMP
        WHERE user_id=:uid AND period_key=:pk AND jobs_used>=1
        AND EXISTS (SELECT 1 FROM jobs WHERE id=:jid AND actual_start IS NULL
                    AND status IN ('pending','submitted','scheduled','cancelled','rejected'))
        AND NOT EXISTS (SELECT 1 FROM print_jobs WHERE scheduled_job_id=:jid)
        AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims WHERE job_id=:jid AND state='accepted')
        """), {"uid": owner, "pk": key, "jid": job_id})
    if refunded.rowcount:
        db.execute(text("INSERT INTO system_config (key,value) VALUES (:key,:owner)"),
                   {"key": _released_key(job_id), "owner": json.dumps(owner)})


def recharge_reopened_job(db, job_id):
    """A reset or resubmission after a refund needs fresh admission for its owner."""
    released = db.execute(text("DELETE FROM system_config WHERE key=:key RETURNING value"),
                          {"key": _released_key(job_id)}).first()
    if released is None:
        return
    uid = int(released[0])
    owner = db.execute(text("SELECT id,quota_jobs,quota_grams,quota_hours,quota_period FROM users "
                            "WHERE id=:uid"), {"uid": uid}).mappings().first()
    remember_job_charge(db, charge_job_quota(db, owner), [job_id])


def forget_job_quota(db, job_id):
    # Two equality tests, not IN: the credential write guard fails closed on IN (a job delete by API key was refused).
    db.execute(text("DELETE FROM system_config WHERE key=:admission OR key=:released"),
               {"admission": admission_key(job_id), "released": _released_key(job_id)})


# ---------------------------------------------------------------------------
# Print consumption (grams / hours) charged when a job completes
# ---------------------------------------------------------------------------

def _insert_ignore():
    from core.db_compat import sql
    return sql.insert_or_ignore_prefix()


def _on_conflict_ignore():
    from core.db_compat import sql
    return sql.on_conflict_ignore("key")


def sqlalchemy_runner(db):
    """Adapt a SQLAlchemy session to the ``run(sql, params)`` shape used below."""
    return lambda statement, params: db.execute(text(statement), params)


def qmark_runner(cursor):
    """Adapt a qmark DB-API cursor (core.db_utils.get_db) to ``run(sql, params)``."""
    def run(statement, params):
        values = []

        def bind(match):
            values.append(params[match.group(1)])
            return "?"
        return cursor.execute(re.sub(r"(?<!:):([A-Za-z_]\w*)", bind, statement), tuple(values))
    return run


def _json_value(value):
    if isinstance(value, (bytes, str)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def job_material_grams(run, job_id) -> float:
    """Grams a job uses: model colour requirements, else its print file's filament list."""
    row = run("SELECT m.color_requirements FROM jobs j JOIN models m ON m.id = j.model_id "
              "WHERE j.id = :jid", {"jid": job_id}).fetchone()
    req = _json_value(row[0]) if row else None
    total = 0.0
    if isinstance(req, dict):
        for slot in req.values():
            if isinstance(slot, dict) and slot.get("grams"):
                total += float(slot["grams"])
    if total > 0:
        return total
    row = run("SELECT filaments_json FROM print_files WHERE job_id = :jid ORDER BY id LIMIT 1",
              {"jid": job_id}).fetchone()
    filaments = _json_value(row[0]) if row else None
    if isinstance(filaments, list):
        for fil in filaments:
            if isinstance(fil, dict):
                grams = fil.get("used_grams") or fil.get("weight_grams")
                if grams:
                    total += float(grams)
    return total


def _as_datetime(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value if isinstance(value, datetime) else None


# Idempotency markers live in system_config under this prefix, keyed by the
# print ATTEMPT (not jobs.id): the monitor path keys on the print_jobs row,
# the manual path on the job's completion timestamp. So a reset-and-reprint is
# a new attempt and charges again, while a manual completion followed by the
# monitor's observation of the same print charges once. reset_job/delete_job
# clear a job's markers, so a reused SQLite id never inherits a stale one. The
# prefix is excluded from the diagnostics dump.
QUOTA_ATTEMPT_PREFIX = "quota_attempt:"


def _attempt_seq(run, job_id):
    """The job's print-attempt counter: cert-fix-D's shared counter (core.print_attempts)."""
    from core.print_attempts import attempt_seq
    return attempt_seq(run, job_id)


def bump_print_attempt(run, job_id) -> int:
    """A reset starts a new physical print attempt (one shared counter, core.print_attempts).

    Delegates to core.print_attempts.bump_print_attempt, which also records the reset
    anchor the filament ledger needs. reset_job calls that directly; this wrapper keeps
    the quota API for callers that only know core.quota."""
    from core.print_attempts import bump_print_attempt as bump
    return bump(run, job_id)


def clear_print_consumption_markers(run, job_id) -> None:
    """Drop a job's attempt counter and its manual charge markers (on delete/reset).

    Also drop the monitor charge markers for the job's observed prints, so a
    deleted job leaves nothing behind and SQLite id reuse is safe.
    """
    run("DELETE FROM system_config WHERE key LIKE :a OR key = :b",
        {"a": f"{QUOTA_ATTEMPT_PREFIX}job:{int(job_id)}:%",
         "b": f"{QUOTA_ATTEMPT_PREFIX}seq:{int(job_id)}"})
    rows = run("SELECT id FROM print_jobs WHERE scheduled_job_id = :jid", {"jid": job_id}).fetchall()
    for r in rows:
        run("DELETE FROM system_config WHERE key = :k",
            {"k": f"{QUOTA_ATTEMPT_PREFIX}print:{int(r[0])}"})


def record_print_consumption(run, job_id, *, grams=None, measured_hours=None, attempt_key=None, now=None,
                             print_job_id=None) -> None:
    """Charge a completed print's material and time to its owner's quota usage.

    The owner is the user the job is charged to (else its submitter). Hours are
    the measured print duration when known (monitor duration, or actual start
    to completion), otherwise the job's planned duration. Charged once per print
    attempt: ``attempt_key`` identifies the observed print (the monitor passes
    the print_jobs id); without one the key is the job's completion timestamp,
    so a later reprint charges again. Runs inside the caller's transaction.
    """
    job = run("SELECT COALESCE(charged_to_user_id, submitted_by), duration_hours, actual_start, actual_end "
              "FROM jobs WHERE id = :jid", {"jid": job_id}).fetchone()
    if not job or job[0] is None:
        return
    if attempt_key is None:
        # The job attempt this charge belongs to: a known physical print's own attempt
        # (core.filament_ledger.print_attempt: its binding, else its reset window),
        # never simply the job's current one; otherwise the current attempt.
        if print_job_id is not None:
            from core.filament_ledger import print_attempt
            seq = print_attempt(run, job_id, print_job_id).seq
        else:
            seq = _attempt_seq(run, job_id)
        attempt_key = f"job:{int(job_id)}:{int(seq)}"
    marker = QUOTA_ATTEMPT_PREFIX + attempt_key
    if run(f"{_insert_ignore()} system_config (key, value) VALUES (:k, :v){_on_conflict_ignore()}",
           {"k": marker, "v": "true"}).rowcount != 1:
        return
    user_id = job[0]
    user = run("SELECT quota_period FROM users WHERE id = :uid", {"uid": user_id}).fetchone()
    if not user:
        return
    if grams is None:
        grams = job_material_grams(run, job_id)
    hours = measured_hours
    if hours is None:
        start, end = _as_datetime(job[2]), _as_datetime(job[3])
        if start and end and end > start:
            hours = (end - start).total_seconds() / 3600.0
        else:
            hours = job[1] or 0.0
    grams = max(0.0, float(grams or 0.0))
    hours = max(0.0, float(hours or 0.0))
    if grams == 0 and hours == 0:
        return
    key = _farm_period_key(run, user[0] or "monthly", now=now)
    run("""INSERT INTO quota_usage (user_id, period_key, grams_used, hours_used, jobs_used)
        VALUES (:uid, :pk, :grams, :hours, 0)
        ON CONFLICT(user_id, period_key) DO UPDATE SET
            grams_used = COALESCE(quota_usage.grams_used, 0) + :grams,
            hours_used = COALESCE(quota_usage.hours_used, 0) + :hours,
            updated_at = CURRENT_TIMESTAMP""",
        {"uid": user_id, "pk": key, "grams": grams, "hours": hours})
