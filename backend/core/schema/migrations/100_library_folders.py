"""Read-only sources and the upload identities copied from them."""
from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Index, Integer,
                        MetaData, Table, Text, UniqueConstraint, inspect, text)

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:100-library-folders'
metadata = MetaData()
# Existing parents are references only. Never create or alter them here.
for parent in ('groups', 'print_files'):
    Table(parent, metadata, Column('id', Integer, primary_key=True))

folders = Table('library_folders', metadata,
    Column('id', Integer, primary_key=True),
    Column('name', Text, nullable=False),
    Column('relpath', Text, nullable=False),
    Column('org_id', Integer, ForeignKey('groups.id', ondelete='CASCADE', name='fk_library_org')),
    Column('excludes', Text, nullable=False),
    Column('created_at', DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP')),
    Column('updated_at', DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP')),
    UniqueConstraint('name', name='uq_library_folder_name'))

links = Table('library_folder_files', metadata,
    Column('id', Integer, primary_key=True),
    Column('folder_id', Integer, ForeignKey('library_folders.id', ondelete='CASCADE', name='fk_library_folder'), nullable=False),
    Column('relpath', Text, nullable=False),
    Column('print_file_id', Integer, ForeignKey('print_files.id', ondelete='CASCADE', name='fk_library_file'), nullable=False),
    Column('size', BigInteger, nullable=False),
    Column('mtime_ns', BigInteger, nullable=False),
    Column('added_at', DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP')),
    UniqueConstraint('print_file_id', name='uq_library_print_file'))

lookup = Index('ix_library_folder_path', links.c.folder_id, links.c.relpath)


def apply(connection):
    for table in (folders, links):
        table.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    dialect = connection.dialect
    for table, unique in ((folders, 'name'), (links, 'print_file_id')):
        name = table.name
        columns = schema.get_columns(name) if schema.has_table(name) else []
        if ([(c['name'], c['type'].compile(dialect=dialect), c['nullable']) for c in columns]
                != [(c.name, c.type.compile(dialect=dialect), c.nullable) for c in table.c]
                or schema.get_pk_constraint(name)['constrained_columns'] != ['id']
                or [u['column_names'] for u in schema.get_unique_constraints(name)] != [[unique]]
                or schema.get_check_constraints(name)):
            raise MigrationError(f'Library folder schema differs for {name}')
        for column in columns[1:]:
            default = table.c[column['name']].server_default
            if str(column['default'] or '').lower() != (str(default.arg).lower() if default else ''):
                raise MigrationError(f'Library folder defaults differ for {name}')
        keys = schema.get_foreign_keys(name)
        if (len(keys) != len(table.foreign_keys) or
                any(k['referred_columns'] != ['id'] or k['options'].get('ondelete') != 'CASCADE'
                    or k['referred_schema'] is not None for k in keys)
                or {(tuple(k['constrained_columns']), k['referred_table']) for k in keys}
                != {((k.parent.name,), k.column.table.name) for k in table.foreign_keys}):
            raise MigrationError(f'Library folder references differ for {name}')
        indexes = [i for i in schema.get_indexes(name) if not i.get('duplicates_constraint')]
        if ([(i['name'], i['column_names']) for i in indexes]
                != ([(lookup.name, ['folder_id', 'relpath'])] if table is links else [])
                or any(i['unique'] or i.get('column_sorting') or i.get('include_columns')
                       or i.get('dialect_options', {}).get(dialect.name + '_where') is not None for i in indexes)):
            raise MigrationError(f'Library folder index differs for {name}')
