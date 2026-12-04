"""Read the visible print queue and outstanding scheduled order requirements against stock."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from itertools import chain

from sqlalchemy import bindparam, text

from core.base import DEFAULT_JOB_PRIORITY
from core.controlled_parts import any_controlled_data, job_visibility
from core.display_names import display_names, job_name
from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
from core.filament_estimates import as_json, model_grams, positive, source_grams
from core.filament_sources import indexed_materials
from core.print_payload import canonical_loaded_material
from core.rbac import check_org_access, should_filter_org
from modules.inventory.stock import source_stock_key, stock_rollup
from modules.jobs.services import education_order
from modules.models_library.services import cached_plate_facts
from modules.orders.services import IN_HAND, open_components

NO_ESTIMATE = 'No filament estimate for this file'


def job_demand(db, actor, org, scoped):
    visible, params = job_visibility(actor, 'j') if any_controlled_data(db) else ('1=1', {})
    scope = 'AND (j.charged_to_org_id=:org OR j.charged_to_org_id IS NULL)' if scoped else ''
    # SchedulerPlanning._run_once orders candidates by priority, position, age and ID,
    # then education_order applies per-printer Education queue positions.
    query = text(f"""SELECT j.id, j.item_name, m.name AS model_name, m.org_id AS model_org,
        j.quantity AS plates, j.scheduled_start, j.printer_id, j.queue_position, j.plate_index,
        s.id AS submission_id, COALESCE(s.print_file_id,j.print_file_id,m.print_file_id) AS print_file_id,
        m.color_requirements, COALESCE(j.filament_type,m.default_filament_type) AS default_filament_type,
        pf.filaments_json, pf.file_hash, pf.blob_state,
        pf.id AS file_id, pf.org_id AS file_org, pf.original_filename, pf.project_name
        FROM jobs j LEFT JOIN models m ON m.id=j.model_id
        LEFT JOIN education_submissions s ON s.job_id=j.id
        LEFT JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL}
        WHERE j.status IN :live AND s.archived_at IS NULL AND ({visible}) {scope}
        ORDER BY COALESCE(j.priority,:priority), (j.queue_position IS NULL), j.queue_position,
        j.created_at,j.id""").bindparams(bindparam('live', expanding=True))
    rows = db.execute(query, dict(params, live=IN_HAND, org=org, priority=DEFAULT_JOB_PRIORITY)).mappings().all()
    # The dispatch file can differ from the file used to name a job in the Jobs list.
    foreign_jobs = [r['id'] for r in rows if not check_org_access(actor, r['model_org'])]
    foreign_names = display_names(db, 'job', foreign_jobs, actor, visibility_checked=True)
    for r in education_order(rows, {r['id'] for r in rows if r['submission_id']}, lambda r, k: r[k]):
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


def demand_plan(db, actor, org, includes_orders):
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
                                                  scheduled_start=line['scheduled_start'])
            else:
                row['owed_g'] += amount
                row['owed_plates'] += count
    for row in rows.values():
        demand = row['queued_g'] + row['owed_g']
        after = row['stock_g'] - demand
        row.update(demand_g=demand, after_g=after, short=after < 0, shortfall_g=max(0, -after),
                   below_threshold_after=after < row['threshold_g'])
    ordered = sorted(rows.values(), key=lambda r: (not r['short'], -r['shortfall_g'],
                                                   not r['below_threshold_after'], r['material'], r['color']))
    return dict(generated_at=datetime.now(timezone.utc), includes_orders=includes_orders, rows=ordered,
                unknown=unknown, notes=['Prints already in progress count in full.'])
