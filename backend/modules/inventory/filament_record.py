"""Filament material-record fields, validation helpers, and length/weight conversions."""
from __future__ import annotations

import math
import re
from typing import Any, Optional

FILAMENT_RECORD_FIELDS = (
    "density_g_cm3",
    "diameter_mm",
    "net_weight_g",
    "empty_spool_weight_g",
    "nozzle_temp_min_c",
    "nozzle_temp_max_c",
    "bed_temp_min_c",
    "bed_temp_max_c",
    "chamber_temp_c",
    "drying_temp_c",
    "drying_hours",
    "article_number",
    "finish",
    "pattern",
    "translucent",
    "glow",
    "multi_color_hexes",
    "multi_color_direction",
)

MULTI_COLOR_DIRECTIONS = frozenset(("coaxial", "longitudinal"))
MAX_USE_LENGTH_MM = 2_000_000.0
_HEX6_RE = re.compile(r"^[0-9A-Fa-f]{6}$")


def filament_record_fields(filament: Any) -> dict[str, Any]:
    """Return every optional material-record field on a FilamentLibrary row."""
    return {field: getattr(filament, field, None) for field in FILAMENT_RECORD_FIELDS}


def reject_bool_number(value: Any, label: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number")
    return value


def clean_optional_text(value: Any, max_length: int, label: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{label} must not contain control characters")
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > max_length:
        raise ValueError(f"{label} must be at most {max_length} characters")
    return stripped


def clean_multi_color_hexes(value: Any) -> Optional[list[str]]:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("Multi-colour hexes must be a list")
    if not (2 <= len(value) <= 8):
        raise ValueError("Multi-colour requires between 2 and 8 colours")
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in item):
            raise ValueError("Each multi-colour value must be six hexadecimal digits")
        raw = item.strip()
        if raw.startswith("#"):
            raw = raw[1:]
        if not _HEX6_RE.match(raw):
            raise ValueError("Each multi-colour value must be six hexadecimal digits")
        cleaned.append(raw.upper())
    return cleaned


def clean_multi_color_direction(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Multi-colour direction must be 'coaxial' or 'longitudinal'")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Multi-colour direction must not contain control characters")
    stripped = value.strip()
    if not stripped:
        return None
    if stripped not in MULTI_COLOR_DIRECTIONS:
        raise ValueError("Multi-colour direction must be 'coaxial' or 'longitudinal'")
    return stripped


def validate_temp_pair(low: Optional[int], high: Optional[int], label: str) -> None:
    if low is not None and high is not None and low > high:
        raise ValueError(f"Minimum {label} temperature cannot exceed maximum {label} temperature")


def validate_multi_color_pair(hexes: Optional[list[str]], direction: Optional[str]) -> None:
    if hexes is not None and direction is None:
        raise ValueError("Multi-colour direction is required when multi-colour values are set")
    if direction is not None and hexes is None:
        raise ValueError("Multi-colour direction cannot be set without multi-colour values")


def resolve_spool_weights(spool: Any, filament: Any) -> tuple[float, float]:
    """Use explicit spool weights when sent, otherwise fall back to filament defaults, then 1000g / 250g."""
    fields_set = getattr(spool, "model_fields_set", set())
    if "initial_weight_g" in fields_set:
        initial_weight_g = spool.initial_weight_g
    elif filament is not None and filament.net_weight_g is not None:
        initial_weight_g = filament.net_weight_g
    else:
        initial_weight_g = spool.initial_weight_g

    if "spool_weight_g" in fields_set:
        spool_weight_g = spool.spool_weight_g
    elif filament is not None and filament.empty_spool_weight_g is not None:
        spool_weight_g = filament.empty_spool_weight_g
    else:
        spool_weight_g = spool.spool_weight_g

    return initial_weight_g, spool_weight_g


def length_to_grams(length_mm: float, density_g_cm3: float, diameter_mm: float) -> float:
    """Convert filament length in mm to mass in grams."""
    if (
        isinstance(length_mm, bool)
        or isinstance(density_g_cm3, bool)
        or isinstance(diameter_mm, bool)
        or not (math.isfinite(length_mm) and math.isfinite(density_g_cm3) and math.isfinite(diameter_mm))
        or length_mm < 0
        or density_g_cm3 <= 0
        or diameter_mm <= 0
    ):
        raise ValueError("Length must be non-negative and density and diameter must be positive finite numbers")
    return math.pi * ((diameter_mm / 2.0) ** 2) * length_mm * density_g_cm3 / 1000.0


def grams_to_length(grams: float, density_g_cm3: float, diameter_mm: float) -> float:
    """Convert filament mass in grams to length in mm (inverse of length_to_grams)."""
    if isinstance(grams, bool) or not math.isfinite(grams) or grams < 0:
        raise ValueError("Weight must be a non-negative finite number")
    grams_per_mm = length_to_grams(1.0, density_g_cm3, diameter_mm)
    return grams / grams_per_mm


def spool_length_fields(spool: Any) -> dict[str, Optional[int]]:
    """Derive remaining_length_mm and used_length_mm (rounded to 1 mm) on read."""
    filament = spool.filament
    density = filament.density_g_cm3 if filament is not None else None
    diameter = filament.diameter_mm if filament is not None else None
    if (
        density is None
        or diameter is None
        or not (math.isfinite(density) and math.isfinite(diameter))
        or density <= 0
        or diameter <= 0
    ):
        return {"remaining_length_mm": None, "used_length_mm": None}

    remaining_length_mm: Optional[int] = None
    if spool.remaining_weight_g is not None and math.isfinite(spool.remaining_weight_g):
        remaining_length_mm = round(
            grams_to_length(max(0.0, float(spool.remaining_weight_g)), float(density), float(diameter))
        )

    used_length_mm: Optional[int] = None
    if (
        spool.initial_weight_g is not None
        and spool.remaining_weight_g is not None
        and math.isfinite(spool.initial_weight_g)
        and math.isfinite(spool.remaining_weight_g)
    ):
        used_g = max(0.0, float(spool.initial_weight_g) - float(spool.remaining_weight_g))
        used_length_mm = round(grams_to_length(used_g, float(density), float(diameter)))

    return {"remaining_length_mm": remaining_length_mm, "used_length_mm": used_length_mm}


def resolve_spool_use(body: Any, filament: Any) -> tuple[float, Optional[dict[str, float]]]:
    """Resolve a SpoolUseRequest to grams plus optional length conversion metadata."""
    has_weight = body.weight_used_g is not None or body.grams is not None
    has_length = body.length_mm is not None
    if has_weight and has_length:
        raise ValueError("Send a weight or a length, not both")

    if has_length:
        raw_length = body.length_mm
        if (
            isinstance(raw_length, bool)
            or not math.isfinite(raw_length)
            or raw_length <= 0
            or raw_length > MAX_USE_LENGTH_MM
        ):
            raise ValueError("Filament usage length must be a finite number greater than 0 and at most 2,000,000 mm")
        density = filament.density_g_cm3 if filament is not None else None
        diameter = filament.diameter_mm if filament is not None else None
        missing = []
        if density is None or not math.isfinite(density) or density <= 0:
            missing.append("density")
        if diameter is None or not math.isfinite(diameter) or diameter <= 0:
            missing.append("diameter")
        if missing:
            fields = " and ".join(missing)
            verb = "are" if len(missing) > 1 else "is"
            raise ValueError(
                f"Cannot record usage by length because {fields} {verb} missing. "
                f"Set {fields} on the filament first."
            )
        grams = length_to_grams(float(raw_length), float(density), float(diameter))
        return grams, {
            "length_mm": float(raw_length),
            "density_g_cm3": float(density),
            "diameter_mm": float(diameter),
        }

    if isinstance(body.weight_used_g, bool) or isinstance(body.grams, bool):
        raise ValueError("Filament usage must be a positive number of grams")
    grams = body.resolved_grams
    if not math.isfinite(grams) or grams <= 0:
        raise ValueError("Filament usage must be a positive number of grams")
    return grams, None
