"""Permit one more terminal transition, only for provably unsent operations."""
from importlib import import_module

from core import power_target_operation_schema as schema
from core.power_target_operation_schema import (
    FUNCTION, INDEXES, TABLE, _pg_contract, ddl, dialect, execute, indexes, one, rows, tokens,
)
from core.schema.migrator import MigrationError, acquire_schema_writer_lock

MIGRATION_ID = 'python:096-power-unsent'
legacy = import_module('core.schema.migrations.027_power_target_operations')


def _guard(pg):
    # Keep every 027 identity, monotonicity and write-once check. Only the
    # not_sent outcome and release timestamp may be filled on this extra edge.
    predicate = schema.invalid_update(pg)
    edge = ("(OLD.state='cleanup_uncertain' AND OLD.command_started_at IS NULL "
            "AND NEW.state='complete' AND NEW.outcome IS NOT NULL AND NEW.outcome='not_sent')")
    first = "NOT ((OLD.state='preparing'"
    phase = "NEW.state<>'release_pending'"
    if predicate.count(first) != 1 or predicate.count(phase) != 2:
        raise MigrationError('Power transition source differs')
    return predicate.replace(first, 'NOT (' + edge + " OR (OLD.state='preparing'").replace(
        phase, '(' + phase + ' AND NOT ' + edge + ')')


def sqlite_triggers():
    definitions = schema.sqlite_triggers()
    definitions['ptop_update_guard'] = definitions['ptop_update_guard'].replace(
        schema.invalid_update(False), _guard(False))
    return definitions


def pg_functions():
    return {FUNCTION: schema.pg_functions()[FUNCTION].replace(schema.invalid_update(True), _guard(True))}


def _current_guard(c):
    if dialect(c) == 'sqlite':
        row = one(c, "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='ptop_update_guard'")
        return row and tokens(row[0]) == tokens(sqlite_triggers()['ptop_update_guard'])
    return one(c,
        "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure('public.power_target_operation_guard()')"
    ) == (pg_functions()[FUNCTION],)


def validate_legacy(c):
    # Data-only PostgreSQL restores install trusted current functions before
    # bootstrapping the imported ledger. Never accept a downgraded recorded guard.
    if one(c, 'SELECT 1 FROM odin_schema_migrations WHERE migration_id=?', (MIGRATION_ID,)) or _current_guard(c):
        validate(c)
    else:
        legacy.validate(c)


def adopt_empty(c):
    # Preserve 027's refusal to adopt used, unrecorded history, including
    # when the current guards predate a reconstructed ledger.
    acquire_schema_writer_lock(c)
    schema.boundary(c, adoption=True)
    validate_legacy(c)
    if one(c, 'SELECT 1 FROM power_target_operations LIMIT 1'):
        raise MigrationError('Used unrecorded power storage refuses adoption')


def apply(c):
    legacy._source()
    acquire_schema_writer_lock(c)
    schema.boundary(c, adoption=True)
    if _current_guard(c):
        validate(c)
        return
    schema.validate(c)
    if dialect(c) == 'postgresql':
        execute(c, 'CREATE OR REPLACE FUNCTION public.' + FUNCTION +
                '() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog, public AS $$'
                + pg_functions()[FUNCTION] + '$$')
    else:
        _rebuild_sqlite(c)


def _rebuild_sqlite(c):
    # Like 070, retain external references and copy the original rows before
    # installing the fresh-insert guard. 027 has no foreign keys or sequence.
    previous = one(c, 'PRAGMA legacy_alter_table')[0]
    execute(c, 'PRAGMA legacy_alter_table=ON')
    try:
        for name in schema.sqlite_triggers():
            execute(c, 'DROP TRIGGER ' + name)
        execute(c, 'ALTER TABLE power_target_operations RENAME TO __096_power_operations')
        execute(c, ddl(False))
        execute(c, 'INSERT INTO power_target_operations SELECT * FROM __096_power_operations')
        if one(c, 'SELECT * FROM __096_power_operations EXCEPT SELECT * FROM power_target_operations LIMIT 1'):
            raise MigrationError('Power history copy differs')
        execute(c, 'DROP TABLE __096_power_operations')
        for sql in (*indexes(False).values(), *sqlite_triggers().values()):
            execute(c, sql)
    finally:
        execute(c, 'PRAGMA legacy_alter_table=' + str(int(previous)))


def validate(c):
    validate_boundary(c)
    schema.validate_retained(c)


def validate_boundary(c):
    legacy._source()
    schema.boundary(c)
    _shape(c)


# 027 pins its own trigger producers inside _shape. Keep its physical checks
# here with the 096 producers, without mutating the shared frozen module.
def _shape(c):
    if dialect(c)=='sqlite':
        stored=one(c,"SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(TABLE,))
        if not stored or tokens(stored[0])!=tokens(ddl(False)): raise MigrationError('Power table shape differs')
        extra = rows(c,"SELECT name FROM sqlite_master WHERE name LIKE 'ptop_%' AND tbl_name<>?",(TABLE,))
        if extra: raise MigrationError('Power reserved object differs')
        expected = indexes(False)
        actual={n:sql for n,sql in rows(c,"SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",(TABLE,))}
        if set(actual)!=set(expected) or any(tokens(actual[n])!=tokens(expected[n]) for n in actual): raise MigrationError('Power indices differ')
        # Auto indices must be exactly the primary and nullable global request key.
        auto=[]
        for row in rows(c,'PRAGMA index_list('+TABLE+')'):
            if row[1] not in expected:
                auto.append((row[2],row[3],tuple(x[2] for x in rows(c,'PRAGMA index_info('+row[1]+')'))))
        if sorted(auto)!=[(1,'pk',('operation_nonce',)),(1,'u',('request_nonce',))]: raise MigrationError('Power keys differ')
        expected=sqlite_triggers(); actual=dict(rows(c,"SELECT name,sql FROM sqlite_master WHERE type='trigger' AND (tbl_name=? OR name LIKE 'ptop_%')",(TABLE,)))
        if set(actual)!=set(expected) or any(tokens(actual[n])!=tokens(expected[n]) for n in actual): raise MigrationError('Power triggers differ')
    else:
        if one(c,"SELECT to_regclass('pg_temp._power_target_reference')")[0] is not None: raise MigrationError('Power reference shadowed')
        execute(c,ddl(True,reference=True))
        try:
            for sql in indexes(True,reference=True).values(): execute(c,sql)
            if _pg_contract(c,'public.'+TABLE)!=_pg_contract(c,'pg_temp._power_target_reference'): raise MigrationError('Power physical shape differs')
        finally: execute(c,'DROP TABLE pg_temp._power_target_reference')
        index_names={r[0] for r in rows(c,'SELECT k.relname FROM pg_index i JOIN pg_class k ON k.oid=i.indexrelid WHERE i.indrelid=to_regclass(?)',('public.'+TABLE,))}
        if index_names != {*INDEXES,'ptop_operation_pk','ptop_request_unique'}: raise MigrationError('Power index names differ')
        functions=rows(c,"SELECT p.oid,n.nspname,p.prosrc,p.prosecdef,l.lanname,p.pronargs,p.prorettype::regtype::text,p.proconfig,p.provolatile,p.proisstrict,p.proleakproof,p.proparallel,p.prokind,p.proargdefaults,p.proacl,p.pronargdefaults,p.provariadic,p.proallargtypes,p.proargmodes,p.proargnames,p.prosupport::oid,p.procost,p.prorows FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang WHERE p.proname=?",(FUNCTION,))
        if len(functions)!=1: raise MigrationError('Power function union differs')
        oid,namespace,body,*attrs=functions[0]
        wanted=[False,'plpgsql',0,'trigger',['search_path=pg_catalog, public'],'v',False,False,'u','f',None,None,0,0,None,None,None,0,100.0,0.0]
        if namespace!='public' or body!=pg_functions()[FUNCTION] or attrs!=wanted: raise MigrationError('Power function attributes or ordered body differ')
        triggers=rows(c,"SELECT t.tgname,n.nspname,k.relname,t.tgfoid,t.tgtype,t.tgenabled,t.tgisinternal,t.tgconstraint,t.tgdeferrable,t.tginitdeferred,t.tgnargs,t.tgargs,t.tgqual::text,t.tgoldtable,t.tgnewtable FROM pg_trigger t JOIN pg_class k ON k.oid=t.tgrelid JOIN pg_namespace n ON n.oid=k.relnamespace WHERE t.tgrelid=to_regclass(?) OR t.tgname IN ('power_target_operations_row_guard','power_target_operations_no_truncate') ORDER BY t.tgname",('public.'+TABLE,))
        wanted=[(name,'public',TABLE,oid,kind,'O',False,0,False,False,0,b'',None,None,None) for name,kind in [('power_target_operations_no_truncate',34),('power_target_operations_row_guard',31)]]
        if triggers!=wanted: raise MigrationError('Power trigger footprint differs')
