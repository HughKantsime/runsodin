"""Archive list filters shared by archive reads and exports."""
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException

from core.datetime_wire import to_storage_utc


ARCHIVE_PRINTER_NAME = "COALESCE(p.name, a.deleted_printer_name || ' (deleted)')"


def _day_boundary(value, zone, *, following=False):
    """Convert a farm calendar day to UTC, leaving timestamp filters untouched."""
    if len(value) != 10:
        return None
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:  # fromisoformat also accepts ISO week dates.
            raise ValueError
        if following:
            day += timedelta(days=1)
        return to_storage_utc(datetime.combine(day, time.min, zone))
    except (ValueError, OverflowError):
        raise HTTPException(422, "Enter a valid calendar date in YYYY-MM-DD format.") from None


def build_archive_query(conditions, params, printer_id, status, search,
                         start_date, end_date, user_id, tag, *, zone):
    """Build WHERE clause for archive queries."""
    if printer_id is not None:
        conditions.append("a.printer_id = :printer_id")
        params["printer_id"] = printer_id
    if status:
        conditions.append("a.status = :status")
        params["status"] = status
    if search:
        conditions.append("a.print_name LIKE :search")
        params["search"] = f"%{search}%"
    if start_date:
        conditions.append("a.completed_at >= :start_date")
        params["start_date"] = _day_boundary(start_date, zone) or start_date
    if end_date:
        # Stop before the next local midnight, including fractional seconds and 23/25-hour days.
        until = _day_boundary(end_date, zone, following=True)
        conditions.append("a.completed_at < :end_date" if until else "a.completed_at <= :end_date")
        params["end_date"] = until or end_date
        if start_date:
            # A calendar end is exclusive, while a timestamp includes the instant itself.
            try:
                start = to_storage_utc(params["start_date"])
                end = to_storage_utc(params["end_date"])
            except ValueError:
                pass  # Leave non-ISO timestamp filters to the database as before.
            else:
                if end < start or (until and end == start):
                    raise HTTPException(422, "The end date is before the start date.")
    if user_id is not None:
        conditions.append("a.user_id = :user_id")
        params["user_id"] = user_id
    if tag:
        # Match comma-separated tag field (exact tag match, not substring)
        conditions.append(
            "(a.tags = :tag_exact OR a.tags LIKE :tag_start "
            "OR a.tags LIKE :tag_mid OR a.tags LIKE :tag_end)"
        )
        params["tag_exact"] = tag
        params["tag_start"] = f"{tag},%"
        params["tag_mid"] = f"%, {tag},%"
        params["tag_end"] = f"%, {tag}"

