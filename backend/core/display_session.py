"""TV links and their short-lived, purpose-bound browser and socket credentials."""
from datetime import datetime, timedelta, timezone
import re

from fastapi import HTTPException
import jwt
from sqlalchemy import text
from starlette.routing import get_route_path

from core import auth
from core.api_token_policy import is_display, parse_token_scopes

COOKIE = "odin_display"
# The browser sends this cookie only to the versioned API. Normal SPA requests
# (including ordinary /tv) stay on /api and never acquire a display identity.
COOKIE_PATH = "/api/v1"
LIFETIME = timedelta(minutes=15)
_ROUTES = (
    ("GET", r"/auth/me", False),
    ("GET", r"/printers", False),
    ("GET", r"/alerts/summary", False),
    ("POST", r"/auth/ws-token", False),
    ("GET", r"/cameras/[0-9]+/stream", True),
    ("POST", r"/cameras/[0-9]+/webrtc", True),
    ("GET", r"/cameras/[0-9]+/mjpeg", True),
    ("GET", r"/cameras/[0-9]+/snapshot", True),
)


def display_allowed(method, path, cameras):
    return any(method == verb and (not needs_camera or cameras)
               and re.fullmatch(r"/api(?:/v1)?" + pattern, path)
               for verb, pattern, needs_camera in _ROUTES)


def claims(principal, *, ws=False):
    # No sub. Even an access-token reader that ignores special-purpose flags
    # cannot load the owner's account from this credential.
    return {"aud": "tv-ws" if ws else "tv", "display": True, "role": "viewer",
            "user_id": principal["id"], "group_id": principal.get("group_id"),
            "token_id": principal["_token_id"], "cameras": principal["_display_cameras"]}


def decode(raw, *, ws=False):
    try:
        data = jwt.decode(raw, auth.SECRET_KEY, algorithms=[auth.ALGORITHM],
                          audience="tv-ws" if ws else "tv",
                          options={"require": ["iat", "exp", "user_id", "token_id"]})
    except jwt.PyJWTError:
        return None
    if (data.get("display") is True and data.get("role") == "viewer" and "group_id" in data
            and data.get("ws", False) is ws and (not ws or data.get("capability_snapshot_id"))):
        return data


def admit_display(request):
    """Before route dispatch, including public handlers and idempotency replay."""
    raw = request.cookies.get(COOKIE)
    if raw is None and not get_route_path(request.scope).startswith(COOKIE_PATH + "/"):
        return
    if raw is None:
        # A missing cookie must never fall back to a signed-in owner on the TV.
        if request.headers.get("X-ODIN-Display") or request.query_params.get("tv_display"):
            raise HTTPException(401)
        return
    data = decode(raw)
    if not data:
        raise HTTPException(401)
    if ("idempotency-key" in request.headers
            or not display_allowed(request.method, get_route_path(request.scope), data.get("cameras") is True)):
        raise HTTPException(403)
    expected = request.headers.get("X-ODIN-Display") or request.query_params.get("tv_display")
    if expected and expected != str(data["token_id"]):
        raise HTTPException(401)
    request.state.display_claims = data


def resolve_display(db, data, *, camera=False):
    """Check live authority without retaining an owner's session or their privileges."""
    if not data:
        return None
    row = db.execute(text(
        "SELECT t.name, t.scopes, t.expires_at, u.username, u.group_id FROM api_tokens t "
        "JOIN users u ON t.user_id=u.id WHERE t.id=:tid AND u.id=:uid AND u.is_active IS TRUE "
        "AND u.role IN ('admin','operator')"
    ), {"tid": data["token_id"], "uid": data["user_id"]}).first()
    if not row or row.group_id != data["group_id"] or not row.expires_at:
        return None
    scopes = parse_token_scopes(row.scopes)
    if not is_display(scopes) or ((camera or data.get("cameras")) and "display:cameras" not in scopes):
        return None
    try:
        expiry = datetime.fromisoformat(row.expires_at) if isinstance(row.expires_at, str) else row.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            return None
    except (ValueError, AttributeError, TypeError):
        return None
    return {"id": data["user_id"], "username": row.username, "role": "viewer", "group_id": row.group_id,
            "_auth_kind": "display", "_token_id": data["token_id"], "_token_name": row.name,
            "_display_cameras": data.get("cameras") is True}


def display_user(request, db, data, side_effects):
    from core.audit_actor import bind_verified_actor
    from core.credential_write_guard import mark_noninteractive_principal
    from core.license_lock import authorize_user
    user = resolve_display(db, data)
    if not user:
        raise HTTPException(401, "This display link is no longer valid")
    authorize_user(db, user["id"], request=request)
    if side_effects:
        bind_verified_actor(db, user, "user_api_token")
        mark_noninteractive_principal()
    return user


def socket_user(raw):
    from core.db import SessionLocal
    data = decode(raw, ws=True)
    if data:
        with SessionLocal() as db:
            user = resolve_display(db, data)
            if user:
                user["_capability_snapshot_id"] = data["capability_snapshot_id"]
                return user


def expired_sockets(audience):
    from core.db import SessionLocal
    denied = []
    with SessionLocal() as db:
        for ws, user in audience:
            if not resolve_display(db, claims(user)):
                denied.append(ws)
    return denied
