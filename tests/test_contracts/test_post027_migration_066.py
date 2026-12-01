"""Maintenance targets have the same columns and order on fresh and upgraded databases."""
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

MIGRATION = importlib.import_module('core.schema.migrations.066_maintenance_task_targets')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_retains_legacy_task_and_converges_with_fresh_database(native_engine):
    def shape(connection):
        return {c['name']: (str(c['type']), c['nullable'], c['default'])
                for c in inspect(connection).get_columns('maintenance_tasks')
                if c['name'] not in ('interval_print_count', 'interval_filament_g')}  # columns added after 066

    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        fresh = shape(db)
        for column in MIGRATION.COLUMNS:
            assert fresh[column] == ('TEXT', True, None)
            db.exec_driver_sql(f'ALTER TABLE maintenance_tasks DROP COLUMN {column}')
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:mid'), {'mid': MIGRATION.MIGRATION_ID})
        db.exec_driver_sql("INSERT INTO maintenance_tasks(name,printer_model_filter) VALUES('Legacy','X1')")
    assert bootstrap_database(native_engine)['applied'] == [MIGRATION.MIGRATION_ID]
    with native_engine.begin() as db:
        MIGRATION.apply(db)
        upgraded = shape(db)
        assert list(upgraded.items()) == list(fresh.items())
        assert db.exec_driver_sql("SELECT printer_model_filter,applies_to,applies_to_values FROM maintenance_tasks "
                                  "WHERE name='Legacy'").one() == ('X1', None, None)
    assert bootstrap_database(native_engine)['applied'] == []


@pytest.mark.parametrize('bad_column', ['applies_to INTEGER', 'applies_to_values TEXT DEFAULT 0'])
def test_wrong_shape_is_refused_before_recording_migration(bad_column):
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        db.exec_driver_sql(f'CREATE TABLE maintenance_tasks(id INTEGER PRIMARY KEY, {bad_column})')
        with pytest.raises(MigrationError, match='column .* differs'):
            apply_python_migration(db, MIGRATION.__name__)
        assert db.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:mid'),
                          {'mid': MIGRATION.MIGRATION_ID}).first() is None
    engine.dispose()
