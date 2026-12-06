"""Monthly budgets use the billed organisation and the job's stored estimate."""
import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import bindparam, func, select, text

from core.base import JobStatus
from core.db_compat import as_utc_datetime
from core.display_currency import CURRENCY_MINOR_UNITS
from core.errors import ErrorCode, OdinError
from core.farm_time import farm_zone
from core.finance_currency import read_currency
from core.models import SystemConfig
import license_manager

BUDGET_KEYS = {"budget_amount", "budget_mode"}
UNSCOPED_KEY = "budget_unscoped"


def validate_budget(fields):
    amount = fields.get("budget_amount")
    if amount is not None and (type(amount) not in (float, int) or not 0 < amount <= sys.float_info.max):
        raise HTTPException(422, "Enter a monthly budget greater than zero, or leave it empty.")
    if "budget_mode" in fields and fields["budget_mode"] not in ("warn", "block"):
        raise HTTPException(422, "Choose whether to warn or block when a print goes over budget.")


def budget_settings(db, org):
    if org is None:
        saved = db.scalar(select(SystemConfig.value).where(SystemConfig.key == UNSCOPED_KEY)) or {}
    else:
        raw = db.scalar(text("SELECT settings_json FROM groups WHERE id=:org"), {"org": org})
        saved = json.loads(raw) if raw else {}
    return {"budget_amount": saved.get("budget_amount"), "budget_mode": saved.get("budget_mode", "warn")}


def lock_budget(db, org):
    if org is None:
        if db.get_bind().dialect.name == "postgresql":
            return db.scalar(text("SELECT key FROM system_config WHERE key=:key FOR UPDATE"), {"key": UNSCOPED_KEY}) is not None
        else:
            db.execute(text("UPDATE system_config SET key=key WHERE key=:key"), {"key": UNSCOPED_KEY})
    elif db.get_bind().dialect.name == "postgresql":
        return db.scalar(text("SELECT id FROM groups WHERE id=:org FOR NO KEY UPDATE"), {"org": org}) is not None
    else:
        db.execute(text("UPDATE groups SET settings_json=settings_json WHERE id=:org"), {"org": org})
    return True


def _month_start(zone, month):
    if month is None:
        month = datetime.now(zone)
    elif isinstance(month, datetime):
        if month.tzinfo is None:
            month = month.replace(tzinfo=timezone.utc)
        month = month.astimezone(zone)
    return datetime(month.year, month.month, 1, tzinfo=zone)


def _state(db, org, settings, start, exclude_job=None):
    end = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
    totals = db.execute(text("""
        SELECT SUM(CASE WHEN status IN :spent THEN estimated_cost END) AS spent,
               SUM(CASE WHEN status IN :spent THEN NULL ELSE estimated_cost END) AS reserved,
               COUNT(*) - COUNT(estimated_cost) AS unpriced
        FROM jobs
        WHERE (charged_to_org_id=:org OR (charged_to_org_id IS NULL AND :unscoped))
          AND created_at >= :start AND created_at < :end AND (:include_all OR id <> :exclude)
          AND (status IS NULL OR status NOT IN :released)
    """).bindparams(bindparam("spent", expanding=True), bindparam("released", expanding=True)), {
           "spent": (JobStatus.COMPLETED.value, JobStatus.FAILED.value),
           "released": (JobStatus.CANCELLED.value, JobStatus.REJECTED.value),
           "org": org, "unscoped": org is None, "start": start.astimezone(timezone.utc).replace(tzinfo=None),
           "end": end.astimezone(timezone.utc).replace(tzinfo=None), "include_all": exclude_job is None, "exclude": exclude_job}).one()
    # Stored estimates are rounded at creation. Discard floating-point SUM noise.
    spent, reserved = (round(float(value or 0), 8) for value in (totals.spent, totals.reserved))
    amount = settings["budget_amount"]
    remaining = None if amount is None else float(Decimal(str(amount)) - Decimal(str(spent)) - Decimal(str(reserved)))
    currency = read_currency(db, owner_scope="org", owner_key=org) if org is not None else None
    return {"amount": amount, "mode": settings["budget_mode"], "spent": spent, "reserved": reserved,
            "remaining": remaining,
            "unpriced_jobs": totals.unpriced, "currency": currency or read_currency(db, owner_scope="global", owner_key=0)}


def budget_state(db, org_id, month: date | None = None):
    return _state(db, org_id, budget_settings(db, org_id), _month_start(farm_zone(db), month))


def admission_settings(db, org, *, preview=False):
    """Prepare admission before any user-row lock in this transaction."""
    if not license_manager.get_license().has_feature("print_quotas"):
        return {"budget_amount": None}
    if not preview and org is None and db.get_bind().dialect.name == "postgresql":
        # Every jobs INSERT/UPDATE takes this exact relation lock anyway. Take it
        # early so the first unscoped save can fence writers before its row exists.
        db.execute(text("LOCK TABLE jobs IN ROW EXCLUSIVE MODE"))
    settings = budget_settings(db, org)
    if not preview and settings["budget_amount"] is not None:
        lock_budget(db, org)
        settings = budget_settings(db, org)
    return settings


def admit_existing_job(db, job_id, *, approval):
    job = db.execute(text("SELECT charged_to_org_id, estimated_cost, created_at FROM jobs WHERE id=:job"),
                     {"job": job_id}).one()
    if job.created_at is None:
        return {}
    return admit_budget(db, None, job.charged_to_org_id, job.estimated_cost, exclude_job=job_id,
                        approval=approval, created_at=as_utc_datetime(job.created_at))


def admit_budget(db, actor, org, cost, count=1, *, exclude_job=None, approval=False, created_at=None,
                 preview=False, prepared_settings=None):
    """Take the budget lock before any slicer user-row lock or user quota charge."""
    if cost in (None, 0) or count <= 0:
        return {}
    settings = prepared_settings
    if settings is None:
        settings = admission_settings(db, org, preview=preview)
    if settings["budget_amount"] is None:
        return {}
    if created_at is None and db.get_bind().dialect.name == "postgresql":
        # jobs.created_at defaults to the transaction time, even after a lock wait.
        created_at = db.scalar(select(func.now()))
    start = _month_start(farm_zone(db), created_at)
    state = _state(db, org, settings, start, exclude_job)
    price = Decimal(str(cost)) * count
    if price <= Decimal(str(state["remaining"])):
        return {}
    month = start.strftime("%B")
    currency = state["currency"]
    places = CURRENCY_MINOR_UNITS.get(currency, 2)
    suffix = f" {currency}" if currency else ""
    message = (f"This would go over the {month} budget ({state['remaining']:.{places}f}{suffix} left, "
               f"this print is about {price:.{places}f}{suffix}).")
    if settings["budget_mode"] == "block":
        if approval:
            message = f"Approving this would go over the {month} budget."
        raise OdinError(ErrorCode.quota_exceeded, message, status=429, extra={"reason": "budget_exceeded"})
    return {"budget_warning": message}
