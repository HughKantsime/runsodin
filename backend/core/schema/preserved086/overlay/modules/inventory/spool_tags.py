"""Hardware tag UID normalization, spool tag lookup/linking helpers, and in-memory last-scan store."""
from __future__ import annotations

import base64
import binascii
from collections import OrderedDict
from datetime import datetime, timezone
import threading
import time
from typing import Any, Callable, Optional, Sequence
import unicodedata

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.rbac import check_org_access
from modules.inventory.custom_fields import load_spool_definitions_index
from modules.inventory.filament_record import clean_optional_text, spool_length_fields
from modules.inventory.models import Spool, SpoolTag
from modules.inventory.constants import OTHER_ORG_SPOOL

MAX_TAGS_PER_SPOOL = 10
TAG_UID_MIN_HEX = 8
TAG_UID_MAX_HEX = 20
TAG_LABEL_MAX = 40
READER_ID_MAX = 40
SCAN_FORMAT_MAX = 20
SCAN_PAYLOAD_MAX_BYTES = 8192
_SCAN_PAYLOAD_MAX_B64_CHARS = 12000

LAST_SCAN_TTL_SECONDS = 60.0
MAX_READERS_PER_ORG = 50
DEFAULT_READER_ID = "default"
TAG_SCAN_RATE_LIMIT = "60/minute"

BAMBU_TAG_CONFLICT_DETAIL = "This tag is already the printer-read tag of a spool."
_HEX_DIGITS = frozenset("0123456789ABCDEF")


def normalize_tag_uid(raw: Any) -> str:
    """Normalize a hardware tag UID to 8-20 uppercase hex characters.

    Strips ':', '-', and spaces before checking hex digits and bounds.
    """
    if not isinstance(raw, str):
        raise ValueError("Tag UID must be text.")
    if any(unicodedata.category(ch) == "Cc" for ch in raw):
        raise ValueError("Tag UID must not contain control characters.")
    if not raw.isascii():
        raise ValueError("Tag UID must contain only ASCII hexadecimal digits and separators.")
    cleaned = raw.replace(":", "").replace("-", "").replace(" ", "").upper()
    if not (TAG_UID_MIN_HEX <= len(cleaned) <= TAG_UID_MAX_HEX):
        raise ValueError("Tag UID must be 8 to 20 hexadecimal digits.")
    if any(ch not in _HEX_DIGITS for ch in cleaned):
        raise ValueError("Tag UID must contain only hexadecimal digits (0-9, A-F) and optional :, - or space separators.")
    return cleaned


def clean_tag_label(raw: Any) -> Optional[str]:
    return clean_optional_text(raw, TAG_LABEL_MAX, "Tag label")


def clean_reader_id(raw: Any) -> Optional[str]:
    return clean_optional_text(raw, READER_ID_MAX, "Reader ID")


def clean_scan_format(raw: Any) -> Optional[str]:
    return clean_optional_text(raw, SCAN_FORMAT_MAX, "Tag format")


def validate_payload_b64(raw: Any) -> Optional[bytes]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Tag payload must be base64 text.")
    if len(raw) > _SCAN_PAYLOAD_MAX_B64_CHARS:
        raise ValueError("Tag payload must be at most 8 KB.")
    compact = raw.strip()
    try:
        decoded = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Tag payload must be valid base64.") from None
    if len(decoded) > SCAN_PAYLOAD_MAX_BYTES:
        raise ValueError("Tag payload must be at most 8 KB.")
    return decoded


def serialize_tag(tag: SpoolTag) -> dict[str, Optional[str]]:
    return {"uid": tag.uid, "label": tag.label}


def tags_for_spool(db: Session, spool_id: int) -> list[dict[str, Optional[str]]]:
    rows = (
        db.query(SpoolTag.uid, SpoolTag.label)
        .filter(SpoolTag.spool_id == spool_id)
        .order_by(SpoolTag.id)
        .all()
    )
    return [{"uid": uid, "label": label} for uid, label in rows]


def tags_by_spool_ids(db: Session, spool_ids: Sequence[int]) -> dict[int, list[dict[str, Optional[str]]]]:
    if not spool_ids:
        return {}
    rows = (
        db.query(SpoolTag.spool_id, SpoolTag.uid, SpoolTag.label)
        .filter(SpoolTag.spool_id.in_(spool_ids))
        .order_by(SpoolTag.id)
        .all()
    )
    grouped: dict[int, list[dict[str, Optional[str]]]] = {}
    for spool_id, uid, label in rows:
        grouped.setdefault(spool_id, []).append({"uid": uid, "label": label})
    return grouped


def has_bambu_rfid_conflict(db: Session, normalized_uid: str) -> bool:
    row = db.execute(
        text(
            "SELECT 1 FROM spools WHERE rfid_tag IS NOT NULL "
            "AND UPPER(REPLACE(REPLACE(REPLACE(rfid_tag, ':', ''), '-', ''), ' ', '')) = :uid "
            "LIMIT 1"
        ),
        {"uid": normalized_uid},
    ).first()
    return row is not None


def find_tag_holder(db: Session, normalized_uid: str) -> Optional[tuple[int, Optional[str], Optional[int]]]:
    row = (
        db.query(Spool.id, Spool.qr_code, Spool.org_id)
        .join(SpoolTag, SpoolTag.spool_id == Spool.id)
        .filter(SpoolTag.uid == normalized_uid)
        .first()
    )
    if row is None:
        return None
    return row[0], row[1], row[2]


def tag_in_use_detail(
    normalized_uid: str,
    holder: tuple[int, Optional[str], Optional[int]],
    current_user: dict,
) -> str:
    holder_id, holder_qr, holder_org_id = holder
    if check_org_access(current_user, holder_org_id):
        where = f"spool #{holder_id} ({holder_qr})" if holder_qr else f"spool #{holder_id}"
    else:
        where = OTHER_ORG_SPOOL
    return f"Tag {normalized_uid} is already linked to {where}."


def spool_lookup_payload(db: Session, current_user: dict, spool: Spool) -> dict[str, Any]:
    defs_index = load_spool_definitions_index(db, current_user)
    return {
        "id": spool.id,
        "qr_code": spool.qr_code,
        "brand": spool.filament.brand if spool.filament else None,
        "name": spool.filament.name if spool.filament else None,
        "material": spool.filament.material if spool.filament else None,
        "color_hex": spool.filament.color_hex if spool.filament else None,
        "remaining_weight": spool.remaining_weight_g,
        **spool_length_fields(spool),
        "custom_fields": defs_index.project(spool),
        "initial_weight": spool.initial_weight_g,
        "location_printer_id": spool.location_printer_id,
        "location_slot": spool.location_slot,
        "tags": tags_for_spool(db, spool.id),
    }


def clear_org_on_spool_tags(db: Session, org_id: int) -> None:
    """Keep spool_tags.org_id in step when an organization is deleted and its spools become shared."""
    db.execute(text("UPDATE spool_tags SET org_id = NULL WHERE org_id = :id"), {"id": org_id})


class LastScanStore:
    """In-process, per-organisation map of reader_id to its most recent tag scan."""

    def __init__(
        self,
        *,
        ttl_seconds: float = LAST_SCAN_TTL_SECONDS,
        max_readers: int = MAX_READERS_PER_ORG,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_readers = max_readers
        self._clock = clock
        self._lock = threading.Lock()
        self._by_org: dict[Optional[int], OrderedDict[str, dict[str, Any]]] = {}

    def _prune_locked(self, org_id: Optional[int], now: float) -> OrderedDict[str, dict[str, Any]]:
        bucket = self._by_org.get(org_id)
        if not bucket:
            return OrderedDict()
        expired = [rid for rid, entry in bucket.items() if now - entry["_monotonic"] > self._ttl]
        for rid in expired:
            del bucket[rid]
        if not bucket:
            self._by_org.pop(org_id, None)
            return OrderedDict()
        return bucket

    @staticmethod
    def _public(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "reader_id": entry["reader_id"],
            "uid": entry["uid"],
            "scanned_at": entry["scanned_at"],
            **({"tag": entry["tag"]} if "tag" in entry else {}),
        }

    def record(
        self,
        org_id: Optional[int],
        reader_id: Optional[str],
        uid: str,
        *,
        tag: Optional[dict] = None,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        ts = self._clock() if now is None else now
        key = reader_id or DEFAULT_READER_ID
        entry = {
            "reader_id": key,
            "uid": uid,
            "scanned_at": datetime.now(timezone.utc).isoformat(),
            "_monotonic": ts,
            **({"tag": tag} if tag is not None else {}),
        }
        with self._lock:
            for bucket_id in list(self._by_org):
                self._prune_locked(bucket_id, ts)
            bucket = self._by_org.setdefault(org_id, OrderedDict())
            if key in bucket:
                del bucket[key]
            else:
                while len(bucket) >= self._max_readers:
                    bucket.popitem(last=False)
            bucket[key] = entry
        return self._public(entry)

    def get(
        self,
        org_id: Optional[int],
        reader_id: Optional[str] = None,
        *,
        now: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        ts = self._clock() if now is None else now
        with self._lock:
            bucket = self._prune_locked(org_id, ts)
            if not bucket:
                return None
            if reader_id:
                entry = bucket.get(reader_id)
                return self._public(entry) if entry is not None else None
            readers = [self._public(entry) for entry in reversed(bucket.values())]
            return {**readers[0], "readers": readers}

    def clear(self) -> None:
        with self._lock:
            self._by_org.clear()


last_scan_store = LastScanStore()
