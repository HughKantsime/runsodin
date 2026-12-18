"""Visible archive accounting reads and an atomic operator settlement."""
from collections import Counter
from typing import Literal
from datetime import datetime, timedelta, timezone
from core.spool_weight_changes import notify_after_spool_session_commit
from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError
from core.db import get_db
from core.filament_ledger import InvalidSettlementEvidence
from core.rbac import require_action, require_role, require_scope
from core.order_production import ProductionLinkageChanged
from modules.archives.access import archive_visibility
from modules.archives.filament_settlement import Settlement, archive_row, settle
from modules.archives.archive_queries import ARCHIVE_PRINTER_NAME
from modules.archives.settlement_data import preview, archive_batch, queue_rows

class SettlementRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def handle(request):
            if request.method != 'POST':
                return await handler(request)
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(422, dict(code='invalid_request', message='Check the spool and manual-use selections. Grams must be numbers greater than zero and at most 10000; each selection must be unique and within the allowed limit.')) from exc
        return handle


router = APIRouter(route_class=SettlementRoute)


def _unresolved(db, user, days):
    audience, bindings = archive_visibility(user)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- trusted archive visibility and printer label fragments; all values bound
    rows = db.execute(text("SELECT a.id,a.print_job_id,a.job_id,a.print_name,a.printer_id,a.completed_at,"
        "a.ownership_source,a.ownership_state,a.education_submission_id,a.accounting_state,a.accounting_reason,"
        f"a.consumption_json,{ARCHIVE_PRINTER_NAME} AS printer_name FROM print_archives a "
        "LEFT JOIN printers p ON p.id=a.printer_id WHERE a.accounting_state='unresolved' "
        "AND a.completed_at>=:since AND a.completed_at<=:now AND (" + audience + ') ORDER BY a.completed_at,a.id'),
        dict(bindings, since=now - timedelta(days=days), now=now)).mappings().all()
    statuses, prints, evidence = archive_batch(db, rows)
    return [r for r in rows if statuses[r['id']]['settleable']], statuses, prints, evidence


@router.get('/archives/settlement-queue', tags=['Archives'], dependencies=[Depends(require_scope('read:spools'))])
def settlement_queue(days: int = Query(30, ge=1, le=365), limit: int = Query(25, ge=1, le=50),
    after_id: int | Literal[''] | None = Query(None),
    user=Depends(require_role('viewer', scope='read:jobs')), db: Session=Depends(get_db)):
    rows, statuses, prints, evidence = _unresolved(db, user, days)
    total = len(rows)
    if after_id not in (None, ''):
        # The cursor print may have been settled since the last page.
        cursor = archive_row(db, after_id, user)
        if cursor['completed_at'] is None:
            raise HTTPException(422, 'This print has no finish time.')
        rows = [r for r in rows if (r['completed_at'], r['id']) > (cursor['completed_at'], after_id)]
    page = rows[:limit]
    return dict(total=total, next_after=page[-1]['id'] if len(rows) > limit else None,
                rows=queue_rows(db, page, user, statuses, prints, evidence))


@router.get('/archives/accounting-summary', tags=['Archives'])
def accounting_summary(days: int = Query(30, ge=1, le=365),
    user=Depends(require_role('viewer', scope='read:jobs')), db: Session=Depends(get_db)):
    rows, statuses, _, _ = _unresolved(db, user, days)
    causes = Counter((statuses[r['id']]['accounting_cause']['code'], statuses[r['id']]['accounting_cause']['title']) for r in rows)
    return dict(unresolved=len(rows), by_cause=[dict(code=code, title=title, count=count)
                for (code, title), count in sorted(causes.items(), key=lambda pair: (-pair[1], str(pair[0])))],
                oldest_completed_at=min((r['completed_at'] for r in rows), default=None))


@router.get('/archives/{archive_id}/filament-settlement', tags=['Archives'], dependencies=[Depends(require_scope('read:spools'))])
def filament_settlement(archive_id: int, spool_id: list[int] = Query(default=[], max_length=16),
    user=Depends(require_role('viewer', scope='read:jobs')), db: Session=Depends(get_db)):
    return preview(db, archive_row(db, archive_id, user), user, spool_id)


@router.post('/archives/{archive_id}/settle-filament', tags=['Archives'])
@notify_after_spool_session_commit
def settle_filament(archive_id: int, body: Settlement,
    user=Depends(require_action('archives.settle_filament', scope='write:spools')), db: Session=Depends(get_db)):
    try:
        result = settle(db, archive_id, body, user)
        db.commit()
        return result
    except ProductionLinkageChanged:
        db.rollback()
        raise HTTPException(409, dict(code='linkage_changed', message='The job linked to this print changed. Refresh and try again.')) from None
    except InvalidSettlementEvidence as exc:
        db.rollback()
        raise HTTPException(409, dict(code='unreadable_usage', message=str(exc))) from None
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, 'sqlstate', None) in ('55P03', '40P01') or getattr(exc.orig, 'sqlite_errorcode', None) in (5, 6, 517):
            raise HTTPException(409, dict(code='busy', message='Filament records are busy. Refresh and try again.')) from None
        raise
    except HTTPException as exc:
        db.rollback()
        if exc.status_code in (404, 409, 422) and not isinstance(exc.detail, dict):
            exc.detail = dict(code='settlement_refused', message=exc.detail)
        raise
    except Exception:
        db.rollback()
        raise
