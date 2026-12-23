"""Allow terminal interrupted publications and retain unverified media paths."""
from importlib import import_module

from sqlalchemy import MetaData, inspect, select

from core import timelapse_publication_recovery as current
from core.schema.migrator import MigrationError
from core.schema.timelapse_publication_bootstrap_validation import validate_membership, validate_guards

MIGRATION_ID = 'python:092-timelapse-publication-recovery'
previous = import_module('core.schema.migrations.023_timelapse_retirement_membership')


def apply(db):
    validate_membership(previous, db)
    if not current.prior.expanded(db):
        raise MigrationError('Frame namespace upgrade missing')
    if current.expanded(db):
        validate(db)
        return
    current.leftovers.create(db)
    if db.dialect.name == 'sqlite':
        if db.exec_driver_sql('PRAGMA foreign_keys').scalar_one():
            raise MigrationError('Publication upgrade requires a dedicated transaction')
        for name in current.prior.sqlite_triggers():
            db.exec_driver_sql('DROP TRIGGER ' + name)
        metadata = MetaData()
        for table in (current.original.versions, current.prior.namespaces):
            table.to_metadata(metadata)
        replacement = current.publications.to_metadata(metadata, name='odin_publications_092')
        replacement.create(db)
        old = current.original.publications
        db.execute(replacement.insert().from_select(old.c.keys(), select(old)))
        old.drop(db)
        legacy = db.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one()
        db.exec_driver_sql('PRAGMA legacy_alter_table=ON')
        try:
            db.exec_driver_sql('ALTER TABLE odin_publications_092 RENAME TO timelapse_publications')
        finally:
            db.exec_driver_sql(f'PRAGMA legacy_alter_table={int(legacy)}')
        for ddl in current.sqlite_triggers().values():
            db.exec_driver_sql(ddl)
    else:
        db.exec_driver_sql('ALTER TABLE public.timelapse_publications DROP CONSTRAINT tp_state, '
                           'ADD COLUMN abandoned_reason TEXT, ADD COLUMN abandoned_at TIMESTAMP WITH TIME ZONE')
        db.exec_driver_sql('ALTER TABLE public.timelapse_publications ADD CONSTRAINT tp_state CHECK (' +
                           str(current.state_check.sqltext) + ')')
        for name, body in current.pg_functions().items():
            if body != current.prior.pg_functions().get(name):
                db.exec_driver_sql('CREATE OR REPLACE FUNCTION public.' + name +
                    '() RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog, public AS $membership$'
                    + body + '$membership$')
        for name, ddl in current.pg_triggers().items():
            if name not in current.prior.pg_triggers():
                db.exec_driver_sql(ddl)
    validate(db)


def validate(db):
    if not inspect(db).has_table(current.leftovers.name):
        raise MigrationError('Publication leftovers missing')
    for table in (current.prior.namespaces, current.publications, current.leftovers):
        previous._previous._table(db, table)
    validate_guards(previous, db, current)
