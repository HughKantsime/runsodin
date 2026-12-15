"""Shopify Admin fixtures behind the real pinned HTTP transport, without DNS or sockets."""
from types import SimpleNamespace
import json
import socket
from urllib.parse import parse_qs

import httpx

from core import outbound_http, webhook_utils
from modules.orders import shopify_client

SHOP = 'example.myshopify.com'
CONNECTION = dict(shop=SHOP, client_id='fixture-app-id', client_secret='fixture-app-secret')
SENTINEL = 'PRIVATE-CUSTOMER-FIXTURE'
ACCESS = 'fixture-short-lived-grant'
VARIANT = 'gid://shopify/ProductVariant/'


def order(number=1, variants=(1,)):
    nodes = [dict(id=f'gid://shopify/LineItem/{number}{i}', quantity=i + 2, title=f'Part {i}',
                  sku=f'SKU-{v}', variant={'id': VARIANT + str(v)} if v else None,
                  properties=[SENTINEL], price=SENTINEL) for i, v in enumerate(variants)]
    return dict(id=f'gid://shopify/Order/{number}', name=f'#{number}', createdAt='2026-11-20T14:00:00+02:00',
                displayFulfillmentStatus='UNFULFILLED', shippingLine={'title': 'Ground'},
                lineItems={'nodes': nodes, 'pageInfo': {'hasNextPage': False}},
                customer={'name': SENTINEL}, email=SENTINEL, phone=SENTINEL, note=SENTINEL,
                shippingAddress={'address1': SENTINEL}, billingAddress=SENTINEL)


class ShopifyFake:
    def __init__(self, monkeypatch):
        self.pages = [[order()]]
        self.requests = []
        self.grant = dict(access_token=ACCESS, expires_in=86399, scope='read_orders')
        self.failures = {}
        self.headers = {}
        self.errors = None
        monkeypatch.setenv('ODIN_ITAR_MODE', '0')
        monkeypatch.setattr(shopify_client, '_tokens', {})
        monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', lambda host, port, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', port))])

        def client(**kwargs):
            assert kwargs['trust_env'] is False
            return httpx.Client(transport=httpx.MockTransport(self.handle), **kwargs)

        monkeypatch.setattr(outbound_http, 'httpx', SimpleNamespace(Client=client))

    def handle(self, request):
        self.requests.append(request)
        assert request.method == 'POST' and request.url.scheme == 'https' and request.url.host == SHOP
        assert webhook_utils._dns_pin_state.get()['ips'] == ['93.184.216.34']
        if len(self.requests) in self.failures:
            return httpx.Response(self.failures[len(self.requests)], headers=self.headers, text=SENTINEL)
        if request.url.path == '/admin/oauth/access_token':
            assert request.headers['content-type'] == 'application/x-www-form-urlencoded'
            assert parse_qs(request.content.decode()) == {
                'grant_type': ['client_credentials'], 'client_id': [CONNECTION['client_id']],
                'client_secret': [CONNECTION['client_secret']]}
            return httpx.Response(200, json=self.grant)
        assert request.url.path == '/admin/api/2026-10/graphql.json'
        assert request.headers['X-Shopify-Access-Token'] == ACCESS
        body = json.loads(request.content)
        assert body['query'] == shopify_client.QUERY and 'mutation' not in body['query'].lower()
        page = int(body['variables']['cursor'] or 0)
        info = {'hasNextPage': page + 1 < len(self.pages), 'endCursor': str(page + 1)}
        data = {'data': {'orders': {'nodes': self.pages[page], 'pageInfo': info}}}
        if self.errors is not None:
            data['errors'] = self.errors
        return httpx.Response(200, json=data, headers=self.headers)
