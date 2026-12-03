"""Filter already-authorized inventory rows, retaining their original wire representation."""
import math
import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Annotated

from fastapi import HTTPException, Query
from PIL import ImageColor
from pydantic import AwareDatetime, BeforeValidator

from core.filament_color import hex_color

HEX = r"^#?[a-fA-F0-9]{6}$"


def iso_date(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Enter an ISO date and time with a UTC offset.") from None
    return value


OffsetDate = Annotated[AwareDatetime, BeforeValidator(iso_date)]


ExactValues = Annotated[list[str] | None, Query()]


class LibraryFilters:
    def __init__(self, q: str | None = None, material: ExactValues = None, brand: ExactValues = None,
                 color: Annotated[str | None, Query(pattern=HEX)] = None,
                 color_distance: Annotated[float, Query(ge=0, le=100)] = 0, sort: str | None = None,
                 limit: Annotated[int | None, Query(ge=1, le=500)] = None,
                 offset: Annotated[int | None, Query(ge=0)] = None):
        self.terms = (q or "").lower().split()
        self.exact = {"brand": brand, "material": material}
        self.color = hex_color(color)
        self.distance = color_distance
        self.sort = sort
        self.limit = limit
        self.offset = offset


class SpoolFields:
    def __init__(self, storage_location: ExactValues = None, lot_number: ExactValues = None,
                 sealed: bool | None = None, low_stock: bool | None = None,
                 created_from: OffsetDate | None = None, created_to: OffsetDate | None = None,
                 updated_from: OffsetDate | None = None, updated_to: OffsetDate | None = None,
                 status: str | None = None, filament_id: int | None = None, printer_id: int | None = None,
                 org_id: int | None = None, tag: str | None = None):
        self.exact = {"storage_location": storage_location, "lot_number": lot_number}
        self.flags = {"sealed": sealed, "is_low_stock": low_stock}
        self.ranges = {"created_at": (created_from, created_to), "updated_at": (updated_from, updated_to)}
        self.status, self.filament_id, self.printer_id = status, filament_id, printer_id
        self.org_id, self.tag = org_id, tag


@lru_cache(maxsize=1024)
def lab(color):
    """sRGB to CIELAB, D65 reference white."""
    rgb = [int(color[i:i+2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    xyz = ((0.4124564*r + 0.3575761*g + 0.1804375*b) / 0.95047,
           0.2126729*r + 0.7151522*g + 0.072175*b,
           (0.0193339*r + 0.119192*g + 0.9503041*b) / 1.08883)
    x, y, z = [v ** (1/3) if v > (6/29)**3 else v / (3*(6/29)**2) + 4/29 for v in xyz]
    return 116*y - 16, 500*(x-y), 200*(y-z)


def search_filters(q):
    term = q.strip().lower()
    color = term if re.fullmatch(HEX, term) else None
    if term in ImageColor.colormap:
        color = bytes(ImageColor.getrgb(term)).hex()
    if color:
        return LibraryFilters(color=color, color_distance=10, limit=20)
    return LibraryFilters(q=q, limit=20)


def select_rows(records, filters, spool=None, response=None, *, page=True):
    """Each record is a (public dict, ORM object) pair. Private sort keys stay internal."""
    if page and filters.offset is not None and filters.limit is None:
        raise HTTPException(400, "Send a limit with an offset.")
    names = {"brand", "name", "material", "id", "created_at"}
    if spool:
        names.update(("updated_at", "remaining_weight_g", "percent_remaining", "storage_location"))
    order = []
    if filters.sort is not None:
        for clause in filters.sort.split(","):
            field, _, direction = clause.strip().partition(":")
            if field not in names or direction not in ("asc", "desc"):
                raise HTTPException(400, "Choose a supported sort field and direction.")
            order.append((field, direction))
    exact = {**filters.exact, **(spool.exact if spool else {})}
    exact = {k: {part.lower() for part in v} for k, v in exact.items() if v is not None}

    def value(record, field):
        row, model = record
        if field in ("id", "created_at", "updated_at"):
            return getattr(model, field)
        if spool and field in ("brand", "name", "material"):
            return row.get("filament_" + field)
        return row.get(field)

    def matches(record):
        row, model = record
        if any(str(value(record, k) or "").lower() not in choices for k, choices in exact.items()):
            return False
        if spool:
            if any(v is not None and row[k] != v for k, v in spool.flags.items()):
                return False
            for k, (start, end) in spool.ranges.items():
                if start or end:
                    date = getattr(model, k)
                    if date is None:
                        return False
                    if date.tzinfo is None:
                        date = date.replace(tzinfo=timezone.utc)
                    if (start and date < start) or (end and date > end):
                        return False
        if filters.color:
            color = hex_color(row.get("color_hex"))
            if spool and not color and model.filament:
                color = hex_color(model.filament.color_hex)
            if not color or math.dist(lab(color), lab(filters.color)) > filters.distance:
                return False
        if filters.terms:
            fields = [value(record, k) for k in ("brand", "name", "material", "color_name", "vendor",
                                                "lot_number", "storage_location", "notes", "qr_code")]
            fields.extend(tag["uid"] for tag in row.get("tags", ()))
            haystack = " ".join(str(v) for v in fields if v).lower()
            return all(term in haystack for term in filters.terms)
        return True

    result = [record for record in records if matches(record)]
    if order:
        result.sort(key=lambda record: record[1].id)
    for field, direction in reversed(order):
        def key(record):
            item = value(record, field)
            return item is None, item.casefold() if isinstance(item, str) else item
        result.sort(key=key, reverse=direction == "desc")
    if page and filters.limit is not None:
        if response is not None:
            response.headers["X-Total-Count"] = str(len(result))
        offset = filters.offset or 0
        return result[offset:offset + filters.limit]
    return result
