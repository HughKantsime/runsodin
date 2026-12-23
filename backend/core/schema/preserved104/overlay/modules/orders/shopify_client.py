"""Read-only Shopify Admin requests. Only validated order fields leave this module."""
import hashlib
import re
import time
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException

from core.itar import ItarOutboundBlocked, is_itar_mode
from core.outbound_http import pinned_async_request
from core.webhook_utils import WebhookSSRFError

DOMAIN = re.compile(r'[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com')
VERSION = '2026-10'
TOKEN_PATH = '/admin/oauth/access_token'
# OrderDisplayFulfillmentStatus, Admin GraphQL API 2026-10 (shopify.dev, checked 2026-12-14).
FULFILMENT_STATUSES = frozenset((
    'FULFILLED', 'FULFILLMENT_NOT_REQUIRED', 'IN_PROGRESS', 'ON_HOLD', 'OPEN', 'PARTIALLY_FULFILLED',
    'PENDING_FULFILLMENT', 'REQUEST_DECLINED', 'RESTOCKED', 'SCHEDULED', 'UNFULFILLED'))
GRAPHQL = f'/admin/api/{VERSION}/graphql.json'
QUERY = """
query Orders($cursor: String) {
  orders(first: 50, after: $cursor, query: "financial_status:paid fulfillment_status:unfulfilled status:open") {
    nodes {
      id name createdAt displayFulfillmentStatus shippingLine { title }
      lineItems(first: 100) {
        nodes { id quantity sku title variant { id } }
        pageInfo { hasNextPage }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""
MESSAGES = {
    'bad_credentials': 'Shopify refused the connection. Check the Client ID and Client secret.',
    'missing_scope': 'Check the app has the read_orders scope and protected customer data Level 1',
    'shop_not_found': 'Shopify could not find this store. Check the shop domain.',
    'rate_limited': 'Shopify is limiting requests. Wait until the next attempt.',
    'order_too_large': 'An order has more than 100 items. No orders were imported.',
    'too_many_orders': 'Shopify returned more than 40 pages of orders. No orders were imported.',
    'unexpected_response': 'Shopify returned incomplete or unexpected information. No orders were imported.',
    'shopify_error': 'Could not read from Shopify. Try again later.',
}


class ShopifyError(Exception):
    def __init__(self, code='unexpected_response', *, wait=None, status=None):
        super().__init__(code)
        self.code, self.wait, self.status = code, wait, status

    def response(self):
        message = MESSAGES[self.code]
        if self.status:
            message += f' (HTTP {self.status})'
        return HTTPException(429 if self.wait else 502, {'code': self.code, 'message': message})


def refuse_under_itar():
    if is_itar_mode():
        raise HTTPException(409, 'Shopify is unavailable while ITAR mode is on.')


def _limited(response):
    try:
        seconds = int(response.headers.get('Retry-After', '60'))
    except ValueError:
        seconds = 60
    return ShopifyError('rate_limited', wait=max(60, min(3600, seconds)))


async def _post(shop, path, **kwargs):
    if not DOMAIN.fullmatch(shop) or path not in (TOKEN_PATH, GRAPHQL):
        raise HTTPException(400, 'Enter your store’s myshopify.com domain.')
    refuse_under_itar()
    try:
        response = await pinned_async_request('POST', 'https://' + shop + path,
                                              public_only=True, timeout=15, **kwargs)
    except (httpx.HTTPError, ValueError, WebhookSSRFError, ItarOutboundBlocked):
        raise ShopifyError('shopify_error') from None
    status = response.status_code
    if status in (401, 403, 404):
        raise ShopifyError({401: 'bad_credentials', 403: 'missing_scope', 404: 'shop_not_found'}[status])
    if status == 429:
        raise _limited(response)
    if status != 200:
        raise ShopifyError('shopify_error', status=status)
    try:
        body = response.json()
    except (ValueError, RecursionError):
        raise ShopifyError() from None
    if not isinstance(body, dict) or 'link' in response.headers:
        raise ShopifyError()
    if 'errors' in body:
        if isinstance(body['errors'], list):
            for error in body['errors']:
                ext = error.get('extensions') if isinstance(error, dict) else None
                if isinstance(ext, dict) and ext.get('code') == 'ACCESS_DENIED':
                    raise ShopifyError('missing_scope')
                if isinstance(ext, dict) and ext.get('code') == 'THROTTLED':
                    raise _limited(response)
        raise ShopifyError()
    return body


# One entry per owner per process. A replacement connection never inherits an old grant.
_tokens = {}


def forget_token(owner):
    _tokens.pop(owner, None)


async def token(doc, *, force=False):
    owner = doc['tenant']
    fingerprint = hashlib.sha256('\0'.join(doc[k] for k in ('shop', 'client_id', 'client_secret')).encode()).digest()
    cached = _tokens.get(owner)
    now = time.monotonic()
    if not force and cached and cached[0] == fingerprint and cached[1] - now >= 600:
        return cached[2], False
    reply = await _post(doc['shop'], TOKEN_PATH, data={
        'grant_type': 'client_credentials', 'client_id': doc['client_id'], 'client_secret': doc['client_secret']})
    access, ttl = reply.get('access_token'), reply.get('expires_in')
    if (not isinstance(access, str) or not re.fullmatch(r'[!-~]+', access)
            or type(ttl) is not int or ttl <= 0 or ttl > 2**31-1):
        raise ShopifyError()
    scope = reply.get('scope')
    if not isinstance(scope, str) or 'read_orders' not in re.split(r'[,\s]+', scope):
        raise ShopifyError('missing_scope')
    _tokens[owner] = (fingerprint, now + ttl, access)
    return access, True


def _string(value, *, empty=False):
    if not isinstance(value, str) or '\0' in value or (not empty and not value.strip()):
        raise ShopifyError()
    value.encode('utf-8')
    return value


def _gid(value, kind):
    if not re.fullmatch('gid://shopify/' + kind + '/[0-9]{1,64}', _string(value)):
        raise ShopifyError()
    return value


def _order(node):
    oid = _gid(node['id'], 'Order')
    name = _string(node['name'])
    created = datetime.fromisoformat(_string(node['createdAt']))
    if created.tzinfo is None or len(name) > 100:
        raise ShopifyError()
    shipping = node['shippingLine']
    status = _string(node['displayFulfillmentStatus'])
    if status not in FULFILMENT_STATUSES:
        raise ShopifyError()
    header = dict(external_order_id=oid, order_name=name,
                  ordered_at=created.astimezone(timezone.utc).replace(tzinfo=None),
                  fulfilment_status=status,
                  shipping_method=None if shipping is None else _string(shipping['title']))
    items = node['lineItems']
    more = items['pageInfo']['hasNextPage']
    if more is True:
        raise ShopifyError('order_too_large')
    if more is not False or not isinstance(items['nodes'], list) or not 1 <= len(items['nodes']) <= 100:
        raise ShopifyError()
    rows = []
    for line in items['nodes']:
        qty, variant, sku = line['quantity'], line['variant'], line['sku']
        if type(qty) is not int or not 0 < qty <= 2**31-1:
            raise ShopifyError()
        title = _string(line['title'])
        rows.append(dict(header, external_line_id=_gid(line['id'], 'LineItem'), quantity=qty,
                         variant_id=None if variant is None else _gid(variant['id'], 'ProductVariant'),
                         sku=None if sku is None else _string(sku, empty=True),
                         title=None if variant is None else title))
    if len({r['external_line_id'] for r in rows}) != len(rows):
        raise ShopifyError()
    return oid, rows


async def fetch_orders(doc):
    cursor = None
    orders = {}
    access, refreshed = await token(doc)
    for _ in range(40):
        while True:
            try:
                body = await _post(doc['shop'], GRAPHQL, headers={'X-Shopify-Access-Token': access},
                                   json={'query': QUERY, 'variables': {'cursor': cursor}})
                break
            except ShopifyError as error:
                if error.code != 'bad_credentials':
                    raise
                forget_token(doc['tenant'])
                if refreshed:
                    raise
                access, _ = await token(doc, force=True)
                refreshed = True
        try:
            page = body['data']['orders']
            nodes, info = page['nodes'], page['pageInfo']
            if not isinstance(nodes, list) or len(nodes) > 50 or type(info['hasNextPage']) is not bool:
                raise ShopifyError()
            for node in nodes:
                oid, rows = _order(node)
                if oid in orders:
                    raise ShopifyError()
                orders[oid] = rows
            cursor = info['endCursor']
            if cursor is not None and ('://' in _string(cursor) or len(cursor) > 4096):
                raise ShopifyError()
            if not info['hasNextPage']:
                return orders
            if not cursor:
                raise ShopifyError()
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ShopifyError() from None
    raise ShopifyError('too_many_orders')
