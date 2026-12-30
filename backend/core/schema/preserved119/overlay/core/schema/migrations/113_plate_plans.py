"""Saved arrangements for the plate planner."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:113-plate-plans'
TABLE = 'plate_plans'
DDL = '''CREATE TABLE plate_plans (
    id TEXT NOT NULL PRIMARY KEY,
    org_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
    printer_model TEXT NOT NULL,
    bed_x_mm FLOAT NOT NULL,
    bed_y_mm FLOAT NOT NULL,
    spacing_mm FLOAT NOT NULL,
    margin_mm FLOAT NOT NULL,
    items_json TEXT NOT NULL,
    layout_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    created_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
)'''
INDEX = 'CREATE INDEX ix_plate_plans_org ON plate_plans (org_id, updated_at)'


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
    columns = schema.get_columns(TABLE)
    shape = [(c['name'], c['type'].compile(dialect=connection.dialect), c['nullable']) for c in columns
             if c['default'] is None and not c.get('identity') and not c.get('computed')]
    expected = [
        ('id', 'TEXT', False), ('org_id', 'INTEGER', True), ('name', 'TEXT', False),
        ('printer_id', 'INTEGER', True), ('printer_model', 'TEXT', False),
        ('bed_x_mm', 'DOUBLE PRECISION', False), ('bed_y_mm', 'DOUBLE PRECISION', False),
        ('spacing_mm', 'DOUBLE PRECISION', False), ('margin_mm', 'DOUBLE PRECISION', False),
        ('items_json', 'TEXT', False), ('layout_json', 'TEXT', False),
        ('revision', 'INTEGER', False), ('created_by_user_id', 'INTEGER', True),
        ('created_at', 'TIMESTAMP WITHOUT TIME ZONE', False), ('updated_at', 'TIMESTAMP WITHOUT TIME ZONE', False),
    ]
    foreign = sorted((f['constrained_columns'], f['referred_schema'] or 'public', f['referred_table'],
                      f['referred_columns'], f['options']) for f in schema.get_foreign_keys(TABLE))
    indexes = connection.exec_driver_sql("""SELECT indexdef FROM pg_indexes
        WHERE schemaname='public' AND tablename='plate_plans' ORDER BY indexname""").scalars().all()
    return (shape == expected and len(columns) == len(expected)
            and schema.get_pk_constraint(TABLE)['constrained_columns'] == ['id']
            and not schema.get_check_constraints(TABLE)
            and foreign == [(['created_by_user_id'], 'public', 'users', ['id'], {'ondelete': 'SET NULL'}),
                            (['org_id'], 'public', 'groups', ['id'], {'ondelete': 'CASCADE'}),
                            (['printer_id'], 'public', 'printers', ['id'], {'ondelete': 'SET NULL'})]
            and indexes == [
                'CREATE INDEX ix_plate_plans_org ON public.plate_plans USING btree (org_id, updated_at)',
                'CREATE UNIQUE INDEX plate_plans_pkey ON public.plate_plans USING btree (id)',
            ])


def validate(connection):
    if connection.dialect.name == 'sqlite':
        matches = sqlite_shape(connection.exec_driver_sql)
    elif connection.dialect.name == 'postgresql':
        matches = _postgres_shape(connection)
    else:
        raise MigrationError('Unsupported plate plan dialect')
    if not matches:
        raise MigrationError('Plate plan schema differs')
