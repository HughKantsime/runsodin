"""Allow interrupted frame removal without rewriting sealed retirement plans."""
from importlib import import_module

from sqlalchemy import MetaData, select

from core import timelapse_frame_retirement as current
from core.schema.migrator import MigrationError
from core.schema.timelapse_publication_bootstrap_validation import validate_membership, validate_guards

MIGRATION_ID = 'python:091-timelapse-frame-retirement'
previous = import_module('core.schema.migrations.023_timelapse_retirement_membership')


def apply(db):
    validate_membership(previous, db)
    if current.expanded(db):
        return
    if db.dialect.name == 'sqlite':
        if db.exec_driver_sql('PRAGMA foreign_keys').scalar_one():
            raise MigrationError('Frame namespace upgrade requires a dedicated transaction')
        # Membership triggers reference the table even when installed on
        # another relation. Reinstall them in the same writer transaction.
        for name in previous.sqlite_triggers():
            db.exec_driver_sql('DROP TRIGGER ' + name)
        metadata = MetaData()
        current.original.lifetimes.to_metadata(metadata)
        replacement = current.namespaces.to_metadata(metadata, name='odin_frame_namespaces_091')
        replacement.create(db)
        old = current.original.namespaces
        db.execute(replacement.insert().from_select(old.c.keys(), select(old)))
        old.drop(db)
        # 039's purchase trigger can still refer to the unadopted 025 table.
        # Existing references already use the final namespace name.
        legacy = db.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one()
        db.exec_driver_sql('PRAGMA legacy_alter_table=ON')
        try:
            db.exec_driver_sql('ALTER TABLE odin_frame_namespaces_091 RENAME TO timelapse_frame_namespaces')
        finally:
            db.exec_driver_sql(f'PRAGMA legacy_alter_table={int(legacy)}')
        for ddl in current.sqlite_triggers().values():
            db.exec_driver_sql(ddl)
    else:
        db.exec_driver_sql('ALTER TABLE public.timelapse_frame_namespaces '
                           'DROP CONSTRAINT tn_binding, ADD COLUMN retiring_reason TEXT')
        db.exec_driver_sql('ALTER TABLE public.timelapse_frame_namespaces ADD CONSTRAINT tn_binding CHECK (' +
                           str(current.binding_check.sqltext) + ')')
        for name, body in current.pg_functions().items():
            if body != previous.pg_functions().get(name):
                db.exec_driver_sql('CREATE OR REPLACE FUNCTION public.' + name +
                    '() RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog, public AS $membership$'
                    + body + '$membership$')
        for name, ddl in current.pg_triggers().items():
            if name not in previous.pg_triggers():
                db.exec_driver_sql(ddl)
    validate(db)


def validate(db):
    previous._previous._table(db, current.namespaces)
    validate_guards(previous, db, current)
