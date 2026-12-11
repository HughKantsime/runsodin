"""Upgrade from 088 without rewriting legacy evidence or weakening print identity."""
from importlib import import_module

import pytest
from sqlalchemy import text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.089_print_attempt_evidence")


def restore_088_schema(c):
    c.exec_driver_sql("DROP TABLE print_attempt_evidence")
    c.exec_driver_sql("ALTER TABLE print_jobs DROP COLUMN legacy_tray_id_cutoff")
    c.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {'id': migration.MIGRATION_ID})


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_089_upgrade_replay_and_marker_uniqueness(native_engine):
    fresh = bootstrap_database(native_engine)
    assert migration.MIGRATION_ID in fresh['applied']
    with native_engine.begin() as c:
        restore_088_schema(c)
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'Fixture')")
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(1,1,CURRENT_TIMESTAMP),(3,1,CURRENT_TIMESTAMP)")
        c.exec_driver_sql("INSERT INTO system_config(key,value) VALUES('quota_attempt:filament:print:1:observed_trays','[3]')")
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    with native_engine.begin() as c:
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(2,1,CURRENT_TIMESTAMP)")
        assert c.scalar(text("SELECT count(*) FROM print_attempt_evidence")) == 0
        assert c.scalar(text("SELECT count(*) FROM system_config WHERE key='quota_attempt:filament:print:1:observed_trays'")) == 1
        insert = text("INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,slot,payload) "
                      "VALUES(1,:nonce,'link',NULL,:value) ON CONFLICT DO NOTHING")
        for nonce, value in [('a', '1'), ('a', '2'), ('b', '3')]:
            c.execute(insert, dict(nonce=nonce*32, value=value))
        assert [int(value) for value in c.execute(text(
            "SELECT payload FROM print_attempt_evidence ORDER BY id")).scalars()] == [1, 3]
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as c:
        assert c.exec_driver_sql("SELECT id,legacy_tray_id_cutoff FROM print_jobs ORDER BY id").all() == [
            (1, 3), (2, None), (3, 3)]
        c.exec_driver_sql("DROP INDEX uq_attempt_evidence_marker")
        with pytest.raises(MigrationError, match='uniqueness'):
            migration.validate(c)
