"""Organization fields and per-attempt values outside the immutable 052 snapshot."""
from sqlalchemy import inspect
from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:111-traceability-fields'
DDL = {
    'traceability_field_definitions': '''CREATE TABLE traceability_field_definitions (
        owner_id INTEGER NOT NULL,
        org_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
        field_key VARCHAR(32) NOT NULL,
        label VARCHAR(80) NOT NULL,
        kind VARCHAR(8) NOT NULL,
        choices TEXT,
        required INTEGER NOT NULL,
        position INTEGER NOT NULL,
        retired INTEGER NOT NULL,
        PRIMARY KEY(owner_id, field_key),
        CHECK(kind IN ('text','number','date','choice')),
        CHECK(required IN (0,1)),
        CHECK(retired IN (0,1)),
        CHECK((owner_id=0 AND org_id IS NULL) OR (owner_id>0 AND org_id IS NOT NULL AND org_id=owner_id))
    )''',
    'traceability_field_values': '''CREATE TABLE traceability_field_values (
        job_id INTEGER NOT NULL,
        attempt INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        field_key VARCHAR(32) NOT NULL,
        label VARCHAR(80) NOT NULL,
        kind VARCHAR(8) NOT NULL,
        value TEXT NOT NULL,
        entered_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        entered_at VARCHAR(40) NOT NULL,
        PRIMARY KEY(job_id, attempt, field_key),
        FOREIGN KEY(job_id, attempt) REFERENCES traceability_records(job_id, attempt) ON DELETE CASCADE
    )''',
    'traceability_certificate_layouts': '''CREATE TABLE traceability_certificate_layouts (
        owner_id INTEGER NOT NULL PRIMARY KEY,
        org_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
        sections TEXT NOT NULL,
        CHECK((owner_id=0 AND org_id IS NULL) OR (owner_id>0 AND org_id IS NOT NULL AND org_id=owner_id))
    )''',
}


def apply(connection):
    if connection.dialect.name not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported traceability dialect')
    for name, statement in DDL.items():
        if not inspect(connection).has_table(name):
            connection.exec_driver_sql(statement)
    validate(connection)


def _shape(connection, table):
    schema = inspect(connection)
    foreign = sorted((f['constrained_columns'], f['referred_schema'], f['referred_table'],
                      f['referred_columns'], f['options']) for f in schema.get_foreign_keys(table))
    return (
        [(c['name'], str(c['type']), c['nullable'], c['default'], c.get('identity'), c.get('computed'))
         for c in schema.get_columns(table)],
        schema.get_pk_constraint(table)['constrained_columns'], foreign,
        sorted(c['sqltext'] for c in schema.get_check_constraints(table)),
        schema.get_indexes(table), schema.get_unique_constraints(table),
    )


# Keep comparison statements literal too. The schema writer lock protects these names.
REFERENCE = {
    'traceability_field_definitions': ('_validate_traceability_field_definitions', '''CREATE TABLE _validate_traceability_field_definitions (
        owner_id INTEGER NOT NULL,
        org_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
        field_key VARCHAR(32) NOT NULL,
        label VARCHAR(80) NOT NULL,
        kind VARCHAR(8) NOT NULL,
        choices TEXT,
        required INTEGER NOT NULL,
        position INTEGER NOT NULL,
        retired INTEGER NOT NULL,
        PRIMARY KEY(owner_id, field_key),
        CHECK(kind IN ('text','number','date','choice')),
        CHECK(required IN (0,1)),
        CHECK(retired IN (0,1)),
        CHECK((owner_id=0 AND org_id IS NULL) OR (owner_id>0 AND org_id IS NOT NULL AND org_id=owner_id))
    )''', 'DROP TABLE _validate_traceability_field_definitions'),
    'traceability_field_values': ('_validate_traceability_field_values', '''CREATE TABLE _validate_traceability_field_values (
        job_id INTEGER NOT NULL,
        attempt INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        field_key VARCHAR(32) NOT NULL,
        label VARCHAR(80) NOT NULL,
        kind VARCHAR(8) NOT NULL,
        value TEXT NOT NULL,
        entered_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        entered_at VARCHAR(40) NOT NULL,
        PRIMARY KEY(job_id, attempt, field_key),
        FOREIGN KEY(job_id, attempt) REFERENCES traceability_records(job_id, attempt) ON DELETE CASCADE
    )''', 'DROP TABLE _validate_traceability_field_values'),
    'traceability_certificate_layouts': ('_validate_traceability_certificate_layouts', '''CREATE TABLE _validate_traceability_certificate_layouts (
        owner_id INTEGER NOT NULL PRIMARY KEY,
        org_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
        sections TEXT NOT NULL,
        CHECK((owner_id=0 AND org_id IS NULL) OR (owner_id>0 AND org_id IS NOT NULL AND org_id=owner_id))
    )''', 'DROP TABLE _validate_traceability_certificate_layouts'),
}


def validate(connection):
    for name, statement in DDL.items():
        if connection.dialect.name == 'sqlite':
            sql = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).scalar()
            matches = sql == statement and not inspect(connection).get_indexes(name)
        else:
            # Compare PostgreSQL's native rewriting of checks, types and FK options.
            reference, create, drop = REFERENCE[name]
            connection.exec_driver_sql(create)
            try:
                matches = inspect(connection).has_table(name) and _shape(connection, name) == _shape(connection, reference)
            finally:
                connection.exec_driver_sql(drop)
        if not matches:
            raise MigrationError('Traceability schema differs: ' + name)
