"""Spoolman integration endpoints.

The push-consumption helper lives in `modules/inventory/services.py` so
other modules (jobs_lifecycle.py) can import it through the sanctioned
`.services import` cross-module allowlist entry. Do NOT import that
helper from here — go through services.py.
"""

import logging
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.db import get_db
from core.rbac import require_action, require_role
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
