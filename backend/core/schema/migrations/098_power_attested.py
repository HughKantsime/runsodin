"""Close a started command only with an immutable administrator attestation."""
from datetime import datetime
from importlib import import_module

from core import power_target_operation_schema as schema
from core.power_target_operation_schema import (
    FUNCTION, INDEXES, TABLE, _pg_contract, dialect, execute, indexes, one, rows, tokens,
)
from core.schema.migrator import MigrationError, acquire_schema_writer_lock

MIGRATION_ID = 'python:098-power-attested'
previous = import_module('core.schema.migrations.096_power_unsent')
legacy = previous.legacy
FIELDS = ('attested_by', 'attested_by_name', 'attested_at')
OBSERVATIONS = 'power_operation_observations'


def _replace(source, old, new, count=1):
    if source.count(old) != count:
        raise MigrationError('Power transition source differs')
    return source.replace(old, new)


def _columns(pg):
    timestamp = ' TIMESTAMP WITH TIME ZONE' if pg else ' TEXT'
    return ('attested_by ' + ('BIGINT' if pg else 'INTEGER'), 'attested_by_name TEXT',
            'attested_at' + timestamp)


def _observation_ddl(pg, *, reference=False):
    table = 'TEMP TABLE _power_observation_reference' if reference else 'TABLE ' + OBSERVATIONS
    integer = 'BIGINT' if pg else 'INTEGER'
    kind = '' if pg else " AND typeof(first_seen_boottime_ns)='integer'"
    return f'''CREATE {table} (
        operation_nonce TEXT NOT NULL,
        host_boot_id TEXT NOT NULL,
        first_seen_boottime_ns {integer} NOT NULL,
        CONSTRAINT power_observation_pk PRIMARY KEY (operation_nonce,host_boot_id),
        CONSTRAINT power_observation_time CHECK (first_seen_boottime_ns>=0{kind})
    )'''


def _elapsed(pg, now, start):
    if pg:
        return f"{now} >= {start} + interval '300 seconds'"
    return f"{now} >= strftime('%Y-%m-%dT%H:%M:%fZ',{start},'+300 seconds')"


def _checks(pg):
    outcome = _replace(schema.checks(pg)['ptop_outcome'], "'not_sent'", "'not_sent','operator_attested'")
    types = '' if pg else " AND typeof(attested_by)='integer' AND typeof(attested_by_name)='text'"
    old_enough = _elapsed(pg, 'attested_at', 'command_started_at')
    attestation = (
        "(attested_at IS NULL AND attested_by IS NULL AND attested_by_name IS NULL "
        "AND (outcome IS NULL OR outcome<>'operator_attested')) OR "
        "(state='complete' AND command_started_at IS NOT NULL AND attested_at IS NOT NULL "
        "AND attested_by IS NOT NULL AND attested_by>0 AND attested_by_name IS NOT NULL "
        "AND length(attested_by_name)>0 AND completed_at=attested_at AND changed_at=attested_at "
        "AND (" + old_enough + ") IS TRUE" + types + ")")
    return {'ptop_outcome': outcome, 'ptop_attestation': attestation}


def ddl(pg, *, reference=False):
    source = schema.ddl(pg, reference=reference)
    key = 'CONSTRAINT ptop_operation_pk'
    source = _replace(source, key, ','.join(_columns(pg)) + ',' + key)
    old = 'CONSTRAINT ptop_outcome CHECK(' + schema.checks(pg)['ptop_outcome'] + ')'
    return _replace(source, old, ','.join('CONSTRAINT '+k+' CHECK('+v+')' for k,v in _checks(pg).items()))


def _guard(pg):
    now = "pg_catalog.clock_timestamp()" if pg else "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
    age = _elapsed(pg, now, 'OLD.command_started_at')
    edge = ("((OLD.state IN ('command_started','cleanup_uncertain') AND OLD.command_started_at IS NOT NULL "
            "AND NEW.state='complete' AND NEW.attested_at IS NOT NULL AND NEW.attested_by IS NOT NULL "
            "AND NEW.attested_by_name IS NOT NULL AND NEW.completed_at=NEW.attested_at "
            "AND NEW.release_pending_at=COALESCE(OLD.release_pending_at,NEW.attested_at) "
            "AND NEW.outcome=COALESCE(OLD.outcome,'operator_attested') AND " + age + ") IS TRUE)")
    # Keep all 096 identity, revision, phase and write-once restrictions.
    predicate = _replace(previous._guard(pg), 'NOT ((OLD.state=\'cleanup_uncertain\'',
                         'NOT (' + edge + " OR (OLD.state='cleanup_uncertain'")
    phase = "NEW.state<>'release_pending'"
    predicate = _replace(predicate, phase, phase + ' AND NOT ' + edge, 2)
    differs = 'IS DISTINCT FROM' if pg else 'IS NOT'
    changes = ' OR '.join(f'NEW.{name} {differs} OLD.{name}' for name in FIELDS)
    return predicate + ' OR ((' + changes + ') AND NOT ' + edge + ')'


def _initial():
    return schema.initial() + ' OR ' + ' OR '.join('NEW.' + name + ' IS NOT NULL' for name in FIELDS)


def sqlite_triggers():
    definitions = previous.sqlite_triggers()
    definitions['ptop_insert_guard'] = _replace(definitions['ptop_insert_guard'], schema.initial(), _initial())
    definitions['ptop_update_guard'] = _replace(definitions['ptop_update_guard'], previous._guard(False), _guard(False))
    definitions['ptop_clear_observations'] = (
        f"CREATE TRIGGER ptop_clear_observations AFTER UPDATE ON {TABLE} WHEN NEW.state='complete' "
        f"BEGIN DELETE FROM {OBSERVATIONS} WHERE operation_nonce=NEW.operation_nonce; END")
    return definitions


def pg_functions():
    body = _replace(previous.pg_functions()[FUNCTION], schema.initial(), _initial())
    body = _replace(body, previous._guard(True), _guard(True))
    cleanup = ("IF NEW.state='complete' THEN DELETE FROM public." + OBSERVATIONS +
               " WHERE operation_nonce=NEW.operation_nonce; END IF; RETURN NEW;")
    return {FUNCTION: _replace(body, 'RETURN NEW;', cleanup)}


def current(c):
    if one(c, 'SELECT 1 FROM odin_schema_migrations WHERE migration_id=?', (MIGRATION_ID,)):
        return True
    # PostgreSQL historical data-only restore installs the live physical schema
    # before it imports an older ledger. Validate the full shape before adoption.
    if dialect(c) == 'postgresql':
        return bool(one(c, "SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('public.power_target_operations') "
                        "AND attname='attested_at' AND NOT attisdropped"))
    return any(row[1] == 'attested_at' for row in rows(c, 'PRAGMA table_info(power_target_operations)'))


def validate_legacy(c):
    if current(c):
        validate(c)
    else:
        previous.validate_legacy(c)


def adopt_empty(c):
    acquire_schema_writer_lock(c)
    schema.boundary(c, adoption=True)
    validate_legacy(c)
    if one(c, 'SELECT 1 FROM power_target_operations LIMIT 1'):
        raise MigrationError('Used unrecorded power storage refuses adoption')


def apply(c):
    acquire_schema_writer_lock(c)
    schema.boundary(c, adoption=True)
    if current(c):
        validate(c)
        return
    previous.validate(c)
    execute(c, _observation_ddl(dialect(c) == 'postgresql'))
    if dialect(c) == 'postgresql':
        for column in _columns(True):
            execute(c, 'ALTER TABLE public.power_target_operations ADD COLUMN ' + column)
        execute(c, 'ALTER TABLE public.power_target_operations DROP CONSTRAINT ptop_outcome')
        for name, check in _checks(True).items():
            execute(c, 'ALTER TABLE public.power_target_operations ADD CONSTRAINT ' + name + ' CHECK('+check+')')
        execute(c, 'CREATE OR REPLACE FUNCTION public.' + FUNCTION +
                '() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog, public AS $$'
                + pg_functions()[FUNCTION] + '$$')
    else:
        _rebuild_sqlite(c)


def _rebuild_sqlite(c):
    setting = one(c, 'PRAGMA legacy_alter_table')[0]
    columns = ','.join(schema.COLUMNS)
    execute(c, 'PRAGMA legacy_alter_table=ON')
    try:
        for name in previous.sqlite_triggers():
            execute(c, 'DROP TRIGGER ' + name)
        execute(c, 'ALTER TABLE power_target_operations RENAME TO __098_power_operations')
        execute(c, ddl(False))
        execute(c, f'INSERT INTO power_target_operations ({columns}) SELECT {columns} FROM __098_power_operations')
        if one(c, f'SELECT {columns} FROM __098_power_operations EXCEPT SELECT {columns} FROM power_target_operations LIMIT 1'):
            raise MigrationError('Power history copy differs')
        execute(c, 'DROP TABLE __098_power_operations')
        for sql in (*indexes(False).values(), *sqlite_triggers().values()):
            execute(c, sql)
    finally:
        execute(c, 'PRAGMA legacy_alter_table=' + str(int(setting)))


def validate_boundary(c):
    legacy._source()
    schema.boundary(c)
    _observation_shape(c)
    _shape(c)


def _observation_shape(c):
    if dialect(c) == 'sqlite':
        stored = one(c, "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (OBSERVATIONS,))
        if (not stored or tokens(stored[0]) != tokens(_observation_ddl(False))
                or one(c, 'SELECT 1 FROM sqlite_temp_master WHERE name=?', (OBSERVATIONS,))
                or one(c, "SELECT 1 FROM sqlite_master WHERE tbl_name=? AND type='trigger'", (OBSERVATIONS,))):
            raise MigrationError('Power observation table differs')
        return
    objects = rows(c, "SELECT n.nspname,p.relkind,p.relpersistence FROM pg_class p "
                   "JOIN pg_namespace n ON n.oid=p.relnamespace WHERE p.relname=?", (OBSERVATIONS,))
    if objects != [('public', 'r', 'p')] or one(c, 'SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(?)',
                                                ('public.' + OBSERVATIONS,)):
        raise MigrationError('Power observation table differs')
    execute(c, _observation_ddl(True, reference=True))
    try:
        if _pg_contract(c, 'public.' + OBSERVATIONS) != _pg_contract(c, 'pg_temp._power_observation_reference'):
            raise MigrationError('Power observation table differs')
    finally:
        execute(c, 'DROP TABLE pg_temp._power_observation_reference')


# Frozen 096 checks with the expanded source-owned reference and predicates.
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


def validate(c):
    validate_boundary(c)
    pg = dialect(c) == 'postgresql'
    predicate=' AND '.join('('+value+')' for value in (schema.checks(pg) | _checks(pg)).values())
    # IS NOT TRUE includes NULL/unknown invariants, not just a false WHERE.
    if one(c,'SELECT 1 FROM '+TABLE+' WHERE ('+predicate+') IS NOT TRUE LIMIT 1'): raise MigrationError('Power retained state differs')
    for row in rows(c,'SELECT '+','.join((*schema.TIMES, 'attested_at'))+' FROM '+TABLE):
        for value in row:
            if value is None: continue
            try:
                if dialect(c)=='postgresql':
                    if not isinstance(value,datetime) or value.tzinfo is None: raise ValueError()
                else:
                    parsed=datetime.strptime(value,'%Y-%m-%dT%H:%M:%S.%fZ')
                    if parsed.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]+'Z'!=value: raise ValueError()
            except (ValueError,TypeError,OverflowError): raise MigrationError('Power retained time differs') from None
