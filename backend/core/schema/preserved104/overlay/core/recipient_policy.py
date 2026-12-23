"""Resolve alert resource scope before any recipient, event or channel delivery."""
from sqlalchemy import bindparam, text
from core.rbac import check_org_access


RESOURCE_SCOPE = object()
# Only the filament shortage notifier stages an alert that names no printer, job or spool.
DEMAND_SHORT_TITLE = 'Not enough '


def get_operator_admin_ids(db, group_id=None, *, members_only=False):
    """Approval fallback includes platform reviewers. Group alerts require exact membership."""
    if members_only:
        predicate = 'group_id IS NULL' if group_id is None else 'group_id = :group_id'
    else:
        predicate = '1=1' if group_id is None else "(role = 'admin' OR group_id = :group_id)"
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- predicate is one of four literals chosen by members_only/group_id is None; group_id is bound
    return list(db.execute(text(
        "SELECT id FROM users WHERE is_active IS TRUE AND role IN ('operator', 'admin') AND "
        + predicate), {"group_id": group_id}).scalars())


def resolve_alert_scope(db, *, printer_id=None, job_id=None, spool_id=None, operator_group=RESOURCE_SCOPE):
    if operator_group is not RESOURCE_SCOPE:
        if any(value is not None for value in (printer_id, job_id, spool_id)):
            raise ValueError('A group notification must not override a resource owner')
        return set(get_operator_admin_ids(db, operator_group, members_only=True)), operator_group
    references = [('printers', 'org_id', printer_id),
                  ('jobs', 'charged_to_org_id', job_id), ('spools', 'org_id', spool_id)]
    owners = []
    for table, column, identity in references:
        if identity is None:
            continue
        # Table/column identifiers come exclusively from the fixed list above.
        row = db.execute(text(f'SELECT {column} AS org_id FROM {table} WHERE id=:id'),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- table/column iterate the literal references list in resolve_alert_scope (closed set); values are bound
                         {'id': identity}).mappings().first()
        if row is None:
            raise ValueError('Alert resource not found')
        owners.append(row['org_id'])
    tenants = {owner for owner in owners if owner is not None}
    if len(tenants) > 1:
        raise ValueError('Conflicting alert resource owners')
    users = db.execute(text('SELECT id,role,group_id FROM users WHERE is_active IS TRUE')).mappings()
    from core.controlled_parts import allowed, any_controlled_data
    # This resolver also runs in independent post-commit delivery transactions.
    # Check once per recipient batch, never once per user or across deliveries.
    controlled = any_controlled_data(db)
    eligible = {u['id'] for u in users if all(check_org_access(dict(u), owner) for owner in owners)
                and (not controlled or (allowed(db, 'job', job_id, dict(u))
                                        and allowed(db, 'printer', printer_id, dict(u))))}
    return eligible, next(iter(tenants), None)


def valid_outage_ids(ids):
    """A stored member list is usable only as unique, positive database ids."""
    return (isinstance(ids, (list, tuple)) and bool(ids) and len(set(ids)) == len(ids)
            and all(type(pid) is int and 0 < pid < 2**63 for pid in ids))


def outage_member_rows(db, ids):
    """Load printers for many outage alerts in bounded queries, keyed by id."""
    ids = sorted({pid for pid in ids if type(pid) is int and 0 < pid < 2**63})
    query = text("SELECT id,org_id,gcode_state,last_seen FROM printers WHERE id IN :ids").bindparams(
        bindparam("ids", expanding=True))
    found = {}
    # Stay under SQLite's limit on bound values however many alerts share the lookup.
    for start in range(0, len(ids), 500):
        found.update((row.id, row) for row in db.execute(query, {"ids": ids[start:start + 500]}))
    return found


def outage_members(db, ids, by_id=None):
    """Return surviving members in the order used for the original alert."""
    if not valid_outage_ids(ids):
        return []
    if by_id is None:
        by_id = outage_member_rows(db, ids)
    return [by_id[pid] for pid in ids if pid in by_id]


def available_outage_ids(db, ids, org_id, *, now=None):
    """Queued copy requires an outstanding outage in the original unrestricted scope."""
    from core.controlled_parts import any_controlled_data, policies
    from core.printer_presence import is_online

    rows = outage_members(db, ids)
    if not rows or any(row.org_id != org_id for row in rows):
        return ()
    if any_controlled_data(db) and any(policies(db, "printer_names", row.id) for row in rows):
        return ()
    if now is not None and all(is_online(row.gcode_state, row.last_seen, now) for row in rows):
        return ()
    return tuple(row.id for row in rows)


def outage_available(db, ids, org_id, *, now=None):
    return bool(available_outage_ids(db, ids, org_id, now=now))


def _outage_scope(db, ids, org_id, *, now=None):
    remaining = available_outage_ids(db, ids, org_id, now=now)
    if not remaining:
        raise ValueError("Group alert resources changed")
    return resolve_alert_scope(db, printer_id=remaining[0])


def resolve_plan_scope(db, plan, *, now=None):
    ids = getattr(plan, "printer_ids", ())
    if ids:
        return _outage_scope(db, ids, plan.org_id, now=now)
    return resolve_alert_scope(db, printer_id=plan.printer_id, job_id=plan.job_id, spool_id=plan.spool_id,
                               operator_group=plan.org_id if getattr(plan, 'operator_scoped', False) else RESOURCE_SCOPE)


def resolve_deferred_scope(db, row):
    if row.get("printer_ids"):
        return _outage_scope(db, row["printer_ids"], row["org_id"])
    group = RESOURCE_SCOPE
    # The deferral keeps the original ids even after deletion. Physical spool
    # alerts name a spool; dispatch filament checks name their job.
    if (row['alert_type'] == 'spool_low' and str(row.get('title') or '').startswith(DEMAND_SHORT_TITLE)
            and all(row.get(key) is None for key in ('printer_id', 'job_id', 'spool_id'))):
        group = row['org_id']
    return resolve_alert_scope(db, printer_id=row.get('printer_id'), job_id=row.get('job_id'),
                               spool_id=row.get('spool_id'), operator_group=group)


def education_notification_scope(db, *, org_id=None, job_id=None, printer_id=None):
    """Fail closed for Education mode and Education-owned jobs/active printers."""
    from core.education_mode import education_mode_enabled
    if education_mode_enabled(db):
        return True
    if job_id is not None and db.execute(text(
        'SELECT 1 FROM education_submissions WHERE job_id=:job LIMIT 1'), {'job': job_id}).first():
        return True
    if printer_id is not None and db.execute(text(
        'SELECT 1 FROM education_submissions s JOIN jobs j ON j.id=s.job_id '
        "WHERE j.printer_id=:printer AND j.status IN ('printing','paused','scheduled') LIMIT 1"),
        {'printer': printer_id}).first():
        return True
    return False
