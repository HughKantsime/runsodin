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


def enabled():
    from license_manager import get_license
    return get_license().has_feature("print_quotas")


def utc(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def windows(db, printer_ids, start, end=None):
    if not enabled():
        return {}
    return read_windows(db, printer_ids, start, end)


def reservation_query():
    r = reservations
    creator = users.alias("creator")
    return (select(r, users.c.username, groups.c.name.label("org_name"),
                    creator.c.group_id.label("creator_org_id"), users.c.group_id.label("holder_org_id"),
                    printers.c.org_id.label("printer_org_id"), printers.c.shared.label("printer_shared"))
             .select_from(r.join(printers, printers.c.id == r.c.printer_id)
                          .outerjoin(users, users.c.id == r.c.reserved_for_user_id)
                          .outerjoin(groups, groups.c.id == r.c.org_id)
                          .outerjoin(creator, creator.c.id == r.c.created_by)))


def read_windows(db, printer_ids, start, end=None):
    """Read non-cancelled windows once for the selected lanes. No end means look ahead."""
    result = defaultdict(list)
    ids = list(printer_ids)
    if not ids:
        return result
    r = reservations
    query = (reservation_query()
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
    return row.username or row.org_name or "a scheduled event"


def end_clock(row, zone):
    return row.ends_at.replace(tzinfo=timezone.utc).astimezone(zone).strftime("%H:%M")


def until(db, row):
    return end_clock(row, ZoneInfo(alert_local_timezone(db)))


def manual_message(db, row):
    return f"This printer is reserved for {holder(row)} until {until(db, row)}."


def can_cancel(row, actor):
    return row.created_by == actor.get("id") or (actor.get("role") == "admin" and
        (actor.get("group_id") is None or actor["group_id"] in (row.creator_org_id, row.org_id, row.holder_org_id, row.printer_org_id)))


def calendar(db, printer_ids, start, end, actor):
    return [dict(id=row.id, printer_id=row.printer_id, org_id=row.org_id,
                 reserved_for_user_id=row.reserved_for_user_id, starts_at=row.starts_at.replace(tzinfo=timezone.utc).isoformat(),
                 ends_at=row.ends_at.replace(tzinfo=timezone.utc).isoformat(), holder=holder(row), note=row.note,
                 can_cancel=can_cancel(row, actor))
            for rows in read_windows(db, printer_ids, start, end).values() for row in rows]


def prune(db, now):
    r = reservations
    cutoff = utc(now) - timedelta(days=30)
    return db.execute(r.delete().where((r.c.ends_at < cutoff) | (r.c.cancelled_at < cutoff))).rowcount
