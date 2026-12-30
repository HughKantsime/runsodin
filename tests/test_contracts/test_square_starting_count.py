"""Starting counts through the administrator session, with synthetic Square reads."""
import json
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import AuditLog, SystemConfig
from modules.orders import batch_production as batches, square_store as store
from modules.orders.square_client import ITAR_REFUSAL, SquareReader
from modules.orders import stock_recovery as recovery
from tests.test_contracts.test_batch_acceptance import batch
from tests.test_contracts.test_education_review_workflow import review_db as sqlite_db
from tests.test_contracts.test_finishing_workflow import bom, component, finish_body
from tests.test_contracts.test_square_delivery import http, prepared
from tests.test_contracts.test_square_stock_release import baseline
from tests.test_contracts.test_square_readonly_workflow import mapped, shop
from tests.test_contracts.test_square_setup_delegation import authenticate, path, payload, setup_policy
from tests.test_contracts.test_square_setup_rulings import saved
from tests.test_contracts.test_square_setup_rulings_postgres import review_db as postgres_db
from tests.test_contracts.test_square_store_concurrency import pg_url

# Capture the transport before the shop fixture replaces it with synthetic reads.
_real_read = SquareReader._read


@pytest.fixture(params=['sqlite', pytest.param('postgres', marks=pytest.mark.postgresql)])
def review_db(request):
    return request.getfixturevalue(request.param + '_db')


def check(shop, status, **fields):
    return shop[0].put(path(True), json={'revision': status['revision'], 'quantity': 7, 'check_square': True, **fields})


def audit(shop):
    with Session(shop[3].get_bind()) as db:
        return db.execute(select(AuditLog.details).where(
            AuditLog.action == 'square.stock_baseline').order_by(AuditLog.id.desc())).scalars().first()


def test_starting_count_and_replacement(shop, monkeypatch):
    status = mapped(shop)
    before = datetime.now(timezone.utc)
    original = SquareReader.count

    def count(self, variation, location):
        nonlocal before
        assert (variation, location) == ('V1', 'L1')
        result = original(self, variation, location)
        before = datetime.now(timezone.utc)
        return result

    monkeypatch.setattr(SquareReader, 'count', count)
    previous = None
    for _ in range(2):
        result = check(shop, status)
        after = datetime.now(timezone.utc)
        assert result.status_code == 200
        current = result.json()['connection']
        assert current['revision'] != status['revision']
        baseline = current['mappings'][0]['stock_baseline']
        assert set(baseline) == {'version', 'at', 'quantity', 'attested_by'}
        assert before <= datetime.fromisoformat(baseline['at']) <= after
        assert baseline['quantity'] == 7 and baseline['attested_by'] == 3
        assert baseline['version'] and (not previous or baseline['version'] != previous['version'])
        details = audit(shop)
        assert details['previous_baseline'] == previous
        assert details['checked_square'] is True and details['square_quantity'] == '7.00000'
        unchanged = saved(shop)
        assert check(shop, status).status_code == 409
        assert saved(shop) == unchanged
        previous, status = baseline, current
    for role in ('admin', 'operator', 'viewer'):
        shop[1]['role'] = role
        assert shop[0].get('/products/square').json()['mappings'][0]['stock_baseline'] == baseline


@pytest.mark.parametrize('problem,code,message', [
    ('untracked', 409, 'Square is not tracking a stock count for this variation at this location. In Square, open the item, set this variation to "Track by stock count" (not "Track by availability") for this location, then map it again.'),
    ('unknown', 409, 'Square has no stock count for this variation at this location. Nothing was changed.'),
    ('changed', 409, 'Square shows 7.00000; you stated 8. Nothing was changed.'),
    ('failure', 502, 'Square read failed. No stock was changed. Try again.'),
    ('limited', 503, 'Square rate limit reached. Wait before trying again.'),
    ('itar', 409, ITAR_REFUSAL),
])
def test_starting_count_refusals(shop, monkeypatch, problem, code, message):
    status = mapped(shop)
    before = saved(shop)
    shop[2].clear()
    if problem == 'untracked':
        monkeypatch.setattr(SquareReader, 'variation', lambda *_: {'tracked': False})
    elif problem == 'unknown':
        monkeypatch.setattr(SquareReader, 'count', lambda *_: {'state': 'unknown', 'quantity': None})
    elif problem in ('failure', 'limited'):
        _, session = http(monkeypatch, status=429 if problem == 'limited' else 500)
        monkeypatch.setattr(SquareReader, 'variation', lambda *_: {'tracked': True})
        monkeypatch.setattr(SquareReader, '_read', _real_read)
    elif problem == 'itar':
        monkeypatch.setenv('ODIN_ITAR_MODE', '1')
    result = check(shop, status, quantity=8)
    assert result.status_code == code and result.json()['detail'] == message
    assert saved(shop) == before
    if problem in ('failure', 'limited'):
        assert session.request.call_count == 1
        assert session.request.call_args.args[1].endswith('/v2/inventory/counts/batch-retrieve')
    if problem == 'itar':
        assert shop[2] == []
        assert shop[0].put(path(True), json=payload(status['revision'], True)).status_code == 200
        assert shop[2] == [] and audit(shop)['checked_square'] is False


def test_starting_count_time_and_permissions(shop):
    status = mapped(shop)
    shop[2].clear()
    assert check(shop, status, at=datetime.now(timezone.utc).isoformat()).status_code == 422
    assert check(shop, status, at=None).status_code == 422
    assert check(shop, status, check_square='true').status_code == 422
    assert shop[0].put(path(True), json={'revision': status['revision'], 'quantity': 7}).status_code == 422
    shop[1]['role'] = 'operator'
    assert check(shop, status).status_code == 403
    shop[1]['role'] = 'admin'
    shop[3].add(SystemConfig(key='rbac_permissions', value={'action_access': {'products.square_manage': []}}))
    shop[3].commit()
    assert check(shop, status).status_code == 403
    assert shop[2] == [] and audit(shop) is None


def test_starting_count_token_still_requires_its_own_time(shop):
    status = mapped(shop)
    authenticate(shop)
    fields = payload(status['revision'], True)
    assert check(shop, status, approval_note=fields['approval_note']).status_code == 422
    assert shop[0].put(path(True), json=fields).status_code == 200
    assert audit(shop)['checked_square'] is True


def test_starting_count_revision_rechecked_after_read(shop, monkeypatch):
    status = mapped(shop)
    original = SquareReader.count

    def count(self, *args):
        with Session(shop[3].get_bind()) as db:
            doc, old = store.load(db, 1)
            store.save(db, 1, doc, old)
            db.commit()
        return original(self, *args)

    monkeypatch.setattr(SquareReader, 'count', count)
    assert check(shop, status).status_code == 409
    assert audit(shop) is None


def test_starting_count_pending_additions(shop):
    status = mapped(shop)
    db = shop[3]

    def add(key, product, state):
        definition = json.dumps({'outputs': [{'product_id': product, 'accepted': 1}]})
        db.execute(batches.receipts.insert().values(id=key, owner=1, job_uid=key, claim_token=key,
            recipe_id='recipe', request_hash=key, definition=definition))
        db.execute(batches.additions.insert().values(id=key, owner=1, receipt_id=key, destination='{}',
            request_body='{}', state=state, attempts=int(state == 'unknown')))
        db.commit()

    add('other', 104, 'prepared')
    result = check(shop, status)
    assert result.status_code == 200
    status = result.json()['connection']
    before = saved(shop)
    add('first', 101, 'prepared')
    result = check(shop, status)
    assert result.status_code == 409
    assert result.json()['detail'] == 'Send the prepared stock additions for this product, or review the ones waiting for a starting-count review, before changing its starting count.'
    add('second', 101, 'unknown')
    result = check(shop, status)
    assert result.status_code == 409
    assert result.json()['detail'] == 'Reconcile unknown additions before setting this baseline'
    assert saved(shop) == before


@pytest.mark.parametrize('at', ['2020-01-01T00:00:00Z', '2030-01-01T00:00:00Z', '2099-01-01T00:00:00Z'])
def test_assembly_starting_count(batch, monkeypatch, at):
    assert baseline(batch, at).status_code == 200
    count = batch[-1]['mappings'][0]['stock_baseline']
    preview = bom(batch)
    payload = finish_body(batch, component(batch).json(), preview)
    monkeypatch.setattr(batches, 'now', lambda: '2030-01-01T00:00:00Z')
    result = batch[0].post('/products/production/finishing', json=payload)
    assert result.status_code == 200
    output, = result.json()['outputs']
    row = batch[3].execute(select(batches.additions)).mappings().one()
    if at < result.json()['occurred_at']:
        assert output['baseline_version'] == count['version']
        assert output['stock_baseline'] == count
        recovery.snapshot(batch[3], 1, row)
    else:
        assert 'baseline_version' not in output and 'stock_baseline' not in output
        with pytest.raises(HTTPException) as error:
            recovery.snapshot(batch[3], 1, row)
        assert (error.value.status_code, error.value.detail) == (409, 'baseline_review')
    assert baseline(batch, quantity=400).status_code == 200
    assert batch[0].post('/products/production/finishing', json=payload).json() == result.json()


def test_single_answer_review(batch):
    client, user, calls, db, *_ = batch
    row = prepared(batch)
    assert baseline(batch).status_code == 200
    assert recovery.check(db, user, row['id'])['message'] == 'baseline_review'
    url = f"/products/batches/additions/{row['id']}/baseline-review"
    revision = batch[-1]['revision']
    for fields in [{}, {'answer': None}, {'answer': 'counted', 'answers': None},
                   {'answer': 'counted', 'answers': {'101': 'counted'}}]:
        response = client.post(url, json={'revision': revision, **fields})
        assert response.status_code == 422
        assert response.json()['detail'] == 'Invalid Square request. Check the required fields.'
    calls.clear()
    kept = client.post(url, json={'revision': revision, 'answer': 'not_counted'})
    assert kept.status_code == 200 and kept.json()['readiness'] == 'reviewed'
    recovery.snapshot(db, 1, row)
    withdrawn = client.post(url, json={'revision': client.get('/products/square').json()['revision'], 'answer': 'counted'})
    assert withdrawn.status_code == 200 and withdrawn.json()['state'] == 'withdrawn_baseline'
    assert not calls


@pytest.mark.parametrize('with_count', [False, True])
def test_refuse_unneeded_withdrawal(batch, with_count):
    client, _, _, db, *_ = batch
    if with_count:
        assert baseline(batch, '2020-01-01T00:00:00Z').status_code == 200
    row = prepared(batch)
    url = f"/products/batches/additions/{row['id']}/baseline-review"
    revision = batch[-1]['revision']
    result = client.post(url, json={'revision': revision, 'answers': {'101': 'counted'}})
    assert result.status_code == 409
    assert result.json()['detail'] == 'This addition does not need a starting-count review.'
    assert recovery.operation(db, 1, row['id']) == row
    assert db.execute(select(AuditLog).where(AuditLog.action == 'square.baseline_review')).first() is None
    assert client.post(url, json={'revision': revision, 'answer': 'not_counted'}).status_code == 200
