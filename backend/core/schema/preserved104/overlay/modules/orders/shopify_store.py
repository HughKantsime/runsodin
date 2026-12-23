"""Local connection, sync state and durable Shopify import receipts."""
import json
import re
from importlib import import_module
from uuid import uuid4

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import String, cast, delete, select, update
from sqlalchemy.exc import IntegrityError

from core.models import SystemConfig
from modules.orders import shopify_client as client, square_store

schema = import_module('core.schema.migrations.097_store_orders')
lines, sync = schema.lines, schema.sync
PREFIX = 'shopify_orders:'
CHANNEL = 'shopify'
VARIANT = r'gid://shopify/ProductVariant/[0-9]{1,64}'
LINE = r'gid://shopify/LineItem/[0-9]{1,64}'


def tenant(user):
    group = user.get('group_id')
    if group is None and user.get('role') == 'admin':
        return 0
    if type(group) is not int or group <= 0:
        raise HTTPException(403, 'An organization is required to access Shopify orders.')
    return group


def scope(table, owner):
    return (table.c.owner == owner) & (table.c.channel == CHANNEL)


def key(owner):
    return PREFIX + str(owner)


def load(db, owner, *, for_update=False):
    query = select(SystemConfig.value).where(SystemConfig.key == key(owner))
    value = db.scalar(query.with_for_update() if for_update else query)
    if value is None:
        return None, None
    try:
        if not isinstance(value, str) or len(value) > 2_000_000:
            raise ValueError()
        doc = json.loads(square_store.cipher().decrypt(value.encode()))
        if (doc['version'] != 1 or doc['tenant'] != owner or not client.DOMAIN.fullmatch(doc['shop'])
                or not all(isinstance(doc[k], str) and doc[k] for k in ('client_id', 'client_secret', 'revision'))
                or type(doc['enabled']) is not bool or type(doc['poll_minutes']) is not int
                or not 5 <= doc['poll_minutes'] <= 1440 or not isinstance(doc['mappings'], dict)
                or len(doc['mappings']) > 1000
                or any(not (re.fullmatch(VARIANT, k) and (v == 'ignored' or type(v) is int and v > 0)
                            or re.fullmatch(LINE, k) and v == 'ignored')
                       for k, v in doc['mappings'].items())):
            raise ValueError()
        return doc, value
    except (InvalidToken, ValueError, TypeError, KeyError):
        raise HTTPException(503, 'Cannot read Shopify settings. Check the server encryption key.') from None


def changed():
    raise HTTPException(409, 'Shopify settings changed. Reload them and try again.')


def check(doc, revision):
    if (doc['revision'] if doc else None) != revision:
        changed()


def match(owner, previous):
    return (SystemConfig.key == key(owner)) & (cast(SystemConfig.value, String) == json.dumps(previous))


def locked(db, owner, revision, user=None):
    square_store.lock_owner(db, owner, user)
    doc, previous = load(db, owner)
    check(doc, revision)
    # The company account has no group row. Lock the encrypted row too, including
    # for imports that will leave its revision unchanged.
    if doc and db.execute(update(SystemConfig).where(match(owner, previous))
                          .values(value=SystemConfig.value).execution_options(synchronize_session=False)).rowcount != 1:
        changed()
    return doc, previous


def save(db, owner, doc, previous):
    doc['revision'] = uuid4().hex
    encoded = square_store.cipher().encrypt(json.dumps(doc).encode()).decode()
    if previous is None:
        try:
            db.add(SystemConfig(key=key(owner), value=encoded))
            db.flush()
        except IntegrityError:
            db.rollback()
            changed()
    elif db.execute(update(SystemConfig).where(match(owner, previous)).values(value=encoded)
                    .execution_options(synchronize_session=False)).rowcount != 1:
        changed()


def own_product(db, owner, product_id):
    if not 0 < product_id <= 2**31 - 1:
        raise HTTPException(400, 'Choose a valid product.')
    try:
        return square_store.own_product(db, owner, product_id, lock=True)
    except HTTPException:
        raise HTTPException(404, 'Choose a product that belongs to this organization.') from None


def state(db, owner):
    return db.execute(select(sync).where(scope(sync, owner))).mappings().one_or_none()


def reset(db, owner):
    db.execute(delete(sync).where(scope(sync, owner)))
    db.execute(delete(lines).where(scope(lines, owner), lines.c.order_id.is_(None)))


def forget_tenant(db, owner):
    db.execute(delete(SystemConfig).where(SystemConfig.key == key(owner)))
    db.execute(delete(sync).where(scope(sync, owner)))
    db.execute(delete(lines).where(scope(lines, owner)))
    client.forget_token(owner)


def forget_product(db, product):
    owner = product.org_id or 0
    doc, previous = load(db, owner, for_update=True)
    if doc and product.id in doc['mappings'].values():
        doc['mappings'] = {k: v for k, v in doc['mappings'].items() if v != product.id}
        save(db, owner, doc, previous)
