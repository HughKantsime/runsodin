"""License selection control plane (B1). No hardware reconciliation is enabled by this API."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictInt, field_validator
from sqlalchemy.orm import Session

from core.db import get_db
from core.rbac import require_interactive_session, require_superadmin

router = APIRouter()


class LicenseSelectionInput(BaseModel):
    printers: list[StrictInt]
    users: list[StrictInt]
    expected_revision: StrictInt
    recovery_user_id: StrictInt | None = None
    confirmed_printers: list[StrictInt] = Field(default_factory=list)

    @field_validator('confirmed_printers', mode='before')
    @classmethod
    def validate_confirmations(cls, value):
        from core.license_lock import enabled
        return [] if value is None or not enabled() else value


@router.get('/license/selection', tags=['License'], dependencies=[Depends(require_interactive_session())])
def get_license_selection(current_user: dict = Depends(require_superadmin(scope='read')), db: Session = Depends(get_db)):
    from core.license_lock import selection_status
    result = selection_status(db, read_only=True)
    return result


@router.put('/license/selection', tags=['License'], dependencies=[Depends(require_interactive_session())])
def put_license_selection(body: LicenseSelectionInput, current_user: dict = Depends(require_superadmin(scope='write')), db: Session = Depends(get_db)):
    from core.license_lock import enabled, replace_selection, selection_counts, status_view
    try:
        result = replace_selection(db, **body.model_dump(), actor=current_user['id'])
        from core.audit import log_audit
        details = selection_counts(result) if enabled() else {'revision': result['revision'], 'actor_id': current_user['id']}
        log_audit(db, 'license.selection', 'system', details=details)
        db.commit()
        return status_view(result)
    except Exception:
        db.rollback()
        raise
