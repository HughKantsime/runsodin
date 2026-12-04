"""Allocate piece numbers inside the caller's completion transaction."""
import logging
from datetime import datetime, timezone
from itertools import groupby
from zoneinfo import ZoneInfo

from sqlalchemy import text

from core.farm_time import resolve_farm_zone
from core.traceability import decoded, deferred_serial_evidence, lock_policy_scope, one, rows
from core.scheduler_settings import BLACKOUT_KEY

log = logging.getLogger("odin.serials")
PERIODS = {"never": "", "yearly": "YYYY", "monthly": "YYYYMM", "daily": "YYYYMMDD"}
MAX_COUNTER = 2**53 - 1


class AllocationError(ValueError):
    """A reason safe to show on a print record."""


def local_day(db, instant=None):
    settings = {r["key"]: decoded(r["value"], r["value"]) for r in rows(db,
        "SELECT key,value FROM system_config WHERE key IN ('farm_timezone',:blackout)", blackout=BLACKOUT_KEY)}
    quiet = settings.get(BLACKOUT_KEY)
    name, _ = resolve_farm_zone(settings.get("farm_timezone"), quiet.get("timezone") if isinstance(quiet, dict) else None)
    if isinstance(instant, str):
        instant = datetime.fromisoformat(instant)
    instant = instant or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(ZoneInfo(name)).date()


def number_range(sequence, day, count):
    last_day = sequence.get("period_key") or ""
    effective_day = max(day.isoformat().replace("-", ""), last_day)
    period_length = len(PERIODS[sequence["reset"]])
    start = sequence["next_value"]
    if last_day and effective_day[:period_length] > last_day[:period_length]:
        start = 1
    if start + count - 1 > MAX_COUNTER:
        raise AllocationError("The counter has reached its limit.")
    prefix = sequence["prefix"]
    if sequence["date_part"]:
        prefix += effective_day[:len(sequence["date_part"])] + "-"
    values = [prefix + str(n).zfill(sequence["pad"]) for n in range(start, start + count)]
    return values, start + count, effective_day


def select_sequence(db, owner, model, product):
    return one(db, """SELECT * FROM serial_sequences
        WHERE active AND (org_id=:owner OR (:owner=0 AND org_id IS NULL))
        AND (scope_kind='all' OR (scope_kind='model' AND scope_id=:model)
             OR (scope_kind='product' AND scope_id=:product))
        ORDER BY CASE scope_kind WHEN 'product' THEN 1 WHEN 'model' THEN 2 ELSE 3 END LIMIT 1""",
        owner=owner or 0, model=model, product=product)


def _allocate(db, job, attempt):
    owner = job["charged_to_org_id"]
    if not one(db, "SELECT id FROM serial_sequences WHERE active AND (org_id=:org OR org_id IS NULL) LIMIT 1",
               org=owner or 0):
        return []
    item = one(db, """SELECT i.id,i.product_id FROM order_items i JOIN orders o ON o.id=i.order_id
        JOIN products p ON p.id=i.product_id WHERE i.id=:id AND (o.org_id IS NULL OR o.org_id=:owner)
        AND (p.org_id IS NULL OR p.org_id=:owner)""", id=job["order_item_id"], owner=owner or 0) or {}
    model = job["model_id"]
    if model is not None and not one(db, "SELECT id FROM models WHERE id=:id AND (org_id=:org OR org_id IS NULL)",
                                     id=model, org=owner or 0):
        model = None
    for scope in ([owner, None] if owner else [None]):
        if not lock_policy_scope(db, scope):
            raise AllocationError("The organization no longer exists.")
        seq = select_sequence(db, scope, model, item.get("product_id"))
        if seq:
            break
    if not seq:
        return []
    quantity = job["quantity_on_bed"] if job["quantity_on_bed"] is not None else 1
    if not 1 <= quantity <= 1000:
        raise AllocationError("A print must have between 1 and 1,000 pieces.")
    serials, following, allocation_day = number_range(seq, local_day(db), quantity)
    changed = db.execute(text("""UPDATE serial_sequences SET next_value=:following,period_key=:day,
        updated_at=CURRENT_TIMESTAMP WHERE id=:id AND next_value=:previous AND active"""),
        dict(following=following, day=allocation_day, id=seq["id"], previous=seq["next_value"]))
    if changed.rowcount != 1:
        raise AllocationError("The numbering sequence changed during completion.")
    for index, serial in enumerate(serials, 1):
        inserted = db.execute(text("""INSERT INTO piece_serials
            (serial,org_id,sequence_id,job_id,attempt,piece_index,order_item_id,product_id,model_id)
            VALUES(:serial,:owner,:sequence,:job,:attempt,:idx,:item,:product,:model)
            ON CONFLICT DO NOTHING"""), dict(serial=serial, owner=owner, sequence=seq["id"],
            job=job["id"], attempt=attempt, idx=index, item=item.get("id"), product=item.get("product_id"), model=model))
        if inserted.rowcount != 1:
            raise AllocationError("A serial number is already in use. Check the sequence prefix and next number.")
    return serials


def allocate_for_completion(executor, job, attempt):
    if job["status"] != "completed":
        return {}
    executor.execute(text("SAVEPOINT piece_allocation"))
    try:
        from license_manager import get_license
        previous = deferred_serial_evidence(executor, job["id"], attempt)
        if previous is not None:
            return previous
        if not get_license().has_feature("traceability"):
            return {}
        return {"serials": _allocate(executor, job, attempt)}
    except Exception as exc:
        executor.execute(text("ROLLBACK TO SAVEPOINT piece_allocation"))
        reason = str(exc) if isinstance(exc, AllocationError) else "The numbering sequence could not be saved."
        log.warning("No serials assigned for job %s attempt %s: %s (%s)", job["id"], attempt, reason, type(exc).__name__)
        return {"serials": [], "serial_assignment_error": "No serials assigned: " + reason}
    finally:
        executor.execute(text("RELEASE SAVEPOINT piece_allocation"))


def order_line_piece_groups(db, order_id, user, *, packed=False):
    """Project retained pieces for the authorized order through each job's read policy."""
    from fastapi import HTTPException
    from core.rbac import _is_platform_superadmin, is_scoped_token, token_scope_granted
    from core.rbac_policy import action_roles
    from core.traceability import owned_job
    from license_manager import get_license

    if (not get_license().has_feature("traceability")
            or (is_scoped_token(user) and not token_scope_granted(user.get("_token_scopes", []), "read:jobs"))
            or (not _is_platform_superadmin(user) and user.get("role") not in action_roles(db, "jobs.traceability"))):
        return None if packed else {}
    relation = ("i.id=p.packed_order_item_id AND i.order_id=p.packed_order_id" if packed else
                "i.id=p.order_item_id AND j.order_item_id=i.id AND i.product_id=p.product_id")
    pieces = rows(db, f"""SELECT i.id AS line_id,p.job_id,p.attempt,p.serial FROM piece_serials p
        JOIN jobs j ON j.id=p.job_id AND COALESCE(j.charged_to_org_id,0)=COALESCE(p.org_id,0)
        JOIN order_items i ON {relation}
        WHERE i.order_id=:id AND (:platform=1 OR COALESCE(p.org_id,0)=:owner)
        ORDER BY p.job_id,p.attempt,p.piece_index""", id=order_id,
        platform=int(_is_platform_superadmin(user)), owner=user.get("group_id") or 0)
    by_line = {}
    for (job, attempt), group in groupby(pieces, key=lambda p: (p["job_id"], p["attempt"])):
        try:
            owned_job(db, job, user, attempt=attempt)
        except HTTPException as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            continue
        lines = {}
        for piece in group:
            lines.setdefault(piece["line_id"], []).append(piece["serial"])
        for line, serials in lines.items():
            by_line.setdefault(line, []).append({"job_id": job, "attempt": attempt, "serials": serials})
    return by_line


def order_line_serials(db, order_id, user):
    return {line: [serial for group in groups for serial in group["serials"]]
            for line, groups in order_line_piece_groups(db, order_id, user).items()}
