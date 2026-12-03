"""Admission and parsing for multipart uploads."""
import shutil
import tempfile
from contextlib import AsyncExitStack

from fastapi import HTTPException, Request, params
from fastapi.dependencies.utils import get_dependant, solve_dependencies
from fastapi.routing import APIRoute
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.formparsers import MultiPartException, MultiPartParser

from core.print_file_limits import DISK_CHECK_THRESHOLD, MAX_COMPRESSED_BYTES
from core.print_upload_limits import (
    MAX_BACKUP_BYTES, MAX_BRANDING_BYTES, MAX_LICENSE_BYTES, MAX_ONNX_BYTES,
    MAX_PROFILE_BYTES, MAX_PROJECT_ZIP_BYTES, MAX_USER_CSV_BYTES,
    MULTIPART_FRAMING_BYTES, InvalidContentLengthError, UploadContentLengthExceeded,
    check_upload_content_length, size_refusal,
)
from core.storage_space import existing_storage_directory, print_file_storage_root, revision_storage_root


# Declared form uploads. Slicer and Education parse their authenticated streams directly.
REVISION_PATH = "/models/{model_id}/revisions"
LOGIN_PATH = "/auth/login"
MAX_ANONYMOUS_BODY_BYTES = 64 * 1024
# (method, path) -> (byte limit, check disk space, authenticate before parsing)
UPLOAD_LIMITS = {
    ("POST", LOGIN_PATH): (MAX_ANONYMOUS_BODY_BYTES, False, False),
    ("POST", REVISION_PATH): (MAX_COMPRESSED_BYTES, True, True),
    ("POST", "/print-files/upload"): (MAX_COMPRESSED_BYTES, True, True),
    ("POST", "/prints"): (MAX_COMPRESSED_BYTES, True, True),
    ("POST", "/users/import"): (MAX_USER_CSV_BYTES, False, True),
    ("POST", "/vision/models"): (MAX_ONNX_BYTES, False, True),
    ("POST", "/projects/import"): (MAX_PROJECT_ZIP_BYTES, False, True),
    ("POST", "/profiles/import"): (MAX_PROFILE_BYTES, False, True),
    ("POST", "/branding/logo"): (MAX_BRANDING_BYTES, False, True),
    ("POST", "/branding/favicon"): (MAX_BRANDING_BYTES, False, True),
    ("POST", "/backups/restore"): (MAX_BACKUP_BYTES, False, True),
    ("POST", "/license/upload"): (MAX_LICENSE_BYTES, False, True),
}


class MultipartHeadersTooLarge(MultiPartException):
    pass


class BoundedMultiPartParser(MultiPartParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.total_header_bytes = 0

    def on_part_begin(self):
        super().on_part_begin()
        self.part_header_bytes = 0

    def _count_header_bytes(self, size):
        if self.part_header_bytes + size > 8 * 1024 or self.total_header_bytes + size > 64 * 1024:
            raise MultipartHeadersTooLarge("Multipart headers too large")
        self.part_header_bytes += size
        self.total_header_bytes += size

    def on_header_field(self, data, start, end):
        self._count_header_bytes(end - start)
        super().on_header_field(data, start, end)

    def on_header_value(self, data, start, end):
        self._count_header_bytes(end - start)
        super().on_header_value(data, start, end)

    async def parse(self):
        try:
            return await super().parse()
        except BaseException as exc:
            # Starlette only closes these on MultiPartException and OSError.
            # A streamed refusal or a disconnected client also abandons the form.
            for file in self._files_to_close_on_error:
                file.close()
            if isinstance(exc, MultipartParseError):
                raise MultiPartException("The upload could not be read.") from exc
            raise


class BoundedFormRequest(Request):
    async def _get_form(self, *, max_files=1000, max_fields=1000, max_part_size=1024 * 1024):
        if self._form is None:
            content_type, _ = parse_options_header(self.headers.get("content-type"))
            if content_type != b"multipart/form-data":
                return await super()._get_form(max_files=max_files, max_fields=max_fields,
                                               max_part_size=max_part_size)
            parser = BoundedMultiPartParser(self.headers, self.stream(), max_files=max_files,
                                            max_fields=max_fields, max_part_size=max_part_size)
            try:
                self._form = await parser.parse()
            except MultipartHeadersTooLarge:
                raise HTTPException(400, "The upload could not be read.") from None
            except MultiPartException as exc:
                if "app" in self.scope:
                    raise HTTPException(400, exc.message) from None
                raise
        return self._form


def precheck_upload_request(request, limit, framing_bytes, oversize_detail=None):
    """Refuse oversized multipart requests on Content-Length before reading the body."""
    try:
        return check_upload_content_length(
            request.headers.get("content-length"), max_upload_bytes=limit, framing_bytes=framing_bytes
        )
    except InvalidContentLengthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except UploadContentLengthExceeded as exc:
        raise HTTPException(status_code=413, detail=oversize_detail or str(exc)) from None


def check_disk_space(size, storage_root):
    if size is None or size <= DISK_CHECK_THRESHOLD:
        return
    try:
        enough = all(shutil.disk_usage(existing_storage_directory(path)).free >= 4 * size
                     for path in (storage_root, tempfile.gettempdir()))
    except (OSError, RuntimeError):
        enough = False
    if not enough:
        raise HTTPException(status_code=507, detail="Not enough free disk space for this file")


class MultipartBudget:
    """Check declared and streamed bytes before the multipart parser spools them."""
    def __init__(self, request, limit, storage_root, *, whole_body=False):
        self.limit = limit
        self.storage_root = storage_root
        self.oversize_detail = "Request body is too large." if whole_body else None
        framing = 0 if whole_body else MULTIPART_FRAMING_BYTES
        self.body_limit = limit + framing
        self.declared = precheck_upload_request(request, limit, framing, self.oversize_detail) or 0
        self.received = 0
        if storage_root is not None:
            check_disk_space(self.declared, storage_root)

    def accept(self, chunk):
        self.received += len(chunk)
        if self.received > self.body_limit:
            detail = self.oversize_detail or size_refusal(self.received, self.limit)
            raise HTTPException(status_code=413, detail=detail)
        if self.storage_root is not None and self.received > self.declared:
            check_disk_space(self.received, self.storage_root)
        return max(self.declared, self.received)

    async def stream(self, request):
        async for chunk in request.stream():
            self.accept(chunk)
            yield chunk


class BoundedUploadRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        if not any(isinstance(field.field_info, params.Form) for field in self._flat_dependant.body_params):
            return original

        # FastAPI reconstructs each route at each API mount during registration.
        path = self.path
        for prefix in ("/api/v1/", "/api/"):
            if path.startswith(prefix):
                path = path[len(prefix) - 1:]
                break
        for method in self.methods:
            if (method, path) not in UPLOAD_LIMITS:
                raise ValueError(f"Missing multipart upload limit for {method} {self.path}")
            limit, _, authenticate = UPLOAD_LIMITS[method, path]
            if not authenticate and limit > MAX_ANONYMOUS_BODY_BYTES:
                raise ValueError(f"Anonymous body limit exceeds 64 KiB for {method} {self.path}")

        from core.dependencies import _resolve_current_user
        credentials = get_dependant(path=self.path, call=_resolve_current_user)

        async def handler(request):
            limit, disk_check, authenticate = UPLOAD_LIMITS[request.method, path]
            if authenticate:
                # Resolve the same header/cookie credentials as get_current_user.
                # End the auth DB session before a potentially long multipart read.
                async with AsyncExitStack() as stack:
                    auth_request = Request({**request.scope, "fastapi_inner_astack": stack,
                                            "fastapi_function_astack": stack})
                    solved = await solve_dependencies(
                        request=auth_request, dependant=credentials, async_exit_stack=stack,
                        dependency_overrides_provider=request.app, embed_body_fields=False,
                    )
                    if solved.errors or not await _resolve_current_user(**solved.values):
                        raise HTTPException(status_code=401, detail="Not authenticated")
            storage = None
            if disk_check:
                storage = revision_storage_root() if path == REVISION_PATH else print_file_storage_root()
            budget = MultipartBudget(request, limit, storage, whole_body=not authenticate)

            async def bounded_receive():
                message = await request.receive()
                checked = budget.accept(message.get("body", b""))
                if disk_check:
                    request.state.disk_checked_bytes = checked
                return message

            bounded = BoundedFormRequest(request.scope, bounded_receive, request._send)
            if not authenticate:
                # Check the entire anonymous body before any parser opens a file.
                # Request.form() also ignores unsupported media types without reading.
                await bounded.body()
            return await original(bounded)

        return handler
