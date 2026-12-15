from importlib import import_module

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.097_store_orders")


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_097_upgrade_replay_and_line_identity(native_engine):
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)['applied']
    with native_engine.begin() as c:
        migration.metadata.drop_all(c)
        c.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {'id': migration.MIGRATION_ID})
        c.execute(text("INSERT INTO orders(order_number) VALUES('existing')"))
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    with native_engine.begin() as c:
        assert c.scalar(text("SELECT order_number FROM orders")) == 'existing'
        assert not inspect(c).get_foreign_keys('store_order_lines')
        insert = text("INSERT INTO store_order_lines(owner,channel,external_order_id,external_line_id,"
                      "order_name,ordered_at,fulfilment_status,title,quantity,state) "
                      "VALUES(:owner,'shopify','o','l','#1',CURRENT_TIMESTAMP,'UNFULFILLED',NULL,:qty,:state)")
        c.execute(insert, dict(owner=1, qty=1, state='waiting'))
        for owner, qty, state in [(1, 1, 'waiting'), (2, 0, 'waiting'), (2, 1, 'unknown')]:
            with pytest.raises(IntegrityError), c.begin_nested():
                c.execute(insert, dict(owner=owner, qty=qty, state=state))
        c.execute(insert, dict(owner=2, qty=2, state='imported'))
        migration.apply(c)
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as c:
        assert c.scalar(text("SELECT COUNT(*) FROM store_order_lines")) == 2
        c.exec_driver_sql("ALTER TABLE store_sync_state DROP COLUMN failures")
        with pytest.raises(MigrationError):
            migration.validate(c)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_097_replay_preserves_null_custom_title_and_variant_title(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        c.execute(text("INSERT INTO store_order_lines(id,owner,channel,external_order_id,external_line_id,"
                       "order_name,ordered_at,fulfilment_status,variant_id,title,quantity,state,order_id) "
                       "VALUES(5,1,'shopify','a','b','#1',CURRENT_TIMESTAMP,'UNFULFILLED',NULL,NULL,2,'waiting',NULL),"
                       "(6,1,'shopify','c','d','#2',CURRENT_TIMESTAMP,'UNFULFILLED','v','Part',3,'imported',123)"))
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as c:
        assert c.execute(text("SELECT id,title,quantity,state,order_id FROM store_order_lines ORDER BY id")).all() == [
            (5, None, 2, 'waiting', None), (6, 'Part', 3, 'imported', 123)]
