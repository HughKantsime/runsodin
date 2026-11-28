"""Exercise both real connector and addition locks on owned PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.schema import bootstrap_database
from modules.orders import square_delivery_client as wire, stock_recovery as recovery
from modules.orders.stock_settlement import settle, Settlement
from tests.test_contracts.test_batch_acceptance import batch
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_post027_migration_039 import pg_engine
from tests.test_contracts.test_square_readonly_workflow import shop
from tests.test_contracts.test_stock_addition_settle import STATEMENT, unknown, audits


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
