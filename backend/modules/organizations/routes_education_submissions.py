"""HTTP boundary for durable Education submissions."""

import hashlib
import io
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from core.multipart_bounds import BoundedMultiPartParser, BoundedUploadRoute, MultipartBudget, MultipartHeadersTooLarge
from core.print_upload_limits import size_refusal
from core.db import get_db
from core.errors import ErrorCode, OdinError
from modules.organizations.education_access import require_education_principal
from modules.organizations.education_submission_service import (
    CHUNK_BYTES,
    MAX_UPLOAD_BYTES,
    UPLOAD_ROOT,
    abort_upload,
    begin_upload_attempt,
    finalize_staged_3mf_submission,
    prepare_upload_paths,
    reserve_storage_chunk,
    validate_replay_identity,
)


router = APIRouter(prefix="/education/submissions", tags=["Education"], route_class=BoundedUploadRoute)


class _ReservedUploadFile(UploadFile):
    """Hash every chunk and reserve retained storage before each disk write."""

    def __init__(self, *, db, operation_id, storage_root, retain, file, **kwargs):
        super().__init__(file=file, **kwargs)
        self.db = db
        self.operation_id = operation_id
        self.storage_root = storage_root
        self.retain = retain
        self.byte_count = 0
        self.digest = hashlib.sha256()

    async def write(self, data: bytes) -> None:
        for offset in range(0, len(data), CHUNK_BYTES):
            chunk = data[offset : offset + CHUNK_BYTES]
            if self.byte_count + len(chunk) > MAX_UPLOAD_BYTES:
                raise MultiPartException(size_refusal(self.byte_count + len(chunk), MAX_UPLOAD_BYTES))
            if self.retain:
                reserve_storage_chunk(
                    self.db,
                    operation_id=self.operation_id,
                    amount=len(chunk),
                    storage_root=self.storage_root,
                )
                self.file.write(chunk)
            self.digest.update(chunk)
            self.byte_count += len(chunk)
        self.size = self.byte_count

    async def seek(self, offset: int) -> None:
        if self.retain:
            self.file.flush()
            os.fsync(self.file.fileno())


class _DurableMultipartParser(BoundedMultiPartParser):
    """Admit before file bytes, then stream directly into reserved ODIN storage."""

    def __init__(self, *args, db, principal, storage_root=UPLOAD_ROOT, **kwargs):
        super().__init__(*args, **kwargs)
        self.db = db
        self.principal = principal
        self.storage_root = storage_root
        self.operation_id: str | None = None
        self.cost_center_id: int | None = None
        self.staging_path: Path | None = None
        self.final_path: Path | None = None
        self.replay: dict | None = None
        self.upload: _ReservedUploadFile | None = None
        self.owns_operation = False

    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        ordinary_upload = self._current_part.file
        if ordinary_upload is None:
            return
        if self._current_part.field_name != "file":
            raise MultiPartException("The only permitted file field is 'file'")
        fields = dict(self.items)
        token = str(fields.get("submission_token") or "")
        raw_center = str(fields.get("cost_center_id") or "")
        if not token or not raw_center:
            raise MultiPartException(
                "submission_token and cost_center_id must precede the file field"
            )
        try:
            center_id = int(raw_center)
            if center_id <= 0:
                raise ValueError
        except ValueError as exc:
            raise MultiPartException("cost_center_id must be a positive integer") from exc
        self.operation_id = token
        self.cost_center_id = center_id
        self.replay = begin_upload_attempt(
            self.db,
            operation_id=token,
            principal=self.principal,
            cost_center_id=center_id,
        )
        retain = self.replay is None
        self.owns_operation = retain
        if retain:
            self.staging_path, self.final_path = prepare_upload_paths(
                self.db,
                operation_id=token,
                principal=self.principal,
                original_filename=ordinary_upload.filename or "",
                storage_root=self.storage_root,
            )
            destination = open(self.staging_path, "xb")
        else:
            destination = io.BytesIO()
        ordinary_upload.file.close()
        self.upload = _ReservedUploadFile(
            db=self.db,
            operation_id=token,
            storage_root=self.storage_root,
            retain=retain,
            file=destination,
            size=0,
            filename=ordinary_upload.filename,
            headers=ordinary_upload.headers,
        )
        self._current_part.file = self.upload
        self._files_to_close_on_error.append(destination)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_education_submission(
    request: Request,
    principal: dict = Depends(require_education_principal(write=True)),
    db: Session = Depends(get_db),
):
    """Stream one sliced 3MF into a durable, reviewable Education submission."""
    try:
        budget = MultipartBudget(request, MAX_UPLOAD_BYTES, None)
    except HTTPException as exc:
        code = ErrorCode.quota_exceeded if exc.status_code == 413 else ErrorCode.validation_failed
        raise OdinError(code, exc.detail, status=exc.status_code) from None
    parser = _DurableMultipartParser(
        request.headers,
        budget.stream(request),
        db=db,
        principal=principal,
        max_files=1,
        max_fields=2,
        max_part_size=1024,
    )
    try:
        try:
            await parser.parse()
        except MultipartHeadersTooLarge:
            raise OdinError(ErrorCode.validation_failed, "The upload could not be read.", status=400) from None
        except HTTPException as exc:
            if exc.status_code == 413:
                raise OdinError(ErrorCode.quota_exceeded, exc.detail, status=413) from None
            raise
        except MultiPartException as exc:
            raise OdinError(ErrorCode.validation_failed, str(exc), status=400) from exc
        upload = parser.upload
        if upload is None or parser.operation_id is None or parser.cost_center_id is None:
            raise OdinError(
                ErrorCode.validation_failed,
                "Multipart field 'file' is required",
                status=422,
                extra={"fields": ["file"]},
            )
        await upload.close()
        digest = upload.digest.hexdigest()
        if parser.replay is not None:
            validate_replay_identity(
                db,
                operation_id=parser.operation_id,
                byte_count=upload.byte_count,
                digest=digest,
            )
            return parser.replay
        # Validation and the isolated 3MF analysis block for up to the analysis deadline:
        # admit on the loop (429 at once when the install is busy), then run the whole
        # finalize on the dedicated 3MF executor, never on the event loop.
        from modules.models_library.threemf_parser import ThreeMFBusy, reserve_3mf_analysis, run_on_3mf_executor
        try:
            ticket = reserve_3mf_analysis()
        except ThreeMFBusy as busy:
            raise HTTPException(status_code=429, detail="3MF analysis is busy; try again shortly",
                                headers={"Retry-After": str(busy.retry_after)}) from None
        try:
            return await run_on_3mf_executor(
                finalize_staged_3mf_submission,
                db,
                original_filename=upload.filename or "",
                operation_id=parser.operation_id,
                principal=principal,
                cost_center_id=parser.cost_center_id,
                staging_path=parser.staging_path,
                final_path=parser.final_path,
                byte_count=upload.byte_count,
                digest=digest,
                threemf_ticket=ticket,
            )
        finally:
            ticket.release()
    finally:
        if parser.upload is not None and not parser.upload.file.closed:
            await parser.upload.close()
        if parser.operation_id and parser.owns_operation:
            operation_paths = tuple(
                path for path in (parser.staging_path, parser.final_path) if path is not None
            )
            operation = db.execute(
                text("SELECT state FROM education_upload_operations WHERE operation_id=:id"),
                {"id": parser.operation_id},
            ).fetchone()
            if operation and operation.state not in ("committed", "needs_reconciliation"):
                abort_upload(db, operation_id=parser.operation_id, paths=operation_paths)
