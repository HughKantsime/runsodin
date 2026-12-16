"""Configure mounted sources, browse them live and add ordinary library copies."""
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.db import get_db
from core.db_compat import execute_insert_returning_id
from core.dependencies import log_audit
from core.model_preview_access import accessible_preview_file
from core.rate_limit import limiter
from core.rbac import _is_platform_superadmin, check_org_access, require_action, require_scope, require_superadmin
from license_manager import get_license
from modules.models_library import library_folders as io
from modules.models_library.routes.print_files import store_print_file


def available():
    if get_license().tier == 'education':
        raise HTTPException(404, 'Not found')


router = APIRouter(prefix='/library/folders', tags=['Library folders'], dependencies=[Depends(available)])


class FolderEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str | None = None
    relpath: str | None = None
    org_id: int | None = Field(default=None, gt=0)
    excludes: list[str] | None = None


class AddFile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str


def _source(row, actor):
    if not row or not check_org_access(actor, row.org_id):
        raise HTTPException(404, 'Folder not found.')
    return dict(id=row.id, name=row.name, org_id=row.org_id, relpath=row.relpath, excludes=json.loads(row.excludes))


def _find(db, folder_id, actor, *, lock=False):
    query = 'SELECT * FROM library_folders WHERE id=:id'
    if lock and db.get_bind().dialect.name == 'postgresql':
        query += ' FOR UPDATE'
    return _source(db.execute(text(query), {'id': folder_id}).first(), actor)


def _visible_source(folder_id: int, actor=Depends(require_scope('write')), db: Session = Depends(get_db)):
    return _find(db, folder_id, actor)


@router.get('')
async def folders(actor=Depends(require_action('upload.upload', scope='read:models')), db: Session = Depends(get_db)):
    if not io.configured():
        return {'configured': False, 'folders': []}
    sources = [_source(row, actor) for row in db.execute(text('SELECT * FROM library_folders ORDER BY lower(name),id'))
               if check_org_access(actor, row.org_id)]
    db.rollback()  # Never hold a connection while waiting on a mount.
    rows = await io.listing(io.statuses, sources, _is_platform_superadmin(actor)) if sources else []
    return {'configured': True, 'folders': rows}


def _commit_folder(db, action, source):
    log_audit(db, action, 'library_folder', source['id'], {'name': source['name'], 'org_id': source['org_id']})
    db.commit()


def _save(db, body, source=None):
    if not io.configured():
        raise HTTPException(503, io.OFFLINE)
    values = dict(source or {'relpath': '', 'org_id': None, 'excludes': []})
    values.update(body.model_dump(exclude_unset=True))
    name = (values.get('name') or '').strip()
    if not 1 <= len(name) <= 80 or any(c in name for c in '/\\\0'):
        raise HTTPException(400, 'Enter a folder name of 1 to 80 characters without slashes.')
    values['name'] = name
    io.parts(values['relpath'])
    patterns = values['excludes']
    if (patterns is None or len(patterns) > 50
            or any(not p or len(p) > 200 or '\0' in p or p.startswith('/') for p in patterns)):
        raise HTTPException(400, 'Use up to 50 relative patterns of 1 to 200 characters each.')
    if values['org_id'] is not None and not db.scalar(text(
            'SELECT 1 FROM groups WHERE id=:org_id AND is_org IS TRUE'), values):
        raise HTTPException(400, 'Choose an organization.')
    params = dict(values, excludes=json.dumps(patterns))
    try:
        if source:
            db.execute(text('UPDATE library_folders SET name=:name,relpath=:relpath,org_id=:org_id,'
                            'excludes=:excludes,updated_at=CURRENT_TIMESTAMP WHERE id=:id'), params)
            if values['relpath'] != source['relpath']:
                # The same name in another folder is another file.
                db.execute(text('DELETE FROM library_folder_files WHERE folder_id=:id'), params)
            action = 'library_folder_changed'
        else:
            values['id'] = execute_insert_returning_id(db, 'INSERT INTO library_folders(name,relpath,org_id,excludes) '
                                                       'VALUES(:name,:relpath,:org_id,:excludes)', params)
            action = 'library_folder_created'
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Choose a different folder name or check the organization.') from None
    _commit_folder(db, action, values)
    return values


@router.post('')
def create_folder(body: FolderEdit, actor=Depends(require_superadmin()), db: Session = Depends(get_db)):
    return _save(db, body)


@router.patch('/{folder_id}')
def edit_folder(body: FolderEdit, source=Depends(_visible_source), actor=Depends(require_superadmin()),
                db: Session = Depends(get_db)):
    return _save(db, body, _find(db, source['id'], actor, lock=True))


@router.delete('/{folder_id}')
def remove_folder(source=Depends(_visible_source), actor=Depends(require_superadmin()), db: Session = Depends(get_db)):
    if not io.configured():
        raise HTTPException(503, io.OFFLINE)
    source = _find(db, source['id'], actor, lock=True)
    db.execute(text('DELETE FROM library_folders WHERE id=:id'), source)
    _commit_folder(db, 'library_folder_removed', source)
    return {'status': 'ok'}


def _mark_library(db, actor, folder_id, entries):
    files = {e['path']: e for e in entries if not e['folder']}
    if not files:
        return
    query = text('SELECT relpath,print_file_id,size,mtime_ns FROM library_folder_files '
                 'WHERE folder_id=:id AND relpath IN :paths ORDER BY id DESC').bindparams(
                     bindparam('paths', expanding=True))
    for link in db.execute(query, {'id': folder_id, 'paths': list(files)}):
        entry = files[link.relpath]
        same = (entry['size'], entry['mtime_ns']) == (link.size, link.mtime_ns)
        if entry['library'] and (not same or entry['library']['state'] == 'same'):
            continue
        try:
            row = accessible_preview_file(db, link.print_file_id, actor, listing=True)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            continue
        entry['library'] = dict(print_file_id=row.id, model_id=row.model_id, state='same' if same else 'changed')


def _unchanged(db, source, actor, *, lock=False):
    if _find(db, source['id'], actor, lock=lock) != source:
        raise HTTPException(409, 'The folder settings changed. Open the folder again.')


@router.get('/{folder_id}/browse')
async def browse(folder_id: int, path: str = '', page: int = Query(1, ge=1),
                 actor=Depends(require_action('upload.upload', scope='read:models')), db: Session = Depends(get_db)):
    source = _find(db, folder_id, actor)
    db.rollback()
    result = await io.listing(io.list_directory, source, path, page)
    _unchanged(db, source, actor)
    _mark_library(db, actor, folder_id, result['entries'])
    return result


@router.post('/{folder_id}/files')
@limiter.limit('30/minute')
async def add_file(request: Request, folder_id: int, body: AddFile,
                   actor=Depends(require_action('upload.upload', scope='write:models')), db: Session = Depends(get_db)):
    source = _find(db, folder_id, actor)
    db.rollback()
    async with io.upload(source, body.path) as file:
        entry = dict(path=body.path, folder=False, size=file.size, mtime_ns=file.mtime_ns, library=None)

        def check_duplicate():
            _mark_library(db, actor, folder_id, [entry])
            if entry['library'] and entry['library']['state'] == 'same':
                raise HTTPException(409, {'message': 'This file is already in your library.',
                                          'print_file_id': entry['library']['print_file_id']})

        def link(file_id):
            # The normal upload workflow lock now serializes concurrent adds.
            available()
            _unchanged(db, source, actor, lock=True)
            check_duplicate()
            details = dict(folder_id=folder_id, relpath=body.path, print_file_id=file_id)
            db.execute(text('INSERT INTO library_folder_files(folder_id,relpath,print_file_id,size,mtime_ns) '
                            'VALUES(:folder_id,:relpath,:print_file_id,:size,:mtime_ns)'),
                       dict(details, size=file.size, mtime_ns=file.mtime_ns))
            return details

        _unchanged(db, source, actor)
        check_duplicate()
        db.rollback()
        return await store_print_file(file, None, actor, db, stage_link=link)
