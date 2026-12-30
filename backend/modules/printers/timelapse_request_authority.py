"""Capture only the already authenticated request carrier."""
from core.auth_headers import scoped_token, scoped_token_carrier
from fastapi import HTTPException
from fastapi.security.utils import get_authorization_scheme_param
from core.dependencies import validate_access_token

def selected_evidence(request,db,principal,*,provider,purpose,query_allowed=False):
    carrier=None
    if not principal and query_allowed and request.query_params.get('token'):
        credential=request.query_params['token'];principal=validate_access_token(credential,db)
        if principal:principal=dict(principal,_auth_kind='bearer_jwt');carrier='query'
    if not principal:raise HTTPException(401,'Not authenticated')
    kind=principal.get('_auth_kind')
    if carrier=='query':pass
    elif kind=='session_jwt':carrier='cookie';credential=request.cookies.get('session')
    elif kind=='bearer_jwt':
        scheme,credential=get_authorization_scheme_param(request.headers.get('authorization'));carrier='bearer'
        if scheme.lower()!='bearer':raise HTTPException(401,'Not authenticated')
    elif kind=='user_api_token':
        credential=scoped_token(request)
        carrier=scoped_token_carrier(request)
    elif kind=='legacy_global_api_key':carrier='api_key';credential=request.headers.get('x-api-key')
    else:raise HTTPException(401,'Unsupported authentication')
    if purpose=='read':
        from core.rbac import has_permission, token_scope_granted
        scopes=principal.get('_token_scopes',[])
        if not has_permission(principal.get('role'),'viewer') or (
            (scopes or kind=='user_api_token') and not token_scope_granted(scopes,'read:printers')
        ):
            raise HTTPException(403,'Insufficient timelapse read permission')
    from core.audit_actor import bind_verified_actor
    bind_verified_actor(db, principal)
    return provider.capture_action_credential(request,db,credential,kind=kind,carrier=carrier,purpose=purpose,selected=principal)


def recording_version(request):
    expected=request.query_params.get('version')
    if len(request.query_params.getlist('version'))>1:raise HTTPException(400,'Invalid version precondition')
    if expected is not None:
        import re
        if not re.fullmatch(r'"[A-Za-z0-9_-]{1,64}"',expected):raise HTTPException(400,'Invalid version precondition')
        expected=expected[1:-1]
    return expected


def restore_recording(request, db, principal, root, tid):
    import re
    from core.interfaces.timelapse_media import require_timelapse_media_provider
    from core.timelapse_media_errors import RetirementUnavailable
    from modules.archives.services import restore_timelapse
    values = request.headers.getlist('if-match')
    if not values:
        raise HTTPException(428, 'Choose a recording version.')
    if len(values) != 1 or not re.fullmatch(r'"[A-Za-z0-9_-]{1,64}"', values[0]):
        raise HTTPException(400, 'Invalid recording version.')
    try:
        evidence = selected_evidence(request, db, principal, provider=require_timelapse_media_provider(), purpose='edit')
        engine = db.get_bind()
        db.rollback()
        db.close()
        return restore_timelapse(engine, root, tid, evidence, values[0][1:-1])
    except RetirementUnavailable:
        raise HTTPException(503, 'Could not confirm access to this recording.') from None


def _edit_contention(error):
    from sqlalchemy.exc import DBAPIError
    if not isinstance(error,DBAPIError):return False
    code=getattr(error.orig,'sqlstate',None)
    sqlite=getattr(error.orig,'sqlite_errorcode',None)
    return code in ('55P03','40P01','57014') or (type(sqlite) is int and sqlite & 255 in (5,6))


def retry_recording_video(request, db, principal, root, tid, public_fields):
    from core.interfaces.timelapse_media import require_timelapse_media_provider
    from core.timelapse_media_errors import EditUnavailable, RetirementUnavailable
    from core.timelapse_media_lock import MediaGuardUnavailable
    from modules.archives.services import retry_video
    try:
        evidence = selected_evidence(request, db, principal, provider=require_timelapse_media_provider(), purpose='edit')
        db.rollback()
        return retry_video(db, root, tid, evidence, public_fields)
    except MediaGuardUnavailable:
        raise HTTPException(409, 'busy') from None
    except (EditUnavailable, RetirementUnavailable):
        raise HTTPException(503, 'Could not confirm access to this recording.') from None
    except Exception as error:
        if _edit_contention(error):
            raise HTTPException(409, 'busy') from None
        raise
