"""Recording attention details and administrative history, scoped like the recordings."""
from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.db import get_db
from core.rbac import require_role, get_org_scope, should_filter_org
from core.timelapse_access import immutable_timelapse_policy, _PROJECTION
from core.timelapse_publication_recovery import leftovers

router = APIRouter()
FILES = (leftovers.c.relative_path, leftovers.c.byte_count, leftovers.c.reason)


def attention(db, items, user, *, detail=False):
    result = {}
    nonces = [t.ownership_operation_id for t in items if t.ownership_operation_id]
    if not nonces:
        return result
    rows = db.execute(select(leftovers.c.version_nonce, *FILES).where(
        leftovers.c.version_nonce.in_(nonces), leftovers.c.state == 'attention'
    ).order_by(leftovers.c.relative_path)).mappings()
    for row in rows:
        entry = result.setdefault(row['version_nonce'], {
            'needs_attention': True, 'attention_reason': 'Some recording files are missing or have changed.'})
        if detail and user['role'] == 'admin':
            entry.setdefault('leftovers', []).append({c.name: row[c.name] for c in FILES})
    # Show the folder that must stay with a changed file in the release
    # confirmation, without counting the folder as another damaged object.
    for entry in result.values():
        if 'leftovers' not in entry:
            continue
        files = {item['relative_path']: item for item in entry['leftovers']}
        for item in entry['leftovers']:
            parent = item['relative_path'].rpartition('/')[0]
            if parent.startswith(('frames_', 'publish_')) and item['reason'] != 'missing':
                files.setdefault(parent, dict(relative_path=parent, byte_count=None, reason='contains_unverified'))
        entry['leftovers'] = [files[path] for path in sorted(files)]
    return result


def deletion_response(engine, nonce, release):
    if release:
        with Session(engine) as db:
            rows = db.execute(select(*FILES).where(leftovers.c.version_nonce == nonce,
                              leftovers.c.state == 'released').order_by(leftovers.c.relative_path)).mappings()
            files = [dict(row) for row in rows]
        if files:
            return JSONResponse({'leftovers': files}, headers={'Cache-Control': 'private, no-store'})
    return Response(status_code=204)


@router.get('/timelapses/leftovers', tags=['Timelapses'])
def list_leftovers(response: Response, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                   db: Session = Depends(get_db), current_user: dict = Depends(require_role('admin', scope='read:printers'))):
    policy, params = immutable_timelapse_policy(current_user, mutation=True)
    platform = not should_filter_org(current_user, get_org_scope(current_user))
    # The same immutable capture audience applies after the numeric ID is reused.
    visible = 'EXISTS (SELECT 1 FROM ' + _PROJECTION + ' WHERE a.operation_id=l.version_nonce AND ' + policy + ')'
    if platform:
        visible = '(l.version_nonce IS NULL OR ' + visible + ')'
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- visible joins module constants and the access policy's fixed fragments; account values, limit and offset are bound
    statement = text("SELECT l.* FROM timelapse_leftovers l WHERE l.state<>'attention' AND " + visible +
                     " ORDER BY l.created_at DESC,l.id LIMIT :limit OFFSET :offset")
    response.headers['Cache-Control'] = 'private, no-store'
    return {'leftovers': db.execute(statement, dict(params, limit=limit, offset=offset)).mappings().all()}
