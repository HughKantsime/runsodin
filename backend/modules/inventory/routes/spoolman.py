"""Spoolman integration endpoints.

The push-consumption helper lives in `modules/inventory/services.py` so
other modules (jobs_lifecycle.py) can import it through the sanctioned
`.services import` cross-module allowlist entry. Do NOT import that
helper from here — go through services.py.
"""

import logging
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.db import get_db
from core.rbac import check_org_access, check_org_write, require_action, require_role
from modules.inventory.spoolman_delivery import EARLIER_DELIVERY, usage_request
from core.spoolman_client import MAX_SPOOLMAN_ID, SPOOLMAN_MAX_ROWS
from core.spoolman_settings import get_spoolman_url
from modules.inventory.spoolman_projection import project_spool
from modules.inventory.spoolman_import import build_import_preview, confirm_spoolman_import
from modules.printers.schemas import SpoolmanSpool, SpoolmanSyncResult

log = logging.getLogger("odin.api")
router = APIRouter(prefix="/spoolman", tags=["Spoolman"])


class SpoolmanImportPreviewRequest(BaseModel):
    include_archived: bool = False


class SpoolmanImportConfirmRequest(BaseModel):
    custom_fields: bool = True
    snapshot: str = Field(min_length=1, max_length=128)
    spool_ids: Optional[list[Annotated[int, Field(strict=True, ge=1, le=MAX_SPOOLMAN_ID)]]] = Field(
        default=None, max_length=SPOOLMAN_MAX_ROWS
    )
    include_archived: bool = False


def _fetch_spools(*, url: str, detailed: bool = False) -> list:
    """Read and project every page using the pinned Spoolman client."""
    from core.spoolman_client import SpoolmanRowLimitError, SpoolmanURLRefused, fetch_spools, spool_summary
    try:
        return fetch_spools(10, url=url, project=project_spool if detailed else spool_summary)
    except (SpoolmanURLRefused, SpoolmanRowLimitError) as refused:
        raise HTTPException(status_code=400, detail=str(refused)) from None
    except Exception as e:
        log.error("Spoolman connection failed: %s", type(e).__name__)
        raise HTTPException(status_code=502, detail="Failed to connect to Spoolman. Check Spoolman URL in settings.") from None


async def _fetch_filaments(*, url: str | None = None) -> list:
    """Validated, pinned, paged GET of Spoolman's filaments (core.spoolman_client), projected."""
    from core.spoolman_client import SpoolmanRowLimitError, SpoolmanURLRefused, fetch_filaments
    try:
        return await run_in_threadpool(lambda: fetch_filaments(10, url=url))
    except (SpoolmanURLRefused, SpoolmanRowLimitError) as refused:
        raise HTTPException(status_code=400, detail=str(refused)) from None
    except Exception as e:
        log.error("Spoolman connection failed: %s", type(e).__name__)
        raise HTTPException(status_code=502, detail="Failed to connect to Spoolman. Check Spoolman URL in settings.") from None


@router.post("/sync", response_model=SpoolmanSyncResult, tags=["Spoolman"])
async def sync_spoolman(
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")),
    db: Session = Depends(get_db),
):
    """Count spools in Spoolman and point the operator to Import from Spoolman."""
    spoolman_url = get_spoolman_url(db)
    if not spoolman_url:
        raise HTTPException(status_code=400, detail="Spoolman URL not configured")
    spools = await run_in_threadpool(_fetch_spools, url=spoolman_url)
    return SpoolmanSyncResult(
        success=True,
        spools_found=len(spools),
        slots_updated=0,
        message=f"Found {len(spools)} spools in Spoolman. Use Import from Spoolman on the Spools page to bring them into ODIN.",
    )


@router.post("/import/preview", tags=["Spoolman"])
def preview_spoolman_import(
    body: Optional[SpoolmanImportPreviewRequest] = None,
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")),
    db: Session = Depends(get_db),
):
    """Fetch spools from Spoolman and classify them for import without writing anything."""
    spoolman_url = get_spoolman_url(db)
    if not spoolman_url:
        raise HTTPException(status_code=400, detail="Spoolman URL not configured")
    include_archived = body.include_archived if body is not None else False
    db.rollback()  # Release the config read's connection while fetching upstream pages.
    projected = _fetch_spools(url=spoolman_url, detailed=True)
    return build_import_preview(db, current_user, projected, include_archived=include_archived)


@router.post("/import", tags=["Spoolman"])
def import_from_spoolman(
    body: SpoolmanImportConfirmRequest,
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")),
    db: Session = Depends(get_db),
):
    """Confirm a Spoolman import against its preview snapshot."""
    spoolman_url = get_spoolman_url(db)
    if not spoolman_url:
        raise HTTPException(status_code=400, detail="Spoolman URL not configured")
    db.rollback()
    projected = _fetch_spools(url=spoolman_url, detailed=True)
    return confirm_spoolman_import(
        db,
        current_user,
        projected,
        snapshot=body.snapshot,
        spool_ids=body.spool_ids,
        include_archived=body.include_archived,
        custom_fields=body.custom_fields,
    )


@router.get("/spools", response_model=List[SpoolmanSpool], tags=["Spoolman"])
async def list_spoolman_spools(
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db),
):
    """List available spools from Spoolman."""
    spoolman_url = get_spoolman_url(db)
    if not spoolman_url:
        raise HTTPException(status_code=400, detail="Spoolman URL not configured")
    spools = []
    for s in await run_in_threadpool(_fetch_spools, url=spoolman_url):
        filament = s["filament"]
        spools.append(SpoolmanSpool(
            id=s.get("id"),
            filament_name=filament.get("name") or "Unknown",
            filament_type=filament.get("material") or "PLA",
            color_name=filament.get("color_name"),
            color_hex=filament.get("color_hex"),
            remaining_weight=s.get("remaining_weight"),
        ))
    return spools


@router.get("/filaments", tags=["Spoolman"])
async def get_spoolman_filaments(
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db),
):
    """Fetch all filament types from Spoolman (only the fields ODIN uses)."""
    spoolman_url = get_spoolman_url(db)
    if not spoolman_url:
        raise HTTPException(status_code=400, detail="Spoolman URL not configured")
    return await _fetch_filaments(url=spoolman_url)


class DeliveryDecision(BaseModel):
    action: Literal["retry", "send_again", "mark_sent"]
    attempts: int = Field(ge=0)
    state: Literal["pending", "failed", "outcome_unknown"]


_DELIVERY_OWNER = """s.id=d.spool_id AND s.economic_birth_nonce IS NOT DISTINCT FROM d.spool_birth_nonce"""


@router.get("/deliveries")
def delivery_summary(current_user: dict = Depends(require_role("viewer", scope="read:spools")),
                     db: Session = Depends(get_db)):
    """One badge query for the whole roster. Only Settings gets an installation total."""
    rows = db.execute(text(f"""SELECT d.spool_id, s.id, s.org_id, d.state, COUNT(*)
        FROM filament_delivery_outbox d LEFT JOIN spools s ON {_DELIVERY_OWNER}
        WHERE d.grams_used<>0 AND (d.state IN ('failed','outcome_unknown') OR (d.legacy AND d.state='pending'))
        GROUP BY d.spool_id, s.id, s.org_id, d.state"""))
    badges = {}
    count = 0
    for spool_id, live_id, org, state, total in rows:
        if state != "pending":
            count += total
        if live_id is not None and check_org_access(current_user, org):
            badges[spool_id] = badges.get(spool_id, 0) + total
    return {"count": count if current_user["role"] == "admin" else None, "spools": badges}


def _delivery_spool(db, user, spool_id, *, write=False):
    if write:
        # Serialize decisions with unlinking, including on SQLite.
        db.execute(text("UPDATE spools SET id=id WHERE id=:id"), {"id": spool_id})
    spool = db.execute(text("SELECT org_id,spoolman_spool_id FROM spools WHERE id=:id"), {"id": spool_id}).first()
    allowed = check_org_write if write else check_org_access
    if not spool or not allowed(user, spool.org_id):
        raise HTTPException(404, "Spool not found")
    return spool


@router.get("/deliveries/{spool_id}")
def spool_deliveries(spool_id: int, current_user: dict = Depends(require_role("viewer", scope="read:spools")),
                     db: Session = Depends(get_db)):
    spool = _delivery_spool(db, current_user, spool_id)
    rows = db.execute(text(f"""SELECT d.id,d.spoolman_spool_id,d.grams_used,d.state,d.created_at,d.attempts,
        d.legacy,d.legacy_hold,d.upstream_used_before,
        CASE WHEN d.state<>'in_flight' THEN d.outcome_reason END AS reason,
        CASE WHEN d.state<>'sent' THEN {EARLIER_DELIVERY} ELSE FALSE END AS waiting
        FROM filament_delivery_outbox d JOIN spools s ON {_DELIVERY_OWNER}
        WHERE d.spool_id=:id ORDER BY COALESCE(d.created_at,'1970-01-01'),d.id"""), {"id": spool_id}).mappings().all()
    base = get_spoolman_url(db)
    remote = spool.spoolman_spool_id
    current = None
    if base and remote and any(r.spoolman_spool_id == remote and
            (r.state == "outcome_unknown" or (r.legacy and r.state == "pending")) for r in rows):
        _, current = usage_request(base, remote)
    return {"rows": rows, "linked_id": remote, "current_used": current,
            "can_act": current_user["role"] == "admin" and check_org_write(current_user, spool.org_id)}


@router.post("/deliveries/{spool_id}/{delivery_id}")
def decide_delivery(spool_id: int, delivery_id: str, body: DeliveryDecision,
                    current_user: dict = Depends(require_role("admin", scope="write:spools")),
                    db: Session = Depends(get_db)):
    from modules.archives.services import retry_filament_deliveries

    spool = _delivery_spool(db, current_user, spool_id, write=True)
    params = {"delivery": delivery_id, "spool": spool_id, "state": body.state, "attempts": body.attempts}
    row = db.execute(text(f"""SELECT d.state,d.legacy,d.spoolman_spool_id,{EARLIER_DELIVERY} AS waiting
        FROM filament_delivery_outbox d JOIN spools s ON {_DELIVERY_OWNER}
        WHERE d.id=:delivery AND d.spool_id=:spool AND d.grams_used<>0"""), params).first()
    if not row:
        raise HTTPException(404, "Delivery not found")
    uncertain = row.state == "outcome_unknown" or (row.legacy and row.state == "pending")
    if uncertain != (body.action in ("send_again", "mark_sent")):
        raise HTTPException(409, "Check the latest delivery status before choosing an action.")
    mark = body.action == "mark_sent"
    if not mark:
        if row.waiting:
            raise HTTPException(409, "Waiting behind an earlier delivery.")
        if row.spoolman_spool_id != spool.spoolman_spool_id:
            raise HTTPException(409, "Link the original Spoolman spool before trying again.")
        if not get_spoolman_url(db):
            raise HTTPException(409, "Set the Spoolman URL in Settings first.")
    # A deliberate resend is a new attempt under the safe retry rules. A
    # stale decision cannot replay a later unknown result of the same row.
    changed = db.execute(text("""UPDATE filament_delivery_outbox SET state=:new_state,
        legacy=CASE WHEN :mark THEN legacy ELSE FALSE END, legacy_hold=FALSE,
        outcome_reason=NULL, next_attempt_at=NULL, updated_at=CURRENT_TIMESTAMP
        WHERE id=:delivery AND spool_id=:spool AND state=:state AND attempts=:attempts"""),
        {**params, "new_state": "sent" if mark else "pending", "mark": mark})
    if changed.rowcount != 1:
        raise HTTPException(409, "This delivery has changed. Refresh and check it again.")
    log_audit(db, "spoolman." + body.action, "spool", spool_id,
              {"delivery_id": delivery_id, "actor_id": current_user.get("id"), "previous_state": body.state,
               "attempts": body.attempts})
    db.commit()
    retry_filament_deliveries()
    return {"success": True}
