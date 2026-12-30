"""An optional, unique local destination for each slicer key."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError, validate_column_shape

MIGRATION_ID = 'python:115-drop-folders'
INDEX = 'CREATE UNIQUE INDEX uq_api_tokens_drop_folder ON api_tokens (drop_folder)'


def apply(connection):
    if connection.dialect.name not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported drop folder database')
    schema = inspect(connection)
    columns = {c['name'] for c in schema.get_columns('api_tokens')}
    if 'drop_folder' not in columns:
        connection.exec_driver_sql('ALTER TABLE api_tokens ADD COLUMN drop_folder TEXT')
    if 'drop_hold' not in columns:
        connection.exec_driver_sql('ALTER TABLE api_tokens ADD COLUMN drop_hold BOOLEAN DEFAULT TRUE')
    if not any(i['name'] == 'uq_api_tokens_drop_folder' for i in schema.get_indexes('api_tokens')):
        connection.exec_driver_sql(INDEX)
    validate(connection)


def sqlite_shape(execute):
    columns = {r[1]: tuple(r[2:]) for r in execute("PRAGMA main.table_xinfo('api_tokens')")}
    index = execute("SELECT sql FROM main.sqlite_master WHERE type='index' AND name='uq_api_tokens_drop_folder'").fetchone()
    return (columns.get('drop_folder') == ('TEXT', 0, None, 0, 0)
            and columns.get('drop_hold') == ('BOOLEAN', 0, 'TRUE', 0, 0)
            and index and index[0] == INDEX)


def validate(connection):
    validate_column_shape(connection, 'api_tokens', 'drop_folder', 'TEXT')
    validate_column_shape(connection, 'api_tokens', 'drop_hold', 'BOOLEAN DEFAULT TRUE')
    if connection.dialect.name == 'sqlite':
        valid = sqlite_shape(connection.exec_driver_sql)
    else:
        valid = connection.exec_driver_sql(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' AND tablename='api_tokens' "
            "AND indexname='uq_api_tokens_drop_folder'").scalar() == (
                'CREATE UNIQUE INDEX uq_api_tokens_drop_folder ON public.api_tokens USING btree (drop_folder)')
    if not valid:
        raise MigrationError('Drop folder schema differs')
