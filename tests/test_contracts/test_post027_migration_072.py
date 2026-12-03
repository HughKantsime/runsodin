"""Migration 072 adds optional filament record columns on SQLite and PostgreSQL."""
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

MIGRATION = importlib.import_module('core.schema.migrations.072_filament_record')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_retains_existing_filament_and_converges_with_fresh_database(native_engine):
    def shape(connection):
        schema = 'public' if connection.dialect.name == 'postgresql' else None
        return sorted(
            (c['name'], str(c['type']).upper(), c['nullable'], c['default'])
            for c in inspect(connection).get_columns('filament_library', schema=schema)
        )

    fresh_result = bootstrap_database(native_engine)
    assert MIGRATION.MIGRATION_ID in fresh_result['applied']
    with native_engine.begin() as db:
        fresh_shape = shape(db)
        by_name = {name: (kind, nullable, default) for name, kind, nullable, default in fresh_shape}
        for column, ddl_type in MIGRATION.COLUMNS.items():
            expected_type = 'DOUBLE PRECISION' if db.dialect.name == 'postgresql' and ddl_type == 'FLOAT' else ddl_type
            assert by_name[column] == (expected_type, True, None)
            db.exec_driver_sql(f'ALTER TABLE filament_library DROP COLUMN {column}')
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:mid'), {'mid': MIGRATION.MIGRATION_ID})
        db.exec_driver_sql(
            "INSERT INTO filament_library(brand,name,material,color_hex,cost_per_gram,is_custom) "
            "VALUES('LegacyBrand','Legacy PLA','PLA','AABBCC',0.025,TRUE)"
        )

    upgraded_result = bootstrap_database(native_engine)
    assert upgraded_result['applied'] == [MIGRATION.MIGRATION_ID]
    assert upgraded_result['schema_fingerprint'] == fresh_result['schema_fingerprint']

    with native_engine.begin() as db:
        # Second direct apply is a no-op.
        MIGRATION.apply(db)
        assert shape(db) == fresh_shape
        cols = ', '.join(MIGRATION.COLUMNS.keys())
        row = db.exec_driver_sql(
            f"SELECT brand, name, material, color_hex, cost_per_gram, {cols} "
            "FROM filament_library WHERE brand='LegacyBrand'"
        ).one()
        assert row[:5] == ('LegacyBrand', 'Legacy PLA', 'PLA', 'AABBCC', pytest.approx(0.025))
        assert row[5:] == (None,) * len(MIGRATION.COLUMNS)

    repeat_result = bootstrap_database(native_engine)
    assert repeat_result['applied'] == []
    assert repeat_result['schema_fingerprint'] == fresh_result['schema_fingerprint']


@pytest.mark.parametrize(
    'bad_column',
    [
        'density_g_cm3 INTEGER',
        'diameter_mm FLOAT DEFAULT 1.75',
        'nozzle_temp_min_c INTEGER NOT NULL DEFAULT 200',
        'article_number VARCHAR(32)',
        'translucent INTEGER',
    ],
)
def test_wrong_shape_is_refused_before_recording_migration(bad_column):
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        db.exec_driver_sql(f'CREATE TABLE filament_library(id INTEGER PRIMARY KEY, {bad_column})')
        with pytest.raises(MigrationError, match='Filament record column .* differs'):
            apply_python_migration(db, MIGRATION.__name__)
        assert db.execute(
            text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:mid'),
            {'mid': MIGRATION.MIGRATION_ID},
        ).first() is None
    engine.dispose()
