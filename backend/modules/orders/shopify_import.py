"""Fetch a complete Shopify snapshot before locking and importing any order."""
import asyncio
import logging
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select, update

from core.audit import log_audit
from core.crypto import get_fernet
from core.economic_identity import _add_created
from core.global_order_creation import create_attested_global_order
from core.itar import is_itar_mode
from core.models import SystemConfig
from license_manager import get_license
from modules.orders import shopify_client as client, shopify_store as store
from modules.orders.models import Order, OrderItem
from modules.orders.shopify_store import CHANNEL, lines, scope, sync
from modules.system.services import periodic_alert_lock, run_periodic_alert_check

log = logging.getLogger(__name__)
LOCK = Path(tempfile.gettempdir()) / 'odin-shopify-orders.lock'


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _create(db, owner, header, items, user, request):
    order = Order(platform=CHANNEL, order_number=header['order_name'], org_id=owner or None,
                  order_date=header['ordered_at'], labor_minutes=0,
                  notes='Shipping: ' + header['shipping_method'] if header['shipping_method'] else None)
    if owner:
        _add_created(db, order, 'order', owner_org_id=owner)
    else:
        order = create_attested_global_order(db, order, request, user)
    for product, quantity in items:
        item = OrderItem(order_id=order.id, product_id=product.id, quantity=quantity, unit_price=product.price)
        _add_created(db, item, 'item', owner_org_id=owner or None, global_authority=not owner)
    return order.id


def _stage(db, doc, orders, user, request):
    owner, mappings = doc['tenant'], doc['mappings']
    here = scope(lines, owner)
    db.execute(update(lines).where(here, lines.c.variant_id.is_(None), lines.c.title.is_not(None))
               .values(title=None))
    db.execute(update(lines).where(here, lines.c.order_id.is_(None), lines.c.state.in_(('waiting', 'ignored')),
                                   lines.c.external_order_id.not_in(list(orders))).values(state='closed_in_store'))
    existing = {}
    for row in db.execute(select(lines).where(here, lines.c.external_order_id.in_(list(orders)))).mappings():
        existing.setdefault(row.external_order_id, {})[row.external_line_id] = row

    created, products, inserted = [], {}, 0
    for oid, rows in orders.items():
        previous = existing.get(oid, {})
        if any(r.order_id is not None for r in previous.values()):
            continue
        # Never import a subset if the store edited the lines while the order waited.
        complete = previous.keys() <= {row['external_line_id'] for row in rows}
        items, staged = [], []
        for row in rows:
            old = previous.get(row['external_line_id'])
            mapping = mappings.get(row['variant_id'] or row['external_line_id'])
            if mapping is None:
                complete = False
            elif mapping != 'ignored':
                if mapping not in products:
                    products[mapping] = store.own_product(db, owner, mapping)
                items.append((products[mapping], row['quantity']))
            staged.append((row, old, mapping == 'ignored'))
        order_id = None
        if complete and items and (owner or user is not None):
            order_id = _create(db, owner, rows[0], items, user, request)
            created.append(order_id)
        for row, old, ignored in staged:
            state = 'ignored' if ignored else ('imported' if order_id else 'waiting')
            if old is None:
                db.execute(lines.insert().values(**row, owner=owner, channel=CHANNEL, state=state, order_id=order_id))
                inserted += 1
            elif old.state != state or order_id or any(old[key] != value for key, value in row.items()):
                db.execute(update(lines).where(lines.c.id == old.id).values(**row, state=state, order_id=order_id))
    return {'order_ids': created, 'imported': len(created), 'new_lines': inserted}


def _record(db, doc, error=None):
    owner = doc['tenant']
    current = store.state(db, owner)
    stamp = now()
    delay = error.wait if error and error.wait else 60 * doc['poll_minutes']
    values = dict(last_attempt_at=stamp, next_attempt_at=stamp + timedelta(seconds=delay),
                  last_error_code=error.code if error else None,
                  failures=(current['failures'] if current else 0) + 1 if error else 0)
    if not error:
        values['last_success_at'] = stamp
    if current:
        db.execute(update(sync).where(scope(sync, owner)).values(**values))
    else:
        db.execute(sync.insert().values(owner=owner, channel=CHANNEL, **values))


def run_import(db, owner, *, user=None, request=None):
    doc, _ = store.load(db, owner)
    if not doc:
        if user is None:
            return
        raise HTTPException(409, 'Connect Shopify first.')
    current = store.state(db, owner)
    due = current and current['next_attempt_at']
    if user is None and (not doc['enabled'] or (due and due > now())):
        return
    if due and due > now() and current['last_error_code'] == 'rate_limited':
        raise client.ShopifyError('rate_limited', wait=60).response()
    db.rollback()  # No transaction or owner lock while awaiting Shopify.
    try:
        orders = asyncio.run(client.fetch_orders(doc))
    except client.ShopifyError as error:
        store.locked(db, owner, doc['revision'], user)
        _record(db, doc, error)
        db.commit()
        raise error.response() from None
    store.locked(db, owner, doc['revision'], user)
    result = _stage(db, doc, orders, user, request)
    _record(db, doc)
    if user is not None or result['imported'] or result['new_lines']:
        log_audit(db, 'shopify.orders_imported', 'order', details={
            **result, 'owner': owner, 'source': 'manual' if user is not None else 'poll'})
    db.commit()
    return result


def poll(session_factory=None):
    from core.db import SessionLocal
    factory = session_factory or SessionLocal
    if is_itar_mode() or not get_fernet() or not get_license().has_feature('orders'):
        return
    with periodic_alert_lock(LOCK):
        with factory() as db:
            keys = db.scalars(select(SystemConfig.key).where(
                SystemConfig.key.startswith(store.PREFIX, autoescape=True))).all()
        for key in keys:
            suffix = key[len(store.PREFIX):]
            if not suffix.isdecimal():
                continue
            owner = int(suffix)
            try:
                with factory() as db:
                    run_import(db, owner)
            except Exception:
                log.warning('Shopify owner=%d code=sync_failed', owner)


async def run():
    await run_periodic_alert_check(poll, log, interval=60)
