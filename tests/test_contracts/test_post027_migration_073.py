"""Migration 073 adds nullable spoolman_filament_id and its partial unique index on SQLite and PostgreSQL."""
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from modules.inventory.models import FilamentLibrary
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401

MIGRATION = importlib.import_module('core.schema.migrations.073_spoolman_filament_id')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_retains_existing_filament_enforces_partial_uniqueness_and_converges(native_engine):
    def shape(connection):
        schema = 'public' if connection.dialect.name == 'postgresql' else None
        cols = sorted(
            (c['name'], str(c['type']).upper(), c['nullable'], c['default'])
            for c in inspect(connection).get_columns('filament_library', schema=schema)
        )
        idx = next((i for i in inspect(connection).get_indexes('filament_library', schema=schema)
                    if i['name'] == MIGRATION.INDEX), None)
        return cols, idx

    fresh_result = bootstrap_database(native_engine)
    assert MIGRATION.MIGRATION_ID in fresh_result['applied']
    with native_engine.begin() as db:
        fresh_cols, fresh_idx = shape(db)
        by_name = {name: (kind, nullable, default) for name, kind, nullable, default in fresh_cols}
        assert by_name[MIGRATION.COLUMN] == ('INTEGER', True, None)
        assert fresh_idx is not None and fresh_idx['unique'] and fresh_idx['column_names'] == [MIGRATION.COLUMN]
        db.exec_driver_sql(f'DROP INDEX {MIGRATION.INDEX}')
        db.exec_driver_sql(f'ALTER TABLE filament_library DROP COLUMN {MIGRATION.COLUMN}')
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:mid'), {'mid': MIGRATION.MIGRATION_ID})
        db.exec_driver_sql(
            "INSERT INTO filament_library(brand,name,material,is_custom) "
            "VALUES('LegacyBrand','Legacy A','PLA',TRUE),('LegacyBrand','Legacy B','PLA',TRUE)"
        )

    upgraded_result = bootstrap_database(native_engine)
    assert upgraded_result['applied'] == [MIGRATION.MIGRATION_ID]
    assert upgraded_result['schema_fingerprint'] == fresh_result['schema_fingerprint']

    with native_engine.begin() as db:
        # Second direct apply is a no-op.
        MIGRATION.apply(db)
        cols_after, idx_after = shape(db)
        assert cols_after == fresh_cols
        assert idx_after['column_names'] == [MIGRATION.COLUMN]
        rows = db.exec_driver_sql(
            "SELECT name, spoolman_filament_id FROM filament_library WHERE brand='LegacyBrand' ORDER BY name"
        ).all()
        assert rows == [('Legacy A', None), ('Legacy B', None)]

        # Multiple NULLs are allowed; duplicate non-null values are refused.
        db.exec_driver_sql("UPDATE filament_library SET spoolman_filament_id=77 WHERE name='Legacy A'")
        with pytest.raises(IntegrityError):
            db.exec_driver_sql("UPDATE filament_library SET spoolman_filament_id=77 WHERE name='Legacy B'")

    repeat_result = bootstrap_database(native_engine)
    assert repeat_result['applied'] == []
    assert repeat_result['schema_fingerprint'] == fresh_result['schema_fingerprint']


@pytest.mark.parametrize('wrong', ['column_type', 'column_not_null', 'column_default', 'index_non_unique', 'index_no_where'])
def test_wrong_shape_is_refused_before_recording_migration(wrong):
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        if wrong == 'column_type':
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY, spoolman_filament_id TEXT)')
        elif wrong == 'column_not_null':
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY, spoolman_filament_id INTEGER NOT NULL)')
        elif wrong == 'column_default':
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY, spoolman_filament_id INTEGER DEFAULT 0)')
        else:
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY, spoolman_filament_id INTEGER)')
            if wrong == 'index_non_unique':
                db.exec_driver_sql(f'CREATE INDEX {MIGRATION.INDEX} ON filament_library(spoolman_filament_id) WHERE spoolman_filament_id IS NOT NULL')
            else:
                db.exec_driver_sql(f'CREATE UNIQUE INDEX {MIGRATION.INDEX} ON filament_library(spoolman_filament_id)')
        with pytest.raises(MigrationError, match='Spoolman filament link (column|index) differs'):
            apply_python_migration(db, MIGRATION.__name__)
        assert db.execute(
            text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:mid'),
            {'mid': MIGRATION.MIGRATION_ID},
        ).first() is None
    engine.dispose()


def test_postgresql_partial_unique_index_ddl():
    dialect = postgresql.dialect()
    index = next(i for i in FilamentLibrary.__table__.indexes if i.name == MIGRATION.INDEX)
    assert str(CreateIndex(index).compile(dialect=dialect)) == (
        f'CREATE UNIQUE INDEX {MIGRATION.INDEX} ON filament_library ({MIGRATION.COLUMN}) '
        f'WHERE {MIGRATION.COLUMN} IS NOT NULL'
    )
