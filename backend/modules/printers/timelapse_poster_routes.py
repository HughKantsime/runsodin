"""Read a cached timelapse picture with the recording's current audience."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import get_current_user
from core.interfaces.timelapse_media import require_timelapse_media_provider
from core.rbac import handler_enforces_token_scope
from core.timelapse_media_errors import RetirementUnavailable
from modules.archives.services import admitted_timelapse_poster
from .timelapse_request_authority import recording_version, selected_evidence

router = APIRouter(tags=['Timelapses'], dependencies=[Depends(handler_enforces_token_scope('read:printers'))])


@router.head('/timelapses/{timelapse_id}/poster', response_class=Response)
@router.get('/timelapses/{timelapse_id}/poster', response_class=Response,
            responses={200: {'content': {'image/jpeg': {'schema': {'type': 'string', 'format': 'binary'}}}},
                       304: {'description': 'The picture has not changed.'}})
def get_timelapse_poster(timelapse_id: int, request: Request, token: str | None = None,
                         db: Session = Depends(get_db), current_user: dict = Depends(get_current_user)):
    expected = recording_version(request)
    try:
        evidence = selected_evidence(request, db, current_user, provider=require_timelapse_media_provider(),
                                     purpose='read', query_allowed=True)
        engine = db.get_bind()
        db.rollback()
        db.close()
        nonce, data = admitted_timelapse_poster(engine, timelapse_id, evidence, expected)
    except RetirementUnavailable:
        raise HTTPException(503, 'Could not confirm access to this recording.') from None

    # Loading pictures in the list is not playback. Do not audit it as a recording view.
    etag = f'"{nonce}"'
    headers = {'ETag': etag, 'Cache-Control': 'private, no-cache', 'X-Content-Type-Options': 'nosniff'}
    if any(tag.strip().removeprefix('W/') in ('*', etag)
           for value in request.headers.getlist('if-none-match') for tag in value.split(',')):
        return Response(status_code=304, headers=headers)
    headers['Content-Length'] = str(len(data))
    return Response(b'' if request.method == 'HEAD' else data, media_type='image/jpeg', headers=headers)
