"""Read slicer comments from the ends of a verified plain G-code snapshot."""
import math
import re
from pathlib import Path

from core.fact_text import fact_text
from .threemf_parser import MAX_GCODE_HEADER_BYTES, _FACT_COLOR, _SLICER_HEADER

_SUMMARY = re.compile(r"^;\s*(filament_type|filament_colou?r|filament used \[g\]|total filament weight \[g\])\s*[:=]\s*(.*)$", re.I)
_CURA = re.compile(r"^;\s*generated with Cura_SteamEngine\s+(\d+(?:\.\d+){0,3})", re.I)
_NORMAL = re.compile(r"^;\s*estimated printing time \(normal mode\)\s*=(.*)$", re.I)
_TOTAL = re.compile(r"^;\s*(?:model printing time\s*:[^;]*;\s*)?total estimated time\s*:(.*)$", re.I)
_DURATION = re.compile(r"(?:([0-9]{1,7})d\s*)?(?:([0-9]{1,7})h\s*)?(?:([0-9]{1,7})m\s*)?(?:([0-9]{1,7})s)?", re.I)
_SECONDS = re.compile(r"^;\s*time\s*:\s*([0-9]{1,7})$", re.I)
_HEIGHT = re.compile(r"^;\s*(?:layer_height\s*=|layer height\s*:)\s*((?:[0-9]*\.)?[0-9]+)$", re.I)


def _duration(value):
    match = _DURATION.fullmatch(value.strip())
    if match:
        return sum(int(n or 0) * unit for n, unit in zip(match.groups(), (86400, 3600, 60, 1)))
    return None


def build_time_hours(seconds):
    return max(0.01, round(seconds / 3600, 2)) if seconds else None


def _grams(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 1e7 else None


def read_facts(path):
    with Path(path).open("rb") as source:
        size = source.seek(0, 2)
        source.seek(0)
        head = source.read(MAX_GCODE_HEADER_BYTES)
        tail_start = max(len(head), size - MAX_GCODE_HEADER_BYTES)
        source.seek(tail_start)
        tail = source.read(MAX_GCODE_HEADER_BYTES)
    binary_header = head.startswith(b"GCDE") or b"\0" in head
    if binary_header:
        # Some exports prefix binary instructions with readable slicer comments.
        header = head.partition(b"\0")[0]
        if not header.lstrip().startswith(b";") or b"\n" not in header:
            return "binary_gcode", None
        sample = header.rpartition(b"\n")[0]
    elif tail_start == len(head):
        sample = head + tail
    else:
        sample = head.rpartition(b"\n")[0] + b"\n" + tail.partition(b"\n")[2]
    fields = {}
    weights_truncated = False
    slicer = None
    seconds = height = None
    total = None
    for line in sample.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith(";"):
            continue
        match = _SLICER_HEADER.match(line)
        if match and slicer is None:
            slicer = {"name": match[1], "version": match[2]}
        elif slicer is None and (match := _CURA.match(line)):
            slicer = {"name": "Cura", "version": match[1]}
        elif match := _TOTAL.match(line):
            value = _duration(match[1])
            if value is not None and 0 < value <= 30 * 86400:
                total = value
        elif match := _NORMAL.match(line):
            seconds = _duration(match[1])
        elif match := _SECONDS.match(line):
            seconds = int(match[1])
        elif match := _HEIGHT.match(line):
            value = float(match[1])
            height = value if 0.01 <= value <= 2 else None
        match = _SUMMARY.match(line)
        if match:
            key = match[1].lower()
            values = re.split("[;,]", match[2], maxsplit=64)
            if key in ("filament used [g]", "total filament weight [g]") and len(values) > 64:
                weights_truncated = True
            fields[key] = [v.strip() for v in values[:64]]
    materials = fields.get("filament_type", [])
    colors = fields.get("filament_colour", fields.get("filament_color", []))
    weights = [_grams(v) for v in fields.get("filament used [g]", [])]
    filaments = []
    for i in range(max(len(materials), len(colors), len(weights))):
        color = colors[i] if i < len(colors) else ""
        filaments.append({"slot": i + 1, "type": (fact_text(materials[i]) if i < len(materials) else None) or "Unknown",
                          "color": color if _FACT_COLOR.fullmatch(color) else None,
                          "grams": weights[i] if i < len(weights) else None})
    # Bambu Studio can list a weight per filament even on the "total" line.
    totals = [_grams(v) for v in fields.get("total filament weight [g]", [])]
    weight = None
    if not weights_truncated:
        weight = _grams(sum(totals)) if totals and None not in totals else None
        if weight is None and weights and None not in weights:
            weight = _grams(sum(weights))
    if total is not None:
        seconds = total
    if seconds is None or not 0 < seconds <= 30 * 86400:
        seconds = None
    if slicer is None and not filaments and weight is None and seconds is None and height is None:
        return "no_slicer_facts", None
    return "ok", {"slicer": slicer, "plates": [{"index": 1, "warnings": None, "thumbnail": None,
                  "layer_height": height, "print_time_seconds": seconds, "weight_grams": weight, "filaments": filaments}]}
