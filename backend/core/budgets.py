"""Monthly budgets use the billed organisation and the job's stored estimate."""
import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, select, text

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
    # The configured settings row exists even for an unscoped budget. A no-op
    # update takes SQLite's writer lock. PostgreSQL needs only this row lock.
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
        SELECT SUM(CASE WHEN status IN ('completed','failed') THEN estimated_cost END) AS spent,
               SUM(CASE WHEN status IN ('submitted','pending','scheduled','printing','paused')
                        THEN estimated_cost END) AS reserved,
               COUNT(*) - COUNT(estimated_cost) AS unpriced
        FROM jobs
        WHERE (charged_to_org_id=:org OR (charged_to_org_id IS NULL AND :unscoped))
          AND created_at >= :start AND created_at < :end AND (:include_all OR id <> :exclude)
          AND status IN ('submitted','pending','scheduled','printing','paused','completed','failed')
    """), {"org": org, "unscoped": org is None, "start": start.astimezone(timezone.utc).replace(tzinfo=None),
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


def admit_budget(db, actor, org, cost, count=1, *, approval_job=None, created_at=None):
    """Return optional response fields. Caller holds the lock until job commit."""
    if cost in (None, 0) or count <= 0 or not license_manager.get_license().has_feature("print_quotas"):
        return {}
    if not lock_budget(db, org):
        return {}
    settings = budget_settings(db, org)
    if settings["budget_amount"] is None:
        return {}
    if created_at is None and db.get_bind().dialect.name == "postgresql":
        # jobs.created_at defaults to the transaction time, even after a lock wait.
        created_at = db.scalar(select(func.now()))
    start = _month_start(farm_zone(db), created_at)
    state = _state(db, org, settings, start, approval_job)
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
        if approval_job is not None:
            message = f"Approving this would go over the {month} budget."
        raise OdinError(ErrorCode.quota_exceeded, message, status=429, extra={"reason": "budget_exceeded"})
    return {"budget_warning": message}
