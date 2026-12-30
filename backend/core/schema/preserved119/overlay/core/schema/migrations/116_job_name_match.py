"""Keep an unverified library suggestion separate from the job's print payload."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError, validate_column_shape

MIGRATION_ID = 'python:116-job-name-match'
COLUMN = 'name_matched_file_id'


def apply(connection):
    if connection.dialect.name not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported job name match database')
    if COLUMN not in {c['name'] for c in inspect(connection).get_columns('jobs')}:
        connection.exec_driver_sql('ALTER TABLE jobs ADD COLUMN name_matched_file_id INTEGER')
    validate(connection)


def sqlite_shape(execute):
    columns = {r[1]: tuple(r[2:]) for r in execute("PRAGMA main.table_xinfo('jobs')")}
    return (columns.get(COLUMN) == ('INTEGER', 0, None, 0, 0)
            and not any(r[3] == COLUMN for r in execute("PRAGMA main.foreign_key_list('jobs')")))


def validate(connection):
    validate_column_shape(connection, 'jobs', COLUMN, 'INTEGER')
    if connection.dialect.name == 'sqlite':
        valid = sqlite_shape(connection.exec_driver_sql)
    else:
        schema = inspect(connection)
        column = next(c for c in schema.get_columns('jobs') if c['name'] == COLUMN)
        valid = (not column.get('computed') and not column.get('identity')
                 and not any(COLUMN in fk['constrained_columns'] for fk in schema.get_foreign_keys('jobs')))
    if not valid:
        raise MigrationError('jobs.name_matched_file_id column differs')
