"""Reversible changes to an existing physical print's spool deduction."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:112-filament-corrections'
TABLE = 'filament_corrections'
# A removed usage must not reserve its numeric ID if SQLite reuses it.
DDL = '''CREATE TABLE filament_corrections (
    id VARCHAR(32) NOT NULL PRIMARY KEY,
    archive_id INTEGER NOT NULL,
    print_job_id INTEGER NOT NULL,
    print_birth_nonce VARCHAR(32) NOT NULL,
    usage_id INTEGER REFERENCES spool_usage(id) ON DELETE SET NULL,
    recorded_usage_id INTEGER NOT NULL,
    spool_id INTEGER NOT NULL,
    grams_recorded FLOAT NOT NULL,
    grams_corrected FLOAT NOT NULL,
    balance_changed BOOLEAN NOT NULL,
    note TEXT NOT NULL,
    corrected_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    corrected_at TIMESTAMP NOT NULL,
    undone_at TIMESTAMP,
    undone_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    original_consumption TEXT,
    original_total FLOAT
)'''
INDEX = '''CREATE UNIQUE INDEX uq_filament_corrections_standing ON filament_corrections (usage_id) WHERE undone_at IS NULL'''


def apply(connection):
    if not inspect(connection).has_table(TABLE):
        connection.exec_driver_sql(DDL)
        connection.exec_driver_sql(INDEX)
    validate(connection)


def sqlite_shape(execute):
    rows = execute("SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('table','index') "
                   "AND sql IS NOT NULL ORDER BY type", (TABLE,)).fetchall()
    return [r[0] for r in rows] == [INDEX, DDL]


def _postgres_shape(connection):
    schema = inspect(connection)
    if not schema.has_table(TABLE):
        return False
    columns = [(c['name'], c['type'].compile(dialect=connection.dialect), c['nullable']) for c in schema.get_columns(TABLE)
               if c['default'] is None and not c.get('identity') and not c.get('computed')]
    expected = [
        ('id', 'VARCHAR(32)', False), ('archive_id', 'INTEGER', False), ('print_job_id', 'INTEGER', False),
        ('print_birth_nonce', 'VARCHAR(32)', False), ('usage_id', 'INTEGER', True), ('recorded_usage_id', 'INTEGER', False),
        ('spool_id', 'INTEGER', False), ('grams_recorded', 'DOUBLE PRECISION', False),
        ('grams_corrected', 'DOUBLE PRECISION', False), ('balance_changed', 'BOOLEAN', False), ('note', 'TEXT', False),
        ('corrected_by_user_id', 'INTEGER', True), ('corrected_at', 'TIMESTAMP WITHOUT TIME ZONE', False), ('undone_at', 'TIMESTAMP WITHOUT TIME ZONE', True),
        ('undone_by_user_id', 'INTEGER', True), ('original_consumption', 'TEXT', True), ('original_total', 'DOUBLE PRECISION', True),
    ]
    foreign = sorted((f['constrained_columns'], f['referred_schema'] or 'public', f['referred_table'], f['referred_columns'], f['options'])
                     for f in schema.get_foreign_keys(TABLE))
    indexes = connection.exec_driver_sql("""SELECT indexdef FROM pg_indexes
        WHERE schemaname='public' AND tablename='filament_corrections' ORDER BY indexname""").scalars().all()
    return (columns == expected and len(schema.get_columns(TABLE)) == len(expected)
            and schema.get_pk_constraint(TABLE)['constrained_columns'] == ['id']
            and not schema.get_check_constraints(TABLE)
            and foreign == [([key], 'public', target, ['id'], {'ondelete': 'SET NULL'}) for key, target in (
                ('corrected_by_user_id', 'users'), ('undone_by_user_id', 'users'), ('usage_id', 'spool_usage'))]
            and indexes == [
                'CREATE UNIQUE INDEX filament_corrections_pkey ON public.filament_corrections USING btree (id)',
                'CREATE UNIQUE INDEX uq_filament_corrections_standing ON public.filament_corrections USING btree (usage_id) WHERE (undone_at IS NULL)',
            ])


def validate(connection):
    if connection.dialect.name == 'sqlite':
        matches = sqlite_shape(connection.exec_driver_sql)
    elif connection.dialect.name == 'postgresql':
        matches = _postgres_shape(connection)
    else:
        raise MigrationError('Unsupported filament correction dialect')
    if not matches:
        raise MigrationError('Filament correction schema differs')
