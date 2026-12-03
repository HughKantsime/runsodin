"""Spool hardware tag linking, lookup, reader scan, and last-scan endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, field_validator
from slowapi.util import get_remote_address
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.api_token_policy import TAG_SCAN_SCOPE
from core.db import get_db
from core.dependencies import log_audit
from core.rate_limit import limiter
from core.rbac import (
    _get_org_filter,
    check_org_access,
    mark_token_scope_checker,
    require_action,
    require_org_write,
    require_role,
    require_scope,
)
from modules.inventory.models import Spool, SpoolTag
from modules.inventory.spool_tags import (
    BAMBU_TAG_CONFLICT_DETAIL,
    MAX_TAGS_PER_SPOOL,
    TAG_SCAN_RATE_LIMIT,
    clean_reader_id,
    clean_scan_format,
    clean_tag_label,
    find_tag_holder,
    has_bambu_rfid_conflict,
    last_scan_store,
    normalize_tag_uid,
    serialize_tag,
    spool_lookup_payload,
    tag_in_use_detail,
    tags_for_spool,
    validate_payload_b64,
)

spools_tags_router = APIRouter(prefix="/spools", tags=["Spools"])
tag_scan_router = APIRouter(prefix="/tags", tags=["Spools"])


class LinkSpoolTagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str
    label: Optional[str] = None

    @field_validator("uid", mode="before")
    @classmethod
    def _validate_uid(cls, value):
        return normalize_tag_uid(value)

    @field_validator("label", mode="before")
    @classmethod
    def _validate_label(cls, value):
        return clean_tag_label(value)


class TagScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str
    reader_id: Optional[str] = None
    format: Optional[str] = None
    payload_b64: Optional[str] = None

    @field_validator("uid", mode="before")
    @classmethod
    def _validate_uid(cls, value):
        return normalize_tag_uid(value)

    @field_validator("reader_id", mode="before")
    @classmethod
    def _validate_reader_id(cls, value):
        return clean_reader_id(value)

    @field_validator("format", mode="before")
    @classmethod
    def _validate_format(cls, value):
        return clean_scan_format(value)

    @field_validator("payload_b64", mode="before")
    @classmethod
    def _validate_payload_b64(cls, value):
        validate_payload_b64(value)
        return value


def require_tag_scan_actor():
    """Allow a write:tag_scan token or a signed-in user who may edit spools."""
    session_edit = require_action("spools.edit", scope=TAG_SCAN_SCOPE)

    def checker(
        request: Request,
        user: dict = Depends(require_scope(TAG_SCAN_SCOPE)),
        db: Session = Depends(get_db),
    ):
        if user.get("_auth_kind") == "legacy_global_api_key":
            raise HTTPException(
                status_code=403,
                detail="Sign in or use a token with write:tag_scan permission to submit tag scans.",
            )
        if user.get("_auth_kind") != "user_api_token":
            session_edit(request, user, db)
        request.state.tag_scan_actor = user
        return user

    checker.__odin_rbac_action__ = session_edit.__odin_rbac_action__
    return mark_token_scope_checker(checker, TAG_SCAN_SCOPE)


def tag_scan_rate_key(request: Request) -> str:
    user = getattr(request.state, "tag_scan_actor", None)
    if user and user.get("_auth_kind") == "user_api_token" and user.get("_token_id") is not None:
        return f"tag-scan-token:{user['_token_id']}"
    if user and user.get("id") is not None:
        return f"tag-scan-user:{user['id']}"
    return get_remote_address(request)


@spools_tags_router.get("/lookup-tag/{uid}", tags=["Spools"])
def lookup_spool_by_tag(
    uid: str,
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db),
):
    """Look up a spool by one of its linked hardware tag UIDs."""
    try:
        normalized = normalize_tag_uid(uid)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    spool = (
        db.query(Spool)
        .join(SpoolTag, SpoolTag.spool_id == Spool.id)
        .filter(SpoolTag.uid == normalized)
        .first()
    )
    if not spool or not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")
    return spool_lookup_payload(db, current_user, spool)


@spools_tags_router.get("/{spool_id}/tags", tags=["Spools"])
def list_spool_tags(
    spool_id: int,
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db),
):
    """List hardware tags linked to a spool."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool or not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")
    return tags_for_spool(db, spool.id)


@spools_tags_router.post("/{spool_id}/tags", status_code=status.HTTP_201_CREATED, tags=["Spools"])
def link_spool_tag(
    spool_id: int,
    body: LinkSpoolTagRequest,
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")),
    db: Session = Depends(get_db),
):
    """Link a hardware tag UID to a spool."""
    spool_query = db.query(Spool).filter(Spool.id == spool_id)
    owner = spool_query.with_entities(Spool.org_id).first()
    if owner is None:
        raise HTTPException(status_code=404, detail="Spool not found")
    require_org_write(current_user, owner.org_id, "spool")

    spool = spool_query.with_for_update().populate_existing().first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    # Ownership may have changed while this request waited for the row.
    require_org_write(current_user, spool.org_id, "spool")

    if has_bambu_rfid_conflict(db, body.uid):
        raise HTTPException(status_code=409, detail=BAMBU_TAG_CONFLICT_DETAIL)

    existing_holder = find_tag_holder(db, body.uid)
    if existing_holder is not None:
        raise HTTPException(status_code=409, detail=tag_in_use_detail(body.uid, existing_holder, current_user))

    spool_tags = db.query(SpoolTag).filter(SpoolTag.spool_id == spool.id)
    cap_detail = f"A spool can have at most {MAX_TAGS_PER_SPOOL} linked tags."
    if spool_tags.count() >= MAX_TAGS_PER_SPOOL:
        raise HTTPException(status_code=409, detail=cap_detail)

    tag = SpoolTag(
        uid=body.uid,
        spool_id=spool.id,
        org_id=spool.org_id,
        label=body.label,
        created_by=current_user.get("id"),
    )
    db.add(tag)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        holder = find_tag_holder(db, body.uid)
        if holder is not None:
            raise HTTPException(status_code=409, detail=tag_in_use_detail(body.uid, holder, current_user)) from None
        if db.query(Spool.id).filter_by(id=spool_id).first() is None:
            raise HTTPException(status_code=404, detail="Spool not found") from None
        raise HTTPException(status_code=409, detail=f"Tag {body.uid} is already linked to another spool.") from None

    # SQLite serializes writers at the INSERT, so recheck while holding its write lock.
    if spool_tags.count() > MAX_TAGS_PER_SPOOL:
        db.rollback()
        raise HTTPException(status_code=409, detail=cap_detail)

    log_audit(db, "spool.tag_linked", "spool", spool.id, {"uid": body.uid, "label": body.label})
    db.commit()
    return serialize_tag(tag)


@spools_tags_router.delete("/{spool_id}/tags/{uid}", tags=["Spools"])
def unlink_spool_tag(
    spool_id: int,
    uid: str,
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")),
    db: Session = Depends(get_db),
):
    """Unlink a hardware tag UID from a spool."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    require_org_write(current_user, spool.org_id, "spool")

    try:
        normalized = normalize_tag_uid(uid)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    tag = (
        db.query(SpoolTag)
        .filter(SpoolTag.spool_id == spool.id, SpoolTag.uid == normalized)
        .first()
    )
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found on this spool")

    db.delete(tag)
    db.flush()
    log_audit(db, "spool.tag_unlinked", "spool", spool.id, {"uid": normalized})
    db.commit()
    return {"success": True, "uid": normalized}


@tag_scan_router.post("/scan", tags=["Spools"])
@limiter.limit(TAG_SCAN_RATE_LIMIT, key_func=tag_scan_rate_key)
def report_tag_scan(
    request: Request,
    body: TagScanRequest,
    current_user: dict = Depends(require_tag_scan_actor()),
    db: Session = Depends(get_db),
):
    """Accept an inbound tag scan from a hardware reader or signed-in editor."""
    spool = (
        db.query(Spool)
        .join(SpoolTag, SpoolTag.spool_id == Spool.id)
        .filter(SpoolTag.uid == body.uid)
        .first()
    )
    if spool is not None and check_org_access(current_user, spool.org_id):
        matched_spool_id = spool.id
        spool_payload = spool_lookup_payload(db, current_user, spool)
        known = True
    else:
        matched_spool_id = None
        spool_payload = None
        known = False

    org_bucket = current_user.get("group_id")
    last_scan_store.record(org_bucket, body.reader_id, body.uid)

    return {
        "uid": body.uid,
        "matched_spool_id": matched_spool_id,
        "spool": spool_payload,
        "known": known,
    }


@tag_scan_router.get("/last-scan", tags=["Spools"])
def get_last_tag_scan(
    reader_id: Optional[str] = None,
    org_id: Optional[int] = None,
    current_user: dict = Depends(require_action("spools.edit", scope="read:spools")),
    db: Session = Depends(get_db),
):
    """Return the last scan from a reader (or the latest scan and active readers) for the caller's organisation."""
    try:
        cleaned_reader = clean_reader_id(reader_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    org_bucket = _get_org_filter(current_user, org_id) if org_id is not None else current_user.get("group_id")
    latest = last_scan_store.get(org_bucket, cleaned_reader)
    if latest is None:
        return None
    entries = [latest, *latest.get("readers", [])]
    rows = (
        db.query(SpoolTag.uid, Spool.id, Spool.org_id)
        .join(Spool, Spool.id == SpoolTag.spool_id)
        .filter(SpoolTag.uid.in_({entry["uid"] for entry in entries}))
    )
    visible = {uid: sid for uid, sid, org in rows if check_org_access(current_user, org)}
    for entry in entries:
        entry["matched_spool_id"] = visible.get(entry["uid"])
    return latest
