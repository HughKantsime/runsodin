"""Read and append electricity and carbon settings in system_config."""
import re
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from core.models import SystemConfig

TARIFF = "energy_tariff"
CARBON = "grid_carbon_intensity"
EMPTY = {"weekday": [], "weekend": []}
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):(?:00|30)")


def histories(db):
    rows = db.execute(select(SystemConfig.key, SystemConfig.value).where(SystemConfig.key.in_((TARIFF, CARBON))))
    values = {key: value["versions"] for key, value in rows}
    return values.get(TARIFF, []), values.get(CARBON, [])


def _bounded(value, maximum):
    return type(value) in (float, int) and 0 <= value <= maximum


def _bands(data, day):
    bands = data.get(day)
    if not isinstance(bands, list) or len(bands) > 6:
        raise ValueError(f"Enter up to six {day} bands.")
    ordered = []
    for index, band in enumerate(bands, 1):
        label = f"{day.capitalize()} band {index}"
        if not isinstance(band, dict) or set(band) != {"start", "end", "price"}:
            raise ValueError(f"{label} needs a start, end and price.")
        start, end = band["start"], band["end"]
        if not isinstance(start, str) or not CLOCK.fullmatch(start) or not isinstance(end, str) or (
                end != "24:00" and not CLOCK.fullmatch(end)):
            raise ValueError(f"{label} must start and end on the hour or half hour.")
        if start >= end:
            raise ValueError(f"{label} must end after it starts. Split overnight prices at midnight.")
        if not _bounded(band["price"], 1000):
            raise ValueError(f"{label} needs a price between 0 and 1000.")
        if any(start < prior["end"] and prior["start"] < end for prior in ordered):
            raise ValueError(f"{label} overlaps another band.")
        ordered.append(band)
    return sorted(ordered, key=lambda band: band["start"])


def save_settings(db, data):
    if not isinstance(data, dict) or not data or data.keys() - {"weekday", "weekend", "g_co2e_per_kwh"}:
        raise ValueError("Enter weekday and weekend prices or a grid carbon intensity.")
    updates = {}
    if "weekday" in data or "weekend" in data:
        updates[TARIFF] = {day: _bands(data, day) for day in EMPTY if day in data}
    if "g_co2e_per_kwh" in data:
        value = data["g_co2e_per_kwh"]
        if value is not None and not _bounded(value, 5000):
            raise ValueError("Enter a grid carbon intensity between 0 and 5000, or leave it empty.")
        updates[CARBON] = {"g_co2e_per_kwh": value}

    # Claim missing rows first, in a fixed order. SQLite serializes writers at
    # the insert; PostgreSQL locks each existing row before reading its history.
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    rows = {}
    inserted = set()
    for key in updates:
        claim = insert(SystemConfig).values(key=key, value={"versions": []}).on_conflict_do_nothing(index_elements=["key"])
        if db.execute(claim.returning(SystemConfig.key)).scalar_one_or_none() is not None:
            inserted.add(key)
        rows[key] = db.scalars(select(SystemConfig).where(SystemConfig.key == key).with_for_update()
                               .execution_options(populate_existing=True)).one()
    stamp = datetime.now(timezone.utc).isoformat()
    for key, fields in updates.items():
        row = rows[key]
        versions = row.value["versions"]
        defaults = EMPTY if key == TARIFF else {"g_co2e_per_kwh": None}
        current = versions[-1] if versions else defaults
        if all(current[field] == value for field, value in fields.items()):
            if key in inserted:
                db.delete(row)
            continue
        if len(versions) >= 500:
            raise HTTPException(409, "This setting already has 500 saved versions.")
        saved = {field: fields.get(field, current[field]) for field in defaults}
        row.value = {"versions": [*versions, {"effective_from": stamp, **saved}]}
