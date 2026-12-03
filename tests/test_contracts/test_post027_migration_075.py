"""Migration 075 adds custom_field_definitions (with partial unique indexes) and custom_fields JSON columns on SQLite and PostgreSQL."""
import importlib

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from modules.inventory.models import CustomFieldDefinition
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401

MIGRATION = importlib.import_module('core.schema.migrations.075_custom_fields')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_retains_rows_enforces_partial_uniqueness_and_converges(native_engine):
    def shape(connection):
        schema = 'public' if connection.dialect.name == 'postgresql' else None
        insp = inspect(connection)
        def_cols = sorted(
            (c['name'], str(c['type']).upper(), c['nullable'])
            for c in insp.get_columns(MIGRATION.TABLE, schema=schema)
        )
        def_idx = sorted(
            (i['name'], bool(i['unique']), tuple(i['column_names']))
            for i in insp.get_indexes(MIGRATION.TABLE, schema=schema)
        )
        spool_col = next(c for c in insp.get_columns('spools', schema=schema) if c['name'] == MIGRATION.COLUMN)
        fil_col = next(c for c in insp.get_columns('filament_library', schema=schema) if c['name'] == MIGRATION.COLUMN)
        return def_cols, def_idx, (str(spool_col['type']).upper(), spool_col['nullable']), (str(fil_col['type']).upper(), fil_col['nullable'])

    fresh_result = bootstrap_database(native_engine)
    assert MIGRATION.MIGRATION_ID in fresh_result['applied']
    with native_engine.begin() as db:
        fresh_shape = shape(db)
        assert fresh_shape[2] == ('JSON', True)
        assert fresh_shape[3] == ('JSON', True)
        db.exec_driver_sql(f'DROP TABLE {MIGRATION.TABLE}')
        db.exec_driver_sql(f'ALTER TABLE spools DROP COLUMN {MIGRATION.COLUMN}')
        db.exec_driver_sql(f'ALTER TABLE filament_library DROP COLUMN {MIGRATION.COLUMN}')
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:mid'), {'mid': MIGRATION.MIGRATION_ID})
        db.exec_driver_sql(
            "INSERT INTO filament_library(id,brand,name,material,is_custom) "
            "VALUES(7501,'LegacyBrand','Legacy PLA','PLA',TRUE)"
        )
        db.exec_driver_sql("INSERT INTO spools(id,filament_id,qr_code) VALUES(7501,7501,'SPL-7501')")

    upgraded_result = bootstrap_database(native_engine)
    assert upgraded_result['applied'] == [MIGRATION.MIGRATION_ID]
    assert upgraded_result['schema_fingerprint'] == fresh_result['schema_fingerprint']

    with native_engine.begin() as db:
        # Second direct apply is a no-op.
        MIGRATION.apply(db)
        assert shape(db) == fresh_shape
        assert db.exec_driver_sql('SELECT custom_fields FROM filament_library WHERE id=7501').scalar_one() is None
        assert db.exec_driver_sql('SELECT custom_fields FROM spools WHERE id=7501').scalar_one() is None

        # Partial unique index for org_id IS NULL treats NULL as one value on BOTH databases.
        db.exec_driver_sql(
            "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
            "VALUES('spool',NULL,'batch','Batch','text',FALSE,0)"
        )
        with db.begin_nested():
            with pytest.raises(IntegrityError):
                db.exec_driver_sql(
                    "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
                    "VALUES('spool',NULL,'batch','Batch Dup','text',FALSE,1)"
                )

        # Same key is allowed in a different entity (filament) and in org 1 and org 2.
        db.exec_driver_sql(
            "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
            "VALUES('filament',NULL,'batch','Fil Batch','text',FALSE,0)"
        )
        db.exec_driver_sql(
            "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
            "VALUES('spool',1,'batch','Org1 Batch','text',FALSE,0)"
        )
        db.exec_driver_sql(
            "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
            "VALUES('spool',2,'batch','Org2 Batch','text',FALSE,0)"
        )
        # Duplicate (entity, org_id, key) for non-null org_id is refused.
        with db.begin_nested():
            with pytest.raises(IntegrityError):
                db.exec_driver_sql(
                    "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
                    "VALUES('spool',1,'batch','Org1 Dup','text',FALSE,1)"
                )

    repeat_result = bootstrap_database(native_engine)
    assert repeat_result['applied'] == []
    assert repeat_result['schema_fingerprint'] == fresh_result['schema_fingerprint']


@pytest.mark.parametrize(
    'wrong',
    ['bad_spool_col', 'bad_filament_col', 'spool_not_null', 'org_idx_non_unique', 'global_idx_no_where', 'extra_def_col'],
)
def test_wrong_shape_is_refused_before_recording_migration(wrong):
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        if wrong == 'bad_spool_col':
            db.exec_driver_sql('CREATE TABLE spools(id INTEGER PRIMARY KEY, custom_fields TEXT)')
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY)')
        elif wrong == 'spool_not_null':
            db.exec_driver_sql('CREATE TABLE spools(id INTEGER PRIMARY KEY, custom_fields JSON NOT NULL)')
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY)')
        elif wrong == 'bad_filament_col':
            db.exec_driver_sql('CREATE TABLE spools(id INTEGER PRIMARY KEY)')
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY, custom_fields TEXT)')
        else:
            db.exec_driver_sql('CREATE TABLE spools(id INTEGER PRIMARY KEY)')
            db.exec_driver_sql('CREATE TABLE filament_library(id INTEGER PRIMARY KEY)')
            extra = ', extra_col TEXT' if wrong == 'extra_def_col' else ''
            db.exec_driver_sql(
                f'CREATE TABLE custom_field_definitions(id INTEGER PRIMARY KEY, entity VARCHAR(16) NOT NULL, '
                f'org_id INTEGER, key VARCHAR(40) NOT NULL, label VARCHAR(80) NOT NULL, '
                f'field_type VARCHAR(16) NOT NULL, choices JSON, multi_choice BOOLEAN NOT NULL, '
                f'sort_order INTEGER NOT NULL, created_at DATETIME DEFAULT CURRENT_TIMESTAMP{extra})'
            )
            if wrong == 'org_idx_non_unique':
                db.exec_driver_sql(
                    f'CREATE INDEX {MIGRATION.INDEX_ORG} ON custom_field_definitions(entity, org_id, key) WHERE org_id IS NOT NULL'
                )
            elif wrong == 'global_idx_no_where':
                db.exec_driver_sql(
                    f'CREATE UNIQUE INDEX {MIGRATION.INDEX_ORG} ON custom_field_definitions(entity, org_id, key) WHERE org_id IS NOT NULL'
                )
                db.exec_driver_sql(
                    f'CREATE UNIQUE INDEX {MIGRATION.INDEX_GLOBAL} ON custom_field_definitions(entity, key)'
                )

        with pytest.raises(MigrationError):
            apply_python_migration(db, MIGRATION.__name__)
        assert db.execute(
            text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:mid'),
            {'mid': MIGRATION.MIGRATION_ID},
        ).first() is None
    engine.dispose()


def test_postgresql_partial_unique_index_ddl():
    dialect = postgresql.dialect()
    by_name = {i.name: i for i in CustomFieldDefinition.__table__.indexes}
    assert str(CreateIndex(by_name[MIGRATION.INDEX_ORG]).compile(dialect=dialect)) == (
        f'CREATE UNIQUE INDEX {MIGRATION.INDEX_ORG} ON custom_field_definitions (entity, org_id, key) '
        'WHERE org_id IS NOT NULL'
    )
    assert str(CreateIndex(by_name[MIGRATION.INDEX_GLOBAL]).compile(dialect=dialect)) == (
        f'CREATE UNIQUE INDEX {MIGRATION.INDEX_GLOBAL} ON custom_field_definitions (entity, key) '
        'WHERE org_id IS NULL'
    )
