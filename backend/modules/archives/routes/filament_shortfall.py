"""Operator review of a recorded spool shortfall."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core.db import get_db
from core.order_production import ProductionLinkageChanged
from core.rbac import require_action, require_scope
from core.spool_weight_changes import notify_after_spool_session_commit
from modules.archives.filament_shortfall import ShortfallAcceptance, ShortfallMove, accept_shortfall, move_shortfall, shortfall_options

router = APIRouter()


@router.post('/archives/{archive_id}/accept-filament-shortfall', tags=['Archives'])
@notify_after_spool_session_commit
def accept_filament_shortfall(archive_id: int, body: ShortfallAcceptance,
    user=Depends(require_action('archives.settle_filament', scope='write:spools')), db: Session=Depends(get_db)):
    return _save(db, archive_id, body, user)


@router.get('/archives/{archive_id}/filament-shortfall-options', tags=['Archives'],
            dependencies=[Depends(require_scope('read:spools'))])
def filament_shortfall_options(archive_id: int,
    user=Depends(require_action('archives.settle_filament', scope='read:jobs')), db: Session=Depends(get_db)):
    return shortfall_options(db, archive_id, user)


@router.post('/archives/{archive_id}/move-filament-shortfall', tags=['Archives'])
@notify_after_spool_session_commit
def move_filament_shortfall(archive_id: int, body: ShortfallMove,
    user=Depends(require_action('archives.settle_filament', scope='write:spools')), db: Session=Depends(get_db)):
    return _save(db, archive_id, body, user)


def _save(db, archive_id, body, user):
    try:
        if isinstance(body, ShortfallMove):
            result = move_shortfall(db, archive_id, body, user)
        else:
            result = accept_shortfall(db, archive_id, body, user)
        db.commit()
        return result
    except ProductionLinkageChanged:
        db.rollback()
        raise HTTPException(409, dict(code='linkage_changed', message='The job linked to this print changed. Refresh and try again.')) from None
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, 'sqlstate', None) in ('55P03', '40P01') or getattr(exc.orig, 'sqlite_errorcode', None) in (5, 6, 517):
            raise HTTPException(409, dict(code='busy', message='Filament records are busy. Refresh and try again.')) from None
        raise
    except HTTPException as exc:
        db.rollback()
        if exc.status_code in (404, 409, 422) and not isinstance(exc.detail, dict):
            exc.detail = dict(code='shortfall_refused', message=exc.detail)
        raise
    except Exception:
        db.rollback()
        raise
