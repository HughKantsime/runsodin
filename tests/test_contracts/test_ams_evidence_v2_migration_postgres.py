"""Native parity for migration 114 using the disposable PostgreSQL fixture."""
import pytest
from sqlalchemy import inspect

from core import ams_evidence_schema as frozen, ams_evidence_schema_v2 as current
from core.schema.migrator import MigrationError, _recorded, apply_dedicated_python_migration, apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_ams_evidence_v2_migration import (
    assert_fresh_repeat, migration, populate, retained,
)

pytestmark = [pytest.mark.postgresql, pytest.mark.parametrize('native_engine', ['postgresql'], indirect=True)]


def test_fresh_repeat(native_engine):
    assert_fresh_repeat(native_engine)


def test_upgrade_retains_rows_indexes_and_triggers(native_engine):
    with native_engine.begin() as db:
        db.exec_driver_sql('CREATE TABLE printers(id INTEGER PRIMARY KEY)')
        db.exec_driver_sql('INSERT INTO printers VALUES(1)')
        migration.legacy.apply(db)
        before = populate(db)
        db.exec_driver_sql('CREATE INDEX retained_material ON ams_report_trays(material)')
        db.exec_driver_sql("""CREATE FUNCTION refuse_update() RETURNS trigger LANGUAGE plpgsql
                              AS $$ BEGIN RAISE EXCEPTION 'immutable'; END $$""")
        db.exec_driver_sql("""CREATE TRIGGER no_update BEFORE UPDATE ON ams_report_trays
                              FOR EACH ROW EXECUTE FUNCTION refuse_update()""")
    assert apply_dedicated_python_migration(native_engine, migration.__name__)
    assert not apply_dedicated_python_migration(native_engine, migration.__name__)
    with native_engine.connect() as db:
        assert retained(db) == before
        assert current.installed_materials(db) == current.SCHEMA_MATERIALS_V2
        assert 'retained_material' in {i['name'] for i in inspect(db).get_indexes(migration.TABLE)}
        assert db.exec_driver_sql("SELECT tgenabled FROM pg_trigger WHERE tgname='no_update'").scalar_one() == 'O'


def test_recorded_114_requires_expanded_check(native_engine):
    with native_engine.begin() as db:
        db.exec_driver_sql('CREATE TABLE printers(id INTEGER PRIMARY KEY)')
        migration.legacy.apply(db)
    assert apply_dedicated_python_migration(native_engine, migration.__name__)
    with native_engine.begin() as db:
        assert _recorded(db, migration.MIGRATION_ID)
        db.exec_driver_sql('DROP TABLE ams_report_trays')
        frozen.trays.create(db)
        assert current.installed_materials(db) == frozen.SCHEMA_MATERIALS
        with pytest.raises(MigrationError, match='ck_ams_tray_material'):
            migration.validate_installed(db)
    with pytest.raises(MigrationError, match='ck_ams_tray_material'):
        apply_dedicated_python_migration(native_engine, migration.__name__)


def test_unknown_check_refused(native_engine):
    with native_engine.begin() as db:
        db.exec_driver_sql('CREATE TABLE printers(id INTEGER PRIMARY KEY)')
        migration.legacy.apply(db)
        db.exec_driver_sql('ALTER TABLE ams_report_trays DROP CONSTRAINT ck_ams_tray_material')
        db.exec_driver_sql('ALTER TABLE ams_report_trays ADD CONSTRAINT ck_ams_tray_material CHECK (true)')
        with pytest.raises(MigrationError, match='ck_ams_tray_material.*Restore'):
            apply_python_migration(db, migration.__name__)
