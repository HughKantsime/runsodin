"""Enterprise traceability field definitions, certificate layout and value entry."""
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core import traceability, traceability_fields as fields
from core.db import get_db
from core.dependencies import log_audit
from core.rbac import require_action
from license_manager import feature_gate
from .traceability import policy_owner

router = APIRouter(prefix='/jobs', tags=['Traceability'], dependencies=[Depends(feature_gate('traceability'))])


class Definition(BaseModel):
    key: str | None = None
    label: str = ''
    kind: Literal['text', 'number', 'date', 'choice']
    choices: list[str] | None = None
    required: bool = False
    retired: bool = False


class Settings(BaseModel):
    org_id: int = Field(ge=0)
    fields: list[Definition]
    layout: list[str] | None = None
    reset_layout: bool = False


class Values(BaseModel):
    attempt: int | None = Field(default=None, ge=0)
    values: dict[str, object]


@router.get('/traceability/fields')
def get_fields(response: Response, org_id: int = Query(ge=0),
               user=Depends(require_action('jobs.traceability_fields', scope='read:jobs')), db: Session=Depends(get_db)):
    owner = policy_owner(db, user, org_id)
    result = fields.settings(db, owner)
    response.headers['Cache-Control'] = 'no-store'
    log_audit(db, 'traceability.fields_read', 'group', owner)
    db.commit()
    return result


@router.put('/traceability/fields')
def put_fields(body: Settings, user=Depends(require_action('jobs.traceability_fields', scope='write:jobs')),
               db: Session=Depends(get_db)):
    owner = policy_owner(db, user, body.org_id)
    before = fields.settings(db, owner)
    after = fields.update_settings(db, before, body.fields, body.layout, body.reset_layout)
    log_audit(db, 'traceability.fields_changed', 'group', owner, {'before':before, 'after':after})
    db.commit()
    return after


@router.put('/{job_id}/traceability/fields')
def put_values(job_id: int, body: Values, user=Depends(require_action('jobs.inspect', scope='write:jobs')),
               db: Session=Depends(get_db)):
    job = traceability.owned_job(db, job_id, user, mutate=True, attempt=body.attempt)
    retained = traceability.record(db, job, attempt=body.attempt)
    changed = fields.enter_values(db, job, retained, user['id'], body.values)
    log_audit(db, 'traceability.fields_entered', 'job', job_id, {'attempt':retained['attempt'], 'keys':changed})
    result = traceability.render_record(db, job, retained)
    db.commit()
    return result
