"""Keep the archive receipt through in-place release and restoration."""
from importlib import import_module

from sqlalchemy import CheckConstraint, Column, DateTime, MetaData, Text, inspect, text

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:102-timelapse-original'
previous = import_module('core.schema.migrations.099_timelapse_archive')
copies = previous.copies.to_metadata(MetaData())
copies.append_column(Column('original', Text, nullable=False, server_default=text("'present'")))
copies.append_column(Column('original_changed_at', DateTime))
copies.append_constraint(CheckConstraint("original IN ('present','removing','removed','restoring')",
                                        name='ck_timelapse_archive_original'))
queue, = copies.indexes
RESTORE = 'timelapse_archive_restore'
CHECKING = 'Checking the recording after a database restore.'


def expanded(connection):
    schema = inspect(connection)
    return schema.has_table(copies.name) and any(c['name'] == 'original' for c in schema.get_columns(copies.name))


def apply(connection):
    if not expanded(connection):
        previous.validate(connection)
        if connection.dialect.name == 'sqlite':
            # A rename would make SQLite check every trigger in the database.
            connection.exec_driver_sql('CREATE TEMPORARY TABLE odin_archive_099 AS SELECT * FROM timelapse_archive_copies')
            previous.copies.drop(connection)
            copies.create(connection)
            connection.exec_driver_sql("INSERT INTO timelapse_archive_copies SELECT *, 'present', NULL FROM odin_archive_099")
            connection.exec_driver_sql('DROP TABLE odin_archive_099')
        else:
            connection.exec_driver_sql("""ALTER TABLE timelapse_archive_copies
                ADD COLUMN original TEXT DEFAULT 'present' NOT NULL,
                ADD COLUMN original_changed_at TIMESTAMP WITHOUT TIME ZONE,
                ADD CONSTRAINT ck_timelapse_archive_original
                CHECK (original IN ('present','removing','removed','restoring'))""")
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    name = copies.name
    if not schema.has_table(name):
        raise MigrationError('Timelapse archive table missing')
    reference = copies.to_metadata(MetaData(), name='_check_archive_original')
    reference.indexes.clear()
    reference._prefixes = ['TEMPORARY']
    reference.create(connection)
    try:
        temp = 'temp' if connection.dialect.name == 'sqlite' else connection.scalar(text(
            'SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()'))

        def columns(table, namespace=None):
            return [(c['name'], str(c['type']), c['nullable'], c['default'])
                    for c in schema.get_columns(table, schema=namespace)]

        if (columns(name) != columns(reference.name, temp)
                or schema.get_pk_constraint(name)['constrained_columns'] != ['nonce']
                or schema.get_foreign_keys(name) or schema.get_unique_constraints(name)
                or schema.get_check_constraints(name) != schema.get_check_constraints(reference.name, schema=temp)):
            raise MigrationError('Timelapse archive schema differs')
        indexes = schema.get_indexes(name)
        if (len(indexes) != 1 or indexes[0]['name'] != queue.name or indexes[0]['unique']
                or indexes[0]['column_names'] != ['phase', 'created_at']
                or indexes[0].get('column_sorting') or indexes[0].get('include_columns')
                or indexes[0].get('dialect_options', {}).get(connection.dialect.name + '_where') is not None):
            raise MigrationError('Timelapse archive queue index differs')
    finally:
        reference.drop(connection)


def after_restore(connection):
    previous.after_restore(connection)
    # Protect even stale receipts from policy cleanup until both locations are checked.
    live = text('''EXISTS (SELECT 1 FROM timelapses t WHERE t.status='ready'
        AND t.ownership_operation_id=timelapse_archive_copies.nonce
        AND t.id=timelapse_archive_copies.timelapse_id)''')
    if inspect(connection).has_table('timelapses'):
        connection.execute(previous.copies.update().where(live).values(
            phase='claimed', reason=CHECKING, next_attempt_at=None))
    if inspect(connection).has_table('system_config'):
        from core.system_config_values import write_config_text
        from sqlalchemy.orm import Session
        with Session(bind=connection) as db:
            write_config_text(db, RESTORE, '{"after":0}')
            db.commit()
