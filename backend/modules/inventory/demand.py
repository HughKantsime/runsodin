"""Read the visible print queue and outstanding scheduled order requirements against stock."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from itertools import chain
from math import ceil, floor, isfinite

from sqlalchemy import DateTime, Numeric, bindparam, case, cast, func, literal_column, text

from core.base import JobStatus
from core.controlled_parts import any_controlled_data, job_visibility
from core.db_compat import as_utc_datetime, sqlite_utc_timestamp
from core.display_names import display_names, job_name
from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
from core.farm_time import farm_zone
from core.filament_estimates import as_json, model_grams, positive, source_grams
from core.filament_sources import indexed_materials
from core.print_payload import canonical_loaded_material
from core.rbac import check_org_access, should_filter_org
from modules.inventory.models import FilamentLibrary, Spool, SpoolUsage
from modules.inventory.stock import source_stock_key, spool_stock_key, stock_rollup, visible_stock
from modules.jobs.services import QUEUE_ORDER_SQL, education_order
from modules.models_library.services import cached_plate_facts
from modules.orders.services import IN_HAND, open_components

NO_ESTIMATE = 'No filament estimate for this file'
RATE_WINDOW_DAYS = 30
IN_PROGRESS = (JobStatus.PRINTING, JobStatus.PAUSED)
_STOCK_FIELDS = (FilamentLibrary.material, Spool.color_name, Spool.color_hex, FilamentLibrary.color_hex)


def _stock_groups(db, actor, org, *fields):
    query = db.query(*_STOCK_FIELDS, *fields).select_from(Spool).outerjoin(Spool.filament)
    return visible_stock(query, actor, org).group_by(*_STOCK_FIELDS)


def usage_rates(db, actor, org, aliases, now, days=RATE_WINDOW_DAYS):
    """Usage belongs to a known spool. Only queue/order sources need color alias matching."""
    used_at = SpoolUsage.used_at
    if db.get_bind().dialect.name == 'sqlite':
        used_at = literal_column(sqlite_utc_timestamp('spool_usage.used_at'), type_=DateTime())
    end = as_utc_datetime(now).replace(tzinfo=None)
    recent = case((used_at >= end - timedelta(days=days), cast(SpoolUsage.weight_used_g, Numeric())), else_=0)
    groups = _stock_groups(db, actor, org, func.sum(recent), func.min(used_at)).join(
        SpoolUsage, SpoolUsage.spool_id == Spool.id).filter(SpoolUsage.weight_used_g > 0, used_at <= end)
    totals = defaultdict(Decimal)
    oldest = None
    for material, name, rgb, library_rgb, grams, first in groups:
        totals[spool_stock_key(material, name, rgb, library_rgb)] += grams
        first = as_utc_datetime(first)
        oldest = first if oldest is None else min(oldest, first)
    return totals, oldest


def _roll_weights(db, actor, org):
    groups = _stock_groups(db, actor, org, Spool.initial_weight_g, func.count()).filter(
        Spool.initial_weight_g > 0).group_by(Spool.initial_weight_g)
    counts = defaultdict(Counter)
    for material, name, rgb, library_rgb, weight, count in groups:
        if isfinite(weight):
            counts[spool_stock_key(material, name, rgb, library_rgb)][weight] += count
    return {key: Decimal(str(max(sizes, key=lambda size: (sizes[size], size)))) for key, sizes in counts.items()}


def _forecast(row, used, days, elapsed, roll, today):
    """days: whole days of history shown to the reader; elapsed: the exact span the rate divides by."""
    after = row['after_g']
    daily = used / elapsed if days >= 7 else None
    # Whole days it lasts: part of a day is not promised.
    days_left = floor(max(0, after) / daily) if daily else None
    run_out = None
    if days_left is not None and days_left <= (date.max - today).days:
        run_out = today + timedelta(days=days_left)
    row.update(used_30d_g=used, rate_days=days, daily_use_g=daily,
               rate_basis=f'last_{days}_days' if daily is not None else 'not_enough_history',
               days_left=days_left, run_out_on=run_out, roll_g=roll,
               buy_rolls=ceil(max(0, row['threshold_g'] - after) / roll))


def job_demand(db, actor, org, scoped):
    visible, params = job_visibility(actor, 'j') if any_controlled_data(db) else ('1=1', {})
    scope = 'AND (j.charged_to_org_id=:org OR j.charged_to_org_id IS NULL)' if scoped else ''
    # SchedulerPlanning._run_once orders candidates by priority, position, age and ID,
    # then education_order applies per-printer Education queue positions.
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant join and queue order, job_visibility's code-built predicate (allow-listed alias) and a literal org scope; statuses, org and user are bound
    query = text(f"""SELECT j.id, j.item_name, m.name AS model_name, m.org_id AS model_org,
        j.quantity AS plates, j.status, j.scheduled_start, j.printer_id, j.queue_position, j.plate_index,
        s.id AS submission_id, COALESCE(s.print_file_id,j.print_file_id,m.print_file_id) AS print_file_id,
        m.color_requirements, COALESCE(j.filament_type,m.default_filament_type) AS default_filament_type,
        pf.filaments_json, pf.file_hash, pf.blob_state,
        pf.id AS file_id, pf.org_id AS file_org, pf.original_filename, pf.project_name
        FROM jobs j LEFT JOIN models m ON m.id=j.model_id
        LEFT JOIN education_submissions s ON s.job_id=j.id
        LEFT JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL}
        WHERE j.status IN :live AND s.archived_at IS NULL AND ({visible}) {scope}
        ORDER BY {QUEUE_ORDER_SQL}""").bindparams(bindparam('live', expanding=True))
    rows = db.execute(query, dict(params, live=IN_HAND, org=org)).mappings().all()
    # The dispatch file can differ from the file used to name a job in the Jobs list.
    foreign_jobs = [r['id'] for r in rows if not check_org_access(actor, r['model_org'])]
    foreign_names = display_names(db, 'job', foreign_jobs, actor, visibility_checked=True)
    queue = education_order(rows, {r['id'] for r in rows if r['submission_id']}, lambda r, k: r[k])
    # A stable sort keeps the queue order for running jobs, tied starts and untimed jobs.
    def planned_start(row):
        if row['status'] in IN_PROGRESS:
            return 0, None
        start = row['scheduled_start']
        return (1, as_utc_datetime(start)) if start is not None else (2, None)

    for r in sorted(queue, key=planned_start):
        model_visible = check_org_access(actor, r['model_org'])
        file_visible = check_org_access(actor, r['file_org'])
        if model_visible:
            name = job_name(r['item_name'], model_name=r['model_name'],
                            original_filename=r['original_filename'] if file_visible else None,
                            project_name=r['project_name'] if file_visible else None)
        else:
            if r['id'] not in foreign_names:  # Deleted between the queue and name reads.
                continue
            name = foreign_names[r['id']]
        yield dict(r, name=name, kind='job', accessible=model_visible and file_visible)


def order_demand(db, actor, org, scoped):
    for r in open_components(db, actor, org, scoped):
        name = f"Order #{r['order_number'] or r['order_id']}"
        if 'reason' in r:
            yield dict(kind='order', id=r['order_id'], name=name, reason=r['reason'])
            continue
        yield dict(r, kind='order_component', id=r['order_item_id'], accessible=check_org_access(actor, r['file_org']),
                   name=f"{name} · {r['name']}")


def _sources(row, cached):
    """Return material, stated color and grams. An unresolved source stays unknown."""
    if not row['accessible'] or (row['print_file_id'] is not None and row['file_id'] is None):
        return
    plate = row.get('plate_index')
    if plate not in (None, 0):
        facts = cached(row['file_hash']) if row.get('blob_state') == 'present' else None
        selected = next((p for p in (facts or {}).get('plates', []) if p['index'] == plate + 1), {})
        for item in selected.get('filaments') or []:
            if isinstance(item, dict):
                yield item.get('type'), item.get('color'), positive(item.get('grams'))
        return
    requirements = as_json(row['color_requirements'])
    model = model_grams(requirements)
    raw = as_json(row['filaments_json'])
    if raw:
        indexed = indexed_materials(raw)
        if indexed:
            for index, item in indexed.items():
                color = None if item.get('color_stated') is False else item.get('color')
                yield item.get('type'), color, source_grams(index, indexed, model, len(indexed))
    elif isinstance(requirements, dict):
        for index, key in enumerate(sorted(requirements)):
            item = requirements[key] if isinstance(requirements[key], dict) else {}
            material = canonical_loaded_material(item.get('filament_type') or item.get('type') or row['default_filament_type'])
            yield material, item.get('color'), model.get(index)


def _row(key, name, grams, threshold):
    return dict(material=key[0], color=key[1], color_name=name, stock_g=Decimal(str(grams)),
                queued_g=0, queued_jobs=0, owed_g=0, owed_plates=0,
                threshold_g=threshold, first_short_job=None)


def demand_includes_orders(db, current_user):
    from license_manager import get_license
    from core.rbac import is_scoped_token, token_scope_granted, _is_platform_superadmin
    from core.rbac_policy import page_roles

    return (get_license(persist_clock=False).has_feature('orders')
            and (not is_scoped_token(current_user)
                 or token_scope_granted(current_user.get('_token_scopes') or [], 'read'))
            and (_is_platform_superadmin(current_user) or current_user['role'] in page_roles(db, 'orders')))


def demand_plan(db, actor, org, includes_orders, *, aliases=None):
    if aliases is None:
        aliases = {}
    rows = {}
    for stock in stock_rollup(db, actor, org, aliases=aliases):
        key = stock['material'], stock['color']
        rows[key] = _row(key, stock['color_name'], stock['total_g'], stock['threshold_g'])
    scoped = should_filter_org(actor, org)
    jobs = job_demand(db, actor, org, scoped)
    orders = order_demand(db, actor, org, scoped) if includes_orders else ()
    cached = lru_cache(maxsize=64)(cached_plate_facts)
    unknown = []
    for line in chain(jobs, orders):
        if line['kind'] == 'order':
            unknown.append(line)
            continue
        totals = defaultdict(Decimal)
        reasons = set()
        count = line['plates']
        if type(count) is not int or count < 1:
            reasons.add('No repeat quantity for this job')
        else:
            for material, color, grams in _sources(line, cached):
                key = source_stock_key(material, color, aliases)
                if grams is None:
                    reasons.add(NO_ESTIMATE)
                elif key is None:
                    reasons.add('Filament material or color is unknown or ambiguous')
                else:
                    totals[key] += Decimal(str(grams)) * count
            if not totals and not reasons:
                reasons.add('No filament estimate for this plate' if line.get('plate_index') else NO_ESTIMATE)
        if reasons:
            unknown.append(dict(kind=line['kind'], id=line['id'], name=line['name'], reason='. '.join(sorted(reasons))))
        for key, amount in totals.items():
            if key not in rows:
                rows[key] = _row(key, key[1], 0, 1000)
            row = rows[key]
            if line['kind'] == 'job':
                row['queued_g'] += amount
                row['queued_jobs'] += 1
                if row['first_short_job'] is None and row['queued_g'] > row['stock_g']:
                    row['first_short_job'] = dict(job_id=line['id'], name=line['name'],
                                                  scheduled_start=None if line['status'] in IN_PROGRESS else line['scheduled_start'])
            else:
                row['owed_g'] += amount
                row['owed_plates'] += count
    now = datetime.now(timezone.utc)
    usage, oldest = usage_rates(db, actor, org, aliases, now)
    elapsed = min(Decimal(RATE_WINDOW_DAYS), Decimal(str((now - oldest).total_seconds())) / 86400) if oldest else Decimal(0)
    days = floor(elapsed)
    zone = farm_zone(db)
    today = now.astimezone(zone).date() if days >= 7 else None
    rolls = _roll_weights(db, actor, org)
    for key, row in rows.items():
        demand = row['queued_g'] + row['owed_g']
        after = row['stock_g'] - demand
        row.update(demand_g=demand, after_g=after, short=after < 0, shortfall_g=max(0, -after),
                   below_threshold_after=after < row['threshold_g'])
        _forecast(row, usage[key], days, elapsed, rolls.get(key, Decimal(1000)), today)
    ordered = sorted(rows.values(), key=lambda r: (not r['short'], -r['shortfall_g'],
                                                   not r['below_threshold_after'], r['material'], r['color']))
    notes = ['Prints already in progress count in full.']
    if any(row['daily_use_g'] is not None for row in ordered):
        notes.append(f'Run-out dates use the filament recorded as used in the last {days} days.')
    return dict(generated_at=now, farm_timezone=zone.key, includes_orders=includes_orders, rows=ordered,
                unknown=unknown, notes=notes, rate_window_days=days)
