"""Custom field definition routes under /api/custom-fields."""
from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from core.db import get_db
from core.rbac import (
    AGENT_READ_SCOPE,
    AGENT_WRITE_SCOPE,
    require_action,
    require_any_scope,
    require_role,
)
from modules.inventory.custom_fields import (
    CustomFieldDefinitionCreate,
    CustomFieldDefinitionUpdate,
    create_definition,
    definition_to_dict,
    delete_definition,
    list_visible_definitions,
    update_definition,
)

router = APIRouter(prefix="/custom-fields", tags=["Custom Fields"])

_edit_action = require_action("spools.edit", scope="write:spools")
_admin_write = require_role("admin", scope="write:spools")


@router.get("", tags=["Custom Fields"])
def list_custom_fields(
    entity: str = Query(...),
    org_id: Optional[int] = None,
    current_user: dict = Depends(require_role("viewer")),
    _scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:spools")),
    db: Session = Depends(get_db),
):
    """List custom field definitions visible to the caller for spools or filaments."""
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
