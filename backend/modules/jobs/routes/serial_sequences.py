"""Manage numbering rules and look up retained piece serials."""
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.controlled_parts import allowed
from core.db import get_db
from core.dependencies import log_audit
from core.rbac import _is_platform_superadmin, check_org_access, is_scoped_token, require_action, token_scope_granted
from core.traceability import lock_policy_scope, one, owned_job, rows
from license_manager import feature_gate
from modules.jobs.education_guard import assert_generic_model_reference_allowed
from modules.jobs.models import SerialSequence
from modules.jobs.serials import AllocationError, MAX_COUNTER, PERIODS, local_day, number_range

router = APIRouter(tags=["Traceability"], dependencies=[Depends(feature_gate("traceability"))])
read = Depends(require_action("jobs.traceability", scope="read:jobs"))
manage_read = Depends(require_action("jobs.inspection_policy", scope="read:jobs"))
manage_write = Depends(require_action("jobs.inspection_policy", scope="write:jobs"))


class SequenceDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    org_id: PositiveInt | None = None
    name: str = Field(min_length=1, max_length=80)
    scope_kind: Literal["all", "product", "model"] = "all"
    scope_id: PositiveInt | None = None
    prefix: str = Field(default="", max_length=16, pattern=r"^[A-Za-z0-9_.-]*$")
    date_part: Literal["", "YYYY", "YYYYMM", "YYYYMMDD"] = ""
    pad: int = Field(default=4, ge=1, le=12)
    reset: Literal["never", "yearly", "monthly", "daily"] = "never"
    next_value: int = Field(default=1, ge=1, le=MAX_COUNTER)
    active: bool = True

    @model_validator(mode="after")
    def valid_rule(self):
        if not self.name.strip():
            raise ValueError("Enter a sequence name.")
        if (self.scope_kind == "all") != (self.scope_id is None):
            raise ValueError("Choose a product or model ID only for a product or model sequence.")
        if len(self.date_part) < len(PERIODS[self.reset]):
            raise ValueError("Include the year, month or day in the serial to match how often the counter resets.")
        return self


class SequenceChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    prefix: str | None = None
    date_part: str | None = None
    pad: int | None = None
    reset: str | None = None
    next_value: int | None = None
    active: bool | None = None


def owner_access(db, user, org, *, lock=False):
    if user["role"] != "admin":
        raise HTTPException(403, "Only an administrator can manage serial numbers.")
    if not _is_platform_superadmin(user) and user.get("group_id") != org:
        raise HTTPException(404, "Organization not found")
    if lock:
        exists = lock_policy_scope(db, org)
    else:
        exists = org is None or one(db, "SELECT id FROM groups WHERE id=:id", id=org)
    if not exists:
        raise HTTPException(404, "Organization not found")


def can_read(user, scope):
    return not is_scoped_token(user) or token_scope_granted(user.get("_token_scopes", []), scope)


def visible_model(db, user, identifier):
    if not can_read(user, "read:models") or not allowed(db, "model", identifier, user):
        return False
    try:
        assert_generic_model_reference_allowed(db, identifier)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return False
    return True


def check_target(db, user, rule):
    if rule.scope_kind == "all":
        return
    query = ("SELECT org_id FROM models WHERE id=:id" if rule.scope_kind == "model" else
             "SELECT org_id FROM products WHERE id=:id")
    target = one(db, query, id=rule.scope_id)
    if (not target or target["org_id"] not in (None, rule.org_id) or
        (rule.scope_kind == "model" and not visible_model(db, user, rule.scope_id)) or
        (rule.scope_kind == "product" and not can_read(user, "read"))):
        raise HTTPException(404, "Sequence target not found")


def public(seq):
    return {k: getattr(seq, k) for k in ("id", *SequenceDraft.model_fields)}


def save(db, seq, action):
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "An active sequence already covers this selection.") from None
    result = public(seq)
    log_audit(db, action, "serial_sequence", seq.id, {"org_id": seq.org_id, "active": seq.active})
    db.commit()
    return result


@router.get("/serial-sequences")
def list_sequences(org_id: int | None = Query(None, ge=0), user=manage_read, db: Session=Depends(get_db)):
    org = (user.get("group_id") if org_id is None else org_id) or None
    owner_access(db, user, org)
    query = select(SerialSequence).where(SerialSequence.org_id == org).order_by(SerialSequence.name, SerialSequence.id)
    result = [public(seq) for seq in db.scalars(query)]
    log_audit(db, "serial_sequence.list_read", "group", org or 0)
    db.commit()
    return result


@router.post("/serial-sequences")
def create_sequence(body: SequenceDraft, user=manage_write, db: Session=Depends(get_db)):
    owner_access(db, user, body.org_id, lock=True)
    check_target(db, user, body)
    seq = SerialSequence(**body.model_dump(), period_key="")
    db.add(seq)
    return save(db, seq, "serial_sequence.created")


@router.post("/serial-sequences/preview")
def preview(body: SequenceDraft, sequence_id: PositiveInt | None=None, user=manage_read, db: Session=Depends(get_db)):
    owner_access(db, user, body.org_id)
    check_target(db, user, body)
    draft = body.model_dump()
    if sequence_id:
        seq = db.get(SerialSequence, sequence_id)
        if not seq or seq.org_id != body.org_id:
            raise HTTPException(404, "Sequence not found")
        draft["period_key"] = seq.period_key
    try:
        return {"serials": number_range(draft, local_day(db), 3)[0]}
    except AllocationError as exc:
        raise HTTPException(422, str(exc)) from None


@router.put("/serial-sequences/{sequence_id}")
def update_sequence(sequence_id: int, body: SequenceChanges, user=manage_write, db: Session=Depends(get_db)):
    org = user.get("group_id")
    if _is_platform_superadmin(user):
        # The id-only API needs the immutable owner to select the allocator's lock.
        org = db.scalar(select(SerialSequence.org_id).where(SerialSequence.id == sequence_id))
    owner_access(db, user, org, lock=True)
    seq = db.scalar(select(SerialSequence).where(
        SerialSequence.id == sequence_id, SerialSequence.org_id == org).execution_options(populate_existing=True))
    if not seq:
        raise HTTPException(404, "Sequence not found")
    changes = body.model_dump(exclude_unset=True)
    try:
        # An exhausted sequence stores MAX_COUNTER + 1. Only validate a counter supplied by the caller.
        saved = {key: getattr(seq, key) for key in SequenceDraft.model_fields if key != "next_value"}
        rule = SequenceDraft(**(saved | changes))
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()[0]["msg"]) from None
    if "next_value" in changes:
        if rule.next_value < seq.next_value:
            raise HTTPException(422, "The next number can only be raised.")
        values = {"next_value": rule.next_value}
        if rule.next_value > seq.next_value:
            values["period_key"] = max(local_day(db).strftime("%Y%m%d"), seq.period_key)
        changed = db.execute(update(SerialSequence).where(
            SerialSequence.id == sequence_id, SerialSequence.next_value == seq.next_value
        ).values(**values))
        if changed.rowcount != 1:
            raise HTTPException(409, "The next number changed during this edit. Reload the sequence and try again.")
    for key in changes.keys() - {"next_value"}:
        setattr(seq, key, getattr(rule, key))
    seq.updated_at = func.now()
    return save(db, seq, "serial_sequence.updated")


@router.get("/jobs/{job_id}/serials")
def job_serials(job_id: int, response: Response, attempt: int | None=Query(None, ge=0), user=read, db: Session=Depends(get_db)):
    from core.print_attempts import attempt_seq, sqlalchemy_runner
    seq = attempt_seq(sqlalchemy_runner(db), job_id) if attempt is None else attempt
    job = owned_job(db, job_id, user, attempt=seq)
    response.headers["Cache-Control"] = "no-store"
    pieces = rows(db, """SELECT serial FROM piece_serials WHERE job_id=:id AND attempt=:seq
        AND COALESCE(org_id,0)=:owner ORDER BY piece_index""", id=job_id, seq=seq, owner=job["charged_to_org_id"] or 0)
    log_audit(db, "serial_numbers.read", "job", job_id, {"attempt": seq})
    db.commit()
    return {"job_id": job_id, "attempt": seq, "serials": [r["serial"] for r in pieces]}


@router.get("/serials/{serial}")
def lookup(serial: str, response: Response, org_id: int | None=Query(None, ge=0), user=read, db: Session=Depends(get_db)):
    org = user.get("group_id")
    platform = _is_platform_superadmin(user)
    if org_id is not None and not platform and org_id != (org or 0):
        raise HTTPException(404, "Serial number not found")
    candidates = rows(db, """SELECT * FROM piece_serials WHERE serial=:serial AND
        (:all_owners=1 OR COALESCE(org_id,0)=:owner) ORDER BY org_id,id""",
        serial=serial, all_owners=int(platform and org_id is None), owner=org_id or org or 0)
    visible = []
    for piece in candidates:
        try:
            job = owned_job(db, piece["job_id"], user, attempt=piece["attempt"])
        except HTTPException as exc:
            if exc.status_code in (403, 404, 409):
                continue
            raise
        if job["charged_to_org_id"] == piece["org_id"]:
            visible.append((piece, job))
    if not visible:
        raise HTTPException(404, "Serial number not found")
    if len(visible) > 1:
        raise HTTPException(409, "Choose an organization to look up this serial number.")
    piece, job = visible[0]
    result = {k: piece[k] for k in ("serial", "job_id", "attempt", "piece_index")}
    model = one(db, "SELECT id,org_id FROM models WHERE id=:id", id=piece["model_id"])
    if model and check_org_access(user, model["org_id"]) and visible_model(db, user, model["id"]):
        result["model_id"] = model["id"]
    if can_read(user, "read"):
        product = one(db, "SELECT id,org_id FROM products WHERE id=:id", id=piece["product_id"])
        if product and check_org_access(user, product["org_id"]):
            result["product_id"] = product["id"]
        order = one(db, """SELECT o.id,o.org_id FROM orders o JOIN order_items i ON i.order_id=o.id
            WHERE i.id=:id AND i.product_id=:product""", id=piece["order_item_id"], product=piece["product_id"])
        if order and job["order_item_id"] == piece["order_item_id"] and check_org_access(user, order["org_id"]):
            result.update(order_id=order["id"], order_item_id=piece["order_item_id"])
    response.headers["Cache-Control"] = "no-store"
    log_audit(db, "serial_number.read", "job", piece["job_id"], {"attempt": piece["attempt"], "piece_index": piece["piece_index"]})
    db.commit()
    return result
