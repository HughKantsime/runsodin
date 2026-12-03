"""Migration 076 adds spool_tags with unique uid and FK ON DELETE CASCADE on SQLite and PostgreSQL."""
import importlib

import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401

MIGRATION = importlib.import_module('core.schema.migrations.076_spool_tags')


def _enable_sqlite_fks(engine):
    @event.listens_for(engine, 'connect')
    def _set_fk(dbapi_conn, _conn_record):
        cur = dbapi_conn.cursor()
        cur.execute('PRAGMA foreign_keys=ON')
        cur.close()


def _assert_upgrade_and_convergence(engine):
    def shape(connection):
        schema = 'public' if connection.dialect.name == 'postgresql' else None
        insp = inspect(connection)
        cols = sorted(
            (c['name'], str(c['type']).upper(), bool(c['nullable']))
            for c in insp.get_columns(MIGRATION.TABLE, schema=schema)
        )
        idxs = sorted(
            (i['name'], bool(i['unique']), tuple(i['column_names']))
            for i in insp.get_indexes(MIGRATION.TABLE, schema=schema)
        )
        fks = sorted(
            (
                tuple(fk['constrained_columns']),
                fk['referred_table'],
                tuple(fk['referred_columns']),
                str((fk.get('options') or {}).get('ondelete') or '').upper(),
            )
            for fk in insp.get_foreign_keys(MIGRATION.TABLE, schema=schema)
        )
        return cols, idxs, fks

    fresh_result = bootstrap_database(engine)
    assert MIGRATION.MIGRATION_ID in fresh_result['applied']
    with engine.begin() as db:
        fresh_shape = shape(db)
        db.exec_driver_sql(f'DROP TABLE {MIGRATION.TABLE}')
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:mid'), {'mid': MIGRATION.MIGRATION_ID})
        db.exec_driver_sql(
            "INSERT INTO filament_library(id,brand,name,material,is_custom) "
            "VALUES(7601,'LegacyBrand','Legacy PLA','PLA',TRUE)"
        )
        db.exec_driver_sql("INSERT INTO spools(id,filament_id,qr_code,org_id) VALUES(7601,7601,'SPL-7601',1)")
        db.exec_driver_sql("INSERT INTO spools(id,filament_id,qr_code,org_id) VALUES(7602,7601,'SPL-7602',2)")

    upgraded_result = bootstrap_database(engine)
    assert upgraded_result['applied'] == [MIGRATION.MIGRATION_ID]
    assert upgraded_result['schema_fingerprint'] == fresh_result['schema_fingerprint']

    with engine.begin() as db:
        # Second direct apply is a no-op.
        MIGRATION.apply(db)
        assert shape(db) == fresh_shape

        # Unique UID is enforced install-wide across organisations.
        db.exec_driver_sql(
            "INSERT INTO spool_tags(uid,spool_id,org_id,label,created_by) "
            "VALUES('04A1B2C3D4E5F6',7601,1,'Side sticker',1)"
        )
        with pytest.raises(IntegrityError), db.begin_nested():
            db.exec_driver_sql(
                "INSERT INTO spool_tags(uid,spool_id,org_id,label,created_by) "
                "VALUES('04A1B2C3D4E5F6',7602,2,'Duplicate',2)"
            )

        # Deleting the spool cascades and deletes its tags.
        db.exec_driver_sql('DELETE FROM spools WHERE id=7601')
        remaining = db.exec_driver_sql("SELECT COUNT(*) FROM spool_tags WHERE uid='04A1B2C3D4E5F6'").scalar_one()
        assert remaining == 0

    repeat_result = bootstrap_database(engine)
    assert repeat_result['applied'] == []
    assert repeat_result['schema_fingerprint'] == fresh_result['schema_fingerprint']


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_retains_rows_enforces_uniqueness_cascade_and_converges(native_engine):
    if native_engine.dialect.name == 'sqlite':
        _enable_sqlite_fks(native_engine)
    _assert_upgrade_and_convergence(native_engine)


def test_in_memory_sqlite_upgrade_uniqueness_cascade_and_convergence():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    _enable_sqlite_fks(engine)
    try:
        _assert_upgrade_and_convergence(engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    'wrong,reason',
    [('missing_table', 'table is missing'), ('extra_col', 'columns differ'),
     ('bad_uid_type', 'column uid differs'), ('uid_not_unique', 'uid unique index differs'),
     ('missing_cascade', 'spool_id foreign key differs'), ('missing_spool_index', 'spool_id index differs')],
)
def test_wrong_shape_is_refused_before_recording_migration(wrong, reason):
    engine = create_engine('sqlite://')
    try:
        with engine.begin() as db:
            db.exec_driver_sql('CREATE TABLE spools(id INTEGER PRIMARY KEY)')
            if wrong == 'missing_table':
                with pytest.raises(MigrationError, match=reason):
                    MIGRATION.validate(db)
                return
            extra = ', extra_col TEXT' if wrong == 'extra_col' else ''
            uid_type = 'VARCHAR(64)' if wrong == 'bad_uid_type' else 'VARCHAR(32)'
            fk = 'REFERENCES spools(id)' if wrong == 'missing_cascade' else 'REFERENCES spools(id) ON DELETE CASCADE'
            db.exec_driver_sql(
                f'CREATE TABLE spool_tags(id INTEGER NOT NULL PRIMARY KEY, uid {uid_type} NOT NULL, '
                f'spool_id INTEGER NOT NULL, org_id INTEGER, label VARCHAR(40), '
                f'created_at DATETIME DEFAULT CURRENT_TIMESTAMP, created_by INTEGER{extra}, '
                f'FOREIGN KEY(spool_id) {fk})'
            )
            if wrong == 'uid_not_unique':
                db.exec_driver_sql('CREATE INDEX uq_spool_tags_uid ON spool_tags(uid)')
            else:
                db.exec_driver_sql('CREATE UNIQUE INDEX uq_spool_tags_uid ON spool_tags(uid)')
            if wrong != 'missing_spool_index':
                db.exec_driver_sql('CREATE INDEX ix_spool_tags_spool_id ON spool_tags(spool_id)')

            if wrong == 'missing_spool_index':
                with pytest.raises(MigrationError, match=reason):
                    MIGRATION.validate(db)
            else:
                with pytest.raises(MigrationError, match=reason):
                    apply_python_migration(db, 'core.schema.migrations.076_spool_tags')
    finally:
        engine.dispose()


def test_registration_and_baseline_pin():
    from core.schema.bootstrap import CURRENT_ORM_BASELINE, POST027_MIGRATIONS
    assert CURRENT_ORM_BASELINE == 'spool_tags_076'
    assert POST027_MIGRATIONS[-1] == ('python:076-spool-tags', 'core.schema.migrations.076_spool_tags')
