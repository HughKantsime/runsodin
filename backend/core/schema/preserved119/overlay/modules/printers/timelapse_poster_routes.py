"""Read a cached timelapse picture with the recording's current audience."""
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from core.db import get_db
from core.rbac import require_role
from modules.archives.services import read_timelapse_poster
from .timelapse_request_authority import recording_version

router = APIRouter(tags=['Timelapses'])


@router.head('/timelapses/{timelapse_id}/poster', response_class=Response)
@router.get('/timelapses/{timelapse_id}/poster', response_class=Response,
            responses={200: {'content': {'image/jpeg': {'schema': {'type': 'string', 'format': 'binary'}}}},
                       304: {'description': 'The picture has not changed.'}})
def get_timelapse_poster(timelapse_id: int, request: Request, db: Session = Depends(get_db),
                         current_user: dict = Depends(require_role('viewer', scope='read:printers'))):
    nonce, data = read_timelapse_poster(db, timelapse_id, current_user, recording_version(request))

    # Loading pictures in the list is not playback. Do not audit it as a recording view.
    etag = f'"{nonce}"'
    headers = {'ETag': etag, 'Cache-Control': 'private, no-cache', 'X-Content-Type-Options': 'nosniff'}
    if any(tag.strip().removeprefix('W/') in ('*', etag)
           for value in request.headers.getlist('if-none-match') for tag in value.split(',')):
        return Response(status_code=304, headers=headers)
    headers['Content-Length'] = str(len(data))
    return Response(b'' if request.method == 'HEAD' else data, media_type='image/jpeg', headers=headers)
