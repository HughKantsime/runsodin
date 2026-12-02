"""PostgreSQL revalidation of 047 audit objects after 067 supersedes its enum check."""

from sqlalchemy import inspect, text
from core.schema.migrator import MigrationError


def validate_audit_backfill(audit, connection):
    state = connection.execute(text(
        'SELECT 1 FROM audit_chain_state s WHERE s.id=1 AND s.genesis=:genesis AND ('
        '(s.head_seq=0 AND s.head_hash=s.genesis) OR EXISTS (SELECT 1 FROM audit_logs a '
        'WHERE a.chain_seq=s.head_seq AND a.chain_seq>0 AND a.row_hash=s.head_hash))'
    ), {'genesis': audit.GENESIS}).first()
    if state is None:
        raise MigrationError('Audit chain state is missing or incomplete')
    incomplete = connection.execute(text(
        'SELECT 1 FROM audit_logs WHERE chain_seq IS NULL OR chain_seq<=0 '
        'OR chain_seq>(SELECT head_seq FROM audit_chain_state WHERE id=1) '
        'OR prev_hash IS NULL OR row_hash IS NULL OR (hash_salt IS NULL AND NOT EXISTS '
        '(SELECT 1 FROM audit_redactions WHERE row_id=audit_logs.id)) LIMIT 1'
    )).first()
    if incomplete:
        raise MigrationError('Audit log backfill is incomplete')


def validate_audit_objects(audit, connection):
    audit._source()
    inspector = inspect(connection)
    indexes = inspector.get_indexes('audit_logs')
    if [(i['name'], i['column_names'], bool(i['unique'])) for i in indexes] != [('ix_audit_logs_chain_seq', ['chain_seq'], False)]:
        raise MigrationError('Audit sequence index differs')
    actual = {c['name']: c for c in inspector.get_columns('audit_logs')}
    for name, datatype in audit.COLUMNS.items():
        c = actual.get(name)
        if not c or str(c['type']).upper() != datatype or not c['nullable'] or c['default'] is not None:
            raise MigrationError('Audit integrity column shape differs')
    # Compare source-built reference table shapes, including defaults and keys.
    for name, ddl in audit.TABLES.items():
        ref = 'audit_integrity_reference'
        connection.exec_driver_sql(f'CREATE TEMPORARY TABLE {ref} ({ddl})')
        try:
            inspector = inspect(connection)
            temp_schema = connection.execute(text('SELECT pg_my_temp_schema()::regnamespace::text')).scalar_one()
            expected = inspector.get_columns(ref, schema=temp_schema)
            columns = inspector.get_columns(name)
            shape = lambda cols: [(c['name'], str(c['type']), c['nullable'], str(c['default'])) for c in cols]
            if shape(columns) != shape(expected) or inspector.get_pk_constraint(name)['constrained_columns'] != inspector.get_pk_constraint(ref, schema=temp_schema)['constrained_columns']:
                raise MigrationError('Audit integrity table shape differs: '+name)
            if inspector.get_foreign_keys(name) or inspector.get_indexes(name) or inspector.get_unique_constraints(name) or inspector.get_check_constraints(name):
                raise MigrationError('Audit integrity constraints differ: '+name)
        finally:
            connection.exec_driver_sql(f'DROP TABLE {ref}')
    actual = connection.execute(text("SELECT prosrc,proconfig,prosecdef FROM pg_proc WHERE oid='odin_audit_append()'::regprocedure")).one()
    if tuple(actual) != (audit.pg_functions()['odin_audit_append'], ['search_path=pg_catalog, public'], False):
        raise MigrationError('Audit append function differs')
    trigger = connection.execute(text("SELECT pg_get_triggerdef(oid),tgenabled FROM pg_trigger WHERE tgname='odin_audit_append' AND tgrelid='audit_logs'::regclass")).one()
    if tuple(trigger) != (next(iter(audit.pg_triggers().values())), 'O'):
        raise MigrationError('Audit append trigger differs')
