"""Archive list filters shared by archive reads and exports."""
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException

from core.datetime_wire import to_storage_utc


ARCHIVE_PRINTER_NAME = "COALESCE(p.name, a.deleted_printer_name || ' (deleted)')"


def _date_bound(value, zone, *, following=False):
    """Return the UTC bound and the original farm day, if supplied."""
    if not value:
        return None, None
    if len(value) != 10:
        try:
            return to_storage_utc(value), None
        except ValueError:
            return None, None  # Leave non-ISO timestamp filters to the database.
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:  # fromisoformat also accepts ISO week dates.
            raise ValueError
        boundary = day + timedelta(days=1) if following else day
        return to_storage_utc(datetime.combine(boundary, time.min, zone)), day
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
    start, start_day = _date_bound(start_date, zone)
    end, end_day = _date_bound(end_date, zone, following=True)
    if start and end:
        if start_day and end_day:
            # A skipped local day can have identical UTC boundaries.
            reversed_range = end_day < start_day
        else:
            # A calendar end is exclusive, while a timestamp includes the instant itself.
            reversed_range = end <= start if end_day else end < start
        if reversed_range:
            raise HTTPException(422, "The end date is before the start date.")
    if start_date:
        conditions.append("a.completed_at >= :start_date")
        params["start_date"] = start or start_date
    if end_date:
        # Stop before the next local midnight, including fractional seconds and 23/25-hour days.
        conditions.append("a.completed_at < :end_date" if end_day else "a.completed_at <= :end_date")
        params["end_date"] = end or end_date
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

