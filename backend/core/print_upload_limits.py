"""Shared byte limits for uploaded files and multipart framing."""
from core.print_file_limits import MAX_COMPRESSED_BYTES as MAX_UPLOAD_BYTES, MIB

DEFAULT_REQUEST_BODY_BYTES = MIB
MAX_BAMBU_CATALOGUE_BYTES = MIB
MAX_OPEN_CATALOGUE_BYTES = 16 * MIB
MAX_USER_CSV_BYTES = 5 * MIB
MAX_ONNX_BYTES = 500 * MIB
MAX_PROJECT_ZIP_BYTES = 256 * MIB
MAX_PROFILE_BYTES = 50 * MIB
MAX_BRANDING_BYTES = 5 * MIB
MAX_BACKUP_BYTES = 1024 * MIB
MAX_LICENSE_BYTES = MIB

CHUNK_BYTES = 1024 * 1024
MULTIPART_FRAMING_BYTES = 1024 * 1024


class InvalidContentLengthError(ValueError):
    """Content-Length header is not a valid non-negative integer."""


class UploadContentLengthExceeded(ValueError):
    """Declared Content-Length exceeds the upload limit plus multipart framing."""


def check_upload_content_length(
    content_length, *, max_upload_bytes=MAX_UPLOAD_BYTES, framing_bytes=MULTIPART_FRAMING_BYTES,
):
    """Validate Content-Length before reading a multipart body.

    Returns the parsed byte count, or None when no header was sent. Raises
    InvalidContentLengthError on malformed values and UploadContentLengthExceeded
    when declared length exceeds ``max_upload_bytes + framing_bytes``.
    """
    if content_length is None or content_length == "":
        return None
    try:
        parsed = int(content_length)
    except (TypeError, ValueError) as exc:
        raise InvalidContentLengthError("Invalid Content-Length") from exc
    if parsed < 0:
        raise InvalidContentLengthError("Invalid Content-Length")
    limit = max_upload_bytes + framing_bytes
    if parsed > limit:
        raise UploadContentLengthExceeded(
            f"Multipart upload too large ({parsed} bytes; limit {limit} bytes including framing)"
        )
    return parsed


def size_refusal(size, limit=MAX_UPLOAD_BYTES):
    if limit < MIB:
        return f"File too large ({size} bytes received; limit {limit} bytes)"
    return f'File too large ({size} bytes received; limit {limit} bytes / {limit // MIB} MiB)'
