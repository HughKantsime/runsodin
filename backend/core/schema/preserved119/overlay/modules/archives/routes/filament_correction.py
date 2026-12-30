"""Review, lower and undo the filament charged to one archived print."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core.db import get_db
from core.filament_ledger import CorrectionConflict
from core.order_production import ProductionLinkageChanged
from core.rbac import require_action
from modules.archives.refusal_texts import sentence, shared_sentence
from modules.archives.filament_correction import Correction, change, preview


class CorrectionRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Never echo NaN or infinity in a JSON validation response.
                raise HTTPException(422, dict(code='invalid_request', **sentence('invalid_correction'))) from exc
            except HTTPException as exc:
                # Keep authentication and permission errors from dependencies unchanged.
                detail = shared_sentence(exc.detail)
                if 'code' not in detail and (exc.status_code in (404, 409, 422) or detail.get('text')):
                    exc.detail = dict(code='correction_refused', **detail)
                raise
        return handle


router = APIRouter(route_class=CorrectionRoute)


@router.get('/archives/{archive_id}/filament-correction', tags=['Archives'])
def filament_correction(archive_id: int,
    user=Depends(require_action('archives.correct_filament', scope='write:spools')), db: Session=Depends(get_db)):
    return preview(db, archive_id, user)


def _save(db, identifier, user, body=None):
    try:
        result = change(db, identifier, user, body)
        db.commit()
        return result
    except CorrectionConflict as exc:
        db.rollback()
        raise HTTPException(409, shared_sentence(str(exc))) from None
    except (OperationalError, ProductionLinkageChanged) as exc:
        db.rollback()
        if (isinstance(exc, ProductionLinkageChanged) or getattr(exc.orig, 'sqlstate', None) in ('55P03', '40P01')
                or getattr(exc.orig, 'sqlite_errorcode', None) in (5, 6, 517)):
            raise HTTPException(409, dict(code='busy', **sentence('busy'))) from None
        raise
    except Exception:
        db.rollback()
        raise


@router.post('/archives/{archive_id}/correct-filament', tags=['Archives'])
def correct_filament(archive_id: int, body: Correction,
    user=Depends(require_action('archives.correct_filament', scope='write:spools')), db: Session=Depends(get_db)):
    return _save(db, archive_id, user, body)


@router.post('/archives/{archive_id}/undo-filament-correction', tags=['Archives'])
def undo_filament_correction(archive_id: int,
    user=Depends(require_action('archives.correct_filament', scope='write:spools')), db: Session=Depends(get_db)):
    return _save(db, archive_id, user)
