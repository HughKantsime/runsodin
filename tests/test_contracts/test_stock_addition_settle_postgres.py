"""Exercise both real connector and addition locks on owned PostgreSQL."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from core.models import AuditLog
from core.schema import bootstrap_database
from modules.orders import square_delivery_client as wire, stock_delivery, stock_recovery as recovery
from modules.orders.stock_settlement import settle, Settlement
from tests.test_contracts.test_batch_acceptance import batch
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_post027_migration_033_postgres import owned_postgres_engine
from tests.test_contracts.test_square_delivery import prepared
from tests.test_contracts.test_square_readonly_workflow import shop
from tests.test_contracts.test_stock_addition_settle import STATEMENT, unknown, audits


@pytest.fixture
def pg_engine():
    # These tests commit across independent connections. Each case needs its own database.
    yield from owned_postgres_engine()


def test_missing_postgres_driver_fails_fixture_setup(request, monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)
    with pytest.raises(ModuleNotFoundError, match="psycopg"):
        try:
            request.getfixturevalue("pg_engine")
        except pytest.skip.Exception:
            pytest.fail("A missing required PostgreSQL driver skipped the settlement test")


@pytest.mark.postgresql
def test_simultaneous_statements_under_connector_fence(pg_engine, batch, monkeypatch):
    row = unknown(batch)
    source = batch[3]
    bootstrap_database(pg_engine)
    # Copy only the synthetic receipt and saved destination. Owner zero exercises
    # the connector fence without the organization row lock.
    with Session(pg_engine) as db:
        db.execute(text("INSERT INTO products(id,name) VALUES(101,'Own part')"))
        receipt = dict(source.execute(select(recovery.batches.receipts)).mappings().one())
        db.execute(recovery.batches.receipts.insert().values(**{**receipt, 'owner': 0}))
        db.execute(recovery.batches.additions.insert().values(**{**row, 'owner': 0, 'state': 'unknown', 'attempts': 1}))
        doc, _ = recovery.store.load(source, 1)
        recovery.store.save(db, 0, {**doc, 'tenant': 0}, None)
        db.commit()

    ready = Barrier(2)
    def history_only(_env, _token, path, raw):
        assert path.endswith('/batch-retrieve')
        ready.wait(timeout=10)
        return {'changes': []}
    monkeypatch.setattr(wire, 'exchange', history_only)

    def run(outcome):
        with Session(pg_engine) as db:
            try:
                return settle(db, {**batch[1], 'group_id': None}, row['id'],
                              Settlement(**{**STATEMENT, 'outcome': outcome}))['state']
            except HTTPException as exc:
                assert exc.detail == 'Addition changed while checking. Reload before continuing.'
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ['applied', 'not_applied']))
    with Session(pg_engine) as db:
        record, = audits(db)
        final = recovery.operation(db, 0, row['id'])['state']
        assert results.count(final) == results.count(409) == 1
        assert final == 'settled_' + record['outcome']


@pytest.mark.postgresql
@pytest.mark.parametrize('path', ['execute_prepared', 'deliver'])
def test_late_delivery_reply_after_settlement_on_postgres(pg_engine, batch, monkeypatch, path):
    row = prepared(batch)
    source = batch[3]
    bootstrap_database(pg_engine)
    with Session(pg_engine) as db:
        db.execute(text("INSERT INTO products(id,name) VALUES(101,'Own part')"))
        receipt = dict(source.execute(select(recovery.batches.receipts)).mappings().one())
        db.execute(recovery.batches.receipts.insert().values(**{**receipt, 'owner': 0}))
        db.execute(recovery.batches.additions.insert().values(**{**row, 'owner': 0, 'state': 'prepared', 'attempts': 0}))
        doc, _ = recovery.store.load(source, 1)
        recovery.store.save(db, 0, {**doc, 'tenant': 0, 'stock_writes_enabled': True}, None)
        db.commit()

    user = {**batch[1], 'group_id': None}
    settled_audits = []

    def retrieve_only(_env, _token, req_path, _raw):
        assert req_path.endswith('/batch-retrieve')
        return {'changes': []}

    monkeypatch.setattr(wire, 'exchange', retrieve_only)

    def settle_in_flight():
        with Session(pg_engine) as other:
            if path == 'execute_prepared':
                other.execute(update(AuditLog).where(AuditLog.action == 'production.stock_send_reserved')
                              .values(timestamp=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=16)))
                other.commit()
            res = settle(other, user, row['id'], Settlement(**{**STATEMENT, 'outcome': 'not_applied'}))
            assert res['state'] == 'settled_not_applied'
            settled_audits.extend(audits(other))

    with Session(pg_engine) as db:
        if path == 'execute_prepared':
            monkeypatch.setattr(wire, 'LIVE_WRITES_ENABLED', True)
            constructed = []

            class LateAckWriter:
                def __init__(self, _env, _token):
                    constructed.append(True)

                def send(self, _raw, *, tenant_enabled):
                    assert tenant_enabled is True
                    settle_in_flight()
                    return True

            monkeypatch.setattr(wire, 'SquareWriter', LateAckWriter)
            answer = recovery.execute_prepared(db, user, row['id'])
            assert len(constructed) == 1
            assert answer['state'] == answer['readiness'] == 'settled_not_applied'
            assert answer['attempts'] == 1 and answer['settled_by']
        else:
            def late_transport(_destination, _body):
                settle_in_flight()
                return True

            answer = stock_delivery.deliver(db, 0, row['id'], transport=late_transport,
                                            expected_destination=json.loads(row['destination']))
            assert answer == {'state': 'settled_not_applied', 'attempts': 1}

    with Session(pg_engine) as db:
        assert len(settled_audits) == 1
        assert recovery.operation(db, 0, row['id'])['state'] == 'settled_not_applied'
        assert audits(db) == settled_audits
