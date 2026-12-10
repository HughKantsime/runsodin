"""Bounded upload staging, with cleanup on rejection and cancellation."""
import hashlib
import os
import tempfile
from contextlib import asynccontextmanager
from fastapi import HTTPException

from core.multipart_bounds import BoundedUploadRoute as UploadPrecheckRoute, check_disk_space
from core.print_file_limits import MAX_COMPRESSED_BYTES as MAX_UPLOAD_BYTES
from core.print_upload_limits import CHUNK_BYTES, size_refusal
from core.storage_space import print_file_storage_root


async def write_upload(upload, suffix, *, storage_root=None, disk_checked_bytes=0):
    root = storage_root if storage_root is not None else print_file_storage_root()
    known_size = getattr(upload, "size", None)
    if known_size is not None and known_size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=size_refusal(known_size, MAX_UPLOAD_BYTES))
    if known_size is not None and known_size > disk_checked_bytes:
        check_disk_space(known_size, root)
    path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as destination:
            path = destination.name
            total = 0
            digest = hashlib.sha256()
            while True:
                chunk = await upload.read(min(CHUNK_BYTES, MAX_UPLOAD_BYTES - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=size_refusal(total, MAX_UPLOAD_BYTES))
                if total > max(known_size or 0, disk_checked_bytes):
                    check_disk_space(total, root)
                destination.write(chunk)
                digest.update(chunk)
        return path, digest.hexdigest()
    except BaseException:
        if path is not None:
            os.unlink(path)
        raise


@asynccontextmanager
async def staged_upload(upload, suffix, *, storage_root=None):
    path, digest = await write_upload(upload, suffix, storage_root=storage_root)
    try:
        yield path, digest
    finally:
        os.unlink(path)
