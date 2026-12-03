"""Custom field definition routes under /api/custom-fields."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import case, update
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import (
    AGENT_READ_SCOPE,
    AGENT_WRITE_SCOPE,
    check_org_access,
    require_action,
    require_org_write,
    require_any_scope,
    require_role,
)
from modules.inventory.custom_fields import (
    CustomFieldDefinitionCreate,
    CustomFieldDefinitionUpdate,
    create_definition,
    definition_to_dict,
    definitions_for_org,
    delete_definition,
    list_visible_definitions,
    update_definition,
)
from modules.inventory.models import CustomFieldDefinition, Spool

router = APIRouter(prefix="/custom-fields", tags=["Custom Fields"])

_edit_action = require_action("spools.edit", scope="write:spools")
_admin_write = require_role("admin", scope="write:spools")


@router.get("", tags=["Custom Fields"])
def list_custom_fields(
    entity: str = Query(...),
    org_id: Optional[int] = None,
    spool_id: Optional[int] = None,
    for_new: Optional[bool] = None,
    current_user: dict = Depends(require_role("viewer")),
    _scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:spools")),
    db: Session = Depends(get_db),
):
    """List custom field definitions visible to the caller for spools or filaments."""
    if ((spool_id is not None and for_new is not None) or
            (entity != "spool" and (spool_id is not None or for_new is not None))):
        raise HTTPException(400, "Choose one spool definition scope")
    if spool_id is not None or for_new:
        target_org_id = current_user.get("group_id")
        if spool_id is not None:
            spool = db.get(Spool, spool_id)
            if spool is None or not check_org_access(current_user, spool.org_id):
                raise HTTPException(404, "Spool not found")
            target_org_id = spool.org_id
        defs = sorted(definitions_for_org(db, entity, target_org_id).values(), key=lambda d: (d.sort_order, d.id))
    else:
        defs = list_visible_definitions(db, entity, current_user, requested_org_id=org_id)
    return [definition_to_dict(d, current_user) for d in defs]


@router.post("", status_code=status.HTTP_201_CREATED, tags=["Custom Fields"])
def create_custom_field(
    body: CustomFieldDefinitionCreate,
    current_user: dict = Depends(_edit_action),
    _admin: dict = Depends(_admin_write),
    db: Session = Depends(get_db),
):
    """Create a custom field definition."""
    defn = create_definition(db, body, current_user)
    return definition_to_dict(defn, current_user)


class DefinitionOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity: Literal["spool", "filament"]
    org_id: Optional[StrictInt]
    ids: list[StrictInt]


@router.put("/order", status_code=status.HTTP_204_NO_CONTENT)
def reorder_custom_fields(
    body: DefinitionOrder,
    current_user: dict = Depends(_edit_action),
    _admin: dict = Depends(_admin_write),
    db: Session = Depends(get_db),
):
    if body.entity == "spool":
        require_org_write(current_user, body.org_id, "custom field")
    elif body.org_id is not None:
        raise HTTPException(400, "Filament fields must be shared")
    definitions = db.query(CustomFieldDefinition).filter_by(entity=body.entity, org_id=body.org_id).all()
    by_id = {d.id: d for d in definitions}
    if len(body.ids) != len(by_id) or set(body.ids) != by_id.keys():
        raise HTTPException(409, "The list changed. Reload and try again.")
    if body.ids:
        ranks = {field_id: order for order, field_id in enumerate(body.ids, start=1)}
        updated = db.execute(
            update(CustomFieldDefinition)
            .where(CustomFieldDefinition.id.in_(body.ids), CustomFieldDefinition.entity == body.entity,
                   CustomFieldDefinition.org_id == body.org_id)
            .values(sort_order=case(ranks, value=CustomFieldDefinition.id))
            .execution_options(synchronize_session=False)
        )
        if updated.rowcount != len(body.ids):
            db.rollback()
            raise HTTPException(409, "The list changed. Reload and try again.")
    log_audit(db, "custom_field.updated", "custom_field_definition",
              details={"entity": body.entity, "org_id": body.org_id, "keys": [by_id[i].key for i in body.ids]})
    db.commit()


@router.patch("/{field_id}", tags=["Custom Fields"])
def update_custom_field(
    field_id: int,
    body: CustomFieldDefinitionUpdate,
    force: bool = False,
    current_user: dict = Depends(_edit_action),
    _admin: dict = Depends(_admin_write),
    db: Session = Depends(get_db),
):
    """Update a custom field definition's label, choices, or sort order."""
    defn = update_definition(db, field_id, body, current_user, force_query=force)
    return definition_to_dict(defn, current_user)


@router.delete("/{field_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Custom Fields"])
def delete_custom_field(
    field_id: int,
    current_user: dict = Depends(_edit_action),
    _admin: dict = Depends(_admin_write),
    db: Session = Depends(get_db),
):
    """Delete a custom field definition without rewriting stored spool or filament rows."""
    delete_definition(db, field_id, current_user)
