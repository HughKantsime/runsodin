"""Read the spool's recorded changes without reconstructing missing balances."""
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import (
    Float, and_, bindparam, case, cast, column, false, func, literal, literal_column,
    or_, select, table, text, tuple_, union_all,
)

from core.db_compat import as_utc_datetime, sqlite_utc_timestamp
from core.filament_ledger import LEGACY_MANUAL_NOTES, row_kind
from core.models import AuditLog
from core.printer_display_facts import may_read
from core.rbac import _is_platform_superadmin, check_org_access, is_scoped_token, token_scope_granted
from core.rbac_policy import page_roles
from modules.archives.services import settlement_actors
from modules.inventory.models import SpoolUsage
from modules.jobs.services import visible_job_names

PAGE_SIZE = 50
USAGE_ACTIONS = {'use': 'manual', 'spool.balance_edited': 'edit'}
AUDIT_ACTIONS = {'inventory.rfid_merged': 'rfid_merge', 'inventory.rfid_binding_undone': 'rfid_undo',
                 'spool.ams_override': 'ams_override'}
# record_ams_measurement formats the threshold with :g, including scientific notation.
AMS_BAND = r'-?[0-9]+([.][0-9]+)?(e[+-][0-9]+)?'
AMS_OVERRIDE_NOTE = (f'^The AMS reading differed by more than {AMS_BAND} g '
                     'and replaced the weight set by the operator[.]$')
READINGS = table('spool_weight_readings', *(column(c) for c in
                 ('id', 'spool_id', 'recorded_at', 'kind', 'grams', 'printer_id')))


def _kind(notes):
    if notes == 'manual: weigh adjustment' or (notes or '').startswith(LEGACY_MANUAL_NOTES):
        return 'weigh'
    if notes == 'manual: balance edit':
        return 'edit'
    return {'ledger': 'print', 'auto': 'print', 'manual': 'manual'}.get(row_kind(notes), 'usage')


def _audit_scope(spool):
    # Audit rows survive deletion and SQLite may reuse a spool ID. Within the
    # creation second only accept rows after this spool's own QR-bearing create.
    same_spool = (AuditLog.entity_type == 'spool', AuditLog.entity_id == spool.id)
    if spool.created_at is None:
        return (false(),)
    if not spool.qr_code:
        return (*same_spool, AuditLog.timestamp > spool.created_at)
    birth = select(func.max(AuditLog.id)).where(
        *same_spool, AuditLog.action == 'create', AuditLog.details['qr_code'].as_string() == spool.qr_code
    ).correlate(None).scalar_subquery()
    return (*same_spool, func.coalesce(AuditLog.id > birth, AuditLog.timestamp > spool.created_at))


def _usage_audits(db, spool, page):
    ids = [e.id for e in page if e.source == 'usage']
    if not ids:
        return {}
    details = AuditLog.details
    usage_id = details['usage_id'].as_integer()
    balance = case((AuditLog.action == 'use', details['remaining'].as_float()), else_=details['after_g'].as_float())
    audits = select(usage_id, AuditLog.action, balance, literal_column('audit_logs.actor_username')).where(
        *_audit_scope(spool), AuditLog.action.in_(USAGE_ACTIONS), usage_id.in_(ids))
    return {uid: (USAGE_ACTIONS[action], remaining, actor) for uid, action, remaining, actor in db.execute(audits)}


def _events(db, spool):
    usage = SpoolUsage
    reading = READINGS.c
    before = AuditLog.details['before_g'].as_float()
    after = AuditLog.details['after_g'].as_float()
    # Decreases already have usage rows. Increases and first balances are
    # recorded only in the balance-edit audit.
    audit_kind = case(AUDIT_ACTIONS, value=AuditLog.action, else_='edit')
    balance_set = and_(AuditLog.action == 'spool.balance_edited', after.is_not(None),
                       or_(before.is_(None), before < after))
    # The scoped audit is the correction. Omit its zero-gram ledger marker
    # before paging, including older markers without a usage_id.
    keep_usage = or_(usage.weight_used_g != 0, usage.notes.is_(None), ~usage.notes.regexp_match(AMS_OVERRIDE_NOTE))
    events = union_all(
        select(usage.used_at.label('at'), literal('usage').label('source'), usage.id,
               usage.weight_used_g.label('grams'), usage.notes, usage.job_id,
               literal_column('spool_usage.charged_printer_id').label('printer_id'),
               literal(None).label('actor'), cast(None, Float).label('before_g')).where(
            usage.spool_id == spool.id, keep_usage),
        select(reading.recorded_at, reading.kind, reading.id, reading.grams, None, None,
               reading.printer_id, None, None).where(reading.spool_id == spool.id),
        select(AuditLog.timestamp, audit_kind, AuditLog.id, after, AuditLog.details['reason'].as_string(), None,
               AuditLog.details['printer_id'].as_integer(), literal_column('audit_logs.actor_username'), before).where(
            *_audit_scope(spool), or_(balance_set, AuditLog.action.in_(AUDIT_ACTIONS))),
    ).subquery('events')
    at = events.c.at
    missing = datetime.min
    if db.get_bind().dialect.name == 'sqlite':
        at = literal_column(sqlite_utc_timestamp('events.at'))
        missing = missing.isoformat(' ', timespec='microseconds')
    return select(events, func.coalesce(at, missing).label('instant')).subquery()


def _cursor(value, sqlite):
    try:
        at, source, identity = value.split('|')
        instant = datetime.fromisoformat(at)
        if (instant.tzinfo or source not in ('usage', 'ams', 'runout', 'edit', *AUDIT_ACTIONS.values())
                or not 0 < int(identity) <= 2147483647):
            raise ValueError
        return (instant.isoformat(' ', timespec='microseconds') if sqlite else instant, source, int(identity))
    except ValueError:
        raise HTTPException(422, 'Invalid history page.') from None


def _names(db, user, events):
    def can_read(page):
        return may_read(user, page) and user['role'] in page_roles(db, page)

    jobs, printers = {}, {}
    job_ids = {e.job_id for e in events if e.job_id is not None}
    if job_ids and can_read('jobs'):
        jobs = visible_job_names(db, user, job_ids)
    printer_ids = {e.printer_id for e in events if e.printer_id is not None}
    if printer_ids and can_read('printers'):
        query = text("SELECT id,name,nickname,org_id,shared FROM printers WHERE id IN :ids").bindparams(
            bindparam('ids', expanding=True))
        printers = {p.id: p.nickname or p.name for p in db.execute(query, {'ids': list(printer_ids)})
                    if p.shared or check_org_access(user, p.org_id)}
    return jobs, printers


def history_page(db, spool, user, cursor):
    events = _events(db, spool)
    key = (events.c.instant, events.c.source, events.c.id)
    query = select(events).order_by(*(c.desc() for c in key)).limit(PAGE_SIZE + 1)
    if cursor is not None:
        query = query.where(tuple_(*key) < _cursor(cursor, db.get_bind().dialect.name == 'sqlite'))
    records = db.execute(query).all()
    page = records[:PAGE_SIZE]
    jobs, printers = _names(db, user, page)
    can_audit = _is_platform_superadmin(user) and (
        not is_scoped_token(user) or token_scope_granted(user.get('_token_scopes', []), 'read'))
    audits = _usage_audits(db, spool, page)
    settlements = settlement_actors(db, user, [
        e.id for e in page if e.source == 'usage' and (e.notes or '').startswith('auto:settlement: archive ')
    ])
    rows = []
    for e in page:
        kind = e.source
        balance = e.grams if e.source in ('ams', 'ams_override', 'edit') else None
        actor = e.actor
        if e.source == 'usage':
            if e.id in audits:
                kind, balance, actor = audits[e.id]
            else:
                kind = _kind(e.notes)
        row = dict(
            id=f'{e.source}-{e.id}', at=as_utc_datetime(e.at) if e.at else None,
            kind=kind, grams=None if kind == 'ams_override' else e.grams, balance_g=balance,
            job_id=e.job_id if e.job_id in jobs else None, job_name=jobs.get(e.job_id),
            printer_id=e.printer_id if e.printer_id in printers else None, printer_name=printers.get(e.printer_id),
            actor=settlements.get(e.id) if kind == 'print' else (actor if can_audit else None),
        )
        if kind == 'ams_override':
            row.update(before_g=e.before_g, after_g=balance, reason=e.notes)
        rows.append(row)
    next_cursor = None
    if len(records) > PAGE_SIZE:
        last = page[-1]
        next_cursor = f'{last.instant}|{last.source}|{last.id}'
    return dict(rows=rows, next_cursor=next_cursor)
