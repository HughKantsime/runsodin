"""Administrator catalogue loads and local filament selection."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.db import get_db
from core.itar import is_itar_mode
from core.rbac import require_action, require_role
from modules.inventory import open_catalogue as catalogue
from .catalogue import catalogue_admin

router = APIRouter(prefix='/filaments/open-catalogue', tags=['Filaments'])
edit = require_action('spools.edit', scope='write:spools')
admin = [Depends(catalogue_admin), Depends(edit)]


class CatalogueEntry(BaseModel):
    id: str = Field(strict=True, min_length=1, max_length=200)


async def _upload(request: Request):
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'Choose a JSON catalogue file.')
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > catalogue.MAX_BYTES:
            raise HTTPException(413, catalogue.SIZE_MESSAGE)
        raw.extend(chunk)
    return raw


def _load(db, raw, source):
    try:
        return catalogue.load(db, raw, source)
    except catalogue.TooLarge as exc:
        raise HTTPException(413, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.post('/upload', dependencies=admin)
def upload(raw=Depends(_upload), db: Session = Depends(get_db)):
    return _load(db, raw, 'upload')


@router.post('/fetch', dependencies=admin)
def fetch(db: Session = Depends(get_db)):
    try:
        raw = catalogue.fetch()
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except catalogue.TooLarge as exc:
        raise HTTPException(413, str(exc)) from None
    except catalogue.DownloadError as exc:
        raise HTTPException(502, str(exc)) from None
    return _load(db, raw, 'fetch')


@router.get('', dependencies=[Depends(require_role('viewer', scope='read:spools'))])
def status(response: Response):
    response.headers['X-Catalogue-Download-Allowed'] = 'false' if is_itar_mode() else 'true'
    return catalogue.status()


@router.delete('', dependencies=admin)
def remove():
    catalogue.remove()
    return {'loaded': False}


@router.get('/search', dependencies=[Depends(edit)])
def search(q: str = '', material: str = '', limit: int = Query(20, ge=1, le=50)):
    return catalogue.search(q, material, limit)


@router.post('/add', dependencies=[Depends(edit)])
def add(body: CatalogueEntry, db: Session = Depends(get_db)):
    try:
        return catalogue.add(db, body.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
