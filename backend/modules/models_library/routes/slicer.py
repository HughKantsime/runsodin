"""Receive the print-host requests sent by desktop slicers."""
import asyncio
import errno
import logging
from pathlib import Path
from threading import Event
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Security
from fastapi.security import APIKeyHeader, HTTPBearer
from python_multipart.exceptions import FormParserError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException
from starlette.responses import JSONResponse, PlainTextResponse

from core.ams_mapping import accessible_printer
from core.api_token_policy import SLICER_SCOPE
from core.audit_actor import bind_verified_actor
from core.auth_headers import scoped_token
from core.db import get_db
from core.dependencies import resolve_drop_owner, resolve_user_api_token
from core.errors import ErrorCode, OdinError
from core.license_lock import LicenseLockError
from core.multipart_bounds import BoundedMultiPartParser, BoundedUploadRoute, MultipartBudget
from core.print_payload import PlateSelectionError
from core.print_file_limits import EDUCATION_UPLOAD_BYTES, MAX_COMPRESSED_BYTES, MIB
from core.print_upload_limits import MAX_UPLOAD_BYTES
from core.rate_limit import limiter
from core.rbac import handler_enforces_token_scope
from core.slicer_tokens import DuplicateSlicerJob, SlicerRefusal, admit_job, audit, check_action
from modules.models_library.routes.models_crud import stage_model_schedule
from modules.models_library.routes.print_files import ALLOWED_PRINT_FILE_EXTENSIONS, store_print_file
from modules.models_library.schemas import ModelScheduleOptions
from modules.models_library.upload_storage import print_file_storage_root
from modules.organizations.services import check_slicer_education, submit_slicer_education

router = APIRouter(tags=["Slicer"], route_class=BoundedUploadRoute, dependencies=[
    Depends(handler_enforces_token_scope(SLICER_SCOPE)),
    Security(APIKeyHeader(name="X-Api-Key", scheme_name="SlicerKey", auto_error=False)),
    Security(HTTPBearer(scheme_name="SlicerBearer", auto_error=False)),
])


class FileTooLarge(MultiPartException):
    pass


class UploadCancelled(SlicerRefusal):
    pass


async def receive_education(request, db, actor, file):
    disconnected = Event()

    async def watch_disconnect():
        while True:
            if (await request.receive())["type"] == "http.disconnect":
                disconnected.set()
                return

    def check_connection():
        if disconnected.is_set():
            raise UploadCancelled(499, "Upload cancelled.")

    watcher = asyncio.create_task(watch_disconnect())
    try:
        await run_in_threadpool(submit_slicer_education, db, actor, file, check_connection)
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logging.getLogger("odin.api").debug("Slicer disconnect watcher failed (%s)", type(exc).__name__)


class SlicerForm(BoundedMultiPartParser):
    """Bound part headers in memory and file data in the multipart spool."""
    active_part = False
    complete = False

    def __init__(self, *args, education=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.limit = EDUCATION_UPLOAD_BYTES if education else MAX_UPLOAD_BYTES
        self.size_message = size_message(education)

    def on_headers_finished(self):
        super().on_headers_finished()
        self.part_bytes = 0
        self.active_part = True

    def on_part_end(self):
        super().on_part_end()
        self.active_part = False

    def on_end(self):
        super().on_end()
        self.complete = True

    async def parse(self):
        try:
            form = await super().parse()
            if not self.complete:
                raise MultiPartException("Incomplete upload")
            return form
        except BaseException:
            # Publish the unfinished part through the normal callback so all open
            # uploads can be closed, including on disconnect or malformed headers.
            if self.active_part:
                self.on_part_end()
            for _, part in self.items:
                if isinstance(part, UploadFile):
                    part.file.close()
            raise

    def on_part_data(self, data, start, end):
        self.part_bytes += end - start
        if self.part_bytes > self.limit:
            raise FileTooLarge(self.size_message)
        super().on_part_data(data, start, end)


def size_message(education):
    limit = EDUCATION_UPLOAD_BYTES if education else MAX_COMPRESSED_BYTES
    return f"The file exceeds the {limit // MIB} MiB limit."


def refusal(exc, stored, *, education=False):
    if isinstance(exc, SlicerRefusal):
        status, message = exc.status_code, exc.detail
    elif isinstance(exc, OSError):
        logging.getLogger("odin.api").warning("Slicer file storage failed (errno=%s, strerror=%r, path=%r)",
                                              exc.errno, exc.strerror, exc.filename)
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            status, message = 507, "Ask an administrator to free storage space."
        else:
            status, message = 503, "Ask an administrator to check ODIN's file storage."
    elif isinstance(exc, LicenseLockError):
        status, message = exc.status_code, "Ask an administrator to check your license access."
    elif isinstance(exc, FileTooLarge):
        status, message = 413, exc.message
    elif isinstance(exc, (MultiPartException, FormParserError)):
        status, message = 400, "Send one file using your slicer's upload button."
    else:
        status = getattr(exc, "status_code", getattr(exc, "status", 500))
        code = getattr(exc, "code", None)
        headers = getattr(exc, "headers", None) or {}
        if status == 507:
            message = "Ask an administrator to free storage space."
        elif isinstance(exc, OdinError) and exc.extra.get("reason") == "budget_exceeded":
            message = exc.detail
        elif code == ErrorCode.quota_exceeded:
            message = "Your quota has been reached, so check your allowance before sending again."
        elif status == 413:
            message = size_message(education)
        elif code == ErrorCode.training_required:
            message = "Complete the required training before submitting this file."
        elif code == ErrorCode.feature_disabled or "X-ODIN-License-Feature" in headers:
            message = "Ask an administrator to check the license for this action."
        elif isinstance(exc, PlateSelectionError):
            message = "Choose a plate that exists in this file."
        elif status == 403:
            message = "Ask an administrator to check your permission for this action."
        elif status == 404:
            message = "Check that you can still use the selected destination."
        elif status == 429:
            message = "Wait a moment before sending the file again."
        elif status in (400, 422):
            message = "Check the file format and the selected destination."
        elif status == 409:
            message = "Check the file and its destination before trying again."
        else:
            message = "Check the upload in ODIN before trying again."
    if stored:
        message = "The file is in your library. " + message
    return PlainTextResponse(message, status_code=status, headers=getattr(exc, "headers", None))


def authorize(db, request, drop=None):
    if drop is None:
        actor = resolve_user_api_token(scoped_token(request), db, request, for_slicer=True)
    else:
        actor = resolve_drop_owner(db, request, drop.key_id, drop.folder)
    if not actor:
        raise SlicerRefusal(401, "Enter a valid slicer key from your ODIN account.")
    request.state.slicer_actor = actor
    bind_verified_actor(db, actor)
    settings = actor["_slicer"]
    if drop is not None:
        from core.drop_folders import require_available
        actor.update(_drop_folder=drop.folder, _drop_claim=drop.claim)
        require_available(db, settings["arrival"])
    if settings["arrival"] not in ("library", "queue", "education"):
        raise SlicerRefusal(403, "Create a slicer key with a valid destination.")
    check_action(db, actor, "upload.upload")
    if settings["arrival"] == "queue":
        check_action(db, actor, "jobs.submit")
        if settings["printer_id"] is not None:
            accessible_printer(db, settings["printer_id"], actor)
    elif settings["arrival"] == "education":
        check_slicer_education(db, actor, settings["cost_center_id"])
    return actor


def record_refusal(db, request, stored=None, *, reason=None):
    db.rollback()
    actor = getattr(request.state, "slicer_actor", None)
    if actor:
        audit(db, actor, "refused", stored["id"] if stored else None, reason=reason)
        db.commit()


def queue_upload(db, actor, file_id, model_id, digest, plate, start, prepared_settings):
    printer_id = actor["_slicer"]["printer_id"]
    if printer_id is not None:
        accessible_printer(db, printer_id, actor)
    options = ModelScheduleOptions(plate_index=plate, hold=not start, print_file_id=file_id, payload_sha256=digest)
    # Web creation charges quota before appending to the audit chain (which
    # can lock the actor row). Keep that order inside the queue savepoint.
    try:
        staged = stage_model_schedule(db, model_id, printer_id, options, actor, uploaded_file_id=file_id,
                                      prepared_settings=prepared_settings)
        db.flush()
    except (OdinError, HTTPException):
        # A duplicate refuses the whole upload even if it no longer fits the
        # budget/quota. The savepoint rolls back this check on every refusal.
        admit_job(db, actor, file_id, digest)
        raise
    admit_job(db, actor, file_id, digest)
    return staged


async def receive(request, db, *, upload, drop=None):
    stored = None
    form = None
    education = False
    schedule = {}
    try:
        actor = await run_in_threadpool(authorize, db, request, drop)
        from core.credential_write_guard import mark_noninteractive_principal
        mark_noninteractive_principal()
        if not upload:
            from core.app import __version__
            return {"api": "0.1", "server": __version__}
        db.rollback()  # Release admission and training locks while the client sends bytes.
        education = actor["_slicer"]["arrival"] == "education"
        if drop is not None:
            if drop.failure:
                raise SlicerRefusal(409, drop.failure)
            file = drop.file
            fields = {"print": "false" if actor["_drop_hold"] else "true"}
        else:
            budget = MultipartBudget(request, EDUCATION_UPLOAD_BYTES if education else MAX_UPLOAD_BYTES,
                                     None if education else print_file_storage_root())

            parser = SlicerForm(request.headers, budget.stream(request), education=education,
                                max_files=1, max_fields=32, max_part_size=4096)
            form = await parser.parse()
            file = form.get("file")
            fields = form
        if not isinstance(file, UploadFile) or not file.filename:
            raise SlicerRefusal(400, "Choose a sliced file to send.")
        file.filename = Path(file.filename.replace("\\", "/")).name
        start = fields.get("print", "false")
        raw_plate = fields.get("plateindex", "1")
        if start not in ("true", "false"):
            raise SlicerRefusal(400, "Choose Upload or Upload and print in your slicer.")
        if not isinstance(raw_plate, str) or not raw_plate.isascii() or not raw_plate.isdigit() or len(raw_plate) > 9 or int(raw_plate) < 1:
            raise SlicerRefusal(400, "Choose a plate number starting at one.")
        plate = int(raw_plate) - 1
        folder = fields.get("path")
        if isinstance(folder, str):
            actor["_slicer_folder"] = "".join(c for c in folder[:255] if c.isprintable()).strip()
        mode = actor["_slicer"]["arrival"]
        if mode == "education":
            if plate:
                raise SlicerRefusal(400, "Export the selected plate as plate one for teacher review.")
            if not file.filename.lower().endswith(".3mf"):
                raise SlicerRefusal(400, "Send a sliced 3MF file for teacher review.")
            await receive_education(request, db, actor, file)
            location = "/education?tab=submissions"
        else:
            if mode == "library" and "plateindex" in fields:
                actor["_slicer_plate"] = plate
            if Path(file.filename).suffix.lower() not in ALLOWED_PRINT_FILE_EXTENSIONS:
                raise SlicerRefusal(400, "Send a 3MF, G-code, or binary G-code file.")
            queue_error = None
            alert_plan = None

            def stage_job(file_id, model_id, digest, *, prepared_settings):
                nonlocal queue_error, alert_plan, schedule
                try:
                    with db.begin_nested():
                        schedule, alert_plan = queue_upload(db, actor, file_id, model_id, digest, plate, start == "true",
                                                            prepared_settings)
                except DuplicateSlicerJob:
                    raise  # Reject the whole upload, including the new file.
                except Exception as exc:
                    queue_error = exc  # Keep the library file if scheduling alone failed.

            stored = await store_print_file(file, None, actor, db, required_scope=SLICER_SCOPE,
                                            stage_job=stage_job if mode == "queue" else None)
            if queue_error is not None:
                raise queue_error
            if alert_plan is not None:
                from modules.notifications.services import deliver_staged_alert
                if drop is not None:
                    from core.itar import is_itar_mode
                    if is_itar_mode():
                        from dataclasses import replace
                        alert_plan = replace(alert_plan, suppress_external=True)
                await run_in_threadpool(deliver_staged_alert, db, alert_plan)
            location = "/models?" + urlencode({"q": stored["model_name"]})
        response = {"done": True, "files": {"local": {"name": file.filename}}}
        if "budget_warning" in schedule:
            response["budget_warning"] = schedule["budget_warning"]
        return JSONResponse(response, status_code=201,
                            headers={"Location": request.scope.get("root_path", "") + location})
    except Exception as exc:
        if not isinstance(exc, (HTTPException, OdinError, MultiPartException, FormParserError, OSError)):
            logging.getLogger("odin.api").warning("Slicer upload failed (%s)", type(exc).__name__)
        try:
            if drop is not None and getattr(request.state, "slicer_actor", None):
                request.state.slicer_actor.update(_drop_folder=drop.folder, _drop_claim=drop.claim)
            record_refusal(db, request, stored, reason="cancelled" if isinstance(exc, UploadCancelled) else None)
        except Exception:
            db.rollback()
            logging.getLogger("odin.api").warning("Could not record the slicer refusal")
        return refusal(exc, stored, education=education)
    finally:
        if form is not None:
            await form.close()


@router.get("/api/version")
@limiter.limit("60/minute")
async def version(request: Request, db=Depends(get_db)):
    return await receive(request, db, upload=False)


@router.post("/api/files/local", status_code=201, openapi_extra={"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "required": ["file"], "properties": {
        "file": {"type": "string", "format": "binary"}, "path": {"type": "string"},
        "print": {"type": "string", "enum": ["true", "false"]}, "plateindex": {"type": "integer", "minimum": 1},
    }}}
}}})
@limiter.limit("30/minute")
async def upload_file(request: Request, db=Depends(get_db)):
    return await receive(request, db, upload=True)
