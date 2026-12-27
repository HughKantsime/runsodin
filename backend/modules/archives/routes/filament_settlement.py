"""Visible archive accounting reads and an atomic operator settlement."""
from collections import Counter
import re
from datetime import datetime, timedelta, timezone
from core.spool_weight_changes import notify_after_spool_session_commit
from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError
from core.db import get_db
from core.tenancy_mode import install_has_organizations
from core.filament_ledger import InvalidSettlementEvidence
from core.rbac import require_action, require_role, require_scope
from core.order_production import ProductionLinkageChanged
from modules.archives.access import archive_visibility
from modules.archives.filament_settlement import Settlement, archive_row, settle
from modules.archives.archive_queries import ARCHIVE_PRINTER_NAME
from modules.archives.settlement_data import preview, archive_batch, queue_rows, not_settleable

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


def _window(user, days):
    audience, bindings = archive_visibility(user)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (" WHERE a.accounting_state='unresolved' AND a.completed_at>=:since AND a.completed_at<=:now "
            "AND (" + audience + ')'), dict(bindings, since=now - timedelta(days=days), now=now)


def _unresolved(db, window, bindings, chunk=None):
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- trusted archive visibility and printer label fragments; all values bound
    return db.execute(text("SELECT a.id,a.print_job_id,a.job_id,a.print_name,a.printer_id,a.completed_at,"
        "a.ownership_source,a.ownership_state,a.education_submission_id,a.accounting_state,a.accounting_reason,"
        f"a.consumption_json,{ARCHIVE_PRINTER_NAME} AS printer_name FROM print_archives a "
        "LEFT JOIN printers p ON p.id=a.printer_id" + window + " ORDER BY a.completed_at,a.id"
        + (" LIMIT :chunk" if chunk else "")), dict(bindings, chunk=chunk)).mappings().all()


def _cursor(after):
    try:
        stamp, identifier = after.split(',')
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,6})?(?:[+-][0-9]{2}:[0-9]{2})?', stamp):
            raise ValueError
        datetime.fromisoformat(stamp)
        if not re.fullmatch(r'[1-9][0-9]{0,18}', identifier) or int(identifier) > 2**63 - 1:
            raise ValueError
        return stamp, int(identifier)
    except ValueError:
        raise HTTPException(422, 'Invalid page. Reload the list of prints.') from None


def _remaining_count(db, window, bindings):
    # Eligibility depends on the frozen snapshot. Stream only those fields for
    # the first-page count, without loading archive details or ledger history.
    has_org = install_has_organizations(db)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed visibility and keyset predicates with bound values
    query = text("SELECT a.ownership_source,a.ownership_state,a.education_submission_id,a.accounting_reason,"
                 "j.spool_snapshot FROM print_archives a JOIN print_jobs j ON j.id=a.print_job_id" + window)
    candidates = db.execute(query.execution_options(yield_per=100), bindings).mappings()
    return sum(not_settleable(db, row, row, has_org) is None for row in candidates)


@router.get('/archives/settlement-queue', tags=['Archives'], dependencies=[Depends(require_scope('read:spools'))])
def settlement_queue(days: int = Query(30, ge=1, le=365), limit: int = Query(25, ge=1, le=50),
    after: str | None = Query(None),
    user=Depends(require_role('viewer', scope='read:jobs')), db: Session=Depends(get_db)):
    window, bindings = _window(user, days)
    seek = " AND (a.completed_at,a.id) > (:ended,:identifier)"
    cursor = _cursor(after) if after is not None else None
    if cursor and db.get_bind().dialect.name == 'postgresql':
        cursor = datetime.fromisoformat(cursor[0]), cursor[1]
    chunk = 4 * limit
    page, statuses, prints, evidence = [], {}, {}, {}
    while len(page) <= limit:
        if cursor:
            bindings.update(ended=cursor[0], identifier=cursor[1])
        rows = _unresolved(db, window + (seek if cursor else ''), bindings, chunk)
        if not rows:
            break
        batch, physical, records = archive_batch(db, rows)
        for row in rows:
            identifier, pid = row['id'], row['print_job_id']
            if batch[identifier]['settleable']:
                page.append(row)
                statuses[identifier] = batch[identifier]
                prints[pid] = physical[pid]
                evidence[pid] = records.get(pid, ('none', []))
        if len(rows) < chunk:
            break
        cursor = rows[-1]['completed_at'], rows[-1]['id']
    result = dict(next_after=None, rows=queue_rows(db, page[:limit], user, statuses, prints, evidence))
    if len(page) > limit:
        last = page[limit - 1]
        stamp = last['completed_at']
        # SQLite compares the original timestamp text, including fractional precision.
        if isinstance(stamp, datetime):
            stamp = stamp.isoformat()
        result['next_after'] = f"{stamp},{last['id']}"
    if after is None:
        result['total'] = len(page)
        if len(rows) == chunk:
            bindings.update(ended=cursor[0], identifier=cursor[1])
            result['total'] += _remaining_count(db, window + seek, bindings)
    return result


@router.get('/archives/accounting-summary', tags=['Archives'])
def accounting_summary(days: int = Query(30, ge=1, le=365),
    user=Depends(require_role('viewer', scope='read:jobs')), db: Session=Depends(get_db)):
    candidates = _unresolved(db, *_window(user, days))
    statuses, _, _ = archive_batch(db, candidates)
    rows = [r for r in candidates if statuses[r['id']]['settleable']]
    causes = (statuses[r['id']]['accounting_cause'] for r in rows)
    counts = Counter((c['code'], c['title'], c['text']) for c in causes)
    return dict(unresolved=len(rows), by_cause=[dict(code=code, title=title, text=identifier, count=count)
                for (code, title, identifier), count in sorted(counts.items(), key=lambda pair: (-pair[1], str(pair[0])))],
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
