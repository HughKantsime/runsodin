"""O.D.I.N. — Camera & Timelapse Routes"""
from core.interfaces.timelapse_media import require_timelapse_media_provider
from core.timelapse_media_errors import RecordingConflict,RetirementUnavailable,EditUnavailable,NoCompletedReceiptYet
from core.rbac import should_filter_org, require_action, require_superadmin, require_interactive_session

# Domain: printers
# Depends on: core, organizations
# Owns tables: timelapses (shared with archives)

from pathlib import Path
from typing import Annotated, Optional
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
import logging
import os
import subprocess

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.audit import audit_download
from core.audit_views import audit_view, view_recorder
from fastapi.concurrency import run_in_threadpool
from core.db import get_db
from core.errors import ErrorCode, OdinError
from core.timelapse_media_lock import MediaGuardBusy, MediaGuardUnavailable
from core.request_worker import run_serially
from core.controlled_parts import allowed
from core.display_names import display_names
from core.dependencies import get_current_user, log_audit, validate_access_token
from core.rbac import require_role, check_org_access, require_org_write, has_permission, token_scope_granted, handler_enforces_token_scope
from modules.printers.models import Printer
from modules.archives.models import Timelapse
from core.timelapse_access import assert_timelapse_access,timelapse_visibility,visible_printer_name,inherit_timelapse_owner
from modules.printers.routes import get_camera_url, sync_go2rtc_config
from modules.printers.bambu_chamber_camera import SOURCE as CHAMBER_CAMERA_SOURCE
from modules.printers.go2rtc_access import go2rtc_target
from modules.printers.controlled_camera import frame_guard as _controlled_frame_guard

from modules.archives.services import retryable_videos, timelapse_poster_fields
from . import routes_camera_health, timelapse_leftovers, timelapse_poster_routes
from .timelapse_request_authority import selected_evidence, recording_version, _edit_contention, retry_recording_video

log = logging.getLogger("odin.api")
router = APIRouter()
router.include_router(routes_camera_health.router)
router.include_router(timelapse_leftovers.router)
router.include_router(timelapse_poster_routes.router)
TIMELAPSE_ROOT="/data/timelapses"


def _authorize_media(current_user: dict) -> None:
    """Apply the same role and scoped-token policy after optional media-token validation."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not has_permission(current_user["role"], "viewer"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    scopes = current_user.get("_token_scopes", [])
    if scopes or current_user.get("_auth_kind") == "user_api_token":
        if not token_scope_granted(scopes, "read:printers"):
            raise HTTPException(status_code=403, detail="Insufficient token scope")


def _timelapse_print_names(db, items, current_user):
    ids = dict.fromkeys(t.print_job_id for t in items if t.print_job_id is not None)
    visible = [job_id for job_id in ids if allowed(db, 'job', job_id, current_user)]
    return display_names(db, 'job', visible, current_user)


@router.get("/timelapses", tags=["Timelapses"])
def list_timelapses(
    printer_id: Optional[int] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    limit: int = Query(default=50, le=200),
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_role("viewer", scope="read:printers")),
):
    """List recordings. print_name is the job's display name, or null when absent or unavailable to the reader."""
    condition,parameters=timelapse_visibility(current_user)
    q=db.query(Timelapse).filter(text(condition)).params(**parameters).order_by(Timelapse.created_at.desc(),Timelapse.id.desc())
    if printer_id:
        q = q.filter(Timelapse.printer_id == printer_id)
    if status_filter:
        q = q.filter(Timelapse.status == status_filter)
    total = q.count()
    items = q.offset(offset).limit(limit).all()
    names = _timelapse_print_names(db, items, current_user)
    attention = timelapse_leftovers.attention(db, items, current_user)
    from modules.archives.services import timelapse_archive_badges
    archived = timelapse_archive_badges(db, items)
    posters = timelapse_poster_fields(items)
    retryable = retryable_videos(db, items)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "timelapses": [
            {
                "id": t.id,
                "printer_id": t.printer_id,
                "printer_name": visible_printer_name(db,t,current_user),
                "print_job_id": t.print_job_id,
                "print_name": names.get(t.print_job_id),
                "filename": t.filename,
                "frame_count": t.frame_count,
                "duration_seconds": t.duration_seconds,
                "file_size_mb": t.file_size_mb,
                "status": t.status,
                "can_retry_video": t.id in retryable,
                **attention.get(t.ownership_operation_id, {}),
                **posters[t.id],
                **archived.get(t.ownership_operation_id, {}),
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "completed_at": t.completed_at.isoformat() if t.completed_at else None,
            }
            for t in items
        ],
    }


class TimelapseFactsRecheckRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    timelapse_ids: list[Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]] | None = Field(default=None, min_length=1, max_length=100)
    all_ready: StrictBool = False

    @model_validator(mode='after')
    def one_selection(self):
        if (self.timelapse_ids is not None) == self.all_ready:
            raise ValueError('Select timelapse_ids or all_ready, exclusively')
        return self


@router.post('/timelapses/recheck-facts', tags=['Timelapses'],
             dependencies=[Depends(require_interactive_session())])
def recheck_timelapse_facts(
    body: TimelapseFactsRecheckRequest,
    request: Request,
    response: Response,
    after_id: int = Query(default=0, ge=0, le=9223372036854775807),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_superadmin()),
):
    """Explicit session-admin repair, with at most 100 videos per request."""
    if after_id and not body.all_ready:
        raise HTTPException(422, 'after_id is only valid with all_ready')
    provider = require_timelapse_media_provider()
    evidence = selected_evidence(request, db, current_user, provider=provider, purpose='read')
    engine = db.get_bind()
    db.rollback()
    db.close()
    response.headers['Cache-Control'] = 'private, no-store'
    return provider.recheck_facts(engine, TIMELAPSE_ROOT, evidence,
                                  timelapse_ids=body.timelapse_ids, after_id=after_id)


@router.get("/timelapses/{timelapse_id}", tags=["Timelapses"])
def get_timelapse(
    timelapse_id: int,
    response: Response,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_role("viewer", scope="read:printers")),
):
    """Get a recording. print_name is the job's display name, or null when absent or unavailable to the reader."""
    t = db.query(Timelapse).filter(Timelapse.id == timelapse_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Timelapse not found")
    assert_timelapse_access(db,t,current_user)
    if t.ownership_operation_id:response.headers["ETag"]='"'+t.ownership_operation_id+'"'
    return _recording_fields(db, t, current_user)


def _recording_fields(db, t, current_user):
    return {
        "can_retry_video": t.id in retryable_videos(db, [t]),
        "id": t.id,
        "printer_id": t.printer_id,
        "printer_name": visible_printer_name(db,t,current_user),
        "print_job_id": t.print_job_id,
        "print_name": _timelapse_print_names(db, [t], current_user).get(t.print_job_id),
        "filename": t.filename,
        "frame_count": t.frame_count,
        "duration_seconds": t.duration_seconds,
        "file_size_mb": t.file_size_mb,
        "status": t.status,
        **timelapse_poster_fields([t])[t.id],
        **timelapse_leftovers.attention(db, [t], current_user, detail=True).get(t.ownership_operation_id, {}),
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "completed_at": t.completed_at.isoformat() if t.completed_at else None,
    }


def _recording_busy():
    error = OdinError(ErrorCode.http_error, 'The recording is busy. Please try again.', status=503, retriable=True)
    return JSONResponse(error.to_envelope(), status_code=error.status, headers={'Retry-After': '1'})


def _read_lifetime(request,db,principal,tid,*,query_allowed=False,attachment=False):
    if len(request.headers.getlist('range'))>1:raise HTTPException(416,'Multiple byte ranges refused')
    expected=recording_version(request)
    try:
        provider=require_timelapse_media_provider()
        evidence=selected_evidence(request,db,principal,provider=provider,purpose='read',query_allowed=query_allowed)
        engine=db.get_bind();db.rollback();db.close()
        response = provider.admitted_response(engine,TIMELAPSE_ROOT,tid,evidence,range_header=request.headers.get('range'),head=request.method=='HEAD',filename=f'odin_timelapse_{tid}.mp4' if attachment else None,expected_nonce=expected)
        try:
            if request.method == 'HEAD':
                return response
            if attachment:
                audit_download(db, 'timelapse.downloaded', 'timelapse', tid)
            else:
                audit_view(db, 'timelapse.viewed', 'timelapse', tid)
        except BaseException:
            response.close()
            raise
        return response
    except MediaGuardBusy:return _recording_busy()
    except (RetirementUnavailable,MediaGuardUnavailable) as error:raise HTTPException(503,detail='Timelapse admission refused: '+getattr(error,'reason','writer_active')) from None

@router.api_route("/timelapses/{timelapse_id}/video",methods=['GET','HEAD'],tags=['Timelapses'],dependencies=[Depends(handler_enforces_token_scope('read:printers'))])
def get_timelapse_video(timelapse_id:int,request:Request,token:Optional[str]=None,db:Session=Depends(get_db),current_user:dict=Depends(get_current_user)):
    return _read_lifetime(request,db,current_user,timelapse_id,query_allowed=True,attachment=True)

@router.delete("/timelapses/{timelapse_id}",status_code=204,responses={200:{'description':'Files left on disk'},409:{'description':'Recording needs attention'}},tags=['Timelapses'])
def delete_timelapse(timelapse_id:int,request:Request,release:bool=False,db:Session=Depends(get_db),current_user:dict=Depends(require_role('admin',scope='write:printers'))):
    import re
    from core.timelapse_request_budget import VerificationBudget
    value=request.headers.get('if-match')
    if value is None:raise HTTPException(428,'Exact lifetime If-Match required')
    if len(request.headers.getlist('if-match'))!=1:raise HTTPException(400,'Invalid lifetime If-Match')
    if not re.fullmatch(r'"[A-Za-z0-9_-]{1,64}"',value):raise HTTPException(400,'Invalid lifetime If-Match')
    nonce=value[1:-1]
    budget = None
    try:
        provider=require_timelapse_media_provider()
        evidence=selected_evidence(request,db,current_user,provider=provider,purpose='retire')
        engine=db.get_bind();db.rollback();db.close();budget=VerificationBudget(media_wait_seconds=2)
        try:
            provider.sealed_lifetime_receipt(engine,evidence,operation_id=nonce,original_id=timelapse_id)
            return timelapse_leftovers.deletion_response(engine,nonce,release)
        except NoCompletedReceiptYet:pass
        with Session(engine) as admission:
            provider.authorize_retirement(admission,evidence,timelapse_id,nonce)
        provider.prepare_request_lifetime_retirement(engine,TIMELAPSE_ROOT,timelapse_id,evidence,expected_nonce=nonce,budget=budget,release=release)
        provider.retire_sealed_lifetime(engine,TIMELAPSE_ROOT,timelapse_id,evidence,expected_nonce=nonce,budget=budget)
        provider.sealed_lifetime_receipt(engine,evidence,operation_id=nonce,original_id=timelapse_id)
        return timelapse_leftovers.deletion_response(engine,nonce,release)
    except RecordingConflict as error:
        paths=', '.join(item['relative_path'] for item in error.files)
        raise HTTPException(409,detail={'reason':error.reason,'leftovers':error.files,
            'message':f'ODIN cannot verify these files and will leave them alone: {paths}. You can release the recording.'}) from None
    except MediaGuardBusy:
        return _recording_busy()
    except MediaGuardUnavailable:
        raise HTTPException(503, detail=timelapse_leftovers.deletion_refusal('phase_uncertain')) from None
    except RetirementUnavailable as error:
        if (error.reason == 'manifest_limit' and budget is not None
                and budget.progress_committed and budget.time_spent()):
            retry = OdinError(ErrorCode.timelapse_delete_continues,
                              'ODIN needs more time to delete this recording. Try again to continue where it stopped.',
                              status=503)
            return JSONResponse(retry.to_envelope(), status_code=retry.status, headers={'Retry-After': '1'})
        raise HTTPException(503, detail=timelapse_leftovers.deletion_refusal(error.reason)) from None


def _check_ffmpeg() -> bool:
    """Check if ffmpeg is available."""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=5)  # noqa: S603 S607
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _get_timelapse_path(t: Timelapse) -> Path:
    """Resolve and validate timelapse video path."""
    video_path = Path(os.path.realpath(Path("/data/timelapses") / t.filename))
    if not str(video_path).startswith("/data/timelapses/"):
        raise HTTPException(status_code=404, detail="Not found")
    if not video_path.is_file():
        raise HTTPException(status_code=404, detail="Video file not found")
    return video_path


@router.api_route("/timelapses/{timelapse_id}/stream",methods=['GET','HEAD'],tags=['Timelapses'],dependencies=[Depends(handler_enforces_token_scope('read:printers'))])
def stream_timelapse(timelapse_id:int,request:Request,token:Optional[str]=None,db:Session=Depends(get_db),current_user:dict=Depends(get_current_user)):
    return _read_lifetime(request,db,current_user,timelapse_id,query_allowed=True)

@router.api_route("/timelapses/{timelapse_id}/download",methods=['GET','HEAD'],tags=['Timelapses'],dependencies=[Depends(handler_enforces_token_scope('read:printers'))])
def download_timelapse(timelapse_id:int,request:Request,db:Session=Depends(get_db),current_user:dict=Depends(get_current_user)):
    return _read_lifetime(request,db,current_user,timelapse_id,attachment=True)


def _edit_request(tid,request,body,db,principal,kind):
    import re
    from core.timelapse_recipes import make_recipe
    value=request.headers.get('if-match')
    if value is None:raise HTTPException(428,'Exact recording If-Match required')
    if len(request.headers.getlist('if-match'))!=1 or not re.fullmatch(r'"[A-Za-z0-9_-]{1,64}"',value):raise HTTPException(400,'Invalid recording If-Match')
    identifier=body.get('operation_id')
    if type(identifier) is not str or not re.fullmatch('[0-9a-f]{32}',identifier):raise HTTPException(400,'Invalid edit operation ID')
    try:
        recipe=make_recipe(kind,start_seconds=body.get('start_seconds',0),end_seconds=body.get('end_seconds')) if kind=='trim' else make_recipe(kind,multiplier=body.get('multiplier'))
    except ValueError:raise HTTPException(400,'Invalid edit recipe') from None
    try:
        provider=require_timelapse_media_provider()
        evidence=selected_evidence(request,db,principal,provider=provider,purpose='edit')
        engine=db.get_bind();db.rollback();db.close()
        receipt=provider.execute_edit(engine,TIMELAPSE_ROOT,tid,evidence,identifier,nonce=value[1:-1],recipe=recipe)
        return Response(content=__import__('json').dumps(receipt),media_type='application/json',headers={'ETag':'"'+receipt['result_nonce']+'"'})
    except MediaGuardBusy:return _recording_busy()
    except (EditUnavailable,RetirementUnavailable,MediaGuardUnavailable,OSError,ValueError):raise HTTPException(503,'Timelapse edit could not be confirmed') from None
    except Exception as error:
        if _edit_contention(error):raise HTTPException(503,'Timelapse edit is busy; retry the same operation') from None
        raise

@router.post('/timelapses/{timelapse_id}/trim',tags=['Timelapses'])
def trim_timelapse(timelapse_id:int,request:Request,body:dict=Body(...),db:Session=Depends(get_db),current_user:dict=Depends(require_role('operator',scope='write:printers'))):
    return _edit_request(timelapse_id,request,body,db,current_user,'trim')

@router.post('/timelapses/{timelapse_id}/retry-video', status_code=202, tags=['Timelapses'])
def retry_timelapse_video(timelapse_id: int, request: Request, db: Session = Depends(get_db), current_user: dict = Depends(require_role('operator', scope='write:printers'))):
    return retry_recording_video(request, db, current_user, TIMELAPSE_ROOT, timelapse_id, _recording_fields)


@router.post('/timelapses/{timelapse_id}/restore', status_code=202, tags=['Timelapses'])
def restore_timelapse(timelapse_id: int, request: Request, db: Session = Depends(get_db), current_user: dict = Depends(require_role('operator', scope='write:printers'))):
    from .timelapse_request_authority import restore_recording
    return restore_recording(request, db, current_user, TIMELAPSE_ROOT, timelapse_id)

VALID_SPEED_MULTIPLIERS={.5,1,1.5,2,4,8}

@router.post('/timelapses/{timelapse_id}/speed',tags=['Timelapses'])
def speed_timelapse(timelapse_id:int,request:Request,body:dict=Body(...),db:Session=Depends(get_db),current_user:dict=Depends(require_role('operator',scope='write:printers'))):
    return _edit_request(timelapse_id,request,body,db,current_user,'speed')

@router.get('/timelapses/{timelapse_id}/edits/{operation_id}',tags=['Timelapses'])
def edit_receipt(timelapse_id:int,operation_id:str,request:Request,db:Session=Depends(get_db),current_user:dict=Depends(require_role('operator',scope='write:printers'))):
    try:
        provider=require_timelapse_media_provider()
        evidence=selected_evidence(request,db,current_user,provider=provider,purpose='edit')
        engine=db.get_bind();db.rollback();db.close()
        return provider.execute_edit(engine,TIMELAPSE_ROOT,timelapse_id,evidence,operation_id,lookup=True)
    except MediaGuardBusy:return _recording_busy()
    except (EditUnavailable,RetirementUnavailable,MediaGuardUnavailable,OSError,ValueError):raise HTTPException(503,'Timelapse edit could not be confirmed') from None
    except Exception as error:
        if _edit_contention(error):raise HTTPException(503,'Timelapse edit is busy; retry the same operation') from None
        raise


# ====================================================================
# Cameras
# ====================================================================

@router.get("/cameras", tags=["Cameras"])
def list_cameras(db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """List printers with active camera streams.

    Returns cameras based on DB state (printers with camera URLs).
    A nonempty list triggers a go2rtc config sync so streams can recover.
    """
    from core.rbac import get_org_scope
    org = get_org_scope(current_user)
    pq = db.query(Printer).filter(Printer.is_active.is_(True), Printer.camera_enabled.is_(True))
    if should_filter_org(current_user, org):
        pq = pq.filter((Printer.org_id == org) | (Printer.org_id == None) | (Printer.shared == True))
    printers = pq.all()

    cameras = []
    for p in printers:
        from core.controlled_parts import allowed
        if not allowed(db, 'printer', p.id, current_user):
            continue
        url = get_camera_url(p)
        if url:
            cameras.append({"id": p.id, "name": p.name, "nickname": p.nickname, "model": p.model,
                            "has_camera": True, "display_order": p.display_order or 0, "camera_enabled": bool(p.camera_enabled)})

    if cameras:
        try:
            sync_go2rtc_config(db)
        except Exception:
            log.warning("Failed to sync go2rtc config while listing cameras")

    return sorted(cameras, key=lambda x: x.get("display_order", 0))


class CameraToggleRequest(BaseModel):
    enabled: StrictBool


@router.patch("/cameras/{printer_id}/toggle", tags=["Cameras"])
def toggle_camera(
    printer_id: int,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
    body: CameraToggleRequest | None = None,
):
    """Set the requested state, or toggle the camera when no body is supplied."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    # Changing the camera is a change to the printer: org ownership only. Sharing grants viewing.
    require_org_write(current_user, printer.org_id, "printer")

    # NULL streams nowhere (go2rtc and /cameras select TRUE only), so it is "off".
    new_state = body.enabled if body is not None else not bool(printer.camera_enabled)
    db.execute(text("UPDATE printers SET camera_enabled = :enabled WHERE id = :id"),
               {"enabled": new_state, "id": printer_id})
    db.commit()

    return {"id": printer_id, "camera_enabled": new_state}


@router.get("/cameras/{printer_id}/stream", tags=["Cameras"])
def get_camera_stream(printer_id: int, db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Get go2rtc stream info for a printer camera."""
    printer = routes_camera_health.camera_printer(db, printer_id, current_user)
    camera_url = get_camera_url(printer)
    if not camera_url:
        raise HTTPException(status_code=404, detail="Camera not found")

    from core.controlled_parts import policies
    controlled_camera = bool(policies(db, 'printer', printer_id))
    stream_name = f"printer_{printer_id}"

    return {
        "printer_id": printer_id,
        "printer_name": printer.name,
        "stream_name": stream_name,
        "webrtc_url": f"/api/cameras/{printer_id}/webrtc",
        "transport": "mjpeg" if current_user.get("_auth_kind") == "display" or controlled_camera or camera_url == CHAMBER_CAMERA_SOURCE or camera_url.lower().startswith(("http://", "https://")) else "webrtc",
    }


@router.post("/cameras/{printer_id}/webrtc", tags=["Cameras"])
async def camera_webrtc(printer_id: int, request: Request, db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Proxy WebRTC signaling to go2rtc."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_access(current_user, printer.org_id) and not printer.shared:
        raise HTTPException(status_code=404, detail="Printer not found")

    if not printer.is_active or not printer.camera_enabled:
        raise HTTPException(status_code=404, detail="Camera not found")
    from core.controlled_parts import assert_access
    assert_access(db, 'printer', printer_id, current_user)
    from core.controlled_parts import policies, refuse
    if policies(db, 'printer', printer_id):
        refuse(db, 'controlled_part_use_authenticated_mjpeg', 'printer', printer_id)
    camera_url = get_camera_url(printer)
    if not camera_url:
        raise HTTPException(status_code=404, detail="Camera not found")

    stream_name = f"printer_{printer_id}"
    body = await request.body()

    # Ensure go2rtc has this stream configured before proxying.
    # Only sync if the stream is genuinely missing — never restart just
    # because go2rtc is temporarily unreachable (e.g. mid-restart).
    go2rtc = await run_in_threadpool(lambda: go2rtc_target())  # one address check for both requests; refused under ITAR mode if not local
    try:
        async with httpx.AsyncClient(**go2rtc.client_kwargs) as client:
            streams_resp = await client.get(
                f"{go2rtc.url}/api/streams", timeout=2.0,
            )
            if streams_resp.status_code == 200:
                streams = streams_resp.json()
                if stream_name not in streams:
                    await run_serially(sync_go2rtc_config, db)
    except Exception:
        # go2rtc not reachable — write config but don't force a restart
        # (it may already be restarting). The client will retry.
        await run_serially(sync_go2rtc_config, db)

    try:
        async with httpx.AsyncClient(**go2rtc.client_kwargs) as client:
            resp = await client.post(
                f"{go2rtc.url}/api/webrtc?src={stream_name}",
                content=body,
                headers={"Content-Type": request.headers.get("content-type", "application/sdp")},
                timeout=5.0,
            )
        if resp.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"go2rtc returned {resp.status_code}")
        db.expire_all()
        assert_access(db, 'printer', printer_id, current_user)
        if policies(db, 'printer', printer_id):
            refuse(db, 'controlled_part_use_authenticated_mjpeg', 'printer', printer_id)
        await run_in_threadpool(audit_view, db, "camera.viewed", "printer", printer_id, "webrtc")
        return Response(content=resp.content, media_type=resp.headers.get("content-type", "application/sdp"))
    except httpx.ConnectError:
        raise HTTPException(status_code=502, detail="go2rtc is not reachable")
    except (httpx.TimeoutException, httpx.RemoteProtocolError):
        raise HTTPException(status_code=504, detail="go2rtc not ready — try again")


# ====================================================================
# OBS overlay camera (public route, token required)
# ====================================================================



def overlay_camera_principal(db: Session, token: Optional[str], printer: Optional[Printer]) -> dict:
    """Authorize an overlay camera stream from a scoped API token.

    OBS browser sources cannot log in or send headers, so the copied overlay
    URL carries a per-user scoped API token (``?token=odin_...``, revocable
    and expirable in Account > API Tokens). The token's user must be able to
    see the printer, exactly as for /cameras/{id}/webrtc.
    """
    from core.dependencies import resolve_user_api_token
    principal = resolve_user_api_token(token, db) if token else None
    if not principal:
        raise HTTPException(status_code=401, detail="A camera token is required")
    # Only a camera-only token (sole scope read:cameras) opens the relay: broader
    # tokens (read:printers, read, admin, ...) never belong in an OBS URL.
    from core.api_token_policy import is_camera_only
    if not is_camera_only(principal.get("_token_scopes") or []):
        raise HTTPException(status_code=403, detail="Overlay cameras need a camera-only (read:cameras) token")
    if printer is None or not (check_org_access(principal, printer.org_id) or printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    if not printer.is_active or not printer.camera_enabled or not get_camera_url(printer):
        raise HTTPException(status_code=404, detail="Camera not found")
    from core.controlled_parts import assert_access
    assert_access(db, 'printer', printer.id, principal)
    return principal


# A stream re-checks its token, user and camera this often, and ends on refusal.
OVERLAY_REVALIDATE_SECONDS = 30
# One token often serves a whole dashboard (Home Assistant: every printer's live tile), so its
# cap spans printers; the per-user and per-printer caps below still bound each camera.
OVERLAY_MAX_STREAMS_PER_TOKEN = 16
OVERLAY_MAX_STREAMS_PER_USER_PRINTER = 3   # one user's share of a printer's camera
OVERLAY_MAX_STREAMS_PER_PRINTER = 8        # small global ceiling per printer (per API worker)
# These caps are kept per API worker process (in memory): with N uvicorn workers a
# printer can serve up to N x the ceiling (and a token N x its cap). Accepted: the
# caps bound one worker's resources, and each stream still holds one go2rtc reader.
from modules.printers.mjpeg_relay import STREAMS as _overlay_streams


def overlay_stream_count() -> int:
    return len(_overlay_streams)


def _overlay_check(bind, token, printer_id) -> dict:
    """Blocking authorization (bcrypt, DB) in its own session. Returns who is watching
    and whether they may change the printer (owner/org operators and admins)."""
    with Session(bind=bind) as db:
        printer = db.query(Printer).filter(Printer.id == printer_id).first()
        principal = overlay_camera_principal(db, token, printer)
        privileged = (principal.get("role") in ("admin", "operator")
                      and check_org_access(principal, printer.org_id))
        return {"token_id": principal.get("_token_id"), "user_id": principal.get("id"), "privileged": bool(privileged)}


def _overlay_claim(viewer, printer_id):
    from modules.printers.mjpeg_relay import claim_stream
    return claim_stream(_overlay_streams, viewer, printer_id,
                        per_token=OVERLAY_MAX_STREAMS_PER_TOKEN,
                        per_user=OVERLAY_MAX_STREAMS_PER_USER_PRINTER,
                        per_printer=OVERLAY_MAX_STREAMS_PER_PRINTER,
                        label="overlay camera")


def _overlay_release(entry):
    from modules.printers.mjpeg_relay import release_stream
    release_stream(_overlay_streams, entry)


@router.get("/overlay/{printer_id}/camera", tags=["Overlay"])
async def overlay_camera_stream(printer_id: int, token: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """Camera-only OBS token relay; recheck authority without holding a session."""
    from modules.printers.mjpeg_relay import open_mjpeg
    from core.audit_actor import bind_verified_actor
    from fastapi.concurrency import run_in_threadpool
    def authorize():
        printer = db.get(Printer, printer_id)
        principal = overlay_camera_principal(db, token, printer)
        bind_verified_actor(db, principal, 'user_api_token')
    await run_in_threadpool(authorize)
    record = view_recorder(db, 'camera.viewed', 'printer', printer_id, 'mjpeg')
    bind = db.get_bind()
    db.close()

    def sync():
        with Session(bind=bind) as session:
            sync_go2rtc_config(session)

    return await open_mjpeg(
        printer_id, check=lambda: _overlay_check(bind, token, printer_id),
        sync=sync, claim=_overlay_claim, release=_overlay_release,
        revalidate_seconds=OVERLAY_REVALIDATE_SECONDS, audit=record,
        check_frame=_controlled_frame_guard(bind, printer_id),
    )


# One still frame for dashboards that poll (Home Assistant asks every ~10 s per camera).
# It reads go2rtc's JPEG of the already-shared upstream, so it opens no stream and takes no
# stream slot; callers of one printer inside the window below share a single upstream read.
OVERLAY_SNAPSHOT_SHARE_SECONDS = 1.0
OVERLAY_SNAPSHOT_FAILURE_SECONDS = 10.0   # a camera that just failed is not asked again for this long
OVERLAY_SNAPSHOT_SYNC_SECONDS = 60.0      # relay config sync at most this often per printer
OVERLAY_SNAPSHOT_KEEP_SECONDS = 30.0      # frames older than this are dropped from memory
OVERLAY_SNAPSHOT_MAX_BYTES = 8 * 1024 * 1024
_snapshot_frames: dict = {}    # printer_id -> (monotonic time, jpeg bytes)
_snapshot_failures: dict = {}  # printer_id -> (monotonic time, relay_missing: bool)
_snapshot_synced: dict = {}    # printer_id -> monotonic time of the last relay sync
_snapshot_locks: dict = {}     # printer_id -> asyncio.Lock (single flight per printer)


class _RelayHasNoStream(Exception):
    """go2rtc answered, but not with a frame for this camera (unknown stream, or no source yet)."""


async def _overlay_frame(printer_id: int) -> bytes:
    """The camera's current JPEG. Raises _RelayHasNoStream when the relay has none, or
    HTTPException(502) for anything else; a failure is remembered briefly so callers
    queued on a dead camera do not each wait out the upstream timeout."""
    import asyncio, time
    from modules.printers.route_utils import mjpeg_stream_name
    lock = _snapshot_locks.setdefault(printer_id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _snapshot_frames.get(printer_id)
        if cached and now - cached[0] < OVERLAY_SNAPSHOT_SHARE_SECONDS:
            return cached[1]
        failed = _snapshot_failures.get(printer_id)
        if failed and now - failed[0] < OVERLAY_SNAPSHOT_FAILURE_SECONDS:
            if failed[1]:
                raise _RelayHasNoStream()
            raise HTTPException(status_code=502, detail="Camera snapshot unavailable")
        for stale in [pid for pid, (at, _) in _snapshot_frames.items() if now - at > OVERLAY_SNAPSHOT_KEEP_SECONDS]:
            del _snapshot_frames[stale]
        frame, missing = bytearray(), False
        try:
            go2rtc = await run_in_threadpool(lambda: go2rtc_target())  # one address check; trust_env stays off in both modes, as before
            async with httpx.AsyncClient(**{**go2rtc.client_kwargs, "trust_env": False}) as client:
                async with client.stream("GET", f"{go2rtc.url}/api/frame.jpeg",
                                         params={"src": mjpeg_stream_name(printer_id)}, timeout=15,
                                         follow_redirects=False) as upstream:
                    if upstream.status_code != 200:
                        missing = True
                    else:
                        async for chunk in upstream.aiter_bytes():
                            frame.extend(chunk)
                            if len(frame) > OVERLAY_SNAPSHOT_MAX_BYTES:
                                break
        except httpx.HTTPError:
            frame = bytearray()
        if missing or len(frame) > OVERLAY_SNAPSHOT_MAX_BYTES or not frame.startswith(b"\xff\xd8\xff"):
            _snapshot_failures[printer_id] = (time.monotonic(), missing)
            if missing:
                raise _RelayHasNoStream()
            raise HTTPException(status_code=502, detail="Camera snapshot unavailable")
        _snapshot_failures.pop(printer_id, None)
        _snapshot_frames[printer_id] = (time.monotonic(), bytes(frame))
        return _snapshot_frames[printer_id][1]


@router.get("/overlay/{printer_id}/snapshot", tags=["Overlay"])
async def overlay_camera_snapshot(printer_id: int, token: Optional[str] = Query(None), db: Session = Depends(get_db)):
    """One JPEG for a camera-only token: the same authorization as the overlay stream
    (token, printer visibility, camera enabled, controlled-part audience) on every request."""
    from core.audit_actor import bind_verified_actor
    from core.audit_views import audit_view
    from fastapi.concurrency import run_in_threadpool
    from fastapi.responses import Response

    def authorize():
        principal = overlay_camera_principal(db, token, db.get(Printer, printer_id))
        bind_verified_actor(db, principal, 'user_api_token')

    await run_in_threadpool(authorize)
    import time
    try:
        frame = await _overlay_frame(printer_id)
    except _RelayHasNoStream:
        # The relay does not know this camera yet (first use, or a restart): sync its config
        # and retry, but at most once a minute per printer so a dead camera cannot keep
        # rewriting the relay under other viewers.
        last = _snapshot_synced.get(printer_id)
        if last is not None and time.monotonic() - last < OVERLAY_SNAPSHOT_SYNC_SECONDS:
            raise HTTPException(status_code=502, detail="Camera snapshot unavailable") from None
        _snapshot_synced[printer_id] = time.monotonic()
        await run_serially(sync_go2rtc_config, db)
        _snapshot_failures.pop(printer_id, None)
        try:
            frame = await _overlay_frame(printer_id)
        except _RelayHasNoStream:
            raise HTTPException(status_code=502, detail="Camera snapshot unavailable") from None
    # The frame may have been read for another caller: authorize again before releasing it.
    # The first check cached "no controlled work" on this request; work marked while the frame
    # was awaited must be seen, so that answer is dropped as well as the loaded rows.
    from core.controlled_cache import request_cache
    cache = request_cache(db)
    if cache is not None:
        for key in ('_controlled_present', '_controlled_any', '_controlled_history'):
            cache.pop(key, None)
    db.expire_all()
    await run_in_threadpool(authorize)
    await run_in_threadpool(audit_view, db, 'camera.viewed', 'printer', printer_id, 'snapshot')
    return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
