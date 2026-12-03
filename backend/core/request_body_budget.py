"""Bound HTTP request bodies before application middleware or parsers can buffer them."""
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.routing import compile_path, get_route_path

from core.multipart_bounds import UPLOAD_LIMITS
from core.print_upload_limits import DEFAULT_REQUEST_BODY_BYTES, MAX_OPEN_CATALOGUE_BYTES, MIB


# (method, API route template, maximum wire bytes), sorted by method and path.
EXCEPTIONS = (
    # Roster imports can confirm 10,000 accounts in one request.
    ("POST", "/education/roster/{connection_id}/import", 4 * MIB),
    # The paired roster preview uses the same import workflow budget.
    ("POST", "/education/roster/{connection_id}/preview", 4 * MIB),
    # Leave headroom for the catalogue reader to return its own size refusal.
    ("POST", "/filaments/open-catalogue/upload", MAX_OPEN_CATALOGUE_BYTES + 64 * 1024),
    # Slicer profiles carry raw configuration text.
    ("POST", "/profiles", 4 * MIB),
    # Apply uses the profile workflow budget.
    ("POST", "/profiles/{profile_id}/apply", 4 * MIB),
    # Revisions carry the full replacement text.
    ("POST", "/profiles/{profile_id}/revisions", 4 * MIB),
    # 200 rows of 2,000-character notes and labels, including JSON Unicode escapes.
    ("POST", "/spools/receive/bulk", 8 * MIB),
    # Profile edits can replace the entire configuration.
    ("PUT", "/profiles/{profile_id}", 4 * MIB),
)

_API_RULES = [
    (method, compile_path(path)[0], None) for method, path in
    (*UPLOAD_LIMITS, ("POST", "/education/submissions"))
] + [(method, compile_path(path)[0], limit) for method, path, limit in EXCEPTIONS]


def request_limit(method, path):
    if (method, path) == ("POST", "/slicer/api/files/local"):
        return None
    for prefix in ("/api/v1/", "/api/"):
        if path.startswith(prefix):
            relative = path[len(prefix) - 1:]
            for rule_method, pattern, limit in _API_RULES:
                if method == rule_method and pattern.fullmatch(relative):
                    return limit
            break
    return DEFAULT_REQUEST_BODY_BYTES


def size_refusal(limit):
    size = f"{limit / MIB:g} MiB" if limit >= MIB else f"{limit / 1024:g} KiB"
    return JSONResponse({"detail": f"Request body is too large. The limit for this request is {size}."},
                        status_code=413)


class RequestBodyBudgetMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = request_limit(scope["method"], get_route_path(scope))
        if limit is None:
            return await self.app(scope, receive, send)

        lengths = [value for key, value in scope["headers"] if key.lower() == b"content-length"]
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit():
                response = JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)
                return await response(scope, receive, send)
            # Compare decimal magnitudes without converting unbounded input to an int.
            length = lengths[0].lstrip(b"0")
            maximum = str(limit).encode()
            if (len(length), length) > (len(maximum), maximum):
                return await size_refusal(limit)(scope, receive, send)

        received = 0
        ended = False
        started = False

        async def bounded_receive():
            nonlocal received, ended
            if received <= limit:
                message = await receive()
                ended = not message.get("more_body", False)
                received += len(message.get("body", b""))
                if received <= limit:
                    return message
            raise ClientDisconnect()

        async def checked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                # For an unframed HTTP/1 request the server normally supplies an
                # immediate empty body. Account for any ASGI bytes supplied even
                # if the perimeter refused before reading. Never wait for a
                # chunked upload before returning an authentication challenge.
                if (message["status"] == 401 and not lengths and scope.get("http_version", "1.1") in ("1.0", "1.1")
                        and not any(k.lower() == b"transfer-encoding" for k, _ in scope["headers"])):
                    while not ended and received <= limit:
                        await bounded_receive()
                if received <= limit:
                    started = True
            if received <= limit:
                await send(message)

        try:
            await self.app(scope, bounded_receive, checked_send)
        except Exception:
            if received <= limit or started:
                raise
        if received > limit:
            if started:
                # ASGI servers close incomplete responses when the app raises.
                raise ClientDisconnect()
            # Parsers can translate receive errors into their own responses.
            # Only the budget refusal is published after crossing the boundary.
            await size_refusal(limit)(scope, receive, send)
