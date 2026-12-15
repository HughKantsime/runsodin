"""Shopify connection, explicit variant choices and read-only order imports."""
import asyncio
from datetime import timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt
from sqlalchemy import case, delete, select
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.db import get_db
from core.models import SystemConfig
from core.rate_limit import limiter
from core.rbac import require_action, require_interactive_session, require_role
from modules.orders import shopify_client as client, shopify_store as store, square_store
from modules.orders.models import Product
from modules.orders.shopify_import import run_import


class SafeShopifyRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI validation details can include the original request body.
                raise HTTPException(422, 'Check the Shopify fields and try again.') from None
        return safe


router = APIRouter(prefix='/store-orders/shopify', tags=['Shopify orders'], route_class=SafeShopifyRoute)
viewer = require_role('viewer', scope='read')
admin = require_role('admin', scope='write')


def interactive(user=Depends(require_interactive_session())):
    square_store.assert_interactive(user)


manage = [Depends(interactive), Depends(require_action('orders.shopify_manage', scope='write'))]


class Connection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    shop: str
    client_id: SecretStr
    client_secret: SecretStr
    enabled: StrictBool = True
    poll_minutes: StrictInt = Field(default=15, ge=5, le=1440)
    expected_revision: str | None = None


class Mapping(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str
    variant_id: str = Field(pattern='^' + store.VARIANT + '$')
    product_id: StrictInt | Literal['ignored']


class CustomLineChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str
    line_id: str = Field(pattern='^' + store.LINE + '$')
    product_id: Literal['ignored']


def public(db, owner, doc):
    if not doc:
        return {'connected': False, 'revision': None, 'mappings': {}}
    result = {k: doc[k] for k in ('revision', 'shop', 'mappings', 'enabled', 'poll_minutes')}
    state = store.state(db, owner)
    if state:
        for k in ('last_attempt_at', 'last_success_at', 'next_attempt_at'):
            result[k] = state[k].replace(tzinfo=timezone.utc) if state[k] else None
        result['last_error_code'] = state['last_error_code']
        result['error'] = client.MESSAGES.get(state['last_error_code'])
    # Products.list also includes shared products and, for platform admins, other owners.
    result['product_ids'] = db.scalars(select(Product.id).where(Product.org_id == (owner or None))).all()
    return {'connected': True, 'company_wide': owner == 0, **result}


@router.get('/status')
def status(user=Depends(viewer), db: Session = Depends(get_db)):
    owner = store.tenant(user)
    doc, _ = store.load(db, owner)
    return public(db, owner, doc)


@router.get('/lines')
def waiting(user=Depends(viewer), db: Session = Depends(get_db)):
    owner = store.tenant(user)
    doc, _ = store.load(db, owner)
    if not doc:
        return {'revision': None, 'lines': []}
    lines = store.lines
    title = case((lines.c.variant_id.is_not(None), lines.c.title)).label('title')
    rows = db.execute(select(lines.c.order_name, lines.c.external_line_id.label('line_id'),
                             lines.c.variant_id, lines.c.sku, title, lines.c.quantity)
                      .where(store.scope(lines, owner), lines.c.state == 'waiting')
                      .order_by(lines.c.id)).mappings()
    return {'revision': doc['revision'], 'lines': [dict(row) for row in rows]}


@router.put('/connection', dependencies=manage)
def configure(data: Connection, user=Depends(admin), db: Session = Depends(get_db)):
    owner = store.tenant(user)
    square_store.cipher()
    old, _ = store.load(db, owner)
    store.check(old, data.expected_revision)
    if not client.DOMAIN.fullmatch(data.shop):
        raise HTTPException(400, 'Enter your store’s myshopify.com domain without https:// or a path.')
    doc = dict(version=1, tenant=owner, shop=data.shop, enabled=data.enabled, poll_minutes=data.poll_minutes,
               client_id=data.client_id.get_secret_value(), client_secret=data.client_secret.get_secret_value())
    for value in (doc['client_id'], doc['client_secret']):
        if not 1 <= len(value) <= 4096 or not all(33 <= ord(c) <= 126 for c in value):
            raise HTTPException(400, 'Enter a valid Client ID and Client secret.')
    db.rollback()
    try:
        asyncio.run(client.token(doc, force=True))
    except client.ShopifyError as error:
        raise error.response() from None
    old, previous = store.locked(db, owner, data.expected_revision, user)
    same = old and old['shop'] == data.shop
    doc['mappings'] = old['mappings'] if same else {}
    store.save(db, owner, doc, previous)
    if not same:
        store.reset(db, owner)
    log_audit(db, 'shopify.connection_saved', 'system_config', details={'owner': owner})
    db.commit()
    return public(db, owner, doc)


@router.delete('/connection', dependencies=manage)
def disconnect(revision: str, user=Depends(admin), db: Session = Depends(get_db)):
    owner = store.tenant(user)
    _, previous = store.locked(db, owner, revision, user)
    if db.execute(delete(SystemConfig).where(store.match(owner, previous))
                  .execution_options(synchronize_session=False)).rowcount != 1:
        store.changed()
    store.reset(db, owner)
    log_audit(db, 'shopify.disconnected', 'system_config', details={'owner': owner})
    db.commit()
    client.forget_token(owner)
    return public(db, owner, None)


@router.put('/mapping', dependencies=manage)
def map_variant(data: Mapping | CustomLineChoice, user=Depends(admin), db: Session = Depends(get_db)):
    owner = store.tenant(user)
    doc, previous = store.locked(db, owner, data.revision, user)
    if isinstance(data, CustomLineChoice):
        key = data.line_id
        lines = store.lines
        if not db.scalar(select(lines.c.id).where(store.scope(lines, owner), lines.c.external_line_id == key,
                                                  lines.c.variant_id.is_(None), lines.c.state == 'waiting')):
            raise HTTPException(404, 'This custom line is no longer waiting for a choice.')
    else:
        key = data.variant_id
        if data.product_id != 'ignored':
            store.own_product(db, owner, data.product_id)
    if key not in doc['mappings'] and len(doc['mappings']) >= 1000:
        raise HTTPException(409, 'This store already has 1,000 saved choices.')
    doc['mappings'][key] = data.product_id
    store.save(db, owner, doc, previous)
    log_audit(db, 'shopify.variant_mapped', 'product', details={
        'owner': owner, **data.model_dump(exclude={'revision'})})
    db.commit()
    return public(db, owner, doc)


@router.delete('/mapping', dependencies=manage)
def unmap_variant(revision: str, variant_id: str | None = Query(None, pattern='^' + store.VARIANT + '$'),
                  line_id: str | None = Query(None, pattern='^' + store.LINE + '$'),
                  user=Depends(admin), db: Session = Depends(get_db)):
    if (variant_id is None) == (line_id is None):
        raise HTTPException(422, 'Choose one variant or custom line.')
    owner = store.tenant(user)
    doc, previous = store.locked(db, owner, revision, user)
    doc['mappings'].pop(variant_id or line_id, None)
    store.save(db, owner, doc, previous)
    choice = {'variant_id': variant_id} if variant_id else {'line_id': line_id}
    log_audit(db, 'shopify.variant_unmapped', 'product', details={'owner': owner, **choice})
    db.commit()
    return public(db, owner, doc)


@router.post('/import', dependencies=[Depends(interactive)])
@limiter.limit('6/minute')
def import_now(request: Request, user=Depends(require_action('orders.create', scope='write')),
               db: Session = Depends(get_db)):
    return run_import(db, store.tenant(user), user=user, request=request)
