"""Orders and sync receipts through the registered routers and fake Shopify."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from modules.orders import shopify_client as client, shopify_import as importer, shopify_store as store
from tests.support.shopify_fake import ACCESS, CONNECTION, SENTINEL, VARIANT, ShopifyFake, order
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_economic_creator_wiring import creators
from tests.test_contracts.test_square_readonly_workflow import shop, connect as connect_square

BASE = '/store-orders/shopify'


@pytest.fixture
def fake(monkeypatch):
    from core.rate_limit import limiter
    limiter.reset()
    yield ShopifyFake(monkeypatch)
    limiter.reset()


@pytest.fixture
def api(shop, fake, monkeypatch):
    import license_manager
    from core.registry import registry
    from modules.orders.production import OrderFulfillmentService
    from modules.orders.routes import router
    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    http, user, _, db, app, _ = shop
    license = SimpleNamespace(tier='community', has_feature=lambda feature: True)
    monkeypatch.setattr(license_manager, 'get_license', lambda: license)
    monkeypatch.setattr(importer, 'get_license', lambda: license)
    app.include_router(router)
    db.execute(text("UPDATE products SET price=12.5 WHERE id=101"))
    db.commit()

    def check(response):
        for private in (ACCESS, CONNECTION['client_id'], CONNECTION['client_secret'], SENTINEL):
            assert private not in response.text
        return response
    original = http.request
    monkeypatch.setattr(http, 'request', lambda *a, **kw: check(original(*a, **kw)))
    return SimpleNamespace(http=http, user=user, db=db, license=license,
                           factory=sessionmaker(db.get_bind()))


def connect(http, **kwargs):
    r = http.put(BASE + '/connection', json={**CONNECTION, **kwargs})
    assert r.status_code == 200, r.text
    return r.json()


def choose(http, variant, product, **kw):
    revision = http.get(BASE + '/status', **kw).json()['revision']
    r = http.put(BASE + '/mapping', json=dict(revision=revision, variant_id=VARIANT + str(variant),
                                             product_id=product), **kw)
    assert r.status_code == 200, r.text
    return r.json()


def run(http, **kw):
    r = http.post(BASE + '/import', **kw)
    assert r.status_code == 200, r.text
    return r.json()


def test_privacy_paging_identity_and_no_regression(api, fake, caplog):
    http, db = api.http, api.db
    assert not http.get(BASE + '/status').json()['connected']
    assert http.post(BASE + '/import').status_code == 409
    assert not fake.requests
    square, _ = connect_square(http)
    db.execute(text("INSERT INTO orders(order_number,platform,org_id) VALUES('earlier','direct',1)"))
    db.commit()
    old = db.execute(text("SELECT * FROM orders WHERE order_number='earlier'")).one()
    db.rollback()
    assert connect(http)['poll_minutes'] == 15
    fake.pages = [[order(1, (1, 2)), order(2, (2,))], [order(3, (1, 1))]]
    assert run(http) == dict(imported=0, order_ids=[], new_lines=5)
    assert len(http.get(BASE + '/lines').json()['lines']) == 5
    choose(http, 1, 101)
    assert run(http)['imported'] == 1
    choose(http, 2, 'ignored')
    assert run(http)['imported'] == 1
    assert run(http)['imported'] == 0
    assert not http.get(BASE + '/lines').json()['lines']
    assert http.get('/products/square').json() == square
    assert db.execute(text("SELECT * FROM orders WHERE order_number='earlier'")).one() == old
    rows = db.execute(text("SELECT * FROM orders WHERE platform='shopify'")).all()
    assert {r.order_number for r in rows} == {'#1', '#3'}
    for row in rows:
        assert row.status == 'pending' and row.org_id == 1 and row.notes == 'Shipping: Ground'
        assert row.economic_uid and not row.customer_name and not row.customer_email
        assert str(row.order_date).startswith('2026-11-20 12:00')
    assert db.execute(text("SELECT quantity,unit_price,product_id FROM order_items WHERE economic_uid IS NOT NULL "
                           "ORDER BY quantity")).all() == [(2,12.5,101), (2,12.5,101), (3,12.5,101)]
    assert not db.scalar(text("SELECT count(*) FROM jobs WHERE order_item_id IS NOT NULL"))
    assert db.scalar(text("SELECT count(*) FROM store_order_lines WHERE state='ignored'")) == 2
    assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='shopify.orders_imported'")) == 4
    assert db.scalar(text("SELECT value FROM system_config WHERE key='shopify_orders:1'")).startswith('"gAAAA')
    assert ACCESS not in str(store.load(db, 1)[0])
    dump = '\n'.join(db.connection().connection.driver_connection.iterdump())
    for private in (ACCESS, SENTINEL, CONNECTION['client_id'], CONNECTION['client_secret']):
        assert private not in dump and private not in caplog.text
    assert len(fake.requests) == 9
    for forbidden in ('mutation', 'customer', 'address', 'email', 'phone', 'note', 'price', 'properties'):
        assert forbidden not in client.QUERY.lower()
    assert http.delete('/orders/' + str(rows[0].id)).status_code == 204
    fake.pages[0][0]['lineItems']['nodes'][0]['quantity'] = 17
    assert run(http)['imported'] == 0
    assert db.scalar(text("SELECT count(*) FROM orders WHERE platform='shopify'")) == 1


def test_connection_errors_and_itar(api, fake, monkeypatch, caplog):
    http = api.http
    for domain in ('shop.example.com', 'Shop.myshopify.com', 'bad.myshopify.com/', '-s.myshopify.com', 's.myshopify.com\n'):
        assert http.put(BASE + '/connection', json={**CONNECTION, 'shop': domain}).status_code == 400
    for invalid in ({'extra': SENTINEL}, {'client_id': [SENTINEL]}, {'poll_minutes': 4}, {'poll_minutes': 1441}):
        assert http.put(BASE + '/connection', json={**CONNECTION, **invalid}).status_code == 422
    with monkeypatch.context() as patch:
        patch.setenv('ODIN_ITAR_MODE', '1')
        patch.setattr('core.webhook_utils._real_getaddrinfo', lambda *a, **kw: pytest.fail('DNS under ITAR'))
        assert http.put(BASE + '/connection', json=CONNECTION).status_code == 409
    with monkeypatch.context() as patch:
        patch.delenv('ENCRYPTION_KEY')
        assert http.put(BASE + '/connection', json=CONNECTION).status_code == 503
    assert not fake.requests
    for status, code in [(401, 'bad_credentials'), (403, 'missing_scope'), (404, 'shop_not_found'), (500, 'shopify_error')]:
        fake.failures[len(fake.requests)+1] = status
        r = http.put(BASE + '/connection', json=CONNECTION)
        assert r.json()['detail']['code'] == code
    fake.grant['scope'] = 'read_all_orders,read_products'
    assert http.put(BASE + '/connection', json=CONNECTION).json()['detail']['code'] == 'missing_scope'
    for key in ('access_token', 'expires_in'):
        value = fake.grant.pop(key)
        assert http.put(BASE + '/connection', json=CONNECTION).json()['detail']['code'] == 'unexpected_response'
        fake.grant[key] = value
    assert not http.get(BASE + '/status').json()['connected']
    assert SENTINEL not in caplog.text


def test_late_bad_page_never_stages_or_closes_and_errors_are_safe(api, fake):
    http, db = api.http, api.db
    connect(http)
    run(http)
    fake.pages = [[order(2)], [order(3)]]
    line = fake.pages[1][0]['lineItems']
    line['nodes'][0]['quantity'] = True
    for case, code in [('malformed', 'unexpected_response'), ('large', 'order_too_large'),
                       ('link', 'unexpected_response'), ('denied', 'missing_scope'), ('other', 'unexpected_response')]:
        line['pageInfo']['hasNextPage'] = case == 'large'
        fake.headers = {'Link': '<https://elsewhere.invalid/>; rel="next"'} if case == 'link' else {}
        if case in ('denied', 'other'):
            fake.errors = [{'message': SENTINEL, 'extensions': {'code': 'ACCESS_DENIED' if case == 'denied' else 'OTHER'}}]
        assert http.post(BASE + '/import').json()['detail']['code'] == code
    assert db.execute(text("SELECT order_name,state FROM store_order_lines")).all() == [('#1', 'waiting')]
    assert store.state(db, 1)['failures'] == 5


@pytest.mark.parametrize('throttle,delay,expected', [(False, '4001', 3600), (True, '5', 60)])
def test_throttle_defers_poll_and_manual(api, fake, throttle, delay, expected):
    connect(api.http)
    if throttle:
        fake.errors = [{'extensions': {'code': 'THROTTLED'}}]
    else:
        fake.failures[2] = 429
    fake.headers = {'Retry-After': delay}
    for _ in range(2):
        assert api.http.post(BASE + '/import').status_code == 429
    state = store.state(api.db, 1)
    assert state.last_error_code == 'rate_limited'
    assert state.next_attempt_at - state.last_attempt_at == timedelta(seconds=expected)
    importer.poll(api.factory)
    assert len(fake.requests) == 2


def test_only_one_refresh_on_401_and_early_expiry(fake):
    doc = dict(CONNECTION, tenant=1)
    fake.grant['expires_in'] = 599
    asyncio.run(client.token(doc))
    fake.grant['expires_in'] = 86400
    asyncio.run(client.fetch_orders(doc))
    assert [r.url.path for r in fake.requests] == [client.TOKEN_PATH, client.TOKEN_PATH, client.GRAPHQL]
    fake.requests.clear()
    fake.failures = {1: 401, 3: 401}
    with pytest.raises(client.ShopifyError, match='bad_credentials'):
        asyncio.run(client.fetch_orders(doc))
    assert [r.url.path for r in fake.requests] == [client.GRAPHQL, client.TOKEN_PATH, client.GRAPHQL]


def test_paging_limit(fake):
    fake.pages = [[order(i)] for i in range(41)]
    with pytest.raises(client.ShopifyError, match='too_many_orders'):
        asyncio.run(client.fetch_orders(dict(CONNECTION, tenant=1)))
    assert len(fake.requests) == 41


def test_poll_gates_and_closed_lines(api, fake, monkeypatch):
    http, db = api.http, api.db
    monkeypatch.setattr(importer, 'LOCK', importer.Path(db.get_bind().url.database).with_suffix('.lock'))
    old = connect(http, enabled=False)
    importer.poll(api.factory)
    assert len(fake.requests) == 1
    connect(http, expected_revision=old['revision'])
    choose(http, 1, 101)
    fake.pages = [[order(), order(2, (None,))]]
    for name, value in [('ODIN_ITAR_MODE', '1'), ('ENCRYPTION_KEY', '')]:
        with monkeypatch.context() as patch:
            patch.setenv(name, value)
            importer.poll(api.factory)
    api.license.has_feature = lambda key: False
    importer.poll(api.factory)
    assert len(fake.requests) == 2
    api.license.has_feature = lambda key: key == 'orders'
    importer.poll(api.factory)
    importer.poll(api.factory)
    assert len(fake.requests) == 3
    assert db.scalar(text("SELECT count(*) FROM orders")) == 1
    assert 'poll' in str(db.scalar(text("SELECT details FROM audit_logs WHERE action='shopify.orders_imported'")))
    fake.pages = [[]]
    run(http)
    assert db.execute(text("SELECT state FROM store_order_lines ORDER BY id")).scalars().all() == ['imported', 'closed_in_store']


def test_tenants_revisions_permissions_and_lapsed_license(api, fake):
    http, user = api.http, api.user
    first = connect(http)
    run(http)
    assert http.put(BASE + '/mapping', json=dict(revision=first['revision'], variant_id=VARIANT+'1',
                                               product_id=102)).status_code == 404
    status = choose(http, 1, 101)
    assert http.delete(BASE + '/connection', params={'revision': first['revision']}).status_code == 409
    user.update(id=5, group_id=2)
    assert not http.get(BASE + '/status').json()['connected']
    connect(http)
    assert not http.get(BASE + '/lines').json()['lines']
    choose(http, 1, 102)
    assert run(http)['imported'] == 1
    user.update(id=3, group_id=1, role='viewer')
    assert http.get(BASE + '/status').json()['mappings'] == {VARIANT+'1': 101}
    assert http.post(BASE + '/import').status_code == 403
    assert http.put(BASE + '/connection', json=CONNECTION).status_code == 403
    user.update(role='admin', _auth_kind='user_api_token', _token_scopes=['read', 'write'])
    assert http.put(BASE + '/connection', json=CONNECTION).status_code == 403
    assert http.post(BASE + '/import').status_code == 403
    user.update(_auth_kind='jwt', _token_scopes=[])
    api.license.has_feature = lambda feature: False
    assert http.get(BASE + '/status').status_code == 200
    assert http.get(BASE + '/lines').status_code == 200
    assert http.post(BASE + '/import').status_code == 403
    assert http.put(BASE + '/connection', json=CONNECTION).status_code == 403
    assert http.delete(BASE + '/connection', params={'revision': status['revision']}).status_code == 200
    assert len(fake.requests) == 4


def test_owner_zero_requires_attested_import(creators, review_db, fake, monkeypatch):
    from cryptography.fernet import Fernet
    from modules.orders.routes.shopify import router
    monkeypatch.setenv('ENCRYPTION_KEY', Fernet.generate_key().decode())
    http, auth, _, _ = creators
    http.app.include_router(router)
    review_db.execute(text("INSERT INTO products(id,name) VALUES(103,'Shared')"))
    review_db.commit()
    headers = auth('platform')
    assert http.put(BASE + '/connection', json=CONNECTION, headers=headers).status_code == 200
    choose(http, 1, 103, headers=headers)
    assert importer.run_import(review_db, 0)['imported'] == 0
    assert review_db.scalar(select(store.lines.c.state)) == 'waiting'
    assert run(http, headers=headers)['imported'] == 1
    assert review_db.scalar(text("SELECT count(*) FROM cost_global_order_origins")) == 1
    assert review_db.scalar(text("SELECT economic_uid FROM order_items"))


def test_rollback_on_failed_audit_and_cleanup(api, fake):
    http, db = api.http, api.db
    connect(http)
    status = choose(http, 1, 101)
    db.execute(text("CREATE TRIGGER refuse_audit BEFORE INSERT ON audit_logs "
                    "BEGIN SELECT RAISE(ABORT, 'fixture'); END"))
    db.commit()
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        importer.run_import(db, 1)
    db.rollback()
    for table in ('store_order_lines', 'orders', 'order_items', 'store_sync_state'):
        assert db.scalar(text('SELECT count(*) FROM ' + table)) == 0
    db.execute(text('DROP TRIGGER refuse_audit'))
    db.commit()
    params = {'revision': status['revision'], 'variant_id': VARIANT + '1'}
    assert http.delete(BASE + '/mapping', params=params).json()['mappings'] == {}
    run(http)
    choose(http, 1, 101)
    assert http.delete('/products/101').status_code == 204
    assert not http.get(BASE + '/status').json()['mappings']
    from modules.orders import services
    services.lock_tenant_for_deletion(db, 1)
    services.forget_tenant(db, 1)
    db.commit()
    assert not http.get(BASE + '/status').json()['connected']
    assert store.state(db, 1) is None
    assert not db.scalar(select(store.lines.c.id))


def concurrent_imports(api, fake, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    connect(api.http)
    choose(api.http, 1, 101)
    original = client.fetch_orders
    barrier = Barrier(2)

    async def simultaneous(doc):
        data = await original(doc)
        barrier.wait(timeout=10)
        return data

    def attempt():
        with api.factory() as db:
            return importer.run_import(db, 1)['imported']

    with monkeypatch.context() as patch:
        patch.setattr(client, 'fetch_orders', simultaneous)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(attempt) for _ in range(2)]
            assert sorted(r.result(timeout=30) for r in results) == [0, 1]
    assert run(api.http)['imported'] == 0
    for table in ('store_order_lines', 'orders', 'order_items'):
        assert api.db.scalar(text('SELECT count(*) FROM ' + table)) == 1


def test_simultaneous_imports(api, fake, monkeypatch):
    concurrent_imports(api, fake, monkeypatch)


def test_reconfiguration_during_fetch_refuses_stale_snapshot(api, fake, monkeypatch):
    from fastapi import HTTPException
    connect(api.http)
    choose(api.http, 1, 101)
    original = client.fetch_orders

    async def change_choice(doc):
        snapshot = await original(doc)
        choose(api.http, 1, 'ignored')
        return snapshot

    monkeypatch.setattr(client, 'fetch_orders', change_choice)
    with pytest.raises(HTTPException) as refusal:
        importer.run_import(api.db, 1)
    assert refusal.value.status_code == 409
    api.db.rollback()
    assert not api.db.scalar(select(store.lines.c.id))
    assert not api.db.scalar(text("SELECT count(*) FROM orders"))
    assert store.state(api.db, 1) is None


def test_only_one_renewal_even_if_expiring_grant_and_401_coincide(fake):
    doc = dict(CONNECTION, tenant=1)
    fake.grant['expires_in'] = 599
    asyncio.run(client.token(doc))
    fake.failures = {3: 401}
    with pytest.raises(client.ShopifyError, match='bad_credentials'):
        asyncio.run(client.fetch_orders(doc))
    assert [r.url.path for r in fake.requests] == [client.TOKEN_PATH, client.TOKEN_PATH, client.GRAPHQL]


def test_waiting_mapping_limit_and_wrong_key(api, fake, monkeypatch):
    from cryptography.fernet import Fernet
    connect(api.http)
    doc, previous = store.load(api.db, 1)
    doc['mappings'] = {VARIANT + str(i): 'ignored' for i in range(1000)}
    store.save(api.db, 1, doc, previous)
    api.db.commit()
    response = api.http.put(BASE + '/mapping', json={
        'revision': doc['revision'], 'variant_id': VARIANT + '1001', 'product_id': 101})
    assert response.status_code == 409
    monkeypatch.setenv('ENCRYPTION_KEY', Fernet.generate_key().decode())
    assert api.http.get(BASE + '/status').status_code == 503
    assert api.http.post(BASE + '/import').status_code == 503
    assert len(fake.requests) == 1


def test_custom_choices_apply_only_to_one_waiting_line(api, fake):
    http, db = api.http, api.db
    connect(http)
    status = choose(http, 1, 101)
    fake.pages = [[order(1, (1, None)), order(2, (None,))]]
    assert run(http)['imported'] == 0
    lines = http.get(BASE + '/lines').json()['lines']
    variant, mixed, custom = [line['line_id'] for line in lines]

    def ignore(line_id, product='ignored'):
        return http.put(BASE + '/mapping', json=dict(revision=status['revision'], line_id=line_id,
                                                     product_id=product))

    assert ignore(mixed, 101).status_code == 422
    assert ignore(variant).status_code == 404
    assert ignore('gid://shopify/LineItem/999').status_code == 404
    api.user.update(role='viewer')
    assert ignore(mixed).status_code == 403
    api.user.update(role='admin')
    status = ignore(mixed).json()
    assert status['mappings'] == {VARIANT+'1': 101, mixed: 'ignored'}
    assert run(http)['imported'] == 1
    assert [line['line_id'] for line in http.get(BASE + '/lines').json()['lines']] == [custom]
    assert ignore(mixed).status_code == 404
    status = ignore(custom).json()
    assert run(http)['imported'] == 0
    assert not http.get(BASE + '/lines').json()['lines']
    assert db.execute(text("SELECT state FROM store_order_lines ORDER BY id")).scalars().all() == [
        'imported', 'ignored', 'ignored']
    assert db.execute(text("SELECT product_id,quantity FROM order_items")).all() == [(101, 2)]
    assert custom in str(db.scalars(text("SELECT details FROM audit_logs WHERE action='shopify.variant_mapped'")).all())
    removed = http.delete(BASE + '/mapping', params={'revision': status['revision'], 'line_id': custom})
    assert removed.json()['mappings'] == {VARIANT+'1': 101, mixed: 'ignored'}


def test_custom_choice_shares_variant_limit(api, fake):
    connect(api.http)
    fake.pages = [[order(1, (None,))]]
    run(api.http)
    doc, previous = store.load(api.db, 1)
    doc['mappings'] = {VARIANT + str(i): 'ignored' for i in range(1000)}
    store.save(api.db, 1, doc, previous)
    api.db.commit()
    response = api.http.put(BASE + '/mapping', json=dict(
        revision=doc['revision'], line_id=fake.pages[0][0]['lineItems']['nodes'][0]['id'], product_id='ignored'))
    assert response.status_code == 409


def test_waiting_line_uses_current_variant_sku_and_quantity_until_import(api, fake):
    http, db = api.http, api.db
    connect(http)
    run(http)
    line = fake.pages[0][0]['lineItems']['nodes'][0]
    choose(http, 1, 101)
    line.update(variant={'id': VARIANT+'2'}, sku='NEW', quantity=6, title='Replacement')
    assert run(http)['imported'] == 0
    waiting = http.get(BASE + '/lines').json()['lines'][0]
    assert (waiting['variant_id'], waiting['sku'], waiting['quantity']) == (VARIANT+'2', 'NEW', 6)
    choose(http, 2, 104)
    line.update(quantity=7, sku='FINAL')
    assert run(http)['imported'] == 1
    line.update(quantity=9, sku='LATER', variant=None)
    assert run(http)['imported'] == 0
    assert db.execute(text('SELECT product_id,quantity FROM order_items')).one() == (104, 7)
    assert db.execute(text('SELECT variant_id,sku,quantity,title FROM store_order_lines')).one() == (
        VARIANT+'2', 'FINAL', 7, 'Replacement')


def test_bad_fulfillment_status_rejects_entire_snapshot(api, fake):
    connect(api.http)
    choose(api.http, 1, 101)
    fake.pages = [[order()], [order(2)]]
    for value in ('unfulfilled', 'READY NOW', 'OPEN\n', 'UNKNOWN_STATUS', '_'):
        fake.pages[1][0]['displayFulfillmentStatus'] = value
        response = api.http.post(BASE + '/import')
        assert response.status_code == 502
        assert response.json()['detail']['code'] == 'unexpected_response'
    for table in ('store_order_lines', 'orders', 'order_items'):
        assert not api.db.scalar(text('SELECT count(*) FROM ' + table))


def test_custom_title_is_private_even_before_legacy_cleanup(api, fake, caplog):
    http, db = api.http, api.db
    caplog.set_level('INFO')
    connect(http)
    fake.pages = [[order(1, (None, 1))]]
    fake.pages[0][0]['lineItems']['nodes'][0]['title'] = SENTINEL
    run(http)
    custom, variant = http.get(BASE + '/lines').json()['lines']
    assert custom['title'] is None and custom['quantity'] == 2 and custom['sku'] == 'SKU-None'
    assert variant['title'] == 'Part 1'
    assert db.execute(select(store.lines.c.title).order_by(store.lines.c.id)).scalars().all() == [None, 'Part 1']
    assert SENTINEL not in '\n'.join(db.connection().connection.driver_connection.iterdump())
    assert SENTINEL not in str(db.scalars(text('SELECT details FROM audit_logs')).all())
    assert SENTINEL not in caplog.text
    db.execute(text("UPDATE store_order_lines SET title='Old private title' WHERE variant_id IS NULL"))
    db.commit()
    assert 'Old private title' not in http.get(BASE + '/lines').text
    fake.pages = [[]]
    run(http)
    assert db.execute(text('SELECT title,state FROM store_order_lines WHERE variant_id IS NULL')).one() == (
        None, 'closed_in_store')


@pytest.mark.parametrize('rotated', [False, True])
def test_new_grant_never_retries_on_401(fake, monkeypatch, rotated):
    doc = dict(CONNECTION, tenant=1)
    if rotated:
        asyncio.run(client.token(doc))
        fake.requests.clear()
        monkeypatch.setitem(CONNECTION, 'client_secret', 'rotated-fixture')
        doc.update(CONNECTION)
    fake.failures = {2: 401}
    with pytest.raises(client.ShopifyError, match='bad_credentials'):
        asyncio.run(client.fetch_orders(doc))
    assert [r.url.path for r in fake.requests] == [client.TOKEN_PATH, client.GRAPHQL]


def test_idle_poll_only_updates_sync_time_manual_still_audited(api, fake, monkeypatch):
    db = api.db
    connect(api.http)
    stamp = importer.now()
    monkeypatch.setattr(importer, 'now', lambda: stamp)
    assert importer.run_import(db, 1)['new_lines'] == 1
    stamp += timedelta(minutes=16)
    assert importer.run_import(db, 1) == dict(imported=0, order_ids=[], new_lines=0)
    assert store.state(db, 1).last_success_at == stamp
    assert run(api.http)['imported'] == 0
    rows = db.scalars(text("SELECT details FROM audit_logs WHERE action='shopify.orders_imported' ORDER BY id")).all()
    assert len(rows) == 2 and 'poll' in rows[0] and 'manual' in rows[1]


def test_custom_line_still_requires_complete_reply(fake):
    fake.pages = [[order(1, (None,))]]
    del fake.pages[0][0]['lineItems']['nodes'][0]['title']
    with pytest.raises(client.ShopifyError, match='unexpected_response'):
        asyncio.run(client.fetch_orders(dict(CONNECTION, tenant=1)))
