"""Printer calendar reads shared by planning, dispatch and the Timeline."""
from collections import defaultdict
from datetime import timedelta, timezone
from importlib import import_module
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import MetaData, column, select, table
from core.farm_time import alert_local_timezone

reservations = import_module("core.schema.migrations.085_printer_reservations").table(MetaData())
users = table("users", column("id"), column("username"), column("group_id"))
groups = table("groups", column("id"), column("name"))
printers = table("printers", column("id"), column("org_id"), column("shared"))


class ReservationView(BaseModel):
    id: int
    printer_id: int
    org_id: int | None
    reserved_for_user_id: int | None
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    holder: str
    note: str
    can_cancel: bool


def mode():
    from license_manager import get_license
    license_info = get_license()
    if license_info.has_feature("print_quotas"):
        return "all"
    return "maintenance" if license_info.has_feature("maintenance") else None


def enabled():
    return mode() is not None


def utc(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def reservation_query(access):
    r = reservations
    query = (select(r, users.c.username, groups.c.name.label("org_name"),
                    printers.c.org_id.label("printer_org_id"), printers.c.shared.label("printer_shared"))
             .select_from(r.join(printers, printers.c.id == r.c.printer_id)
                          .outerjoin(users, users.c.id == r.c.reserved_for_user_id)
                          .outerjoin(groups, groups.c.id == r.c.org_id)))
    if access == "maintenance":
        query = query.where(r.c.reserved_for_user_id.is_(None), r.c.org_id.is_(None))
    return query


def windows(db, printer_ids, start, end=None):
    """Read non-cancelled windows once for the selected lanes. No end means look ahead."""
    access = mode()
    if access is None:
        return {}
    result = defaultdict(list)
    ids = list(printer_ids)
    if not ids:
        return result
    r = reservations
    query = (reservation_query(access)
             .where(r.c.printer_id.in_(ids), r.c.cancelled_at.is_(None), r.c.ends_at > utc(start))
             .order_by(r.c.starts_at, r.c.id))
    if end is not None:
        query = query.where(r.c.starts_at < utc(end))
    for row in db.execute(query):
        result[row.printer_id].append(row)
    return result


def job_user(job):
    return job.charged_to_user_id or job.submitted_by


def memberships(db, jobs):
    ids = {job_user(job) for job in jobs} - {None}
    return dict(db.execute(select(users.c.id, users.c.group_id).where(users.c.id.in_(ids))).all()) if ids else {}


def reservation_blocks(windows, user_id, group_id, start, end):
    """First conflicting half-open interval. An unknown finish checks only the start instant."""
    start = utc(start)
    end = utc(end) if end is not None else None
    for row in windows:
        if (row.starts_at >= end if end is not None else row.starts_at > start):
            break
        if row.ends_at <= start:
            continue
        if row.reserved_for_user_id is not None:
            if row.reserved_for_user_id == user_id:
                continue
        elif row.org_id is not None and row.org_id == group_id:
            continue
        return row
    return None


def job_conflict(rows, job, members, now, hours):
    user = job_user(job)
    end = now + timedelta(hours=hours) if hours else None
    return reservation_blocks(rows, user, members.get(user), now, end)


def start_conflict(db, printer_id, job, now, hours):
    rows = windows(db, [printer_id], now).get(printer_id)
    if rows:
        return job_conflict(rows, job, memberships(db, [job]), now, hours)


def holder(row):
    # No person and no organisation is a maintenance window. A name that cannot be read is not.
    if row.reserved_for_user_id is None and row.org_id is None:
        return "maintenance"
    return row.username or row.org_name or "a scheduled event"


def end_clock(row, zone, now):
    return local_clock(row.ends_at, zone, now)


def local_clock(instant, zone, now):
    end = utc(instant).replace(tzinfo=timezone.utc).astimezone(zone)
    today = utc(now).replace(tzinfo=timezone.utc).astimezone(zone).date()
    if end.date() == today:
        return end.strftime("%H:%M")
    return f"{end:%a %b} {end.day}, {end:%H:%M}"


def until(db, row, now):
    return end_clock(row, ZoneInfo(alert_local_timezone(db)), now)


def manual_message(db, row, now):
    return f"This printer is reserved for {holder(row)} until {until(db, row, now)}."


def can_cancel(row, actor):
    if row.created_by is not None and row.created_by == actor.get("id"):
        return True
    org = actor.get("group_id")
    return actor.get("role") == "admin" and (org is None or org in (row.org_id, row.printer_org_id))


def calendar(db, printer_ids, start, end, actor):
    return [dict(id=row.id, printer_id=row.printer_id, org_id=row.org_id,
                 reserved_for_user_id=row.reserved_for_user_id, starts_at=row.starts_at.replace(tzinfo=timezone.utc).isoformat(),
                 ends_at=row.ends_at.replace(tzinfo=timezone.utc).isoformat(), holder=holder(row), note=row.note,
                 can_cancel=can_cancel(row, actor))
            for rows in windows(db, printer_ids, start, end).values() for row in rows]
