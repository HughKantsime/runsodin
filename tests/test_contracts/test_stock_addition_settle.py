"""An administrator can close one uncertain addition without writing to Square."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from core.models import AuditLog
from modules.orders import square_delivery_client as wire, square_store as store, stock_recovery as recovery
from modules.orders import stock_settlement as settlement
from tests.test_contracts.test_batch_acceptance import batch
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_square_delivery import history, http, prepared
from tests.test_contracts.test_square_readonly_workflow import shop
from tests.test_contracts.test_square_stock_release import baseline

STATEMENT = {'outcome': 'applied', 'note': 'Checked the item history.', 'attested': True}


@pytest.fixture(autouse=True)
def no_writer(monkeypatch):
    monkeypatch.setattr(wire, 'SquareWriter', lambda *_: pytest.fail('A settlement constructed a writer'))


def unknown(batch):
    row = prepared(batch)
    batch[3].execute(update(recovery.batches.additions).where(
        recovery.batches.additions.c.id == row['id']).values(state='unknown', attempts=1))
    batch[3].commit()
    return row


def post(batch, row, body=STATEMENT):
    return batch[0].post(f"/products/batches/additions/{row['id']}/settle", json=body)


def audits(db):
    return db.execute(select(AuditLog.details).where(AuditLog.action == settlement.ACTION)).scalars().all()


@pytest.mark.parametrize('outcome', ['applied', 'not_applied'])
def test_closes_once_releases_baseline_and_retains_audit(batch, monkeypatch, outcome):
    row = unknown(batch)
    client, user, _, db = batch[:4]
    user['username'] = 'Mika'
    assert baseline(batch).status_code == 409
    _, session = http(monkeypatch, {'changes': []})
    answer = post(batch, row, {**STATEMENT, 'outcome': outcome})
    assert answer.status_code == 200, answer.text
    result = answer.json()
    state = 'settled_' + outcome
    assert result['state'] == result['readiness'] == state
    assert result['retry_allowed'] is False and result['attempts'] == 1
    if outcome == 'not_applied':
        assert result['items'] == [{'product': 'Own part', 'quantity': 4, 'location': 'Shop', 'location_id': 'L1'}]
    assert session.request.call_count == 1 and session.request.call_args.args[1].endswith('/batch-retrieve')
    assert audits(db) == [{'addition_id': row['id'], 'receipt_id': row['receipt_id'], 'owner': 1,
                           'outcome': outcome, 'attested_by': user['id'], 'note': STATEMENT['note'],
                           'last_check': 'manual_review', 'seconds_since_reservation': None,
                           'settled_by': 'Mika', 'settled_at': result['settled_at']}]
    assert recovery.operation(db, 1, row['id'])['request_body'] == row['request_body']
    page = client.get('/products/production/history', params={'state': 'settled'}).json()
    assert page['additions'] == [{'id': row['id'], 'receipt_id': row['receipt_id'], 'state': state,
                                 'attempts': 1, 'settled_by': 'Mika', 'settled_at': result['settled_at']}]
    assert client.get('/products/production/history?state=unknown').json()['receipts'] == []
    monkeypatch.setattr(wire, 'SquareInventoryProbe', lambda *_: pytest.fail('Unexpected Square read'))
    assert post(batch, row).status_code == 409
    monkeypatch.setattr(wire, 'LIVE_WRITES_ENABLED', True)
    assert client.post(f"/products/batches/additions/{row['id']}/send").status_code == 409
    checked = client.post(f"/products/production/additions/{row['id']}/check").json()
    assert checked['readiness'] == state and checked['settled_by'] == 'Mika'
    assert baseline(batch).status_code == 200


@pytest.mark.parametrize('state', ['prepared', 'confirmed', 'withdrawn_baseline'])
def test_refuses_other_states(batch, state):
    row = prepared(batch)
    batch[3].execute(update(recovery.batches.additions).values(state=state))
    batch[3].commit()
    response = post(batch, row)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Only an addition with an unknown outcome can be settled.'


@pytest.mark.parametrize('patch', [{'note': None}, {'note': '  '}, {'note': 'x\x00y'}, {'note': 'x'*501}, {'outcome': 'unknown'},
                                   {'attested': False}, {'attested': 1}, {'attested': 'true'}])
def test_requires_valid_statement(shop, patch):
    assert post(shop, {'id': 'missing'}, {**STATEMENT, **patch}).status_code == 422
    assert post(shop, {'id': 'missing'}, {'outcome': 'applied', 'attested': True}).status_code == 422


@pytest.mark.parametrize('minutes', [7, 15])
def test_wait_uses_reservation_time(batch, monkeypatch, minutes):
    row = unknown(batch)
    db = batch[3]
    db.add(AuditLog(timestamp=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(minutes=minutes),
                    action='production.stock_send_reserved', details={'addition_id': row['id']}))
    db.commit()
    _, session = http(monkeypatch, {'changes': []})
    response = post(batch, row)
    if minutes < 15:
        assert response.status_code == 409 and '8 more minutes' in response.json()['detail']
        assert not session.request.called and not audits(db)
    else:
        assert response.status_code == 200
        assert 900 <= audits(db)[0]['seconds_since_reservation'] < 960


def test_history_match_wins_without_statement(batch, monkeypatch):
    row = unknown(batch)
    http(monkeypatch, history(row['request_body']))
    response = post(batch, row)
    assert response.status_code == 409 and response.json()['detail'] == 'Square now confirms this addition. Nothing to settle.'
    assert recovery.operation(batch[3], 1, row['id'])['state'] == 'confirmed' and not audits(batch[3])


@pytest.mark.parametrize('reason', ['disconnected', 'account', 'environment', 'mapping', 'read_failure', 'itar', 'malformed', 'missing_list', 'repeated_cursor'])
def test_blocked_check_keeps_unknown(batch, monkeypatch, reason):
    row = unknown(batch)
    db = batch[3]
    http(monkeypatch, status=502)
    if reason == 'disconnected':
        monkeypatch.setattr(store, 'load', lambda *_: (None, None))
    elif reason == 'itar':
        monkeypatch.setattr('core.itar.is_itar_mode', lambda: True)
    elif reason == 'missing_list':
        http(monkeypatch, {})
    elif reason == 'malformed':
        http(monkeypatch, {'changes': 'unreadable'})
    elif reason == 'repeated_cursor':
        http(monkeypatch, {'changes': [], 'cursor': 'same'})
    elif reason != 'read_failure':
        doc, previous = store.load(db, 1)
        if reason == 'mapping':
            doc['mappings'].clear()
        elif reason == 'environment':
            doc['environment'] = 'production'
        else:
            doc['merchant_id'] = 'other'
        store.save(db, 1, doc, previous)
        db.commit()
    checked = batch[0].post(f"/products/production/additions/{row['id']}/check")
    assert checked.status_code == 200 and checked.json()['readiness'] == 'blocked'
    response = post(batch, row)
    assert response.status_code == 409
    assert 'Reconnect the Square account or fix the mapping, then check again.' in response.json()['detail']
    assert recovery.operation(db, 1, row['id'])['state'] == 'unknown' and not audits(db)


@pytest.mark.parametrize('winner', ['check', 'settle'])
def test_check_and_settle_race(batch, monkeypatch, winner):
    row = unknown(batch)
    user, db = batch[1], batch[3]
    engine = db.get_bind()
    reading, finished = Event(), Event()
    statement = settlement.Settlement(**STATEMENT)
    from threading import local
    caller = local()

    def exchange(_env, _token, path, raw):
        assert path.endswith('/batch-retrieve')
        if caller.action != winner:
            reading.set()
            assert finished.wait(10)
        return history(row['request_body']) if caller.action == 'check' else {'changes': []}

    monkeypatch.setattr(wire, 'exchange', exchange)

    def run(action):
        caller.action = action
        with Session(engine) as session:
            try:
                if action == 'check':
                    return recovery.check(session, user, row['id'])['state']
                return settlement.settle(session, user, row['id'], statement)['state']
            except HTTPException as exc:
                assert exc.detail == 'Addition changed while checking. Reload before continuing.'
                return exc.status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        loser = pool.submit(run, 'settle' if winner == 'check' else 'check')
        assert reading.wait(10)
        try:
            final = run(winner)
        finally:
            finished.set()
        assert loser.result(timeout=10) == 409
    assert final == ('confirmed' if winner == 'check' else 'settled_applied')
    assert recovery.operation(db, 1, row['id'])['state'] == final
    assert len(audits(db)) == int(winner == 'settle')


def test_audit_failure_keeps_addition_unknown(batch, monkeypatch):
    row = unknown(batch)
    http(monkeypatch, {'changes': []})
    def unavailable(*_):
        raise RuntimeError('audit unavailable')
    monkeypatch.setattr(settlement, 'log_audit', unavailable)
    with pytest.raises(RuntimeError, match='audit unavailable'):
        post(batch, row)
    assert recovery.operation(batch[3], 1, row['id'])['state'] == 'unknown'
    assert audits(batch[3]) == []


def test_settled_filter_includes_finished_assemblies(batch, monkeypatch):
    from tests.test_contracts.test_finishing_workflow import bom, component, finish_body
    preview = bom(batch)
    receipt = component(batch).json()
    client = batch[0]
    assembly = client.post('/products/production/finishing', json=finish_body(batch, receipt, preview))
    assert assembly.status_code == 200
    db = batch[3]
    db.execute(update(recovery.batches.additions).values(state='unknown', attempts=1))
    db.commit()
    row = db.execute(select(recovery.batches.additions)).mappings().one()
    http(monkeypatch, {'changes': []})
    assert post(batch, row).status_code == 200
    page = client.get('/products/production/history?state=settled').json()
    assert [r['id'] for r in page['receipts']] == [assembly.json()['id']]
    assert page['additions'][0]['state'] == 'settled_applied'
