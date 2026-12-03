"""Validate upstream Spoolman rows before inventory classification."""
import json
import math
import re

from core.spoolman_client import MAX_SPOOLMAN_ID
from modules.inventory.filament_record import (
    _has_control_character, clean_multi_color_direction, clean_multi_color_hexes, validate_multi_color_pair,
)

_HEX6_OR_8_RE = re.compile(r"^[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")
_MAX_SAFE_INTEGER = 2**53 - 1


class _RefusedRowText(ValueError):
    """A text field in a Spoolman row contained a control character."""


def _extra_scalar(value) -> bool:
    if isinstance(value, str):
        # JSON escapes can encode lone surrogates, which cannot be sent as UTF-8.
        return not re.search(r"[\ud800-\udfff]", value)
    if type(value) is int:
        return -_MAX_SAFE_INTEGER <= value <= _MAX_SAFE_INTEGER
    return type(value) is float and math.isfinite(value)


def _project_extra(extra, ignored: list[int]) -> dict:
    if not isinstance(extra, dict):
        ignored[0] += 1
        return {}
    projected = {}
    nonempty = 0
    for key, encoded in extra.items():
        if encoded is None or encoded == "":
            continue
        if isinstance(encoded, str) and encoded.strip(" \t\r\n") in ("null", '""'):
            continue
        nonempty += 1
        if (nonempty > 30 or not isinstance(key, str) or not 1 <= len(key) <= 64 or _has_control_character(key)
                or not _extra_scalar(key) or not isinstance(encoded, str) or len(encoded) > 2000):
            ignored[0] += 1
            continue
        try:
            value = json.loads(encoded)
        except (ValueError, RecursionError):
            ignored[0] += 1
            continue
        if (isinstance(value, bool) or _extra_scalar(value)
                or (isinstance(value, list) and len(value) <= 50 and all(map(_extra_scalar, value)))):
            projected[key] = value
        else:
            ignored[0] += 1
    return projected


def _clean_positive_id(value, ignored: list[int]) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= MAX_SPOOLMAN_ID):
        ignored[0] += 1
        return None
    return value


def _clean_float(value, low: float, high: float, ignored: list[int]) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        ignored[0] += 1
        return None
    if not (low <= value <= high):
        ignored[0] += 1
        return None
    return float(value)


def _clean_int(value, low: int, high: int, ignored: list[int]) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not (low <= value <= high):
        ignored[0] += 1
        return None
    return value


def _clean_bool(value, ignored: list[int]) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        ignored[0] += 1
        return False
    return value


def _clean_text(value, max_length: int, ignored: list[int], *, multiline: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        ignored[0] += 1
        return None
    if multiline:
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    if _has_control_character(value.replace("\n", "").replace("\t", "") if multiline else value):
        raise _RefusedRowText("Control character in Spoolman text")
    stripped = value.strip()
    if len(stripped) > max_length:
        ignored[0] += 1
        return None
    return stripped or None


def _clean_color_hex(value, ignored: list[int]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        ignored[0] += 1
        return None
    if _has_control_character(value):
        raise _RefusedRowText("Control character in Spoolman colour")
    raw = value.strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if not raw:
        return None
    if not _HEX6_OR_8_RE.match(raw):
        ignored[0] += 1
        return None
    return raw[:6].upper()


def _clean_multi_color(raw_hexes, raw_direction, ignored: list[int]) -> tuple[list[str] | None, str | None]:
    hexes: list[str] | None = None
    if raw_hexes is not None:
        if not isinstance(raw_hexes, str):
            ignored[0] += 1
        elif _has_control_character(raw_hexes):
            raise _RefusedRowText("Control character in Spoolman multi-colour hexes")
        else:
            stripped = raw_hexes.strip()
            if stripped:
                parts = [part.strip() for part in stripped.split(",")]
                normalized: list[str] = []
                valid_parts = True
                for part in parts:
                    candidate = part[1:] if part.startswith("#") else part
                    if not _HEX6_OR_8_RE.match(candidate):
                        valid_parts = False
                        break
                    normalized.append(candidate[:6])
                if not valid_parts:
                    ignored[0] += 1
                else:
                    try:
                        hexes = clean_multi_color_hexes(normalized)
                    except ValueError:
                        ignored[0] += 1

    direction: str | None = None
    if raw_direction is not None:
        if not isinstance(raw_direction, str):
            ignored[0] += 1
        elif _has_control_character(raw_direction):
            raise _RefusedRowText("Control character in Spoolman multi-colour direction")
        else:
            try:
                direction = clean_multi_color_direction(raw_direction)
            except ValueError:
                ignored[0] += 1

    if hexes is not None or direction is not None:
        try:
            validate_multi_color_pair(hexes, direction)
        except ValueError:
            ignored[0] += 1
            hexes = None
            direction = None
    return hexes, direction


def _project_filament_dict(filament: dict, ignored: list[int]) -> dict:
    raw_vendor = filament.get("vendor")
    if raw_vendor is None:
        vendor_dict = {}
    elif isinstance(raw_vendor, dict):
        vendor_dict = raw_vendor
    else:
        ignored[0] += 1
        vendor_dict = {}

    multi_hexes, multi_direction = _clean_multi_color(
        filament.get("multi_color_hexes"),
        filament.get("multi_color_direction"),
        ignored,
    )
    return {
        "id": _clean_positive_id(filament.get("id"), ignored),
        "extra": _project_extra(filament.get("extra", {}), ignored),
        "name": _clean_text(filament.get("name"), 200, ignored),
        "vendor": {
            "name": _clean_text(vendor_dict.get("name"), 100, ignored),
            "empty_spool_weight": _clean_float(vendor_dict.get("empty_spool_weight"), 0.0, 100_000.0, ignored),
        },
        "material": _clean_text(filament.get("material"), 100, ignored),
        "price": _clean_float(filament.get("price"), 0.0, 1_000_000.0, ignored),
        "density": _clean_float(filament.get("density"), 0.1, 25.0, ignored),
        "diameter": _clean_float(filament.get("diameter"), 0.5, 5.0, ignored),
        "weight": _clean_float(filament.get("weight"), 0.0, 100_000.0, ignored),
        "spool_weight": _clean_float(filament.get("spool_weight"), 0.0, 100_000.0, ignored),
        "article_number": _clean_text(filament.get("article_number"), 64, ignored),
        "settings_extruder_temp": _clean_int(filament.get("settings_extruder_temp"), 0, 600, ignored),
        "settings_bed_temp": _clean_int(filament.get("settings_bed_temp"), 0, 600, ignored),
        "color_hex": _clean_color_hex(filament.get("color_hex"), ignored),
        "multi_color_hexes": multi_hexes,
        "multi_color_direction": multi_direction,
        "external_id": _clean_text(filament.get("external_id"), 128, ignored),
    }


def project_filament(filament: dict) -> dict:
    """Validate and project one Spoolman filament row for import (never raw upstream)."""
    ignored = [0]
    raw_id = filament.get("id")
    filament_id = raw_id if not isinstance(raw_id, bool) and isinstance(raw_id, int) and 1 <= raw_id <= MAX_SPOOLMAN_ID else None
    try:
        projected = _project_filament_dict(filament, ignored)
    except _RefusedRowText:
        return {"id": filament_id, "data": None, "ignored_values": ignored[0], "refused_text": True}
    return {"id": projected["id"], "data": projected, "ignored_values": ignored[0], "refused_text": False}


def project_spool(spool: dict) -> dict:
    """Validate and project one Spoolman spool row for import (never raw upstream)."""
    ignored = [0]
    raw_id = spool.get("id")
    spool_id = raw_id if not isinstance(raw_id, bool) and isinstance(raw_id, int) and 1 <= raw_id <= MAX_SPOOLMAN_ID else None
    try:
        raw_filament = spool.get("filament")
        if raw_filament is None:
            projected_filament = None
        elif isinstance(raw_filament, dict):
            projected_filament = _project_filament_dict(raw_filament, ignored)
        else:
            ignored[0] += 1
            projected_filament = None

        projected = {
            "id": _clean_positive_id(raw_id, ignored),
            "extra": _project_extra(spool.get("extra", {}), ignored),
            "filament": projected_filament,
            "initial_weight": _clean_float(spool.get("initial_weight"), 0.0, 100_000.0, ignored),
            "spool_weight": _clean_float(spool.get("spool_weight"), 0.0, 100_000.0, ignored),
            "used_weight": _clean_float(spool.get("used_weight"), 0.0, 100_000.0, ignored),
            "remaining_weight": _clean_float(spool.get("remaining_weight"), 0.0, 100_000.0, ignored),
            "price": _clean_float(spool.get("price"), 0.0, 1_000_000.0, ignored),
            "location": _clean_text(spool.get("location"), 100, ignored),
            "lot_nr": _clean_text(spool.get("lot_nr"), 50, ignored),
            "comment": _clean_text(spool.get("comment"), 2000, ignored, multiline=True),
            "archived": _clean_bool(spool.get("archived"), ignored),
            "first_used": _clean_text(spool.get("first_used"), 64, ignored),
            "last_used": _clean_text(spool.get("last_used"), 64, ignored),
            "registered": _clean_text(spool.get("registered"), 64, ignored),
        }
    except _RefusedRowText:
        return {"id": spool_id, "data": None, "ignored_values": ignored[0], "refused_text": True}
    return {"id": projected["id"], "data": projected, "ignored_values": ignored[0], "refused_text": False}
