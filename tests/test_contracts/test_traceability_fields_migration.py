"""Restore inventory, foreign keys and retention for migration 111."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.schema import bootstrap_database
from core.traceability_delivery import prepare_job_deletion
from modules.system import backup_service
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_post027_migration_111 import both, migration, native_engine, pg_engine, through_110


def test_backup_before_and_after_upgrade(tmp_path, monkeypatch):
    path = tmp_path / 'fields.db'
    engine = create_engine('sqlite:///' + str(path))
    try:
        through_110(engine, monkeypatch)
        backup_service.validate_database(path)
        bootstrap_database(engine)
        backup_service.validate_database(path)
        assert set(migration.DDL) == {
            'traceability_field_values', 'traceability_field_definitions', 'traceability_certificate_layouts'
        } <= set(canonical_tables())
        for name, (reference, statement, _) in migration.REFERENCE.items():
            assert statement.replace(reference, name) == migration.DDL[name]
        for table in migration.DDL:
            with engine.begin() as db:
                db.exec_driver_sql(f'CREATE INDEX unexpected ON {table}(owner_id)')
            with pytest.raises(backup_service.BackupValidationError, match='traceability fields'):
                backup_service.validate_database(path)
            with engine.begin() as db:
                db.exec_driver_sql('DROP INDEX unexpected')
        with engine.begin() as db:
            db.exec_driver_sql('DROP TABLE traceability_field_values')
        with pytest.raises(backup_service.BackupValidationError, match='traceability fields'):
            backup_service.validate_database(path)
    finally:
        engine.dispose()


@both
def test_owner_and_receipt_constraints(native_engine):
    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        c = db.connection()
        if native_engine.dialect.name == 'sqlite':
            c.exec_driver_sql('PRAGMA foreign_keys=ON')
        c.exec_driver_sql("INSERT INTO groups(id,name) VALUES(301,'Plant')")
        c.exec_driver_sql("INSERT INTO jobs(id,item_name,status) VALUES(301,'Kept','completed')")
        c.exec_driver_sql("INSERT INTO traceability_records(job_id,attempt,snapshot,snapshot_sha256,captured_at) "
                          "VALUES(301,0,'{}','digest','now')")
        c.exec_driver_sql("INSERT INTO traceability_field_definitions VALUES(301,301,'a','Lot','text',NULL,1,0,0)")
        c.exec_driver_sql("INSERT INTO traceability_certificate_layouts VALUES(301,301,'[]')")
        c.exec_driver_sql("INSERT INTO traceability_field_values VALUES(301,0,301,'a','Lot','text','AA',NULL,'now')")
        for bad in (
            "INSERT INTO traceability_certificate_layouts VALUES(0,301,'[]')",
            "INSERT INTO traceability_field_definitions VALUES(0,NULL,'b','Lot','bad',NULL,1,0,0)",
            "INSERT INTO traceability_field_values VALUES(301,1,301,'a','Lot','text','AA',NULL,'now')",
        ):
            with pytest.raises(IntegrityError), c.begin_nested():
                c.exec_driver_sql(bad)
        prepare_job_deletion(db, 301)
        c.exec_driver_sql('DELETE FROM groups WHERE id=301')
        assert not c.exec_driver_sql('SELECT * FROM traceability_field_values').first()
        assert not c.exec_driver_sql('SELECT * FROM traceability_field_definitions').first()
        assert not c.exec_driver_sql('SELECT * FROM traceability_certificate_layouts').first()
