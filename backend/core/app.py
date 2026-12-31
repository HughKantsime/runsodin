"""FastAPI factory, module discovery, startup wiring, and middleware."""

import asyncio
import importlib
import logging
import os
import pathlib
from contextlib import asynccontextmanager
from threading import Event

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from core.license_lock import LicenseLockError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import get_route_path
from sqlalchemy import text

log = logging.getLogger("odin.api")
_TASK_SHUTDOWN_SECONDS = 10

_version_file = pathlib.Path(__file__).parent.parent.parent / "VERSION"
if _version_file.exists():
    __version__ = _version_file.read_text().strip()
else:
    __version__ = "2.14.1"


from core.app_websocket import ConnectionManager, ws_manager, _ws_broadcaster
from core.app_maintenance import (
    _discover_modules, _resolve_load_order, _periodic_cleanup,
    _check_schema_drift, _revoke_legacy_biometric_tokens, _apply_amber_default_branding, _check_signing_secret,
)

# Middleware setup

def _setup_middleware(app: FastAPI) -> None:
    """Configure rate limits and host validation."""
    from core.config import settings
    from core.rate_limit import limiter
    from slowapi import _rate_limit_exceeded_handler
    from slowapi.errors import RateLimitExceeded

    # Rate limiting
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    from core.remote_access import trusted_hosts
    hosts = trusted_hosts(settings)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=hosts,
    )


def _register_cors(app: FastAPI) -> None:
    from core.config import settings
    from core.remote_access import cors_origins

    _cors_origins = cors_origins(settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-API-Key",
            "Accept",
            # v1.8.9 (codex pass 10): agent-surface headers. Without
            # these in the allow-list, browser cross-origin clients
            # would fail preflight when sending the new primitives,
            # making safe retries + dry-run unavailable exactly in
            # the deployments where CORS is in play.
            "Idempotency-Key",
            "X-Dry-Run",
        ],
        expose_headers=[
            # Let JS read the replay indicator so SDKs can surface
            # "this was replayed" to their caller.
            "X-Idempotent-Replay",
            "X-ODIN-Export-Truncated",
            "X-ODIN-Export-Row-Limit",
            # GET /jobs: number of jobs matching the filters (the body stays a plain list).
            "X-Total-Count",
            # Printer DELETE stays 204; training scope warnings ride here.
            "X-ODIN-Training-Warnings",
        ],
    )

from core.app_allowlist import _ip_allowlist_denial


def _register_http_middleware(app: FastAPI, *, response_middleware=()) -> None:
    """Register @app.middleware("http") handlers for security headers and auth.

    ASGI middleware ordering note: `@app.middleware("http")` wraps
    earlier-registered middleware with later-registered ones. The net
    effect: the LAST registration in this function becomes the OUTERMOST
    wrapper registered here. The factory wraps it with trusted-proxy restoration.
    Security headers and CORS enclose the IP check, which precedes audit,
    response filtering, licence checks, and authentication.

    Codex pass 1 (2026-04-14) flagged a critical auth-bypass risk in
    the prior ordering: the idempotency middleware was registered
    outermost so cached replays could short-circuit BEFORE auth ran.
    An expired/revoked token could keep replaying 2xx responses
    forever. The ordering below puts `authenticate_request` outside
    idempotency/dry-run so every request — cache hit, cache miss,
    pending, or conflict — first passes the live auth chain (JWT
    expiry, token expiry, is_active, blacklist, session cookie). The
    idempotency and dry-run layers sit inside, only reached by
    authorized callers.

    `security_headers` is registered LAST and is therefore the
    OUTERMOST wrapper. It must wrap auth: when auth returns 401/403
    via JSONResponse without calling call_next, those early responses
    still need CSP/HSTS/etc. (ODIN-136 root cause: HSTS missing on
    `/api/health` 401 because security_headers was previously
    innermost and never ran on auth-rejected responses.) The
    middleware is purely additive on the response side — it does not
    short-circuit requests, so wrapping auth introduces no bypass.
    """
    from core.config import settings
    from core.camera_relay_path import is_relay_request
    from core.middleware.dry_run import dry_run_middleware
    from core.middleware.idempotency import idempotency_middleware

    _CSP_DIRECTIVES = "; ".join([
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "media-src 'self' blob:",
        "frame-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
    ])

    # v1.8.9 (post-codex-fix-1): dry-run + idempotency registered BEFORE
    # authenticate_request so auth wraps them on the inbound path.
    # A cache-replay request must pass the live auth chain (token
    # expiry, revocation, is_active) first; only then does idempotency
    # decide whether to replay. See idempotency_middleware for the
    # claim-before-execute protocol.
    app.middleware("http")(dry_run_middleware)
    app.middleware("http")(idempotency_middleware)

    def _is_public_browser_request(request: Request) -> bool:
        """Return whether a request may reach the public browser shell.

        The SPA document and its static bundle must load before a user has a
        session cookie.  API and server-owned prefixes remain behind the
        perimeter, except for the explicit route exceptions below.
        """
        if request.method not in ("GET", "HEAD"):
            return False
        # Security decisions must use the router's ASGI path, not the URL
        # reconstructed from the attacker-controlled Host header. Affected
        # Starlette versions can otherwise produce a request.url.path that
        # disagrees with the path actually dispatched by the router.
        path = get_route_path(request.scope)
        reserved = ("/slicer", "/api", "/static", "/health", "/ws", "/openapi.json")
        return not any(path == prefix or path.startswith(prefix + "/") for prefix in reserved)

    @app.middleware("http")
    async def authenticate_request(request: Request, call_next):
        """Check the configured API key or alternative credentials."""
        from core.db import SessionLocal
        from fastapi.responses import JSONResponse

        path = get_route_path(request.scope)
        from core.api_token_policy import SLICER_TOKEN_SUFFIX
        from core.auth_headers import scoped_token
        from core.rbac_routes import SLICER_ROUTES
        slicer_route = any(path == route_path for _, route_path in SLICER_ROUTES)
        if (path == "/slicer" or path.startswith("/slicer/")) and not slicer_route:
            return PlainTextResponse("Check the slicer address in ODIN.", status_code=404)
        if not slicer_route and (scoped_token(request) or "").endswith(SLICER_TOKEN_SUFFIX):
            return JSONResponse(status_code=403, content={"detail": "A slicer key can only send files."})
        _api_path = ""
        if path.startswith("/api/v1/"):
            _api_path = path[7:]
        elif path.startswith("/api/"):
            _api_path = path[4:]

        # Routes exempt from the global API key (they authenticate otherwise
        # or are public by design).
        if (
            path in ("/health", "/health/ready", "/ws", "/api/v1/ws")
            or path.endswith("/label")
            or path.endswith("/labels/batch")
            or _api_path.startswith("/auth")
            or (_api_path == "/display/session" and request.method == "POST")
            or slicer_route  # Receiver verifies its own upload-only key.
            or _api_path.startswith("/overlay/")
            or _api_path.startswith("/setup")
            or _api_path == "/license"
            or (_api_path == "/branding" and request.method == "GET")
            or path.startswith("/static/branding")
            or _is_public_browser_request(request)
            or request.method == "OPTIONS"
        ):
            return await call_next(request)

        if not settings.api_key:
            return await call_next(request)

        import hmac

        # Check X-API-Key header (API clients, CLI tools)
        api_key = request.headers.get("X-API-Key")
        if api_key:
            # Global API key (constant-time comparison)
            if hmac.compare_digest(api_key, settings.api_key):
                return await call_next(request)
            # Per-user scoped tokens (odin_ prefix) are validated by get_current_user
            if api_key.startswith("odin_"):
                return await call_next(request)
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid or missing API key"},
            )

        # Native clients deliberately do not retain browser cookies. Admit a
        # full access JWT, then let the route enforce its own auth and RBAC.
        from core.auth_headers import bearer_token
        bearer = bearer_token(request)
        if bearer and bearer.startswith("odin_"):
            return await call_next(request)  # Scoped token validation belongs to the route.
        if bearer and bearer.strip():
            from core.dependencies import validate_perimeter_access_token
            from starlette.concurrency import run_in_threadpool

            def validate_native_bearer():
                # SQLAlchemy sessions must be created, used and closed together
                # off the event loop, including when validation raises.
                with SessionLocal() as auth_db:
                    return validate_perimeter_access_token(bearer.strip(), auth_db, request=request)

            try:
                principal = await run_in_threadpool(validate_native_bearer)
            except LicenseLockError as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)
            except Exception:
                return JSONResponse(status_code=503, content={"detail": "Service temporarily unavailable"})
            if principal is not None:
                return await call_next(request)

        # Fallback: allow requests with a valid session cookie (browser SPA auth).
        # The login endpoint (bypassed above) sets an httpOnly session cookie;
        # subsequent browser requests include it automatically via credentials:'include'.
        session_cookie = request.cookies.get("session")
        if session_cookie:
            from core.auth import decode_token
            import jwt as _jwt
            from core.auth import SECRET_KEY, ALGORITHM
            cookie_valid = False
            try:
                token_data = decode_token(session_cookie)
                if token_data:
                    # Reject mfa_pending and ws-only tokens at the perimeter
                    payload = _jwt.decode(session_cookie, SECRET_KEY, algorithms=[ALGORITHM])
                    if not payload.get("mfa_pending") and not payload.get("ws"):
                        cookie_valid = True
            except Exception:
                pass  # malformed / expired cookie → fall through to 401
            if cookie_valid:
                return await call_next(request)

        # admit_display already verified the cookie and enforced the route allowlist.
        if getattr(request.state, "display_claims", None):
            return await call_next(request)

        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid or missing API key"},
        )

    from core.middleware.license_principal import LicensePrincipalMiddleware
    app.add_middleware(LicensePrincipalMiddleware, is_public_browser_request=_is_public_browser_request)

    for middleware in response_middleware:
        app.add_middleware(middleware)

    @app.middleware("http")
    async def check_ip_allowlist(request: Request, call_next):
        from core.db import SessionLocal

        # CORS handles preflights upstream. The camera relay authenticates its peer and token.
        if request.scope["path"] not in ("/health", "/health/ready") and not is_relay_request(request.scope):
            denial = _ip_allowlist_denial(SessionLocal, request.client.host if request.client else None)
            if denial == 403:
                return JSONResponse(status_code=403, content={"detail": "IP address not allowed"})
            if denial == 503:
                return JSONResponse(status_code=503, content={"detail": "Service temporarily unavailable"})

        from core.display_session import admit_display
        from fastapi import HTTPException
        try:
            admit_display(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        return await call_next(request)

    # Outside in: in-flight limit, trusted proxy, security headers, CORS, body budget, IP allowlist,
    # audit, controlled responses, licence, auth, idempotency, dry run, trusted host.
    from core.request_body_budget import RequestBodyBudgetMiddleware
    app.add_middleware(RequestBodyBudgetMiddleware)
    _register_cors(app)

    # ODIN-136: security_headers must stay outermost inside the trusted proxy.
    # Auth and IP checks can return 401/403/503 without calling the next layer.
    # When security_headers was inside them, those responses lost HSTS and CSP.
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        """Attach CSP and other security headers to every response."""
        response = await call_next(request)
        path = get_route_path(request.scope)
        if (path.startswith("/slicer/") and response.status_code >= 400
                and not response.headers.get("content-type", "").startswith("text/plain")):
            # Middleware can refuse before the upload handler (IP policy, fleet lock or rate limit).
            messages = {401: "Enter a valid slicer key from your ODIN account.",
                        403: "Ask an administrator to check access from your account and network.",
                        404: "Check the slicer address in ODIN.", 405: "Check the slicer address in ODIN.",
                        429: "Wait a moment before sending the file again."}
            headers = {k: v for k, v in response.headers.items() if k not in ("content-type", "content-length")}
            response = PlainTextResponse(messages.get(response.status_code, "Try connecting to ODIN again later."),
                                         status_code=response.status_code, headers=headers)
        response.headers["Content-Security-Policy"] = _CSP_DIRECTIVES
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "0"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # HSTS emitted unconditionally: RFC 6797 §7.2 requires UAs to ignore the
        # header over plain HTTP, so this is safe behind a TLS-terminating proxy
        # (openresty/NPM on the LAN edge) where request.url.scheme is "http".
        response.headers["Strict-Transport-Security"] = (
            "max-age=63072000; includeSubDomains; preload"
        )
        if path == "/openapi.json" or path.startswith(("/api/", "/slicer/")):
            # API responses can contain student, user, job, report, or auth
            # state. Shared lab browsers and intermediary caches must not keep it.
            # A poster may stay in the browser only with authorization on every reuse.
            route = getattr(request.scope.get("route"), "path", None)
            poster = (route in ("/api/timelapses/{timelapse_id}/poster", "/api/v1/timelapses/{timelapse_id}/poster")
                      and request.method in ("GET", "HEAD") and response.status_code in (200, 304)
                      and response.headers.get("Cache-Control") == "private, no-cache")
            if not poster:
                response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

# App factory

def _mount_static_assets(app,static_dir):
    from pathlib import Path
    from core.branding_storage import branding_directory,BrandingAssets
    directory=branding_directory(Path(static_dir).resolve()/'branding')
    assets=BrandingAssets(directory)
    app.state.branding_assets=assets
    app.mount('/static/branding',assets,name='branding-assets')
    app.mount('/static',StaticFiles(directory=static_dir),name='static')

def create_app() -> FastAPI:
    """Create and fully configure the ODIN FastAPI application.

    1. Discover all modules under backend/modules/.
    2. Resolve load order by REQUIRES/IMPLEMENTS declarations.
    3. Build ModuleRegistry; call each module's register(app, registry) at
       module-level (not in lifespan) so routes are registered before the
       SPA catch-all route and before the first request arrives.
    4. Create FastAPI instance with lifespan (for DB init, event bus, bg tasks).
    5. Attach middleware and CORS.
    6. Register WebSocket endpoint, health endpoint, and frontend static files.

    Returns the fully configured app object. Uvicorn finds it via main:app.
    """
    # Credential-bearing URLs (?token=...) must never reach access or error logs.
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.config import settings
    from core.db import engine, Base, get_db
    from core.auth import decode_token
    from core.registry import registry
    from core.itar import is_itar_mode, enforce_boot_config, env_configured_urls, license_portal_off

    # v1.8.9: ITAR boot-audit. If ODIN_ITAR_MODE=1, every configured
    # outbound destination must resolve to a private/loopback range or
    # the container refuses to start. This fails loud rather than
    # leaking the first outbound request.
    #
    # Webhook URLs live in `system_config` (DB-backed) so we can only
    # audit the statically-known ones here (license_server_url). The
    # webhook runtime guard (`enforce_request_destination` inside
    # safe_post/trusted_post) catches DB-configured URLs at send time.
    if is_itar_mode():
        log.warning(
            "ODIN_ITAR_MODE=1 — refusing outbound to public addresses. "
            "Private/loopback targets only. This is a hard mode."
        )
        # Codex pass 8 (2026-04-15): spoolman_url was missing from the
        # boot audit. Include every statically-known outbound URL.
        urls = [
            getattr(settings, "spoolman_url", "") or "",
            *env_configured_urls(),
        ]
        if license_portal_off():
            log.warning("ITAR mode: the license portal is off (no license server address is set). "
                        "Licences are activated from a file.")
        else:
            urls.insert(0, settings.license_server_url)
        enforce_boot_config(urls)

    # ODIN-142 Wake 2b: Bambu MQTT broker policy boot audit.
    # Refuses to start if `ODIN_ALLOW_INSECURE_BAMBU_BROKER` is set
    # together with `ODIN_ITAR_MODE=1`, or if the insecure-broker port
    # is unparsable, or if the allowlist contains a public IP literal.
    # No-op on production deploys (no env vars set).
    from modules.printers.telemetry.bambu.broker_policy import (
        enforce_boot_audit as _bambu_broker_boot_audit,
    )
    _bambu_broker_boot_audit()

    # Opt-in stress-test instrumentation. Env-gated so production code path
    # is byte-identical when unset. See tests/stress/mqtt/instrument.py.
    _stress_dir = os.environ.get("ODIN_STRESS_INSTRUMENTATION")
    if _stress_dir:
        try:
            from tests.stress.mqtt.instrument import install as _install_stress
            _install_stress(_stress_dir)
            log.warning("ODIN_STRESS_INSTRUMENTATION active — wrote to %s", _stress_dir)
        except Exception as _e:
            log.error("stress instrumentation install failed: %s", _e)

    # Module discovery and registry (at import time, not in lifespan)
    pkg_names = _discover_modules()
    ordered_pkgs = _resolve_load_order(pkg_names)

    log.info(f"Module load order: {[p.split('.')[-1] for p in ordered_pkgs]}")

    # Lifespan (DB init, event bus, background tasks)
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from core.audit_writer import background_section
        from core.schema.bootstrap import configure_orm
        configure_orm()
        if os.environ.get("SUPERVISOR_PROCESS_NAME") != "backend":
            from core.config import warn_unused_settings
            warn_unused_settings(log)
        from core.interfaces.filament_ownership import log_external_filament_accounting
        log_external_filament_accounting(logging.getLogger("uvicorn.error"))
        from core.event_bus import get_event_bus
        from core.ws_hub import subscribe_to_bus as ws_subscribe
        from modules.printers import register_subscribers as printers_register
        from modules.notifications import register_subscribers as notifications_register
        from modules.archives import register_subscribers as archives_register

        import faulthandler
        import signal
        faulthandler.register(signal.SIGUSR1, all_threads=True)

        _check_schema_drift(engine, Base)
        from core.dispatch_target_lock import data_folder_lock_warning
        warning = data_folder_lock_warning(engine)
        if warning:
            log.warning('%s', warning)
        from core.job_timeline import start, shutdown
        start("api", engine.url)

        # 2.0 one-time data cleanup: biometric refresh tokens minted before the
        # credential-route hardening (a scoped token could create one) are
        # revoked once, so every device re-enrols under the interactive-only
        # rule. Guarded by a system_config flag — no schema change.
        try:
            _revoke_legacy_biometric_tokens(engine)
        except Exception as e:
            log.warning("One-time biometric token revocation did not complete: %s", e)  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- static message; exception comes from SQL whose only bound values are the marker key, never token data

        try:
            with background_section():
                _check_signing_secret(engine)
        except Exception:
            log.warning("Could not check saved phone sign-ins. ODIN will try again at the next start.")

        # 2.2 one-time data fix: untouched green accent defaults move to the designed amber
        # (branding.AMBER_DEFAULTS). Guarded by a system_config flag; no schema change.
        try:
            _apply_amber_default_branding(engine)
        except Exception as e:
            log.warning("One-time branding default update did not complete: %s", type(e).__name__)

        # v1.8.9 codex pass 4: second ITAR audit, now that DB is
        # populated. The early `create_app`-level check only sees
        # static settings (license_server_url). DB-configured
        # webhooks / update URLs are only visible after migrations
        # run. Fail closed BEFORE accepting traffic if any of those
        # resolve to a public address under ITAR mode.
        if is_itar_mode():
            from core.itar import collect_db_configured_urls
            db_urls = collect_db_configured_urls()
            if db_urls:
                log.info(
                    "ITAR mode: auditing %d DB-configured outbound URL(s).",
                    len(db_urls),
                )
                enforce_boot_config(db_urls)
            # Saved printers with a public IP address (reported by id and name only).
            from core.itar import enforce_boot_printer_addresses
            enforce_boot_printer_addresses()

        # Validate all declared dependencies are satisfied
        registry.validate_dependencies()

        from modules.push.apns import warn_if_unconfigured
        warn_if_unconfigured(engine)

        # Wire event bus subscribers
        _bus = get_event_bus()
        ws_subscribe(_bus)
        printers_register(_bus)
        notifications_register(_bus)
        archives_register(_bus)

        log.info("Event bus initialized with module subscribers")

        if not settings.api_key:
            log.warning(
                "API_KEY is not set — perimeter authentication is DISABLED. "
                "All requests are accepted without an API key. "
                "Set API_KEY in your environment or docker-compose.yml for production use."
            )

        # Sync go2rtc camera config on startup
        try:
            from modules.printers.camera_relay import rotate_relay_secret
            from modules.printers.route_utils import sync_go2rtc_config_standalone
            # Per-boot secret for the internal camera relay (and go2rtc's RTSP credentials).
            # The container entrypoint rotates it and writes the go2rtc config before
            # go2rtc starts; then the API keeps it, and this sync restarts nothing.
            if os.environ.get("ODIN_CAMERA_RELAY_SECRET_ROTATED") != "1":
                rotate_relay_secret()
            sync_go2rtc_config_standalone()
            log.info("go2rtc config synced on startup")
        except Exception as e:
            log.warning(f"go2rtc config sync failed on startup: {e}")

        # Revoke combined read:cameras tokens (never valid in a release; overlay
        # URLs must carry camera-only tokens). Idempotent; never blocks startup.
        try:
            from core.db import SessionLocal
            from core.api_token_policy import revoke_legacy_camera_tokens
            with background_section(), SessionLocal() as session:
                revoked = await asyncio.to_thread(revoke_legacy_camera_tokens, session)
            if revoked:
                log.warning("Revoked %d legacy combined read:cameras API token(s)", revoked)
        except Exception as e:
            log.warning("Legacy camera token revocation failed on startup: %s", type(e).__name__)  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs only the exception class name

        try:
            from core.api_token_policy import revoke_invalid_displays
            with background_section(), SessionLocal() as session:
                await asyncio.to_thread(revoke_invalid_displays, session)
        except Exception:
            # Invalid combinations are also refused on every use.
            log.warning("Could not remove invalid TV display links at startup")

        def background_task(coro, *, name):
            # Tasks copy this context into their loops and to_thread calls.
            # Leave it before the lifespan yields to the server.
            with background_section():
                return asyncio.create_task(coro, name=name)

        from core.ws_hub import current_event_id
        last_event_id = await asyncio.to_thread(current_event_id)
        broadcast_task = asyncio.create_task(_ws_broadcaster(last_event_id), name="broadcast")
        cleanup_task = asyncio.create_task(_periodic_cleanup(), name="cleanup")
        # Replays job alerts a crash or a failed dispatch left in the outbox (migration 034).
        from modules.notifications.alert_outbox import run_sweeper
        from modules.notifications.automation_sender import run_sweeper as run_hook_sweeper
        outbox_task = background_task(run_sweeper(), name="outbox")
        hook_stop = Event()
        from modules.archives.services import start_filament_sweeper
        stop_filament_sweeper = start_filament_sweeper()
        hook_task = background_task(run_hook_sweeper(stop_event=hook_stop), name="hook")
        from modules.system.audit_integrity_job import run as audit_maintenance
        audit_task = asyncio.create_task(audit_maintenance(), name="audit")
        from modules.system.retention_job import run as nightly_retention
        retention_task = asyncio.create_task(nightly_retention(), name="retention")
        # Raises maintenance due-soon / overdue alerts once per stage change (hourly).
        from modules.system.maintenance_alerts import run as maintenance_alerts
        maintenance_alert_task = background_task(maintenance_alerts(), name="maintenance alert")
        from modules.inventory.demand_alerts import run as demand_alerts
        demand_alert_task = background_task(demand_alerts(), name="demand alert")
        from modules.orders.shopify_import import run as poll_shopify
        shopify_task = background_task(poll_shopify(), name="shopify")
        from modules.notifications.offline_alerts import run as offline_alerts
        offline_task = background_task(offline_alerts(), name="offline")
        from modules.notifications.temperature_alerts import run as temperature_alerts
        temperature_task = background_task(temperature_alerts(), name="temperature")
        from modules.models_library.services import poll_drop_folders
        drop_task = background_task(poll_drop_folders(), name="drop folders")
        from modules.notifications.pause_reminders import run as pause_reminders
        pause_reminder_task = background_task(pause_reminders(), name="pause reminder")
        from modules.printers.dispatch_background import startup, drain
        startup()
        from modules.printers.quiet_dispatch import run as retry_quiet_dispatch
        quiet_dispatch_task = background_task(retry_quiet_dispatch(), name="quiet dispatch")
        from modules.jobs.services import auto_plan
        planning_task = background_task(auto_plan.run(), name="planning")
        from modules.printers.services import start_plug_energy
        stop_plug_energy = start_plug_energy()
        try:
            try:
                yield
            finally:
                # Give planning a chance to finish its transaction before its services
                # stop. Bounded: a task that ignores cancellation must not hang shutdown.
                quiet_dispatch_task.cancel()
                planning_task.cancel()
                await asyncio.wait({planning_task}, timeout=_TASK_SHUTDOWN_SECONDS)
                hook_stop.set()
                stop_filament_sweeper()
                await asyncio.to_thread(stop_plug_energy)
                await asyncio.to_thread(drain, 30)
        finally:
            shutdown()
            tasks = (
                broadcast_task, cleanup_task, outbox_task, hook_task, audit_task,
                retention_task, maintenance_alert_task, demand_alert_task, shopify_task,
                offline_task, temperature_task, pause_reminder_task, drop_task,
            )
            for task in tasks:
                task.cancel()
            done, pending = await asyncio.wait(
                (*tasks, quiet_dispatch_task, planning_task), timeout=_TASK_SHUTDOWN_SECONDS,
            )
            for task in done:
                if not task.cancelled():
                    task.exception()  # Retrieve failures as gather(return_exceptions=True) did.
            if pending:
                log.warning("Background tasks did not stop in time (%s)",
                            ", ".join(sorted(task.get_name() for task in pending)))
            app.state.branding_assets.close()
            # SQLite's checkpoint on last close is best effort. A worker thread
            # may still hold a connection after its task has been cancelled.
            engine.dispose()

    # FastAPI instance
    app = FastAPI(
        title="O.D.I.N.",
        description=(
            "Orchestrated Dispatch & Inventory Network — "
            "Self-hosted 3D print farm management"
        ),
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )

    # Keep the advertised documentation entry points alongside versioned URLs.
    from starlette.responses import RedirectResponse
    from core.app_docs import docs_page

    _frontend_dist = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "dist"

    @app.api_route("/api/v1/docs", methods=["GET", "HEAD"], include_in_schema=False)
    async def swagger_docs(request: Request):
        return docs_page(request.scope.get("root_path", ""), _frontend_dist)

    @app.get("/api/docs", include_in_schema=False)
    @app.get("/api/redoc", include_in_schema=False)
    @app.api_route("/api/v1/redoc", methods=["GET", "HEAD"], include_in_schema=False)
    async def swagger_docs_alias(request: Request):
        return RedirectResponse(request.scope.get("root_path", "").rstrip("/") + "/api/v1/docs")

    from core.app_errors import register_error_handlers
    register_error_handlers(app)

    # Middleware (order matters: added in reverse call order for ASGI stack)
    _setup_middleware(app)
    from core.middleware.controlled_response import ControlledResponseMiddleware
    from core.middleware.audit_actor import AuditActorMiddleware
    _register_http_middleware(app, response_middleware=(ControlledResponseMiddleware, AuditActorMiddleware))
    from core.remote_access import TrustedProxySchemeMiddleware
    app.add_middleware(TrustedProxySchemeMiddleware, trusted=settings.odin_trusted_proxies)
    from core.middleware.in_flight_limit import InFlightLimitMiddleware, in_flight_settings
    limit, lease = in_flight_settings()
    if limit is not None:
        app.add_middleware(InFlightLimitMiddleware, limit=limit, lease_seconds=lease)
    log.info("API requests in flight: limit %s, lease %g seconds", limit or "off", lease)

    # Static files for branding assets
    static_dir = os.path.join(os.path.dirname(__file__), "..", "static")
    os.makedirs(static_dir, exist_ok=True)
    _mount_static_assets(app,static_dir)

    # Health endpoint (registered before module routes to ensure priority)
    @app.get("/health", tags=["System"], include_in_schema=False)
    async def health_root():
        """Root-level health check — delegates to system module health_check."""
        from modules.system import routes as system
        return await system.health_check()

    @app.get("/health/ready", tags=["System"], include_in_schema=False)
    def health_ready_root(db=Depends(get_db)):
        """Public orchestrator probe backed by database and migration checks."""
        from modules.system.routes_health import readiness_check
        return readiness_check(db)

    # WebSocket endpoint
    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket, token: str = Query(default=None)):
        """
        WebSocket endpoint for real-time printer telemetry and job updates.

        Requires a short-lived, purpose-limited JWT passed as a query parameter
        (?token=...). Rejects all other credentials and unauthenticated connections.
        """
        from core.db import SessionLocal as _ws_session
        denial = _ip_allowlist_denial(_ws_session, ws.client.host if ws.client else None)
        if denial is not None:
            await ws.close(code=4003, reason="IP address not allowed" if denial == 403 else "Service temporarily unavailable")
            return

        principal = None
        if token:
            token_data = decode_token(token)
            if not token_data:
                from core.display_session import socket_user
                principal = await asyncio.to_thread(socket_user, token)
            if token_data:
                try:
                    import jwt as jwt_library
                    from core import auth as auth_module
                    from core.db import SessionLocal

                    payload = jwt_library.decode(
                        token,
                        auth_module.SECRET_KEY,
                        algorithms=[auth_module.ALGORITHM],
                    )
                    capability_snapshot_id = payload.get("capability_snapshot_id")
                    if (
                        payload.get("ws") is True
                        and isinstance(capability_snapshot_id, str)
                        and capability_snapshot_id
                    ):
                        with SessionLocal() as db:
                            row = db.execute(
                                text("SELECT id, username, role, group_id, created_at FROM users WHERE username = :username AND is_active IS TRUE"),
                                {"username": token_data.username},
                            ).fetchone()
                            jti = payload.get("jti")
                            revoked = bool(jti) and db.execute(
                                text("SELECT 1 FROM token_blacklist WHERE jti = :jti"), {"jti": jti}
                            ).first() is not None
                        from core.dependencies import token_predates_account
                        # A ws token names its account by id too; a recreated username
                        # (new id, later created_at) must never inherit it.
                        bound_id = payload.get("user_id")
                        if row and (revoked or token_predates_account(payload, row)
                                    or (bound_id is not None and bound_id != row.id)):
                            row = None
                        if row:
                            principal = dict(row._mapping)
                            principal.pop("created_at", None)
                            principal["_auth_kind"] = "websocket_token"
                            principal["_token_id"] = str(payload.get("jti") or "")
                            principal["_capability_snapshot_id"] = capability_snapshot_id
                except Exception:
                    log.exception("WebSocket principal lookup failed")

        if not principal:
            await ws.close(code=4001, reason="Authentication required")
            return

        from core.license_lock import enabled as license_lock_enabled, LicenseLockError
        try:
            allowed = not license_lock_enabled() or await asyncio.to_thread(ws_manager.principal_allowed, principal)
        except LicenseLockError:
            from starlette.responses import JSONResponse
            if 'websocket.http.response' in ws.scope.get('extensions', {}):
                await ws.send_denial_response(JSONResponse(status_code=503, content={'detail': 'License policy temporarily unavailable'}))
            else:
                await ws.accept()
                await ws.close(code=1013, reason='license_policy_unavailable')
            return
        if not allowed:
            # Accept before closing so browsers receive the documented close
            # code, rather than an opaque failed HTTP handshake (1006).
            await ws.accept()
            await ws.close(code=4403, reason='license_user_locked')
            return
        await ws_manager.connect(ws, principal)
        try:
            await ws_manager.receive_messages(ws)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            ws_manager.disconnect(ws)

    @app.websocket("/api/v1/ws")
    async def websocket_endpoint_v1(ws: WebSocket, token: str = Query(default=None)):
        """Alias for /ws — native clients connect via /api/v1/ws."""
        await websocket_endpoint(ws, token=token)

    # Module registration — MUST happen before SPA catch-all
    for pkg in ordered_pkgs:
        mod = importlib.import_module(pkg)  # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- verified safe — plugin discovery via os.scandir, not user input
        # Record REQUIRES for dependency validation (done at startup)
        registry.record_requires(
            getattr(mod, "MODULE_ID", pkg),
            getattr(mod, "REQUIRES", []),
        )
        if hasattr(mod, "register"):
            try:
                mod.register(app, registry)
                log.debug(f"Registered module: {pkg}")
            except Exception as exc:
                log.error(f"Failed to register module {pkg!r}: {exc}", exc_info=True)

    # Production frontend serving (SPA fallback) — MUST be last route
    if (_frontend_dist / "assets").is_dir():
        from fastapi.responses import FileResponse

        app.mount(
            "/assets",
            StaticFiles(directory=os.path.join(_frontend_dist, "assets")),
            name="frontend-assets",
        )

        @app.get("/{path:path}", include_in_schema=False)
        async def _serve_frontend(path: str):
            if (
                path.startswith("api/")
                or path == "slicer" or path.startswith("slicer/")
                or path.startswith("static/")
                or path.startswith("health")
            ):
                from fastapi import HTTPException
                raise HTTPException(status_code=404)
            exact_path = os.path.realpath(os.path.join(_frontend_dist, path))
            if not exact_path.startswith(os.path.realpath(_frontend_dist)):
                from fastapi import HTTPException
                raise HTTPException(status_code=404)
            if path and os.path.isfile(exact_path):
                return FileResponse(exact_path)
            return FileResponse(os.path.join(_frontend_dist, "index.html"))

    return app
